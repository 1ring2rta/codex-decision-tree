"""Run the real TUI against a temporary localhost Responses provider, without credentials."""

import http.server
import json
import os
import re
from pathlib import Path
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

fixture = dict(
    group=["Export", "Format"],
    decision="Use CSV only",
    reason="Easy to open in spreadsheets",
    impact="Nested fields may be lost",
)
requests = []
hold = threading.Event()
waiting = threading.Event()
review_ready = threading.Event()
review_hold = threading.Event()


def graph_choices():
    return [
        dict(
            fixture,
            decision=title,
            depends_on=parents,
            key=title == "Lowercase tags",
            links=[2] if title == "Include schema" else [],
        )
        for title, parents in (
            ("Bundle files", []),
            ("Lowercase tags", [1]),
            ("Prefix duplicate tags", [3, 2]),
            ("Normalize tag aliases", [3]),
            ("Generate tag index", [4, 5]),
            ("Include schema", []),
        )
    ]


class Provider(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        if not self.path.endswith("/responses"):
            return self.send_error(404)
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        # Codex can make a separate, tool-free request to generate a thread title.
        if payload.get("tools"):
            requests.append(payload)
            i = str(len(requests))
        else:
            i = "title"
        last = payload["input"][-1]
        txt = json.dumps(last, ensure_ascii=False)
        if i != "title" and "native-goal-probe" in json.dumps(payload["input"]):
            if (
                sum("native-goal-probe" in json.dumps(r["input"]) for r in requests)
                >= 2
            ):
                waiting.set()
                hold.wait(20)
        if i != "title" and "wait-for-steer" in txt:
            waiting.set()
            hold.wait(20)
        if i != "title" and any(
            t in txt
            for t in (
                "create-item",
                "Edit D01",
                "read-records",
                "graph-fixture",
                "auto-pressure",
                "derived-fixture",
                "fork-work-fixture",
                "join-work-fixture",
                "Edit D03",
                "Review D01",
            )
        ):
            row = dict(fixture, options=["Also export JSON", "Use JSON only"])
            if "Use XML only" in txt:
                row = dict(id=1, revision=7, decision="Use XML only")
            elif "Edit D01" in txt:
                row = dict(id=1, revision=2, decision="Export CSV and JSON")
            batch = [] if "read-records" in txt or "auto-pressure" in txt else [row]
            if "Review D01" in txt:
                batch = [dict(id=1, revision=2, review="keep")]
            elif "graph-fixture" in txt:
                batch = graph_choices()
            elif "fork-work-fixture" in txt:
                batch = [
                    dict(fixture, decision="Include local names", depends_on=[8]),
                    dict(fixture, decision="Publish case aliases", depends_on=[8]),
                ]
            elif "join-work-fixture" in txt:
                batch = [
                    dict(fixture, decision="Ship a single manifest", depends_on=[9, 10])
                ]
            elif "derived-fixture" in txt or "auto-pressure" in txt:
                batch = [
                    dict(
                        fixture,
                        decision="Publish the tag map",
                        suggest_link=dict(
                            id=7, reason="Both define the export contract."
                        ),
                    )
                ]
            elif "Edit D03" in txt:
                review_ready.set()
                review_hold.wait(20)
                batch = [
                    dict(id=3, revision=3, decision="Preserve tag case"),
                    dict(id=4, revision=2, review="keep"),
                    dict(id=5, revision=2, review="retire"),
                    dict(
                        fixture,
                        id=6,
                        revision=2,
                        decision="Index exact tags",
                        depends_on=[4],
                    ),
                ]
            item = dict(
                type="function_call",
                call_id="call_" + i,
                namespace="mcp__codex_decisions",
                name="record_decision",
                arguments=json.dumps({"decisions": batch}),
            )
            names = {t.get("name") for t in payload["tools"]}
            if "mcp__codex_decisions" not in names and "exec" in names:
                item = dict(
                    type="custom_tool_call",
                    call_id="call_" + i,
                    name="exec",
                    input="text(await tools.mcp__codex_decisions__record_decision("
                    + item["arguments"]
                    + "))",
                )
        else:
            item = dict(
                type="message",
                role="assistant",
                id="msg_" + i,
                content=[dict(type="output_text", text="Local response " + i)],
            )
        events = [
            dict(type="response.created", response=dict(id="resp_" + i)),
            dict(type="response.output_item.done", item=item),
            dict(
                type="response.completed",
                response=dict(
                    id="resp_" + i,
                    status="completed",
                    usage=dict(
                        input_tokens=120000 if "auto-pressure" in txt else 10,
                        output_tokens=5,
                        total_tokens=120005 if "auto-pressure" in txt else 15,
                    ),
                ),
            ),
        ]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for event in events:
            self.wfile.write(("data: " + json.dumps(event) + "\n\n").encode())


def tmux(*args, check=True):
    return subprocess.run(
        ["tmux", "-S", str(root / "socket"), "-f", "/dev/null", *args],
        capture_output=True,
        text=True,
        check=check,
    ).stdout


def start(*args, reopen=False, pick=None):
    command = [
        "env",
        "-i",
        "HOME=" + str(root),
        "CODEX_HOME=" + str(home),
        "PATH=/usr/local/bin:/usr/bin:/bin",
        "TERM=xterm-256color",
        "LANG=C.UTF-8",
        "GIT_ALLOW_PROTOCOL=file",
        *(
            [f"CODEX_DECISIONS_CLI={os.environ['CODEX_DECISIONS_CLI']}"]
            if "CODEX_DECISIONS_CLI" in os.environ
            else []
        ),
        str(binary.with_name("codex-decision-tree") if reopen else binary),
        *opts,
        *args,
    ]
    tmux(
        "new-session",
        "-d",
        "-x",
        "148",
        "-y",
        "38",
        "-s",
        "test",
        "-c",
        str(repo),
        "printf 'shell-left%105sshell-right\\n' ''; "
        + shlex.join(command)
        + "; echo shell-returned; sleep 10",
    )
    if pick:
        # The picker closes its connection before opening the selected chat.
        wait_for("Resume a previous session")
        wait_for(pick)
        key("Enter")
    wait_for("gpt-5.4")
    time.sleep(0.6)


def screen():
    return tmux("capture-pane", "-p", "-t", "test", check=False)


def cursor():
    coords = tmux(
        "display-message", "-p", "-t", "test", "#{cursor_x} #{cursor_y} #{cursor_flag}"
    )
    return tuple(map(int, coords.split()))


def check_exit(*, inline=False):
    # The final text can be painted before the TUI receives turn/completed.
    # Ctrl+D during that window disconnects a live task instead of exiting.
    for _ in range(50):
        if "esc to interrupt" not in screen():
            time.sleep(0.12)
            if "esc to interrupt" not in screen():
                break
        time.sleep(0.1)
    else:
        raise AssertionError("Turn still running before Ctrl+D")
    key("C-d")
    wait_for("shell-returned", timeout=12)
    contents = screen()
    assert "Token usage:" in contents
    assert "resume " in contents
    assert "Decisions" not in contents and "Focus sidebar" not in contents
    assert "Pending ·" not in contents and "Project graph" not in contents
    if inline:
        assert "Local response" in contents
    else:
        assert "shell-left" + " " * 105 + "shell-right" in contents
        assert "│" not in contents
    flags = tmux(
        "display-message",
        "-p",
        "-t",
        "test",
        "#{alternate_on} #{cursor_flag} #{mouse_any_flag}",
    )
    assert flags.strip() == "0 1 0", flags


def wait_for(text, timeout=10):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        contents = screen()
        if "rejected initialize: Already initialized" in contents:
            raise AssertionError("App Server rejected a second initialize")
        if text in contents:
            return
        time.sleep(0.12)
    raise AssertionError("missing " + text)


def key(*args):
    tmux("send-keys", "-t", "test", *args)
    time.sleep(0.22)


def type_text(text):
    tmux("send-keys", "-t", "test", "-l", text)
    time.sleep(0.35)


def send(text):
    type_text(text)
    key("Enter")


def active(req):
    messages = [
        json.dumps(x)
        for x in req["input"]
        if x.get("role") == "developer" and "Decision tracking is " in json.dumps(x)
    ]
    return bool(messages and "Decision tracking is ON" in messages[-1])


def check_slash_menu():
    type_text("/")
    wait_for("/model")
    lines = [line.partition("│")[0].rstrip() for line in screen().splitlines()]
    assert "› /" in lines and lines.index("› /") < len(lines) - 2
    assert any(line.startswith("› /model") for line in lines)
    assert lines[lines.index("› /") - 1].strip().startswith("/decisions ")
    assert not lines[-1].lstrip().startswith("/")


def choose(*items):
    key("Enter")
    for item in items:
        wait_for(". " + item)
        match = re.search(r"([1-9])\. " + re.escape(item), screen())
        assert match, item
        key("Home", *(["Down"] * (int(match[1]) - 1)), "Enter")


def check_graph(thread):
    send("graph-fixture")
    wait_for("Local response 12")
    wait_for("Graph · 7")
    wait_for("↗ D02")
    key("Right", "Home", "Down", "Down")
    wait_for("D03 · Pending")
    key("Left")
    assert "Prefix duplicate tags" not in screen()
    key("Right", "Down", "Home", "Enter")
    wait_for("D04   DECISION")
    choose("Explore project", "Follow link to D02")
    wait_for("D02   DECISION")
    choose("Explore project", "Return from link")
    wait_for("D04   DECISION")
    key("Escape", "Right", "k")
    wait_for("D03 · Pending")
    key("Home", "Left", "Enter")
    wait_for("Enter edit")
    assert screen().splitlines()[0].index("│") == 60
    key("Home", "Right", "Enter")
    wait_for("Pending ·")
    key("Home", "Right", "Enter")
    wait_for("Graph · 7")
    key("Space")
    wait_for("D03 · Processed")
    assert len(requests) == 12
    key("Enter")
    wait_for("Affects 3  D04 D05 D06")
    wait_for("> D03 Lowercase tags")
    send("Preserve tag case")
    wait_for("Review impact")
    wait_for("Downstream review · 3")
    assert len(requests) == 12
    key("Escape")
    wait_for("Enter review")
    key("Enter")
    wait_for("Enter Apply")
    key("Enter")
    assert review_ready.wait(5)
    wait_for("? 3 review")
    assert "decision_event" in json.dumps(requests[-1]["input"])
    assert "revision" not in json.dumps(requests[-1]["input"][-1])
    assert "Edit D03" in json.dumps(requests[-1]["input"][-1])
    key("Down")
    wait_for("D04 · Needs review")
    key("Home", "Enter")
    wait_for("Project graph")
    review_hold.set()
    wait_for("Index exact tags")
    assert "Project graph" in screen() and "Local response 14" not in screen()
    key("Escape")
    wait_for("Local response 14")
    wait_for("Graph · 6")
    wait_for("Index exact tags")
    assert "? 0 review" in screen()
    assert "DRAFT-GRAPH" not in json.dumps(requests)
    with sqlite3.connect(thread / "board.sqlite3") as db:
        rows = {
            i: json.loads(payload)
            for i, payload in db.execute("SELECT id,payload FROM events ORDER BY seq")
        }
    assert rows[1]["revision"] == 8 and rows[2]["revision"] == rows[7]["revision"] == 1
    assert rows[5]["retired"] and rows[3]["value"]["depends_on"] == [1]
    assert not any(r.get("needs_review") for r in rows.values())
    send("/decisions on")
    wait_for("Focus sidebar")
    type_text("DRAFT-GRAPH")
    key("Right")
    assert "Focus sidebar" in screen()
    key("F6")
    assert "DRAFT-GRAPH" in screen() and "Enter Actions" not in screen()
    key("C-u")
    send("/decisions")
    wait_for("Enter Actions")
    key("Home")
    choose("Explore project", "Next key decision")
    wait_for("D03   ★ KEY · Main")
    choose("Review changes")
    wait_for("D04   kept")
    wait_for("D05   retired")
    wait_for("D06   changed")
    key("Escape")
    choose("More actions", "Explore alternatives")
    wait_for("New alternative")
    key("Enter")
    wait_for("Describe an alternative")
    send("Keep original tags as metadata")
    wait_for("T01 saved locally")
    key("Enter")
    wait_for("Use decision only")
    key("Down", "Enter")
    wait_for("Review impact")
    key("Escape", "Escape", "Escape")
    wait_for("D03   ★ KEY · Main")
    assert len(requests) == 14
    choose("More actions", "Remove key mark")
    wait_for("D03   DECISION · You")
    choose("More actions", "Let Main mark key decisions")
    wait_for("D03   ★ KEY · Main")
    key("End")
    choose("Explore project", "Follow link to D02")
    wait_for("D02   DECISION")
    choose("Explore project", "Return from link")
    wait_for("D07   DECISION")
    choose("More actions", "Mark as key")
    wait_for("D07   ★ KEY · You")
    tmux("resize-window", "-t", "test", "-x", "82", "-y", "24")
    time.sleep(0.45)
    wait_for("Project graph")
    key("Enter")
    wait_for("› 1. Work from here")
    assert "Accept locally" in screen()
    key("Down", "Enter")
    wait_for("> D07 Include schema")
    type_text(chr(0x4E2D) * 2)
    assert cursor() == (7, 22, 1), cursor()
    key("Escape")
    key("Escape")
    wait_for("Ask Codex")
    key("C-y")
    wait_for("DRAFT-GRAPH")
    assert cursor()[0] == 2 + len("DRAFT-GRAPH")
    tmux("resize-window", "-t", "test", "-x", "148", "-y", "38")
    wait_for("→ Focus sidebar")
    key("C-u")
    send("/decisions clear")
    wait_for("Clear 7 decisions")
    key("Escape")
    wait_for("Clear cancelled")
    key("Escape")
    send("/decisions clear")
    wait_for("› 1. Cancel")
    key("Down", "Enter")
    wait_for("No active decisions")
    key("Escape")
    send("/decisions undo")
    wait_for("Decisions restored")
    wait_for("6 choices")
    key("End")
    wait_for("D07   ★ KEY · You")
    key("Escape")
    wait_for("Focus sidebar")
    assert len(requests) == 14
    send("/decisions")
    key("Enter", "Up", "Up", "Enter")
    wait_for("› 1. Add a note")
    key("Enter")
    wait_for("Enter save locally")
    send("Alternate export")
    wait_for("C01   LOCAL")
    assert len(requests) == 14
    key("Enter")
    wait_for("› 1. Work from here")
    assert "Edit decision" not in screen() and "Accept locally" not in screen()
    key("Escape")
    choose("Ask once")
    wait_for("Ask · C01")
    wait_for("Ask a question or describe the next task")
    send("What would change?")
    wait_for("Local response 15")
    assert "C02   DONE" in screen()
    assert "Ask C01" in requests[-1]["input"][-1]["content"][0]["text"]
    assert "Alternate export" in json.dumps(requests[-1]["input"][:-1])
    choose("View details")
    wait_for("MAIN")
    key("Escape")
    choose("Explore project", "Follow link to C01")
    wait_for("C01   LOCAL")
    choose("Explore project", "Return from link")
    wait_for("C02   DONE")
    key("Escape")
    wait_for("Focus sidebar")
    send("/decisions")
    wait_for("C02   DONE")
    key("Enter", "Up", "Enter")
    wait_for("› 1. Read all")
    key("Enter")
    wait_for("Read all")
    wait_for("Include schema")
    wait_for("Use XML only")
    wait_for("Alternate export")
    wait_for("Local response 15")
    key("Escape")
    wait_for("C02   DONE")
    key("Escape")
    assert len(requests) == 15
    send("/decisions")
    choose("More actions", "Select to combine")
    key("Home")
    choose("Ask once")
    wait_for("Ask · D01 + C02")
    send("Compare the two approaches")
    wait_for("Local response 16")
    assert "C03   DONE" in screen()
    assert "Ask D01 + C02" in requests[-1]["input"][-1]["content"][0]["text"]
    assert "Local response 15" in json.dumps(requests[-1]["input"][:-1])
    choose("Explore project", "Follow link to D01")
    wait_for("D01   DECISION")
    choose("Explore project", "Return from link")
    choose("Explore project", "Follow link to C02")
    wait_for("C02   DONE")
    key("Escape")
    wait_for("Focus sidebar")


def projection(req):
    texts = [
        c["text"]
        for item in req["input"]
        for c in item.get("content", [])
        if isinstance(c, dict)
        and c.get("text", "").startswith("<external_decision_context>")
    ]
    assert len(texts) == 1, texts
    return json.loads(texts[0].split(">", 1)[1].split("</", 1)[0])


def check_derived():
    working = "Chat only · " if portable else "Working · "
    wait_for(working + "D08")
    wait_for("Suggested link")
    count = len(requests)
    send("/decisions")
    wait_for("Suggested link  D08 ↔ D07")
    key("End")
    wait_for("Derived from D01")
    wait_for("● D08")
    assert "↳ D01" not in screen()
    choose("Review link D08 ↔ D07")
    wait_for("Both define the export contract.")
    wait_for("Add link")
    key("Enter")
    wait_for("Linked D08 ↔ D07")
    assert "Suggested link" not in screen()
    assert len(requests) == count
    key("Escape")
    wait_for(working + "D08")
    send("fork-work-fixture")
    wait_for(working + "D09 + D10")
    if not portable:
        # The currently running turn stays on D08, including tool follow-ups.
        assert projection(requests[-1])["work"] == ["D08"]
    send("join-work-fixture")
    wait_for(working + "D11")
    if portable:
        assert "Include local names" in json.dumps(requests[-2]["input"][-6:])
    else:
        assert projection(requests[-1])["work"] == ["D09", "D10"]
    send("read-next-position")
    wait_for(f"Local response {count+5}")
    if portable:
        assert "Ship a single manifest" in json.dumps(requests[-1]["input"][-6:])
    else:
        context = projection(requests[-1])
        assert context["work"] == ["D11"]
        assert [d["id"] for d in context["choices"]] == ["D11", "D09", "D10", "D08"]


def check_horizontal_scroll():
    tmux("resize-window", "-t", "test", "-x", "74", "-y", "25")
    time.sleep(0.4)
    send("/decisions")
    wait_for("3–4 / 4")
    wait_for("From D04 D05")
    lines = screen().splitlines()
    y = next(i for i, line in enumerate(lines, 1) if re.fullmatch("─+━+", line))
    type_text(f"\033[<0;65;{y}M\033[<32;1;{y}M\033[<0;1;{y}m")
    wait_for("1–2 / 4")
    assert "From D01" in screen() and "From D04 D05" not in screen()
    type_text("\033[<67;15;8M")
    wait_for("2–3 / 4")
    assert "From D03" in screen() and "From D04 D05" not in screen()
    type_text(f"\033[<0;73;{y}M\033[<0;73;{y}m")
    wait_for("3–4 / 4")
    wait_for("From D04 D05")
    key("Home")
    wait_for("1–2 / 4")
    key("Escape")
    tmux("resize-window", "-t", "test", "-x", "148", "-y", "38")
    wait_for("Focus sidebar")
    assert len(requests) == 4


def test_compose():
    start()
    send("/decisions on")
    wait_for("Pending")
    send("create-item")
    wait_for("Local response 2")
    send("graph-fixture")
    wait_for("Local response 4")
    check_horizontal_scroll()
    send("/decisions")
    wait_for("Derived from")
    assert "⚑" not in screen()
    wait_for("Main input")
    choose("Explore project", "Next frontier")
    wait_for("D06   DECISION")
    wait_for("From D04 D05")
    wait_for("↳ D01")
    assert len(requests) == 4
    key("Home")
    wait_for("● D01")
    if portable:
        wait_for("Chat only · Full history")
    choose("Work from here")
    if portable:
        wait_for("Chat only · D01")
        send("portable-test")
        wait_for("Local response 5")
        assert "Use CSV only" in json.dumps(requests[-1]["input"][-6:])
        assert "decision_context" in json.dumps(requests[-1]["input"])
        assert "portable-test" == requests[-1]["input"][-1]["content"][0]["text"]
        assert "Local response 4" in json.dumps(requests[-1]["input"])
        send("derived-fixture")
        wait_for("Local response 7")
        check_derived()
        print("PASS  portable chat selection after changing the official CLI")
        return
    wait_for("Working · D01")
    send("branch-alpha")
    wait_for("Local response 5")
    assert projection(requests[-1])["work"] == ["D01"]
    assert requests[-1]["input"][-1]["content"][0]["text"] == "branch-alpha"
    send("/decisions")
    key("End")
    wait_for("● D07")
    wait_for("Working · D01")
    wait_for("Indexed replies")
    assert len(requests) == 5
    choose("Work from here")
    wait_for("Working · D07")
    parent = next((home / "decisions").iterdir())
    check_exit()
    tmux("kill-server")
    time.sleep(0.6)
    start("resume", parent.name)
    wait_for("Working · D07")
    send("branch-beta")
    wait_for("Local response 6")
    beta = requests[-1]
    assert [r["id"] for r in projection(beta)["choices"]] == ["D07"]
    text = json.dumps(beta["input"])
    assert "branch-alpha" in text and "Local response 5" not in text, text[-1200:]
    for item in beta["input"]:
        if item["type"] in ("function_call", "custom_tool_call"):
            assert sum(i.get("call_id") == item["call_id"] for i in beta["input"]) == 2
    send("/decisions")
    choose("More actions", "Select to combine")
    key("Home")
    wait_for("D01 + D07")
    wait_for("● D01")
    wait_for("● D07")
    choose("Work from 2 cards")
    wait_for("Working · D01 + D07")
    send("both")
    wait_for("Local response 7")
    merged = requests[-1]
    assert projection(merged)["work"] == ["D01", "D07"]
    assert all(f"Local response {i}" in json.dumps(merged["input"]) for i in (5, 6))
    send("/decisions")
    choose("Use full conversation")
    send("normal-chat")
    wait_for("Local response 8")
    assert "<external_decision_context>" not in json.dumps(requests[-1]["input"])
    send("/decisions")
    key("Home")
    choose("Work from here")
    wait_for("Working · D01")
    send("/fork")
    time.sleep(2.5)
    wait_for("Working · D01")
    children = [d for d in (home / "decisions").iterdir() if d != parent]
    assert len(children) == 1, children
    send("/compact")
    wait_for("Context compacted", 20)
    send("recover-history")
    wait_for("Local response 9")
    recovered = projection(requests[-1])
    assert recovered["work"] == ["D01"]
    assert "Local response 5" in json.dumps(
        recovered
    ) and "Local response 6" not in json.dumps(recovered), recovered
    send("/decisions")
    key("End")
    choose("Ask once")
    send("What is the other choice?")
    wait_for("Local response 10")
    assert projection(requests[-1])["work"] == ["D07"]
    key("Escape")
    wait_for("Working · D01")
    send("auto-pressure")
    wait_for("Local response 12", 16)
    assert projection(requests[-1])["work"] == ["D01"]
    assert "Local response 9" in json.dumps(projection(requests[-1])), projection(
        requests[-1]
    )
    check_derived()
    send("/goal native-goal-probe")
    assert waiting.wait(12), "Expected an automatic /goal continuation"
    assert projection(requests[-1])["work"] == ["D11"]
    assert "Continue working toward the active thread goal" in json.dumps(
        requests[-1]["input"]
    )
    assert active(requests[-1]), "Goal lost decision recording instructions"
    send("/goal pause")
    wait_for("Goal paused")
    hold.set()
    print(
        "PASS  real model inputs, resume, fork, reversible selection, merge, retained tool pairs, Ask once, automatic compaction, /compact, /goal continuation and pause"
    )


def test():
    start()
    # Losing the word boundary past the command limit used to leave the
    # adapter out of sync with an empty native composer.
    type_text("x" * 40)
    key("C-w")
    send("/decisions")
    wait_for("OFF · read-only")
    assert "Unrecognized command" not in screen()
    key("Escape")
    # Previously the on-screen command looked right but leaked to the stock
    # slash dispatcher after a correction or an edit to the previous draft.
    type_text("draft")
    key("C-w")
    type_text("/decisioms")
    key("BSpace", "BSpace", "n", "s", "Space", "Enter")
    wait_for("OFF · read-only")
    assert "Unrecognized command" not in screen()
    key("Escape")
    type_text("/decisons")
    key("Left", "Left", "Left", "i", "Enter")
    wait_for("OFF · read-only")
    assert "Unrecognized command" not in screen()
    key("Escape")
    assert not requests
    check_slash_menu()
    key("Up")
    wait_for("› /decisions")
    key("Down")
    wait_for("› /model")
    type_text("de")
    wait_for("› /delete")
    key("Down")
    wait_for("› /decisions")
    key("Enter")
    wait_for("OFF · read-only")
    key("Escape")
    send("/dec")
    wait_for("OFF · read-only")
    key("Escape")
    check_slash_menu()
    type_text("dec")
    key("Tab")
    assert "› /decisions" in [
        line.partition("│")[0].rstrip() for line in screen().splitlines()
    ]
    type_text(" on")
    wait_for("› /decisions on")
    key("Enter")
    wait_for("Pending")
    assert not requests and "/decisions on" not in screen()
    check_slash_menu()
    type_text("m")
    assert "review decisions" not in screen()
    assert "› /m" in [line.partition("│")[0].rstrip() for line in screen().splitlines()]
    key("C-u")
    send("create-item")
    wait_for("Local response 2")
    assert requests[0]["input"][-1]["content"][0]["text"] == "create-item"
    wait_for("▸ Export")
    assert "Organize it now" in json.dumps(requests[0]["input"])
    assert active(requests[0]) and "Use CSV only" not in screen()
    assert "multiple reasonable choices" in json.dumps(requests[0]["input"])
    key("Right", "Enter", "Down", "Enter", "Down")
    wait_for("Use CSV only")
    assert "Planned" not in screen()
    key("Enter")
    wait_for("› 1. Also export JSON")
    wait_for("3. Other")
    key("Up", "Enter")
    wait_for("Enter send to Main")
    wait_for("> D01 Use CSV only")
    lines = screen().splitlines()
    assert "> D01 Use CSV only" in lines[-4]
    assert "D01 Use CSV only" in " ".join(lines[:-5])
    assert not lines[-3].partition("│")[2].strip()
    assert "─" * 20 in lines[-2] and "Esc cancel" in lines[-1]
    x, y, visible = cursor()
    assert x == 103 and y == len(lines) - 3 and visible
    type_text(chr(0x4E2D) * 2)
    assert screen().splitlines()[-3].partition("│")[2].strip() == chr(0x4E2D) * 2
    assert cursor() == (x + 4, y, 1)
    key("Left")
    assert cursor() == (x + 2, y, 1)
    key("End")
    assert cursor() == (x + 4, y, 1)
    type_text("discard-entry-3269")
    key("Escape")
    wait_for("Space")
    key("Left")
    assert cursor()[0] == 2
    type_text("DRAFT-123")
    key("Home", "Right")
    wait_for("→ Focus sidebar")
    key("End", "Right")
    assert "Focus sidebar" in screen() and cursor()[0] == 11
    key("F6")
    assert "DRAFT-123" in screen() and "Enter Actions" not in screen()
    key("C-u")
    send("/decisions")
    wait_for("Enter Actions")
    key("Enter", "Down")
    wait_for("› 2. Edit decision")
    assert len(requests) == 2 and "DRAFT-123" not in screen()
    key("Enter")
    wait_for("2. Use JSON only")
    key("1")
    wait_for("Enter send to Main")
    assert "Also export JSON" in screen() and len(requests) == 2
    key("C-w", "C-y", "Enter")
    wait_for("Export CSV and JSON")
    key("Escape")
    wait_for("Local response 4")
    assert "DRAFT-123" not in screen()
    key("C-u")
    key("Right")
    wait_for("Pending · 0")
    wait_for("Processed  1")
    key("Enter", "Down", "Down")
    wait_for("D01 Export CSV and JSON")
    sidebar = "\n".join(line.partition("│")[2] for line in screen().splitlines())
    assert "Use CSV only" not in sidebar and fixture["impact"] not in sidebar
    assert "DRAFT-123" not in json.dumps(requests)
    user = requests[2]["input"][-1]
    assert user["role"] == "user" and "Edit D01" in json.dumps(user, ensure_ascii=False)
    assert user["content"][0]["text"].splitlines()[1:] == ["Also export JSON"]
    assert "discard-entry-3269" not in json.dumps(requests)
    key("Enter")
    wait_for("Restored")
    key("Down", "Down", "Space")
    wait_for("Processed  1")
    assert len(requests) == 4
    key("Enter")
    wait_for("Back to pending")
    key("Down", "Down", "Enter")
    wait_for("Restored")
    key("Escape")
    key("C-u")
    thread = next((home / "decisions").iterdir())
    send("/decisions off")
    time.sleep(2.2)
    assert (thread / "stock").is_file()
    assert not (thread / "enabled").exists()
    assert "Pending" not in screen()
    wait_for("gpt-5.4")
    type_text("/")
    wait_for("› /model")
    assert "/decisions " not in screen()
    key("C-u")
    send("test-disabled")
    wait_for("Local response 5")
    assert "mcp__codex_decisions" not in json.dumps(requests[-1]["tools"])
    assert "test-disabled" in json.dumps(requests[-1]["input"][-1])
    check_exit()
    tmux("kill-server")
    time.sleep(0.6)
    start("resume", thread.name, reopen=True)
    send("/decisions")
    wait_for("OFF")
    wait_for("read-only")
    wait_for("Export")
    key("Escape")
    send("/decisions on")
    wait_for("Pending")
    thread = next((home / "decisions").iterdir())
    tmux("kill-server")
    time.sleep(2.2)
    start("resume", thread.name)
    wait_for("▸ Export")
    assert "Pending" in screen()
    send("wait-for-steer")
    assert waiting.wait(5)
    key("Right", "Enter", "Down", "Enter", "Down", "Enter")
    wait_for("Enter send to Main")
    type_text("Use XML only")
    steady = cursor()
    time.sleep(0.5)
    assert steady[0] > 100 and cursor() == steady
    key("Enter")
    wait_for("Pending · 0")
    wait_for("Processed  1")
    assert not hold.is_set()
    key("Enter", "Down", "Down")
    wait_for("D01 Use XML only")
    sidebar = "\n".join(line.partition("│")[2] for line in screen().splitlines())
    assert "Export CSV and JSON" not in sidebar
    hold.set()
    wait_for("Local response 8")
    assert "D01 Use XML only" in screen() and "Processed · 1" in screen()
    key("Down", "Enter")
    wait_for("Pending · 0")
    with sqlite3.connect(thread / "board.sqlite3") as db:
        records = [
            json.loads(r[0])
            for r in db.execute("SELECT payload FROM events ORDER BY seq")
        ]
    assert [r["revision"] for r in records] == list(range(1, 9)), records
    assert records[-1]["value"]["decision"] == "Use XML only"
    assert records[-1]["correction"] is None
    assert [r["processed"] for r in records] == [
        False,
        True,
        True,
        False,
        True,
        False,
        True,
        True,
    ]
    assert [r["aligned"] for r in records] == [
        False,
        False,
        False,
        False,
        True,
        False,
        False,
        False,
    ]
    tmux("resize-window", "-t", "test", "-x", "82", "-y", "25")
    time.sleep(0.3)
    wait_for("Enter view processed")
    key("Left")
    tmux("resize-window", "-t", "test", "-x", "148", "-y", "38")
    wait_for("→ Focus sidebar")
    time.sleep(0.35)
    send("read-records")
    wait_for("Local response 10")
    reply = requests[-1]["input"][-1]["output"]
    if isinstance(reply, list):
        reply = reply[-1]["text"]
    result = json.loads(reply)
    if "content" in result:
        result = json.loads(result["content"][0]["text"])
    assert result["records"][0]["revision"] == 8
    assert result["records"][0]["processed"]
    assert result["records"][0]["decision"] == "Use XML only"
    assert "stage" not in result["records"][0]
    check_graph(thread)
    send("/new")
    time.sleep(1.4)
    send("/decisions")
    wait_for("Enter Turn on tracking")
    assert "▸ Export" not in screen()
    assert len(list((home / "decisions").iterdir())) == 1
    key("Enter")
    wait_for("Pending · 0")
    assert len(requests) == 16
    tmux("kill-server")
    time.sleep(0.6)
    start("--no-alt-screen")
    send("/decisions on")
    wait_for("Pending")
    send("inline-exit-test")
    wait_for("Local response 17")
    check_exit(inline=True)
    print(
        "PASS  stock CLI + slash commands, sidebar, nested groups, bottom editor, immediate processing, draft, idle & in-turn correction, history, off, resume, resize, tool read, multi-line canvas, native list controls, option preview, Other, read all, attachments, combined follow-ups, native handoff, opt-in resume, key overrides, clear and undo, downstream review and new thread"
    )


def test_resume_picker():
    start(reopen=True)
    send("/decisions on")
    wait_for("Pending")
    send("create-item")
    wait_for("Local response 2")
    wait_for("▸ Export")
    thread = next((home / "decisions").iterdir())
    check_exit()
    tmux("kill-server")
    time.sleep(0.6)

    start("resume", reopen=True, pick="create-item")
    wait_for("▸ Export")
    send("/decisions")
    wait_for("Project graph")
    wait_for("Use CSV only")
    assert len(requests) == 2
    key("Escape")
    send("read-records")
    wait_for("Local response 4")
    assert "Use CSV only" in json.dumps(requests[-1]["input"][-1])
    assert list((home / "decisions").iterdir()) == [thread]
    check_exit()
    print("PASS  startup resume picker, saved graph and decision tool after reconnect")


def test_trial():
    sys.path.insert(0, str(binary.parent.parent / "plugin"))
    from board import Board
    from components import Components
    from trials import save, Trial, git

    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.org",
            "commit",
            "--allow-empty",
            "-qm",
            "Base",
        ],
        check=True,
    )
    start()
    send("/decisions on")
    wait_for("Pending")
    send("create-item Parent chat sentinel")
    wait_for("Local response 2")
    check_exit()
    tmux("kill-session", "-t", "test")
    requests.clear()
    board = Board(home, next((home / "decisions").iterdir()).name)
    board.record(dict(decisions=[dict(fixture, decision="Parent-only detail")]))
    trial = save(board, board.rows[1], "Use TSV in this trial", [], Components(board))
    with (home / "config.toml").open("a") as config:
        config.write(f'\n[projects."{trial.tree}"]\ntrust_level = "trusted"\n')
    start("--trial", trial.token, reopen=True)
    wait_for("Working · D01")
    key("C-d")
    wait_for("shell-returned", timeout=12)
    tmux("kill-session", "-t", "test")
    for i in range(2):
        start("--trial", trial.token, reopen=True)
        wait_for("Working · D01")
        assert len(requests) == i
        send(f"trial-message-{i}")
        wait_for(f"Local response {i+1}")
        payload = json.dumps(requests[-1]["input"])
        assert (
            "Use TSV in this trial" in payload and "Parent-only detail" not in payload
        )
        assert "Parent chat sentinel" not in payload
        assert "trial-message-0" in payload
        thread = Trial.find(home, trial.token).data["thread"]
        assert thread and thread != board.thread
        if i:
            assert thread == initial
        initial = thread
        check_exit()
        tmux("kill-session", "-t", "test")
    (trial.tree / "result.tsv").write_text("name\tvalue\n")
    git(trial.tree, "add", "result.tsv")
    git(
        trial.tree,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.org",
        "commit",
        "-qm",
        "Trial",
    )
    start("resume", board.thread)
    send("/decisions")
    wait_for("Enter Actions")
    key("Home")
    wait_for("T01   Use TSV in this trial")
    choose("More actions", "Explore alternatives")
    wait_for("New alternative")
    key("Down", "Enter")
    wait_for("Preview merge")
    key("Down", "Down", "Enter")
    wait_for("Stage files")
    wait_for("result.tsv")
    assert not (repo / "result.tsv").exists()
    key("Enter")
    wait_for("Decision review complete")
    assert git(repo, "show", ":result.tsv") == b"name\tvalue\n"
    assert "Review D01" in json.dumps(requests[-2]["input"][-1])
    assert "trial-message-0" not in json.dumps(requests[-2]["input"])
    board.refresh()
    assert board.rows[1]["value"]["decision"] == "Use TSV in this trial"
    assert not board.rows[1].get("needs_review")
    key("Escape", "Escape")
    wait_for("Local response 4")
    check_exit()
    print(
        "PASS  isolated trial, exit before first message, resume, stage files and review in the original thread"
    )


