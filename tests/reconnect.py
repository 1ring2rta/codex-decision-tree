"""Interrupt a two-branch correction, restart Codex and finish the same review."""

from io import BytesIO
import json
import sqlite3
import threading
from unittest.mock import patch

import terminal as tui
from harness import IntentProvider, RECORDS, turn
from long_project import decision
from workspace import context, focus_graph, graph

EDIT = "Hold out entire participants"
REVIEW = (
    "Continue the unresolved decision review and check the affected implementation."
)
QUOTE = "Weight every participant equally."
SEED = "Prepare motion classification. " + QUOTE
FOLLOW = "Add a summary of the scores."
RESPONSES = {
    SEED: dict(
        decisions=[
            decision("Split by window", key=True),
            decision("Compute macro F1", 1),
            decision("Keep the label distribution", 1),
            decision("Score shuffled windows", 2),
            decision("Chart overlapping windows", 3),
        ],
        intents=[dict(quote=QUOTE, nodes=[4])],
    ),
    "Edit D01\n"
    + EDIT: dict(
        decisions=[
            dict(id=1, revision=2, decision=EDIT),
            dict(id=2, revision=2, review="keep"),
            dict(id=3, revision=2, review="keep"),
            dict(id=4, revision=2, review="retire"),
        ]
    ),
    "Review D01\n"
    + REVIEW: dict(
        decisions=[dict(id=5, revision=2, review="retire")],
        intents=[dict(id=1, revision=1, nodes=[2])],
    ),
    FOLLOW: dict(decisions=[decision("Summarize macro F1 by fold", 2)]),
}
waiting = threading.Event()
release = threading.Event()


class Provider(IntentProvider):
    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        req = json.loads(raw)
        if (
            not waiting.is_set()
            and req.get("tools")
            and req["input"][-1].get("type")
            in ("function_call_output", "custom_tool_call_output")
            and len(tui.requests) == 3
        ):
            # The MCP transaction has committed. The reply is still in flight.
            waiting.set()
            release.wait(20)
            return
        with patch.object(self, "rfile", BytesIO(raw)):
            return super().do_POST()


def saved(thread):
    with sqlite3.connect(thread / "board.sqlite3") as db:
        return json.loads(db.execute("SELECT nodes FROM working").fetchone()[0])


def quotation(thread):
    with sqlite3.connect(thread / "board.sqlite3") as db:
        return db.execute(
            "SELECT turn,quote,revision,nodes FROM intents WHERE id=1"
        ).fetchone()


def reconnect(resume_with=None):
    tui.start()
    tui.send("/decisions on")
    graph()
    turn(SEED)
    (thread,) = (tui.home / "decisions").iterdir()
    origin, quote, rev, scope = quotation(thread)
    assert (quote, rev, scope) == (QUOTE, 1, "[4]")
    tui.wait_for("Working · D04 + D05")
    focus_graph("Home")
    tui.choose("Edit decision")
    tui.wait_for("> D01 Split by window")
    tui.send(EDIT)
    tui.wait_for("Downstream review · 4")
    tui.key("Enter")
    try:
        assert waiting.wait(8), "Missing request after the first retirement"
        tui.wait_for("esc to interrupt")
        tui.key("Escape")
        tui.wait_for("Working · D05")
    finally:
        release.set()
    tui.check_exit()
    assert saved(thread) == [5]
    tui.tmux("kill-session", "-t", "test")

    if resume_with:
        tui.switch_installation(resume_with)
    tui.start("resume", thread.name)
    graph()
    tui.wait_for("Working · D05")
    tui.wait_for("Review constraints · D01")
    focus_graph("Home")
    tui.choose("Review changes")
    tui.wait_for("Continue review")
    tui.wait_for(QUOTE)
    tui.key("Enter")
    tui.wait_for("Working · D02 + D03")
    assert saved(thread) == [2, 3]
    review = tui.requests[-2]["input"]
    if not tui.portable:
        # The interrupted edit has ended. Only the retry's own review remains.
        assert sum(item.get("name") == "decision_event" for item in review) == 1
        assert sum(item.get("name") == "decision_continuity" for item in review) == 1
        assert tui.projection(tui.requests[-2])["work"] == ["D01"]
    event = next(
        json.loads(item["output"])
        for item in reversed(review)
        if item.get("name") == "decision_event"
    )
    assert event["action"] == "review" and event["review"] == [dict(id=5, revision=2)]
    continuity = next(
        json.loads(item["output"])
        for item in reversed(review)
        if item.get("name") == "decision_continuity"
    )
    assert "user_intent" not in continuity
    assert continuity["intent_review"]["intents"] == [
        dict(id=1, revision=1, quote=QUOTE, nodes=[4], candidates=[2])
    ], continuity
    assert quotation(thread) == (origin, QUOTE, 2, "[2]")
    follow = turn(FOLLOW, "D02", "D03", after=("D06", "D03"))
    data = context(follow)
    if not tui.portable:
        assert not any(
            item.get("name") in ("decision_event", "decision_continuity")
            for item in follow["input"]
        )
    assert data["user_intent"] == [
        dict(id="I01", revision=2, quote=QUOTE, nodes=["D02"])
    ], data
    assert {r["decision"] for r in data["choices"]} == {
        EDIT,
        "Compute macro F1",
        "Keep the label distribution",
    }, data
    tui.wait_for("Working · D06 + D03")
    turn("Check both reports.", "D06", "D03")
    tui.check_exit()
    assert saved(thread) == [6, 3]
    print(
        "PASS  interrupted review, resume, recover original quote, reconnect both paths, advance one"
    )


if __name__ == "__main__":
    with patch.object(tui, "Provider", Provider), patch.dict(RECORDS, RESPONSES):
        resume_with = tui.resume_executable()
        tui.run(lambda: reconnect(resume_with))
