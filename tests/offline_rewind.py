"""Resume after a native prompt edit while the decision adapter was inactive."""

import sqlite3
import sys
from unittest.mock import patch

import terminal as tui
from harness import IntentProvider, RECORDS, messages, turn
from rewind import (
    EXTRA,
    OLD,
    REPLACEMENT,
    RULE,
    RULES,
    check_after_restart,
    check_request,
    edit_previous,
    seed,
)
from stock_handoff import mentions_graph, wait_for_stock
from workspace import graph


def stop():
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")


def check_unchanged(thread):
    with sqlite3.connect(thread / "board.sqlite3") as db:
        assert db.execute(
            "SELECT revision,quote FROM intents ORDER BY id"
        ).fetchall() == [
            (2, RULE),
            (1, EXTRA),
        ]
        assert db.execute("SELECT state FROM components").fetchall() == [("done",)]


def offline_rewind(read_only):
    replies = seed()
    (thread,) = (tui.home / "decisions").iterdir()
    config = tui.home / "config.toml"
    original = config.read_text()
    if read_only:
        stop()
        config.write_text(
            original
            + '\n[mcp_servers.codex_decisions]\ncommand="/bin/false"\nenabled=false\n'
        )
        tui.start("resume", thread.name)
        tui.wait_for("Read-only")
    else:
        tui.send("/decisions off")
        wait_for_stock(thread)

    edit_previous()
    expected = len(tui.requests) + 1
    tui.send(REPLACEMENT)
    tui.wait_for(f"Local response {expected}")
    assert OLD not in messages(tui.requests[-1], "user")
    assert not mentions_graph(tui.requests[-1]["tools"])
    stop()
    check_unchanged(thread)
    config.write_text(original)

    tui.start("resume", thread.name, reopen=True)
    if not read_only:
        assert (thread / "stock").is_file()
        check_unchanged(thread)
        tui.send("/decisions on")
    graph()
    tui.wait_for("Working · D01")
    check_request(turn("Check the approved archive.", "D01"), *replies)
    check_after_restart(*replies)
    print(
        "PASS  resume after rewind in", "read-only mode" if read_only else "stock Codex"
    )


if __name__ == "__main__":
    read_only = "--read-only" in sys.argv
    if read_only:
        sys.argv.remove("--read-only")
    with patch.object(tui, "Provider", IntentProvider), patch.dict(RECORDS, RULES):
        tui.run(lambda: offline_rewind(read_only))
