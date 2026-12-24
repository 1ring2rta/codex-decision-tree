"""Run the real TUI against a temporary localhost Responses provider, without credentials."""

import http.server
import json
import os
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
    stage="planned",
)
requests = []
hold = threading.Event()
waiting = threading.Event()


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
        if i != "title" and "wait-for-steer" in txt:
            waiting.set()
            hold.wait(20)
        if i != "title" and any(
            t in txt for t in ("create-item", "> D01", "read-records")
        ):
            row = fixture.copy()
            if "Use XML only" in txt:
                row.update(id=1, revision=7, decision="Use XML only", stage="applied")
            elif "> D01" in txt:
                row.update(
                    id=1, revision=2, decision="Also export JSON", stage="applied"
                )
            batch = [] if "read-records" in txt else [row]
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
                    usage=dict(input_tokens=10, output_tokens=5, total_tokens=15),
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


def start(*args):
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
        str(binary),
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
        shlex.join(command) + "; sleep 10",
    )
    wait_for("gpt-5.4")
    time.sleep(0.6)


def screen():
    return tmux("capture-pane", "-p", "-t", "test", check=False)


def cursor():
    coords = tmux(
        "display-message", "-p", "-t", "test", "#{cursor_x} #{cursor_y} #{cursor_flag}"
    )
    return tuple(map(int, coords.split()))


def wait_for(text, timeout=10):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        if text in screen():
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
    assert active(requests[0]) and "Use CSV only" not in screen()
    key("Right", "Enter", "Down", "Enter", "Down")
    wait_for("Use CSV only")
    key("Enter")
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
    key("End")
    key("Right", "Enter")
    wait_for("Enter send to Main")
    send("Also export JSON")
    wait_for("Local response 4")
    wait_for("Pending · 0")
    wait_for("Processed  1")
    key("Enter", "Down", "Down")
    wait_for("Applied")
    wait_for("D01 Also export JSON")
    assert "DRAFT-123" in screen()
    assert "DRAFT-123" not in json.dumps(requests)
    user = requests[2]["input"][-1]
    assert user["role"] == "user" and "> D01" in json.dumps(user, ensure_ascii=False)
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
    wait_for("DRAFT-123")
    key("C-u")
    send("/decisions off")
    wait_for("Decisions disabled")
    key("Right")
    assert "Pending" not in screen()
    send("test-disabled")
    wait_for("Local response 5")
    assert not active(requests[-1])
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
    wait_for("Suggestion  Use XML only")
    hold.set()
    wait_for("Local response 8")
    wait_for("Applied")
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
    send("/new")
    time.sleep(1.4)
    send("/decisions")
    wait_for("/decisions on to start")
    assert "▸ Export" not in screen()
    assert len(list((home / "decisions").iterdir())) == 1
    print(
        "PASS  stock CLI + slash commands, sidebar, nested groups, bottom editor, immediate processing, draft, idle & in-turn correction, history, off, resume, resize, tool read and new thread"
    )


if __name__ == "__main__":
    binary = Path(sys.argv[1]).absolute()
    opts = sys.argv[2:]
    root = Path(tempfile.mkdtemp(prefix="decision-test-", dir="/tmp"))
    home, repo = root / "codex", root / "repo"
    home.mkdir()
    repo.mkdir()
    (repo / ".git").mkdir()
    provider = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    threading.Thread(target=provider.serve_forever, daemon=True).start()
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
        tmux("kill-server", check=False)
        provider.shutdown()
        shutil.rmtree(root)
