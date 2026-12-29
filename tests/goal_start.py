"""Start a real CLI goal before the first tracked chat in an isolated home."""

import json
import sys
from unittest.mock import patch

import terminal as tui
from goal_resume import goal_id, leave_paused
from harness import IntentProvider, messages
from long_project import compact, decision
from reconnect import saved
from stock_handoff import BEFORE, check_stock_turn
from workspace import graph


class GoalProvider(IntentProvider):
    steps = []

    def arguments(self, request):
        if not self.steps:
            return None
        assert "Continue working toward the active thread goal" in json.dumps(
            request["input"]
        )
        step = self.steps.pop(0)
        if step == "read":
            return dict(decisions=[], work_cursor="current")
        batch = dict(decisions=[decision("Keep each participant in one fold")])
        if tui.portable:
            read = tui.record_result(request)
            assert read["decision_context"] == {"work": []}
            batch["work_cursor"] = read["work_cursor"]
        return batch


def pause(thread, *, invitation=False):
    # The loopback provider holds the answer while we inspect its request.
    assert tui.waiting.wait(15)
    identity = goal_id(thread, "active")
    tui.send("/goal pause")
    tui.wait_for("Goal paused (/goal resume)")
    assert goal_id(thread, "paused") == identity
    request = tui.requests[-1]
    developer = messages(request, "developer")
    assert tui.active(request)
    assert sum("automatic goal turns without chat" in s for s in developer) == 1
    assert sum("Organize it now" in s for s in developer) == int(invitation)
    assert not GoalProvider.steps
    return identity, request


def finish():
    tui.hold.set()
    tui.wait_for(f"Local response {len(tui.requests)}")
    tui.wait_for("Working · D01")


def start_goal(*, warm):
    tui.start()
    if tui.binary.name == "codex":
        tui.send("Check the current folder.")
        tui.wait_for("Local response 1")
        assert not tui.active(tui.requests[-1])
        tui.send("/decisions on")
    graph()
    (thread,) = (tui.home / "decisions").iterdir()
    if warm:
        number = len(tui.requests) + 1
        tui.send("Which files are here?")
        tui.wait_for(f"Local response {number}")
        assert tui.active(tui.requests[-1])
    before = len(tui.requests)
    if tui.portable:
        GoalProvider.steps.append("read")
    GoalProvider.steps.append("write")
    tui.send("/goal native-goal-probe Design the validation folds.")
    identity, request = pause(thread, invitation=warm)
    assert len(tui.requests) == before + 2 + int(tui.portable)
    assert tui.active(tui.requests[before])
    result = tui.record_result(request)
    assert result["saved"] == [dict(id=1, revision=1)]
    packet = result["decision_context"] if tui.portable else tui.projection(request)
    assert packet["work"] == ["D01"]
    assert packet["choices"][0]["decision"] == "Keep each participant in one fold"
    finish()
    assert saved(thread) == [1]

    compact()
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")
    tui.start("resume", thread.name)
    leave_paused(thread, identity)
    tui.waiting.clear()
    tui.hold.clear()
    if tui.portable:
        GoalProvider.steps.append("read")
    tui.send("/goal resume")
    resumed, request = pause(thread)
    assert resumed == identity
    packet = (
        tui.record_result(request)["decision_context"]
        if tui.portable
        else tui.projection(request)
    )
    assert packet["work"] == ["D01"]
    finish()
    # Only the first delivered chat gets the invitation to organize.
    number = len(tui.requests) + 1
    tui.send(BEFORE)
    tui.wait_for(f"Local response {number}")
    request = tui.requests[-1]
    assert sum("Organize it now" in s for s in messages(request, "developer")) == int(
        not warm
    )
    history = {item["id"]: item for item in request["input"] if item.get("id")}
    tui.send("/decisions off")
    tui.wait_for_stock(thread)
    leave_paused(thread, identity)
    check_stock_turn(thread, history, "Continue without the graph.")
    print("PASS  goal before chat, first decision, compact, resume and stock handoff")


if __name__ == "__main__":
    if "--compose" not in sys.argv:
        raise SystemExit(
            "Usage: python3 tests/goal_start.py bin/codex --compose [--portable]"
        )
    warm = "--warm" in sys.argv
    if warm:
        sys.argv.remove("--warm")
    with patch.object(tui, "Provider", GoalProvider):
        tui.run(lambda: start_goal(warm=warm))
