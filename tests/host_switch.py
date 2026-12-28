"""Switch hosts twice in one thread using real Codex binaries and a loopback model."""

from collections import Counter
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
from unittest.mock import patch

import terminal as tui
from harness import IntentProvider, RECORDS, messages, turn
from long_project import compact, decision
from workspace import back_to_chat, context, focus_graph, graph


SEED = "Prepare both reports."
ASK = "How do I compare these plots?"
ALTER = "Change the first chart."
RECORD = {
    SEED: dict(
        decisions=[
            decision("Use session F1."),
            decision("Use a separate chart for coverage."),
        ]
    ),
    ALTER: dict(decisions=[decision("Use participant F1.", id=1, revision=1)]),
}


def stop():
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")


def browse(key, card):
    focus_graph(key)
    back_to_chat()
    tui.wait_for("Next input · " + card)


def resume(thread, card, *, portable=False):
    tui.portable = portable
    if portable:
        os.environ["CODEX_DECISIONS_CLI"] = alternate
    elif original:
        os.environ["CODEX_DECISIONS_CLI"] = original
    else:
        os.environ.pop("CODEX_DECISIONS_CLI", None)
    tui.start("resume", thread.name)
    graph()
    tui.wait_for("Working · " + card)


def check_native(prompt, card):
    request = turn(prompt, card)
    data = tui.projection(request)
    assert data["work"] == [card], data
    assert not any(
        i.get("name") in ("decision_context", "decision_event", "decision_continuity")
        for i in request["input"]
    )
    return request, data


def switch():
    tui.start()
    tui.send("/decisions on")
    graph()
    turn(SEED)
    (thread,) = (tui.home / "decisions").iterdir()
    browse("Home", "D01")
    check_native("Prepare the chart.", "D01")
    stop()

    resume(thread, "D01", portable=True)
    label = "Choose a label."
    first = turn(label, "D01")
    assert "Local response 3" in messages(first, "assistant")
    assert any(i.get("name") == "decision_context" for i in first["input"])
    focus_graph()
    tui.choose("More actions", "Ask once")
    tui.wait_for("Ask · D01")
    tui.send(ASK)
    tui.wait_for("Local response 5")
    tui.wait_for("Working · D01")
    browse("Down", "C01")
    discuss = "Continue the discussion."
    last = turn(discuss, "C01")
    assert context(last)["material"][0]["reply"] == "Local response 5"
    # The portable host still sees the native transcript.
    assert "Local response 5" in messages(last, "assistant")
    assert any(i.get("name") == "decision_event" for i in last["input"])
    stop()

    resume(thread, "C01")
    browse("End", "D02")
    other, packet = check_native("Report coverage.", "D02")
    assert not packet.get("material")
    assert {label, "Ask D01\n" + ASK, discuss} <= set(messages(other, "user"))
    calls = Counter(i["call_id"] for i in other["input"] if i.get("call_id"))
    assert calls["call_1"] == 2
    assert all(
        "Local response " + str(n) not in messages(other, "assistant")
        for n in (3, 4, 5, 6)
    )
    browse("Home", "D01")
    parent, packet = check_native("Report the score.", "D01")
    assert not packet.get("material")
    assert "Local response 4" in messages(parent, "assistant")
    assert "Local response 5" not in json.dumps(parent["input"])
    assert "Local response 6" not in messages(parent, "assistant")
    browse("Down", "C01")
    same, packet = check_native("Check the scale.", "C01")
    assert packet["material"][0]["question"] == ASK
    for n in (4, 5, 6):
        assert json.dumps(same["input"]).count("Local response " + str(n)) == 1

    compact()
    restored, packet = check_native("Confirm the comparison.", "C01")
    assert json.dumps(restored["input"]).count("Local response 5") == 1
    assert any(
        r["nodes"] == ["C01"] and r["text"] == "Local response 6"
        for r in packet["prior_replies"]
    ), packet
    turn(ALTER, "C01")
    revised, packet = check_native("Check the revised result.", "C01")
    assert packet["material"][0]["reply_status"] == "outdated"
    for n in (4, 5, 6):
        assert "Local response " + str(n) not in json.dumps(revised["input"])
    stop()
    # Repeat in the other direction. The stock host compacts the thread.
    # Native recovery must use the portable reply that is still applicable.
    resume(thread, "C01", portable=True)
    browse("End", "D02")
    turn("List the coverage checks.", "D02")
    kept = "Local response " + str(len(tui.requests))
    compact()
    # Switch paths so the host emits a new additional-context item instead
    # of reusing the identical selection from before compaction.
    browse("Home", "D01")
    turn("Which scoring rules apply?", "D01")
    stop()
    # Simulate older context with no delivery record. A matching name alone
    # never proves this adapter owns a piece of the native transcript.
    with closing(sqlite3.connect(thread / "board.sqlite3")) as db, db:
        removed = db.execute(
            "DELETE FROM portable_contexts WHERE rowid=(SELECT max(rowid) FROM portable_contexts)"
        )
        assert removed.rowcount == 1
    resume(thread, "D01")
    browse("End", "D02")
    request = turn("Confirm the coverage checks.")
    packet = tui.projection(request)
    assert packet["work"] == ["D02"]
    old = [item for item in request["input"] if item.get("name") == "decision_context"]
    assert len(old) == 1 and json.loads(old[0]["output"])["work"] == ["D01"], old
    assert any(
        r["nodes"] == ["D02"] and r["text"] == kept for r in packet["prior_replies"]
    ), packet
    tui.check_exit()
    print(
        "PASS  native to portable and back, discussion scope, user and tool history, compaction and edit"
    )


if __name__ == "__main__":
    if len(sys.argv) < 3:
        raise SystemExit(
            "Usage: python3 tests/host_switch.py bin/codex OTHER_OFFICIAL_CLI"
        )
    alternate = str(Path(sys.argv.pop(2)).resolve(strict=True))
    original = os.environ.get("CODEX_DECISIONS_CLI")
    with patch.object(tui, "Provider", IntentProvider), patch.dict(RECORDS, RECORD):
        tui.run(switch)
