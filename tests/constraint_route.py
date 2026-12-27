"""Recover a user rule after the review that held it also retires."""

from contextlib import closing
import json
import sqlite3
from unittest.mock import patch

import terminal as tui
from harness import IntentProvider, RECORDS, turn
from long_project import compact, decision
from reconnect import REVIEW
from workspace import context, focus_graph, graph


QUOTE = "Use one vote per participant."
SEED = "Prepare a motion classifier. " + QUOTE
SCORE = "Switch to participant scores."
DROP_SCORE = "Drop the old window count."
FOLDS = "Keep households together."
DROP_REPORT = "Retire the participant report."
RECORD = {
    SEED: dict(
        decisions=[
            decision("Split by window"),
            decision("Report by session", 1),
            decision("Average window counts", 2),
        ],
        intents=[dict(quote=QUOTE, nodes=[3])],
    ),
    SCORE: dict(decisions=[decision("Report by participant", 1, id=2, revision=1)]),
    DROP_SCORE: dict(decisions=[dict(id=3, revision=2, review="retire")]),
    FOLDS: dict(decisions=[decision("Split by household", id=1, revision=1)]),
    DROP_REPORT: dict(decisions=[dict(id=2, revision=3, review="retire")]),
    "Review D01\n"
    + REVIEW: dict(decisions=[], intents=[dict(id=1, revision=1, nodes=[1])]),
}


def source(thread):
    with closing(sqlite3.connect(thread / "board.sqlite3")) as db:
        return db.execute(
            "SELECT turn,quote,revision,nodes FROM intents WHERE id=1"
        ).fetchone()


def run():
    tui.start()
    tui.send("/decisions on")
    graph()
    turn(SEED)
    (thread,) = (tui.home / "decisions").iterdir()
    original, *details = source(thread)
    assert details == [QUOTE, 1, "[3]"]
    tui.wait_for("Working · D03")
    turn(SCORE, "D03")
    turn(DROP_SCORE)
    tui.wait_for("Review constraints · D02")
    tui.wait_for("Working · D02")
    turn(FOLDS, "D02")
    turn(DROP_REPORT)
    tui.wait_for("Working · D01")
    tui.wait_for("Review constraints · D01")
    compact()
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")
    tui.start("resume", thread.name)
    graph()
    tui.wait_for("Review constraints · D01")
    assert source(thread) == (original, QUOTE, 1, "[3]")
    assert "user_intent" not in context(turn("Check the current split.", "D01"))
    focus_graph()
    tui.choose("Review changes")
    tui.wait_for("Continue review")
    tui.wait_for(QUOTE)
    count = len(tui.requests)
    tui.key("Enter")
    tui.wait_for(f"Local response {count+2}")
    payload = tui.requests[count]["input"]
    current = next(
        json.loads(item["output"])
        for item in reversed(payload)
        if item.get("name") == "decision_continuity"
    )
    assert "user_intent" not in current
    assert current["intent_review"]["intents"] == [
        dict(id=1, revision=1, nodes=[3], quote=QUOTE, candidates=[1])
    ]
    assert source(thread) == (original, QUOTE, 2, "[1]")
    assert tui.record_result()["saved_intents"] == [dict(id=1, revision=2)]
    packet = context(turn("Continue evaluation.", "D01"))
    assert packet["user_intent"] == [
        dict(id="I01", revision=2, nodes=["D01"], quote=QUOTE)
    ]
    assert [r["id"] for r in packet["choices"]] == ["D01"]
    assert "Review constraints" not in tui.screen()
    tui.check_exit()
    print(
        "PASS  the surviving review can recover the original quote after two retirements, compaction and restart"
    )


if __name__ == "__main__":
    with patch.object(tui, "Provider", IntentProvider), patch.dict(RECORDS, RECORD):
        tui.run(run)
