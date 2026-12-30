"""Open another selection while the saved goal follows its own branch."""

import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import terminal as tui
from goal_resume import goal_id, leave_paused
from harness import IntentProvider, SEED, turn
from resume_settings import snapshot
from stock_handoff import wait_for_stock, mentions_graph
from workspace import back_to_chat, context, focus_graph, graph


def close():
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")


def run():
    # The last launch goes straight to stock Codex. Keep its daemon
    # and updater out of the disposable home.
    cfg = tui.home / "config.toml"
    catalog = tui.home / "models.json"
    cfg.write_text(
        f'model_catalog_json="{catalog}"\nfeatures.goals=true\n'
        "features.daemon_auto_start=false\n" + cfg.read_text()
    )
    tui.opts.clear()
    tui.start(reopen=True)
    graph()
    turn(SEED)
    tui.wait_for("Working · D06 + D07")
    (thread,) = (tui.home / "decisions").iterdir()

    def export(*args, expected=0):
        count = len(tui.requests)
        proc = subprocess.run(
            [
                tui.binary.with_name("codex-decision-tree"),
                "--handoff",
                thread.name + "/C01+D07",
                *args,
            ],
            env=dict(os.environ, CODEX_HOME=str(tui.home)),
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert proc.returncode == expected, proc.stderr
        assert len(tui.requests) == count
        if expected == 2:
            assert not proc.stdout
            return
        return json.loads(proc.stdout)

    def at(cards, *settings):
        count = len(tui.requests)
        tui.start("--at", thread.name + "/" + cards, *settings, reopen=True)
        graph()
        assert len(tui.requests) == count

    def finish():
        assert tui.waiting.wait(12)
        if not tui.portable:
            assert context(tui.requests[-1])["work"] == ["D07"]
        tui.send("/goal pause")
        tui.wait_for("Goal paused (/goal resume)")
        tui.hold.set()
        tui.wait_for(f"Local response {len(tui.requests)}")
        return goal_id(thread, "paused")

    close()
    sys.path.insert(0, str(tui.binary.parent.parent / "plugin"))
    from board import Board
    from compose import Composer

    board = Board(tui.home, thread.name)
    c = Composer(board)
    c.use((7,))
    c.parts.add(3, board.rows[3], "Selected note")
    c.parts.add(3, board.rows[3], "Private sibling")
    at("D01+D99")
    tui.wait_for("D99 unavailable")
    assert "Next input" not in tui.screen()
    tui.wait_for("Working · D07")
    close()
    at("D07")
    tui.wait_for("Next input · D07")
    focus_graph(command="/decision D03")
    back_to_chat()
    tui.wait_for("Next input · D03")
    assert Composer(board).work == (7,)
    sent = tui.home / "note.json"
    packet = export("--for", "C01")
    assert packet["work"] == ["C01"] and "Selected note" in str(packet)
    assert "Private sibling" not in str(packet) and "D07" not in str(packet)
    sent.write_text(json.dumps(packet))
    tui.send("/goal native-goal-probe")
    goal = finish()
    tui.wait_for("Next input · D03")
    close()
    tui.waiting.clear()
    tui.hold.clear()
    settings = [
        "-c",
        "check_for_update_on_startup=false",
        "-a",
        "on-request",
        "-s",
        "read-only",
    ]
    at("C01+D02", *settings)
    leave_paused(thread, goal)
    tui.wait_for("Next input · C01 + D02")
    count = len(tui.requests)
    tui.send("/decision D99")
    tui.wait_for("D99 unavailable")
    assert len(tui.requests) == count
    assert Composer(board).work == (7,)
    tui.send("/goal resume")
    assert finish() == goal
    tui.wait_for("Next input · C01 + D02")
    assert all("Selected note" not in str(r["input"]) for r in tui.requests)
    data = context(turn("Use the selected inputs.", "C01", "D02"))
    assert "Selected note" in str(data) and "Private sibling" not in str(data)
    tui.wait_for("Working · C01 + D02")
    assert Composer(board).work == (-1, 2)
    assert "Next input" not in tui.screen()
    state = snapshot(thread)
    assert state["approval_policy"] == "on-request"
    assert state["sandbox_policy"]["type"] == "read-only"
    assert export("--check", sent)["status"] == "current"
    tui.send("/decisions off")
    wait_for_stock(thread)
    leave_paused(thread, goal)
    export("--for", "C01", expected=2)
    expected = len(tui.requests) + 1
    tui.send("Continue in the official CLI.")
    tui.wait_for(f"Local response {expected}")
    assert not mentions_graph(tui.requests[-1]["tools"])
    close()
    # Even the dedicated address entry respects a disabled thread.
    tui.start("--at", thread.name + "/D01", *settings, reopen=True)
    leave_paused(thread, goal)
    assert "Project graph" not in tui.screen()
    shell = tui.tmux("display-message", "-p", "-t", "test", "#{pane_pid}").strip()
    children = Path(f"/proc/{shell}/task/{shell}/children").read_text().split()
    assert any(Path(f"/proc/{p}/exe").resolve() == tui.official_cli() for p in children)
    close()
    assert not list((tui.home / "app-server-daemon").glob("*.pid"))
    print("PASS  one-shot addresses, stale group, native goal, note and stock resume")


if __name__ == "__main__":
    if "--compose" not in sys.argv:
        raise SystemExit(
            "Usage: python3 tests/address.py bin/codex --compose [--portable]"
        )
    with patch.object(tui, "Provider", IntentProvider):
        tui.run(run)
