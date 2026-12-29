"""Run the real TUI against a temporary localhost Responses provider, without credentials."""

import http.server
import json
import os
import re
from pathlib import Path
import shlex
import signal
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
TRIAL_RULE = "Preserve the original header order."
TRIAL_GLOBAL = "Use UTF-8 for all exports."
TRIAL_PRIVATE = "Write a second file for this trial only."
TRIAL_OTHER = "Limit the gallery to five images."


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


def record_call(request, number, args):
    """Submit the same decision batch through the tool offered by this CLI."""
    names = {t.get("name") for t in request["tools"]}
    arguments = json.dumps(args)
    if "mcp__codex_decisions" not in names and "exec" in names:
        return dict(
            type="custom_tool_call",
            call_id="call_" + number,
            name="exec",
            input="text(await tools.mcp__codex_decisions__record_decision("
            + arguments
            + "))",
        )
    return dict(
        type="function_call",
        call_id="call_" + number,
        namespace="mcp__codex_decisions",
        name="record_decision",
        arguments=arguments,
    )


def record_result(request=None):
    reply = (request or requests[-1])["input"][-1]["output"]
    if isinstance(reply, list):
        reply = reply[-1]["text"]
    result = json.loads(reply)
    if "content" in result:
        return json.loads(result["content"][0]["text"])
    return result


