"""A goal sees old tool calls after an edit. Restoring a choice needs user input."""

from contextlib import closing
import json
import sqlite3
import sys
from unittest.mock import patch

import terminal as tui
from goal_resume import goal_id
from harness import RECORDS, IntentProvider, messages
from long_project import decision
from workspace import focus_graph, graph


SEED = "Set up validation for accelerometer measurements."
OLD = "Split by window"
NEW = "Split by person"
RESTORE = "Please restore the original window split."
REVISION = decision(OLD, id=1, revision=3)
WRITES = {
    SEED: dict(decisions=[decision(OLD)]),
    "Edit D01\n" + NEW: dict(decisions=[dict(id=1, revision=2, decision=NEW)]),
    RESTORE: dict(decisions=[dict(REVISION, restore_quote=RESTORE)]),
}


class GoalProvider(IntentProvider):
    """Replay the historical choice, try an ungrounded quote, then retry."""

    steps = []
    cursor = {}

    def arguments(self, request):
        continuation = "Continue working toward the active thread goal"
        if not self.steps or continuation not in json.dumps(request["input"]):
            return super().arguments(request)
        step = self.steps.pop(0)
        if step == "read":
            return dict(decisions=[], work_cursor="current")
        if step == "write":
            if tui.portable:
                read = tui.record_result(request)
                self.cursor.update(work_cursor=read["work_cursor"])
                packet = read["decision_context"]
            else:
                packet = tui.projection(request)
                assert "Local response 2" not in messages(request, "assistant")
            assert packet["choices"][0]["decision"] == NEW
            assert any(
                item.get("type") in ("function_call", "custom_tool_call")
                and OLD in json.dumps(item)
                for item in request["input"]
            )
            return dict(
                decisions=[REVISION, decision("Report window scores", 1)], **self.cursor
            )
        result = tui.record_result(request)
        assert "saved" not in result, result
        if step == "quote":
            assert "D01 repeats" in result["error"], result
            return dict(**WRITES[RESTORE], **self.cursor)
        assert "current user" in result["error"], result
        return dict(decisions=[decision("Report person scores", 1)], **self.cursor)


def latest(thread):
    path = thread / "board.sqlite3"
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return {
            n: json.loads(payload)
            for n, payload in db.execute("SELECT id,payload FROM events ORDER BY seq")
        }


def goal_edit():
    tui.start()
    tui.send("/decisions on")
    graph()
    tui.send(SEED)
    tui.wait_for("Local response 2")
    tui.wait_for("Working · D01")
    focus_graph("Home")
    tui.choose("Edit decision")
    tui.wait_for("> D01 " + OLD)
    tui.send(NEW)
    tui.wait_for("Local response 4")
    assert tui.record_result()["saved"] == [dict(id=1, revision=3)]
    if "Esc Chat" in tui.screen():
        tui.key("Escape")
    (thread,) = (tui.home / "decisions").iterdir()
    if tui.portable:
        GoalProvider.steps.append("read")
    GoalProvider.steps.extend(("write", "quote", "retry"))
    tui.send("/goal native-goal-probe Prepare the held-out evaluation.")
    try:
        assert tui.waiting.wait(20), GoalProvider.steps
        assert not GoalProvider.steps
        count = len(tui.requests)
        assert tui.record_result()["saved"] == [dict(id=2, revision=1)]
        goal = goal_id(thread, "active")
        tui.send("/goal pause")
        tui.wait_for("Goal paused (/goal resume)")
        assert goal_id(thread, "paused") == goal
    finally:
        tui.hold.set()
    tui.wait_for(f"Local response {count}")
    rows = latest(thread)
    assert set(rows) == {1, 2} and rows[1]["revision"] == 3
    assert rows[1]["value"]["decision"] == NEW
    assert rows[2]["value"]["decision"] == "Report person scores"
    tui.send(RESTORE)
    tui.wait_for(f"Local response {count + 2}")
    assert tui.record_result()["saved"] == [dict(id=1, revision=4)]
    rows = latest(thread)
    assert rows[1]["value"]["decision"] == OLD and rows[2]["needs_review"]
    assert RESTORE not in json.dumps(rows)
    tui.check_exit()
    print("PASS  old calls retained, stale batch rejected, retry and user restoration")


if __name__ == "__main__":
    if "--compose" not in sys.argv:
        raise SystemExit(
            "Usage: python3 tests/goal_edit.py bin/codex --compose [--portable]"
        )
    with patch.object(tui, "Provider", GoalProvider), patch.dict(
        RECORDS, WRITES, clear=True
    ):
        tui.run(goal_edit)