if __name__ == "__main__":
    binary = Path(sys.argv[1]).absolute()
    opts = sys.argv[2:]
    resume_mode = "--test-resume" in opts
    if resume_mode:
        opts.remove("--test-resume")
    trial_mode = "--test-trial" in opts
    if trial_mode:
        opts.remove("--test-trial")
    portable = "--portable" in opts
    if portable:
        opts.remove("--portable")
    compose = "--compose" in opts
    if compose:
        opts.remove("--compose")
        opts += ["--enable", "goals"]
    root = Path(tempfile.mkdtemp(prefix="decision-test-", dir="/tmp"))
    home, repo = root / "codex", root / "repo"
    home.mkdir()
    repo.mkdir()
    (repo / ".git").mkdir()
    provider = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    threading.Thread(target=provider.serve_forever, daemon=True).start()
    # Catalogs offering persistent effort can interpret /goal <text> literally.
    # Exercise native thread goals with a model offering ordinary effort only.
    if compose:
        catalog = home / "models.json"
        catalog.write_text(
            json.dumps(
                dict(
                    models=[
                        dict(
                            slug="gpt-5.4",
                            display_name="gpt-5.4",
                            shell_type="shell_command",
                            visibility="list",
                            priority=1,
                            supported_in_api=True,
                            supported_reasoning_levels=[
                                dict(effort="medium", description="Standard")
                            ],
                            support_verbosity=False,
                            context_window=128000,
                            auto_compact_token_limit=96000,
                            experimental_supported_tools=[],
                            model_messages=dict(instructions_template="Test model"),
                            truncation_policy=dict(mode="tokens", limit=10000),
                        )
                    ]
                )
            )
        )
        opts += ["-c", f'model_catalog_json="{catalog}"']
    (home / "config.toml").write_text(
        f"""
model = "gpt-5.4"
model_provider = "mock"
check_for_update_on_startup = false
[model_providers.mock]
name = "mock"
base_url = "http://127.0.0.1:{provider.server_port}/v1"
wire_api = "responses"
requires_openai_auth = false
supports_websockets = false
[projects."{repo}"]
trust_level = "trusted"
"""
    )
    try:
        if resume_mode:
            test_resume_picker()
        elif trial_mode:
            test_trial()
        elif compose or portable:
            test_compose()
        else:
            test()
    except BaseException:
        print(screen())
        for req in requests[-6:]:
            print(
                "tracking",
                active(req),
                [t.get("name") for t in req.get("tools", [])],
                json.dumps(req["input"][-1], ensure_ascii=False)[-380:],
            )
        for log in home.glob("log/*.log"):
            print(log.read_text(errors="replace")[-1050:])
        raise
    finally:
        hold.set()
        review_hold.set()
        tmux("kill-server", check=False)
        provider.shutdown()
        shutil.rmtree(root)
