"""Check the real stock executable and its model requests after /decisions off."""

import json
from pathlib import Path
import sqlite3
import time

import terminal as tui
from workspace import back_to_chat, context, focus_graph, graph, reply


BEFORE = "Check the export before handoff."


def wait_for_stock(thread):
    # The isolated tmux shell runs the CLI as its direct child. An adapter
    # could hide the graph while still hosting a stock TUI on a nested PTY.
    shell = tui.tmux("display-message", "-p", "-t", "test", "#{pane_pid}").strip()
    children = Path(f"/proc/{shell}/task/{shell}/children")
    expected = tui.official_cli()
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
                tui.wait_for("5.4")
                return
        time.sleep(0.1)
    raise AssertionError(f"Expected the shell to launch {expected} directly")


def mentions_graph(value):
    text = json.dumps(value)
    return any(
        marker in text
        for marker in (
            "Decision tracking is",
            "codex_decisions",
            "record_decision",
            "decision_context",
            "decision_continuity",
            "decision_event",
        )
    )


def check_stock_turn(thread, history, prompt):
    wait_for_stock(thread)
    assert (thread / "stock").is_file() and not (thread / "enabled").exists()
    tui.type_text("/")
    tui.wait_for("/model")
    assert "/decisions" not in tui.screen() and "Project graph" not in tui.screen()
    tui.key("C-u")
    expected = len(tui.requests) + 1
    tui.send(prompt)
    tui.wait_for(f"Local response {expected}")
    request = tui.requests[-1]
    assert request["input"][-1]["content"][0]["text"] == prompt
    assert any(
        item.get("role") == "user" and BEFORE in json.dumps(item)
        for item in request["input"]
    )
    assert not mentions_graph(request["tools"])
    assert not mentions_graph(request.get("instructions"))
    # Codex replays prior developer messages and portable context items.
    # Only unchanged historical entries with their original IDs may remain.
    for item in request["input"]:
        if mentions_graph(item):
            assert history.get(item.get("id")) == item, item
    tui.check_exit()
    assert f"codex resume {thread.name}" in tui.screen()
    tui.tmux("kill-session", "-t", "test")


def switch_while_busy(thread):
    # A submitted steer still belongs to the user after they turn off the
    # graph. Finish delivery before returning control to the official CLI.
    tui.send("create-item")
    tui.wait_for("Working · D01")
    tui.send("graph-fixture")
    tui.wait_for("Working · D06 + D07")
    tui.send("wait-for-steer Initial instructions")
    assert tui.waiting.wait(5)
    count = len(tui.requests)
    assert context(tui.requests[-1])["work"] == ["D06", "D07"]
    focus_graph("Home")
    back_to_chat()
    tui.send(BEFORE)
    tui.wait_for("Messages to be submitted")
    tui.send("/decisions off")
    tui.wait_for("Returning to stock Codex")
    assert len(tui.requests) == count
    assert (thread / "stock").is_file() and not (thread / "enabled").exists()
    tui.hold.set()
    tui.wait_for(f"Local response {count + 1}")
    items = tui.requests[-1]["input"]
    assert items[-1]["content"][0]["text"] == BEFORE
    history = {item["id"]: item for item in items if item.get("id")}
    check_stock_turn(thread, history, "Check prior messages without a graph.")
    with sqlite3.connect(thread / "board.sqlite3") as db:
        (nodes,) = db.execute("SELECT nodes FROM working").fetchone()
        assert json.loads(nodes) == [6, 7]


def stock_handoff():
    tui.start()
    tui.send("/decisions on")
    graph()
    tui.send("create-item")
    reply(2, "create-item", tool=True)
    tui.wait_for("Working · D01")
    tui.send(BEFORE)
    assert reply(3, BEFORE, "D01") == ["D01"]
    request = tui.requests[-1]
    assert mentions_graph(request["tools"])
    history = {item["id"]: item for item in request["input"] if item.get("id")}
    (thread,) = (tui.home / "decisions").iterdir()
    tui.send("/decisions off")
    check_stock_turn(thread, history, "Check the handoff.")
    # Direct UUID resume bypasses the adapter. Keep this disposable stock
    # process inside the test lifetime, including on the second launch.
    tui.start("--no-daemon", "resume", thread.name)
    check_stock_turn(thread, history, "Check the saved thread.")

    tui.start()
    tui.check_slash_menu()
    tui.key("C-u")
    tui.send("/decisions on")
    graph()
    tui.wait_for("No active decisions")
    tui.send("Start a separate project.")
    reply(6, "Start a separate project.")
    assert mentions_graph(tui.requests[-1]["tools"])
    (other,) = (p for p in thread.parent.iterdir() if p != thread)
    assert (other / "enabled").is_file() and (thread / "stock").is_file()
    switch_while_busy(other)
    print(
        "PASS  stock process, same thread, UUID resume, separate graph and pending steer"
    )


if __name__ == "__main__":
    tui.run(stock_handoff)
