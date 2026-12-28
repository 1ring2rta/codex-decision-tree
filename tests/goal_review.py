"""Follow a split review through compact, restart and two automatic goal turns."""

from contextlib import closing
import json
import sqlite3
import sys
from unittest.mock import patch

import terminal as tui
from goal_resume import goal_id, leave_paused
from harness import RECORDS, IntentProvider, turn
from long_project import compact, decision
from reconnect import saved
from workspace import back_to_chat, focus_graph, graph


RULE = "Weight every participant equally."
SEED = "Evaluate motion recognition. " + RULE
CHANGE = "Split by participant instead."
FIRST = "Keep both measures and retire the outdated score."
SCRIPT = {
    SEED: dict(
        decisions=[
            decision("Split by window", key=True),
            decision("Compute macro F1", 1),
            decision("Measure label balance", 1),
            decision("Score overlapping windows", 2),
            decision("Plot overlapping windows", 3),
        ],
        intents=[dict(quote=RULE, nodes=[2])],
    ),
    CHANGE: dict(decisions=[decision("Split by participant", id=1, revision=1)]),
    FIRST: dict(
        decisions=[
            dict(id=2, revision=2, review="keep"),
            dict(id=3, revision=2, review="keep"),
            dict(id=4, revision=2, review="retire"),
        ]
    ),
}


class Provider(IntentProvider):
    steps = []
    packets = {}
    cursor = None

    def arguments(self, request):
        if not self.steps:
            return super().arguments(request)
        step = self.steps.pop(0)
        if step == "lookup":
            # Additional context in the transcript may still refer to D04.
            # Request the active selection after each automatic continuation.
            return dict(decisions=[], work_cursor="current")
        attach = {}
        if tui.portable:
            result = tui.record_result(request)
            if "decision_context" in result:
                self.packets[step] = result["decision_context"]
                Provider.cursor = result.get("work_cursor")
            attach["work_cursor"] = self.cursor or "missing"
        else:
            self.packets[step] = tui.projection(request)
        if step == "inspect":
            cursor = self.packets.get(step, {}).get("review_cursor", "missing")
            return dict(decisions=[], review_cursor=cursor)
        if step == "retire":
            return dict(decisions=[dict(id=5, revision=2, review="retire")], **attach)
        if step == "advance":
            return dict(
                decisions=[decision("Summarize participant scores", 2)], **attach
            )
        return None


def pause(thread):
    assert tui.waiting.wait(15), "Missing goal continuation"
    number = len(tui.requests)
    goal = goal_id(thread, "active")
    assert "Continue working toward the active thread goal" in json.dumps(
        tui.requests[-1]["input"]
    )
    tui.send("/goal pause")
    tui.wait_for("Goal paused (/goal resume)")
    assert goal_id(thread, "paused") == goal
    tui.hold.set()
    tui.wait_for(f"Local response {number}")
    return goal


def resume(thread, goal, *steps):
    start = len(tui.requests)
    tui.hold.clear()
    tui.waiting.clear()
    Provider.cursor = None
    if tui.portable:
        Provider.steps.append("lookup")
    Provider.steps.extend(steps)
    tui.send("/goal resume")
    assert pause(thread) == goal
    assert not Provider.steps
    assert len(tui.requests) == start + len(steps) + int(tui.portable)
    return tui.requests[start:]


def check_rule(packet, work):
    assert packet["work"] == work, packet
    assert packet["user_intent"] == [
        dict(id="I01", revision=1, quote=RULE, nodes=["D02"])
    ]
    assert "review_cursor" not in packet
    assert all("overlapping" not in row["decision"] for row in packet["choices"])


def goal_review(resume_with=None):
    tui.start()
    tui.send("/decisions on")
    graph()
    turn(SEED)
    tui.wait_for("Working · D04 + D05")
    turn(CHANGE, "D04", "D05")
    turn(FIRST)
    tui.wait_for("Working · D05")
    (thread,) = (tui.home / "decisions").iterdir()
    compact()
    tui.send("/goal native-goal-probe")
    goal = pause(thread)
    tui.check_exit()
    assert saved(thread) == [5]
    tui.tmux("kill-session", "-t", "test")

    if resume_with:
        tui.switch_installation(resume_with)
    tui.start("resume", thread.name)
    graph()
    leave_paused(thread, goal)
    requests = resume(thread, goal, "inspect", "retire", "advance", "finish")
    pending = Provider.packets["inspect"]
    assert pending["work"] == ["D05"]
    assert "user_intent" not in pending and RULE not in json.dumps(pending)
    history = tui.record_result(requests[-3])
    assert history["review_changes"] == [
        dict(
            id="D01",
            revision=2,
            previous_revision=1,
            previous_decision="Split by window",
        )
    ]
    assert history["pending"] == [
        dict(
            id="D05",
            revision=2,
            status="needs_review",
            review_from="D01",
            previous_decision="Plot overlapping windows",
            depends_on=["D03"],
        )
    ]
    # Main needs both paths, including D02's quotation, before it proposes D06.
    check_rule(Provider.packets["advance"], ["D02", "D03"])
    check_rule(Provider.packets["finish"], ["D06", "D03"])
    assert tui.record_result(requests[-1])["saved"] == [dict(id=6, revision=1)]
    tui.wait_for("Working · D06 + D03")
    with closing(sqlite3.connect(thread / "board.sqlite3")) as db:
        row = db.execute("SELECT payload FROM events WHERE id=6").fetchone()
        assert json.loads(row[0])["derived_from"] == [2, 3]
    # The goal uses the saved work, even when the next typed message is
    # scheduled to start elsewhere. A second resume must see the new tip.
    focus_graph("Home")
    back_to_chat()
    tui.wait_for("Next input · D01")
    resume(thread, goal, "next")
    check_rule(Provider.packets["next"], ["D06", "D03"])
    tui.wait_for("Next input · D01")
    tui.check_exit()
    assert saved(thread) == [6, 3]
    print(
        "PASS  goal review restores both paths and the scoped quote in the same turn, then advances one"
    )


if __name__ == "__main__":
    if "--compose" not in sys.argv:
        raise SystemExit("Pass --compose for the native goal test catalog.")
    resume_with = tui.resume_executable()
    with patch.object(tui, "Provider", Provider), patch.dict(RECORDS, SCRIPT):
        tui.run(lambda: goal_review(resume_with))
