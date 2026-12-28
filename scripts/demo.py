"""Play the recorded UCI HAR example through the real decision tool and TUI."""

import csv
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import select
import socket
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
START = "Scripted UCI HAR demo · Choose a validation split for logistic regression."
PERSON = "Split by person. Hold out three people per fold."
CATALOG = """{"models":[{
  "slug":"har-replay", "display_name":"Scripted UCI HAR demo",
  "shell_type":"shell_command", "visibility":"list", "priority":1,
  "supported_in_api":true, "context_window":128000, "experimental_supported_tools":[],
  "supported_reasoning_levels":[{"effort":"medium","description":"Scripted replay"}],
  "support_verbosity":false, "model_messages":{"instructions_template":"Recorded example"},
  "truncation_policy":{"mode":"tokens","limit":10000}
}]}"""
SPLIT = dict(
    group=["Validation"],
    decision="Split by window",
    key=True,
    options=[PERSON],
    reason="Estimate accuracy on random windows of phone motion.",
    impact="The same person can appear in training and validation.",
)
TRAIN = [
    dict(
        group=["Folds"],
        decision="Shuffle windows within each activity",
        depends_on=[1],
        reason="Permute the fold labels for each activity.",
        impact="The class counts match across the two splits.",
    ),
    dict(
        group=["Metric"],
        decision="Pool window accuracy",
        depends_on=[1],
        reason="Score one held-out prediction per window.",
        impact="People with more windows count more.",
    ),
    dict(
        group=["Inputs"],
        decision="Use all 561 features",
        reason="Use the supplied sensor features.",
        impact="Both validation runs use identical inputs.",
    ),
]


def scores(rows):
    for split in ("window", "person"):
        correct = sum(r[split + "_prediction"] == r["actual"] for r in rows)
        yield f"{correct/len(rows):.2%} ({correct:,}/{len(rows):,})"


def record(call_id, **args):
    return dict(
        type="function_call",
        call_id=call_id,
        namespace="mcp__codex_decisions",
        name="record_decision",
        arguments=json.dumps(args),
    )


class Replay(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, data):
        if not data.get("tools"):
            return "Scripted UCI HAR demo"
        last = data["input"][-1]
        demo = self.server
        if demo.tour:
            return demo.tour.reply(data, record)
        if demo.pending and last.get("call_id") == demo.pending:
            demo.pending = None
            output = last["output"]
            text = output if isinstance(output, str) else output[-1]["text"]
            if json.loads(text).get("saved"):
                demo.step += 1
                return demo.messages[demo.step]
            return "Scripted demo · The decision update failed. Exit with Ctrl+D and restart."
        if last.get("role") != "user":
            return demo.messages[demo.step]
        text = last["content"][0].get("text", "").strip()
        if demo.step == 0 and text == START:
            decisions = [SPLIT]
        elif demo.step == 1 and text == "train":
            decisions = TRAIN
        elif demo.step == 2 and text == "Edit D01\n" + PERSON:
            event = next(
                (
                    json.loads(i["output"])
                    for i in reversed(data["input"])
                    if i.get("name") == "decision_event"
                ),
                {},
            )
            refs = {r["id"]: r["revision"] for r in event.get("review", [])}
            if event.get("id") != 1 or set(refs) != {2, 3}:
                return "Scripted demo · The map changed. Exit with Ctrl+D and restart."
            decisions = [
                dict(id=1, revision=event["revision"], decision=PERSON),
                dict(id=2, revision=refs[2], review="retire"),
                dict(id=3, revision=refs[3], review="keep"),
            ]
        else:
            return "Scripted demo · Only train and the suggested D01 edit are available. Press Ctrl+D to exit."
        if not any(t.get("name") == "mcp__codex_decisions" for t in data["tools"]):
            return "Scripted demo · Tracking is unavailable. Press Ctrl+D to exit."
        demo.pending = uuid4().hex
        return record(demo.pending, decisions=decisions)

    def do_POST(self):
        if self.path != "/v1/responses":
            return self.send_error(404)
        length = int(self.headers.get("Content-Length", 0))
        if not 0 < length <= 8 * 1024 * 1024:
            return self.send_error(413)
        try:
            item = self.reply(json.loads(self.rfile.read(length)))
        except (ValueError, TypeError, KeyError, IndexError, AttributeError):
            return self.send_error(400)
        uid = uuid4().hex
        if isinstance(item, str):
            item = dict(
                type="message",
                role="assistant",
                id="msg_" + uid,
                content=[dict(type="output_text", text=item)],
            )
        response = dict(id="resp_" + uid)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for event in (
            dict(type="response.created", response=response),
            dict(type="response.output_item.done", item=item),
            dict(
                type="response.completed", response=dict(response, status="completed")
            ),
        ):
            self.wfile.write(("data: " + json.dumps(event) + "\n\n").encode())


