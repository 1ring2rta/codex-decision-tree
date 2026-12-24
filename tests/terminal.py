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
                row.update(id=1, revision=6, decision="Use XML only", stage="applied")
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


def test():
    start()
    send("/decisions on")
    wait_for("Pending")
    send("create-item")
    wait_for("Local response 2")
    wait_for("▸ Export")
    assert active(requests[0]) and "Use CSV only" not in screen()
    key("Right", "Enter", "Down", "Enter", "Down")
    wait_for("Use CSV only")
    key("Enter")
    wait_for("Sends a user message")
    wait_for("> D01 Use CSV only")
    wait_for("[Suggestion]")
    type_text("discard-entry-3269")
    key("Escape")
    wait_for("Space")
    key("Left")
    type_text("DRAFT-123")
    key("Home", "Right")
    wait_for("→ Focus sidebar")
    key("End")
    key("Right", "Enter")
    wait_for("Sends a user message")
    send("Also export JSON")
    wait_for("Local response 4")
    wait_for("Applied")
    assert "DRAFT-123" in screen()
    assert "DRAFT-123" not in json.dumps(requests)
    user = requests[2]["input"][-1]
    assert user["role"] == "user" and "> D01" in json.dumps(user, ensure_ascii=False)
    assert "[Suggestion] Also export JSON" in json.dumps(user, ensure_ascii=False)
    assert "discard-entry-3269" not in json.dumps(requests)
    key("Space")
    wait_for("Accepted")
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
    wait_for("Sends a user message")
    send("Use XML only")
    wait_for("Awaiting Main")
    hold.set()
    wait_for("Local response 8")
    wait_for("Applied")
    assert "Use XML only" in screen()
    with sqlite3.connect(thread / "board.sqlite3") as db:
        records = [
            json.loads(r[0])
            for r in db.execute("SELECT payload FROM events ORDER BY seq")
        ]
    assert [r["revision"] for r in records] == list(range(1, 8)), records
    assert records[-1]["value"]["decision"] == "Use XML only"
    assert records[-1]["correction"] is None
    tmux("resize-window", "-t", "test", "-x", "82", "-y", "25")
    time.sleep(0.3)
    wait_for("Space accept")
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
    assert result["records"][0]["revision"] == 7
    assert result["records"][0]["decision"] == "Use XML only"
    send("/new")
    time.sleep(1.4)
    send("/decisions")
    wait_for("/decisions on to start")
    assert "▸ Export" not in screen()
    assert len(list((home / "decisions").iterdir())) == 1
    print(
        "PASS  stock CLI + sidebar, nested groups, editing, draft, idle & in-turn correction, history, off, resume, resize, tool read and new thread"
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
