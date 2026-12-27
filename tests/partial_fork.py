"""Send a bounded thread/fork to a real App Server through the normal relay."""

import json
from pathlib import Path
import shlex
import sqlite3
import sys
import time
from unittest.mock import patch


def launch_client(boundary, exe, *args):
    # The interactive /fork command normally leaves both fields empty.
    # Supply only the optional boundary on the client side. The real server
    # performs the fork and all history reads, including after compaction.
    root = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(root / "plugin"), str(root / "dist/deps")]
    import main
    from bridge import Bridge, encode

    class Client(Bridge):
        def client(self, raw):
            if b'"thread/fork"' in raw[:256]:
                request = json.loads(raw)
                if request.get("method") == "thread/fork":
                    request["params"].update(json.loads(Path(boundary).read_text()))
                    raw = encode(request)
            return super().client(raw)

    with patch.object(main, "Bridge", Client):
        main.launch(exe, list(args))


if __name__ == "__main__" and sys.argv[1:2] == ["--client"]:
    launch_client(*sys.argv[2:])

import terminal as tui
from harness import IntentProvider, RECORDS, messages, turn
from long_project import compact
from rewind import EXTRA, KEEP, OLD, RULE, RULES
from workspace import context, graph


def stop():
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")


def fork(parent):
    previous = set(parent.parent.iterdir())
    tui.send("/fork")
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        for child in set(parent.parent.iterdir()) - previous:
            if (child / "enabled").exists():
                graph()
                return child
        time.sleep(0.1)
    raise AssertionError("The fork has no map")


def partial_fork():
    boundary = tui.root / "boundary"
    launcher = tui.root / "client"
    command = [
        sys.executable,
        "-IS",
        str(Path(__file__).resolve()),
        "--client",
        str(boundary),
        str(tui.official_cli()),
    ]
    launcher.write_text("#!/bin/sh\nexec " + shlex.join(command) + ' "$@"\n')
    launcher.chmod(0o700)
    tui.binary = launcher
    tui.start()
    tui.send("/decisions on")
    graph()
    turn(KEEP)
    tui.wait_for("Working · D01")
    turn("Check the export.", "D01")
    kept = f"Local response {len(tui.requests)}"
    turn(OLD, "D01")
    withdrawn = f"Local response {len(tui.requests)}"
    turn(RULE + " " + EXTRA, "D01")
    changed = f"Local response {len(tui.requests)}"
    (parent,) = (tui.home / "decisions").iterdir()
    with sqlite3.connect(parent / "board.sqlite3") as db:
        ids = dict(db.execute("SELECT excerpt, turn FROM turn_sources"))

    for field, anchor in (("beforeTurnId", withdrawn), ("lastTurnId", kept)):
        boundary.write_text(json.dumps({field: ids[anchor]}))
        child = fork(parent)
        request = turn("Check the retained export.", "D01")
        assert OLD not in messages(request, "user")
        assert kept in messages(request, "assistant")
        restored = [dict(id="I01", revision=3, quote=KEEP, project=True)]
        assert context(request)["user_intent"] == restored
        compact()
        stop()
        tui.start("resume", child.name)
        graph()
        packet = context(turn("Check again.", "D01"))
        assert packet["user_intent"] == restored
        for text in (RULE, EXTRA, withdrawn, changed):
            assert text not in str(packet)
        if not tui.portable:
            assert kept in str(packet["prior_replies"])
        stop()
        tui.start("resume", parent.name)
        graph()
        original = context(turn("Check the original.", "D01"))
        assert {item["quote"] for item in original["user_intent"]} == {RULE, EXTRA}
    boundary.write_text("{}")
    child = fork(parent)
    turn("Check the full fork.", "D01")
    stop()
    tui.start("resume", child.name)
    graph()
    complete = context(turn("Verify all retained rules.", "D01"))
    assert complete["user_intent"] == original["user_intent"]
    tui.check_exit()
    print("PASS  both fork boundaries, full fork and independent maps on resume")


if __name__ == "__main__":
    with patch.object(tui, "Provider", IntentProvider), patch.dict(RECORDS, RULES):
        tui.run(partial_fork)