@contextmanager
def display(env):
    # The isolated demo never receives a tmux socket or a command channel.
    for key in (
        "TERM_PROGRAM",
        "LC_TERMINAL",
        "CODEX_DECISIONS_GRAPHICS",
        "CODEX_DECISIONS_TMUX_IMAGES",
    ):
        if value := os.environ.get(key):
            env[key] = value
    if not os.environ.get("TMUX"):
        yield ()
        return
    env["TERM_PROGRAM"] = "tmux"
    if env.get("CODEX_DECISIONS_GRAPHICS", "auto").lower() not in ("auto", "sixel"):
        yield ()
        return
    sys.path.insert(0, str(ROOT / "plugin"))
    from graphics import tmux_sixel
    from tmux_images import PaneImages, WindowChanges

    pane = os.environ.get("TMUX_PANE", "")
    images = PaneImages(pane)
    try:
        parent, child = socket.socketpair(type=socket.SOCK_SEQPACKET)
    except OSError:
        yield ()
        return

    def reply():
        with parent:
            events = None
            try:
                while True:
                    if (
                        events
                        and parent not in select.select([parent, events], [], [])[0]
                    ):
                        try:
                            visible = events.read()
                        except (OSError, EOFError):
                            events.close()
                            events = None
                            parent.sendall(b"~")
                            continue
                        if visible is not None:
                            if not visible:
                                images.close(hidden=True)
                            parent.sendall(b">" if visible else b"<")
                        continue
                    command = parent.recv(1)
                    if command == b"?":
                        size = tmux_sixel(pane) or (0, 0)
                        parent.sendall(struct.pack("!HH", *size))
                    elif command in (b"+", b"!"):
                        client = images.open(retry=command == b"!")
                        parent.sendall(
                            struct.pack("!IIII", *client) if client else b"-"
                        )
                    elif command == b"w" and images.client:
                        try:
                            events = events or WindowChanges(pane)
                        except (OSError, ValueError, subprocess.SubprocessError):
                            parent.sendall(b"-")
                        else:
                            parent.sendall(b"1")
                    elif command == b"-":
                        if events:
                            events.close()
                            events = None
                        images.close()
                        parent.sendall(b"-")
                    else:
                        break
            except (OSError, struct.error):
                pass
            finally:
                if events:
                    events.close()
                images.close()

    worker = Thread(target=reply, daemon=True)
    worker.start()
    try:
        with child:
            env["CODEX_DECISIONS_DISPLAY_FD"] = str(child.fileno())
            yield (child.fileno(),)
    finally:
        worker.join(timeout=1)


def run():
    if sys.argv[1:] not in ([], ["map"]) or not (
        sys.stdin.isatty() and sys.stdout.isatty()
    ):
        raise SystemExit(
            "Run codex-decision-tree --demo [map] in an interactive terminal."
        )
    if (ROOT / "dist/disabled").exists() or not (
        ROOT / "dist/deps/websockets"
    ).is_dir():
        raise SystemExit(
            "Enable the installed decision adapter before running the demo."
        )
    validation = ROOT / "docs/validation"
    with (validation / "predictions.csv").open() as stream:
        rows = list(csv.DictReader(stream))
    window, person = scores(rows)
    tour = None
    if sys.argv[1:]:
        sys.path.insert(0, str(ROOT / "scripts"))
        from map_demo import MapTour

        tour = MapTour(validation / "map.json", rows, window, person)
    with TemporaryDirectory(prefix="har-demo-", dir="/tmp") as tmp, ThreadingHTTPServer(
        ("127.0.0.1", 0), Replay
    ) as demo:
        home, project = Path(tmp) / "codex", Path(tmp) / "uci-har"
        home.mkdir()
        project.mkdir()
        (project / ".git").mkdir()
        (Path(tmp) / "runtime").mkdir()
        (home / "models.json").write_text(CATALOG)
        (home / "config.toml").write_text(
            f"""
model = "har-replay"
model_catalog_json = "{home}/models.json"
model_provider = "replay"
check_for_update_on_startup = false
web_search = "disabled"
[analytics]
enabled = false
[model_providers.replay]
name = "Scripted UCI HAR demo"
base_url = "http://127.0.0.1:{demo.server_port}/v1"
wire_api = "responses"
requires_openai_auth = false
supports_websockets = false
[projects."{project}"]
trust_level = "trusted"
"""
        )
        demo.step, demo.pending, demo.tour = 0, None, tour
        demo.messages = [
            "Scripted UCI HAR demo · Start a fresh demo to replay the example.",
            "Scripted demo · Type train and press Enter to replay recorded UCI HAR scores. No model runs.",
            f"Scripted demo · Recorded window accuracy {window}. The same person can appear on both sides.\n\n"
            "Run /decision. Press Home, Enter, then 2. Choose Split by person and press Enter to preview.",
            f"Scripted demo · Recorded accuracy fell from {window} by window to {person} by person.\n\n"
            "Retired the shuffle. Kept the metric and all 561 features. Press Ctrl+D to exit.",
        ]
        Thread(target=demo.serve_forever, daemon=True).start()
        env = dict(
            HOME=tmp,
            CODEX_HOME=str(home),
            TMPDIR=tmp + "/runtime",
            PATH="/usr/local/bin:/usr/bin:/bin",
            LANG="C.UTF-8",
            TERM=os.environ.get("TERM", "xterm-256color"),
            GIT_ALLOW_PROTOCOL="file",
        )
        if cli := os.environ.get("CODEX_DECISIONS_CLI"):
            env["CODEX_DECISIONS_CLI"] = str(Path(cli).absolute())
        try:
            with display(env) as descriptors:
                return subprocess.run(
                    [ROOT / "bin/codex-decision-tree", tour.start if tour else START],
                    cwd=project,
                    env=env,
                    pass_fds=descriptors,
                ).returncode
        finally:
            demo.shutdown()


if __name__ == "__main__":
    code = run()
    print("Demo closed. Its temporary session has been removed.")
    sys.exit(code)