class Provider(http.server.BaseHTTPRequestHandler):
    def parse_request(self):
        if not super().parse_request():
            return False
        # A CLI left retrying by an interrupted test can reach a later
        # provider when the OS reuses a port. Reject it before any scenario
        # records the request or dispatches a tool.
        if not self.path.startswith(f"/{root.name}/v1/"):
            self.send_error(404)
            return False
        return True

    def log_message(self, *args):
        pass

    def title(self, request):
        return "Local response title"

    def answer(self, request, number):
        return "Local response " + number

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
        if i != "title" and "workspace-question" in txt:
            question = dict(
                id="format",
                header="Format",
                question="Which export format should we preview?",
                options=[
                    dict(label="CSV", description="Use a spreadsheet."),
                    dict(label="JSON", description="Preserve nested fields."),
                ],
            )
            item = dict(
                type="function_call",
                call_id="call_" + i,
                namespace="message_user",
                name="request_user_input",
                arguments=json.dumps(dict(questions=[question])),
            )
        elif i != "title" and any(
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
                "trial-message-0",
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
            args = {"decisions": batch}
            if "create-item Parent chat sentinel" in txt:
                batch.append(dict(fixture, decision="Parent-only detail"))
                args["intents"] = [
                    dict(quote=TRIAL_RULE, nodes=[1]),
                    dict(quote=TRIAL_GLOBAL, project=True),
                    dict(quote=TRIAL_OTHER, nodes=[2]),
                ]
            elif "trial-message-0" in txt:
                args = dict(
                    decisions=[], intents=[dict(quote=TRIAL_PRIVATE, nodes=[1])]
                )
            item = record_call(payload, i, args)
        else:
            text = self.title(payload) if i == "title" else self.answer(payload, i)
            item = dict(
                type="message",
                role="assistant",
                id="msg_" + i,
                content=[dict(type="output_text", text=text)],
            )
        self.respond(i, item, pressure="auto-pressure" in txt)

    def respond(self, i, item, *, pressure=False):
        items = item if isinstance(item, tuple) else (item,)
        events = [
            dict(type="response.created", response=dict(id="resp_" + i)),
            *(dict(type="response.output_item.done", item=part) for part in items),
            dict(
                type="response.completed",
                response=dict(
                    id="resp_" + i,
                    status="completed",
                    usage=dict(
                        input_tokens=120000 if pressure else 10,
                        output_tokens=5,
                        total_tokens=120005 if pressure else 15,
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
    result = subprocess.run(
        ["tmux", "-S", str(root / "socket"), "-f", "/dev/null", *args],
        capture_output=True,
        text=True,
    )
    if check and result.returncode:
        raise AssertionError(f"tmux {args[0]} failed: {result.stderr.strip()}")
    return result.stdout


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
        # A loopback provider needs very few workers, including on large
        # machines where each test starts an independent App Server.
        "TOKIO_WORKER_THREADS=2",
        *(["CODEX_DECISIONS_VIEW=sidebar"] if sidebar else []),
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
    # Reuse the private server across kill-session and resume. Otherwise
    # new-session can race the last session's server shutting down.
    tmux("set-option", "-s", "exit-empty", "off")
    if pick:
        # The picker closes its connection before opening the selected chat.
        wait_for("Resume a previous session")
        wait_for(pick)
        key("Enter")
    wait_for("5.4")  # The 0.180 CLI capitalizes GPT with the goal test catalog.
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
    assert "--remote unix:///tmp/decisions-" not in contents
    assert "Decisions" not in contents and "Focus sidebar" not in contents
    assert "Pending ·" not in contents and "Project graph" not in contents
    assert not re.search(r"\^\[\[\?[0-9;]*c", contents), contents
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


def wait_for(text, timeout=10, *, also=()):
    """Check related lines in the same frame, including during a split redraw."""
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        contents = screen()
        if "rejected initialize: Already initialized" in contents:
            raise AssertionError("App Server rejected a second initialize")
        if text in contents and all(part in contents for part in also):
            return contents
        time.sleep(0.12)
    raise AssertionError("missing " + " / ".join((text, *also)))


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
        # The arrow-key picker can reach rows beyond the nine number keys.
        match = re.search(r"([1-9]\d*)\. " + re.escape(item), screen())
        assert match, item
        key("Home", *(["Down"] * (int(match[1]) - 1)), "Enter")


def hop(target, *arrows):
    before = len(requests)
    key("Enter", *arrows)
    wait_for("› " + target)
    key("Enter")
    wait_for(target + "   Actions")
    key("Escape")
    assert len(requests) == before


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
    hop("D02", "Left", "Down")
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
    hop("D02", "Right")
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
    draft = chr(0x4E2D) * 2
    type_text(draft)
    lines = screen().splitlines()
    quote = next(i for i, line in enumerate(lines) if "> D07 Include schema" in line)
    assert lines[quote + 1].strip() == draft
    assert cursor() == (7, quote + 1, 1), cursor()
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
    choose("More actions", "Ask once")
    wait_for("Ask · C01")
    wait_for("Ask about these choices without changing them")
    send("What would change?")
    wait_for("Local response 15")
    assert "C02   DONE" in screen()
    assert "Ask C01" in requests[-1]["input"][-1]["content"][0]["text"]
    assert "Alternate export" in json.dumps(requests[-1]["input"][:-1])
    choose("Explore project", "View details")
    wait_for("MAIN")
    key("Escape")
    hop("C01", "Left")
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
    choose("More actions", "Ask once")
    wait_for("Ask · D01 + C02")
    send("Compare the two approaches")
    wait_for("Local response 16")
    assert "C03   DONE" in screen()
    assert "Ask D01 + C02" in requests[-1]["input"][-1]["content"][0]["text"]
    assert "Local response 15" in json.dumps(requests[-1]["input"][:-1])
    hop("D01", "Left")
    wait_for("D01   DECISION")
    choose("Explore project", "Return from link")
    hop("C02", "Left", "Down")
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
    assert "Suggested link" not in screen()
    count = len(requests)
    send("/decisions")
    wait_for("Project graph")
    key("End")
    wait_for("Derived from D01")
    wait_for("● D08")
    assert "↳ D01" not in screen()
    hop("D07", "Right")
    wait_for("● D07")
    choose("More actions", "Remove link to D08")
    wait_for("Removed link D07 ↔ D08")
    choose("Explore project", "Return from link")
    wait_for("● D08")
    assert "Suggested link" not in screen() and "Review link" not in screen()
    assert len(requests) == count
    key("Escape")
    wait_for(working + "D08")
    send("fork-work-fixture")
    wait_for(working + "D09 + D10")
    if not portable:
        assert projection(requests[-2])["work"] == ["D08"]
        assert projection(requests[-1])["work"] == ["D09", "D10"]
    send("join-work-fixture")
    wait_for(working + "D11")
    if portable:
        assert "Include local names" in json.dumps(requests[-2]["input"][-6:])
    else:
        assert projection(requests[-2])["work"] == ["D09", "D10"]
        assert projection(requests[-1])["work"] == ["D11"]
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
    # Keep the scroll fixture's unrelated D02/D07 independent. Following
    # D01 here would create provenance edges and a different map geometry.
    wait_for(("Chat only · " if portable else "Working · ") + "D01")
    send("/decisions")
    choose("More actions", "Use full conversation")
    wait_for("Focus sidebar")
    send("graph-fixture")
    wait_for("Local response 4")
    check_horizontal_scroll()
    send("/decisions")
    wait_for("★ Key")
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
    wait_for("Main input")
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
    wait_for("Main input")
    assert "Replies  " in screen() or "Index ≈ " in screen()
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
    choose("More actions", "Use full conversation")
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
    choose("More actions", "Ask once")
    send("What is the other choice?")
    wait_for("Local response 10")
    assert projection(requests[-1])["work"] == ["D07"]
    key("Escape")
    wait_for("Working · D01")
    send("auto-pressure")
    wait_for("Local response 12", 16)
    assert projection(requests[-2])["work"] == ["D01"]
    assert "Local response 9" in json.dumps(requests[-2]["input"])
    # The new path has no dependency on D01. Auto-compaction cannot
    # reintroduce its private answer in the refreshed request.
    assert projection(requests[-1])["work"] == ["D08"]
    assert "Local response 9" not in json.dumps(projection(requests[-1]))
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
    wait_for_stock(thread)
    assert (thread / "stock").is_file()
    assert not (thread / "enabled").exists()
    assert "Pending" not in screen()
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
    result = record_result()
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
    wait_for("Pending" if sidebar else "Project graph")
    send(f"create-item Parent chat sentinel. {TRIAL_RULE} {TRIAL_GLOBAL} {TRIAL_OTHER}")
    wait_for("Local response 2")
    check_exit()
    tmux("kill-session", "-t", "test")
    requests.clear()
    board = Board(home, next((home / "decisions").iterdir()).name)
    assert len(board.intents) == 3
    trial = save(board, board.rows[1], "Use TSV in this trial", [], Components(board))
    with (home / "config.toml").open("a") as config:
        config.write(f'\n[projects."{trial.tree}"]\ntrust_level = "trusted"\n')
    start("--trial", trial.token, reopen=True)
    wait_for("Working · D01")
    key("C-d")
    wait_for("shell-returned", timeout=12)
    tmux("kill-session", "-t", "test")
    initial = None
    for i in range(2):
        start("--trial", trial.token, reopen=True)
        wait_for("Working · D01")
        assert len(requests) == 2 * i
        send(f"trial-message-0 {TRIAL_PRIVATE}" if not i else "trial-message-1")
        wait_for(f"Local response {i+2}")
        payload = json.dumps(requests[-1]["input"])
        assert (
            "Use TSV in this trial" in payload and "Parent-only detail" not in payload
        )
        assert "Parent chat sentinel" not in payload
        assert TRIAL_OTHER not in payload
        request = requests[2 * i]
        if portable:
            data = json.loads(
                next(
                    item["output"]
                    for item in reversed(request["input"])
                    if item.get("name") == "decision_context"
                )
            )
        else:
            data = projection(request)
        expected = {TRIAL_RULE, TRIAL_GLOBAL}
        if i:
            expected.add(TRIAL_PRIVATE)
        assert {entry["quote"] for entry in data["user_intent"]} == expected, data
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
    send("/decisions" if sidebar else "/decision")
    wait_for("Enter Actions")
    key("Home")
    wait_for("T01   Use TSV in this trial" if sidebar else "Alternatives   T01")
    choose("More actions", "Explore alternatives")
    wait_for("New alternative")
    key("Down", "Enter")
    wait_for("Preview merge")
    key("Down", "Down", "Enter")
    wait_for("Stage files")
    wait_for("User constraints")
    wait_for(TRIAL_PRIVATE)
    wait_for("result.tsv")
    assert not (repo / "result.tsv").exists()
    key("Enter")
    wait_for("Decision review complete")
    # The graph can finish its local review before the provider receives
    # the request to check the staged implementation.
    key("Escape")
    if sidebar:
        key("Escape")
    else:
        wait_for("/decision Graph")
        assert "Next input · D01" not in screen()
        wait_for("Working · D01 + D02")
    wait_for("Local response 5")
    assert len(requests) == 5
    assert git(repo, "show", ":result.tsv") == b"name\tvalue\n"
    assert "Review D01" in json.dumps(requests[-2]["input"][-1])
    assert "trial-message-0" not in json.dumps(requests[-2]["input"])
    assert TRIAL_PRIVATE not in json.dumps(requests[-2]["input"])
    continuity = json.loads(
        next(
            item["output"]
            for item in reversed(requests[-2]["input"])
            if item.get("name") == "decision_continuity"
        )
    )
    assert {i["quote"] for i in continuity["user_intent"]} == {
        TRIAL_GLOBAL,
        TRIAL_RULE,
    }
    board.refresh()
    assert len(board.intents) == 3
    assert board.rows[1]["value"]["decision"] == "Use TSV in this trial"
    assert not board.rows[1].get("needs_review")
    check_exit()
    print(
        "PASS  scoped trial intent, exit before first message, resume, isolated trial edits, stage and review"
    )


def official_cli():
    if path := os.environ.get("CODEX_DECISIONS_CLI"):
        return Path(path).resolve(strict=True)
    dist = binary.resolve().parents[1] / "dist"
    path = dist / "upstream"
    if not os.access(path, os.X_OK):
        path = dist / "stock/bin/codex"
    return path.resolve(strict=True)


def wait_for_stock(thread):
    # The isolated tmux shell runs the CLI as its direct child. An adapter
    # could hide the graph while still hosting a stock TUI on a nested PTY.
    shell = tmux("display-message", "-p", "-t", "test", "#{pane_pid}").strip()
    children = Path(f"/proc/{shell}/task/{shell}/children")
    expected = official_cli()
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        for pid in children.read_text().split():
            process = Path("/proc") / pid
            if (process / "exe").resolve() == expected:
                # exec can expose the new executable before its argument
                # range is readable. Check the actual resume command once ready.
                try:
                    command = (process / "cmdline").read_bytes()
                except (FileNotFoundError, ProcessLookupError):
                    continue
                if not command:
                    continue
                args = command.split(b"\0")
                assert args[-3:] == [b"resume", thread.name.encode(), b""], args
                assert b"--remote" not in args
                assert b"--no-daemon" in args
                wait_for("5.4")
                return
        time.sleep(0.1)
    raise AssertionError(f"Expected the shell to launch {expected} directly")


def switch_installation(path, *, allow_portable=False):
    global portable
    assert official_cli() != path, "Pass a second official installation"
    os.environ["CODEX_DECISIONS_CLI"] = str(path)
    portable = False
    if allow_portable:
        # A release change need not change the adapter. Inspect the actual
        # installation independently of the requests checked by the test.
        script = binary.resolve().parents[1] / "scripts/build-composer.sh"
        result = subprocess.check_output([script, "--check"], text=True)
        assert ("Chat only" in result) != ("Native composition" in result)
        portable = "Chat only" in result


def resume_executable():
    """Optional second installation for tests that cross a CLI upgrade."""
    if "--resume-with" not in sys.argv:
        return None
    index = sys.argv.index("--resume-with")
    if index + 1 == len(sys.argv):
        raise SystemExit("Pass --resume-with and another CLI with native composition.")
    path = Path(sys.argv[index + 1]).resolve(strict=True)
    del sys.argv[index : index + 2]
    return path


def run(scenario=None, *, patches=False):
    """Run one scenario with an isolated home, provider and tmux socket."""
    global binary, opts, portable, root, home, repo, sidebar
    sidebar = scenario is None
    binary = Path(sys.argv[1]).absolute()
    opts = sys.argv[2:]
    resume_mode = "--test-resume" in opts
    if resume_mode:
        opts.remove("--test-resume")
    trial_mode = "--test-trial" in opts or "--test-trial-sidebar" in opts
    if trial_mode:
        sidebar = "--test-trial-sidebar" in opts
        opts.remove("--test-trial-sidebar" if sidebar else "--test-trial")
    portable = "--portable" in opts
    if portable:
        opts.remove("--portable")
    compose = "--compose" in opts
    if compose:
        opts.remove("--compose")
        opts += ["--enable", "goals"]
    sandbox = tempfile.TemporaryDirectory(prefix="decision-test-", dir="/tmp")
    root = Path(sandbox.name)
    home, repo = root / "codex", root / "repo"
    home.mkdir()
    repo.mkdir()
    (repo / ".git").mkdir()
    provider = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    # Catalogs offering persistent effort can interpret /goal <text> literally.
    # Exercise native thread goals with a model offering ordinary effort only.
    if compose or patches:
        catalog = home / "models.json"
        catalog.write_text(
            json.dumps(
                dict(
                    models=[
                        dict(
                            slug="gpt-5.4",
                            display_name="gpt-5.4",
                            shell_type="shell_command",
                            **(
                                {"apply_patch_tool_type": "freeform"} if patches else {}
                            ),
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
        (
            'approval_policy = "never"\nsandbox_mode = "workspace-write"\n'
            if patches
            else ""
        )
        + f"""
model = "gpt-5.4"
model_provider = "mock"
check_for_update_on_startup = false
[model_providers.mock]
name = "mock"
base_url = "http://127.0.0.1:{provider.server_port}/{root.name}/v1"
wire_api = "responses"
requires_openai_auth = false
supports_websockets = false
[projects."{repo}"]
trust_level = "trusted"
"""
    )
    threading.Thread(target=provider.serve_forever, daemon=True).start()

    def terminate(signum, frame):
        # Run the same cleanup as Ctrl+C when the test runner times out.
        raise SystemExit(128 + signum)

    previous = signal.signal(signal.SIGTERM, terminate)
    try:
        if scenario is not None:
            scenario()
        elif resume_mode:
            test_resume_picker()
        elif trial_mode:
            test_trial()
        elif compose or portable:
            test_compose()
        else:
            test()
    except SystemExit:
        raise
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
        signal.signal(signal.SIGTERM, previous)
        hold.set()
        review_hold.set()
        try:
            tmux("kill-server", check=False)
        finally:
            provider.shutdown()
            provider.server_close()
            sandbox.cleanup()


if __name__ == "__main__":
    run()
