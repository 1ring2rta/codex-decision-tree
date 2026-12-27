"""Withdraw a score while the real CLI is working on two branches."""

import json
import sys
from unittest.mock import patch

import terminal as tui
from goal_review import Provider, pause, resume
from harness import RECORDS, messages, turn
from long_project import compact, decision
from return_result import assignment
from stock_handoff import mentions_graph, wait_for_stock
from workspace import context, graph


SEED = "Review the recognition results."
RULES = dict(
    decisions=[
        decision("Split by participant"),
        decision("Compute the participant mean", 1),
        decision("Explain the score", 2),
        decision("Audit the labels", 1, links=[2]),
    ]
)
SCORE = "The previous mean was 93.79%."
FRESH = "The corrected mean is 92.04%."


def run():
    tui.start()
    tui.send("/decisions on")
    graph()
    turn(SEED)
    tui.wait_for("Working · D03 + D04")
    (thread,) = (tui.home / "decisions").iterdir()

    def packet(filename, node="D02"):
        path = tui.home / filename
        path.write_text(json.dumps(assignment(thread, node, "--for", node)))
        return path

    def attach(path, text):
        assert (
            assignment(thread, "D02", "--attach", path, text=text)["status"]
            == "attached"
        )

    def observed(step, expected=None):
        packet = Provider.packets[step]
        assert packet["work"] == ["D03", "D04"], packet
        status = {
            r["id"]: r["result_status"]
            for r in packet["choices"]
            if "result_status" in r
        }
        if expected:
            assert not status
            assert [r["text"] for r in packet["agent_results"]] == [expected]
        else:
            assert "agent_results" not in packet
            assert status == {"D02": "withdrawn"}, packet
        assert SCORE not in str(packet)

    first = packet("early.json")
    other = packet("labels.json", "D04")
    attach(first, SCORE)
    current = packet("accepted.json")
    original = turn("Check both branches.", "D03", "D04")
    assert SCORE in str(context(original))
    answer = f"Local response {len(tui.requests)}"
    tui.send("/goal native-goal-probe")
    assert tui.waiting.wait(15), "Expected a running goal continuation"
    # Withdraw before the in-flight response is committed to the local index.
    late = f"Local response {len(tui.requests)}"
    assert assignment(thread, "D02", "--detach", current)["status"] == "detached"
    assignment(thread, "D02", "--attach", first, text="Late update.", success=False)
    assert assignment(thread, "D04", "--check", other)["status"] == "current"
    goal = pause(thread)
    requests = resume(thread, goal, "withdrawn")
    observed("withdrawn")
    history = messages(requests[-1], "assistant")
    for message in (answer, late):
        assert (message in history) == tui.portable, (message, history)
    compact()
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")
    tui.start("resume", thread.name)
    graph()
    tui.wait_for("2. Leave paused")
    tui.key("2")
    tui.wait_for("Goal paused (/goal resume)")
    resume(thread, goal, "restored")
    observed("restored")
    attach(packet("reissued.json"), FRESH)
    resume(thread, goal, "reissued")
    observed("reissued", FRESH)
    tui.send("/decisions off")
    wait_for_stock(thread)
    tui.wait_for("2. Leave paused")
    tui.key("2")
    tui.wait_for("Goal paused (/goal resume)")
    before = len(tui.requests)
    tui.send("Check the ordinary conversation.")
    tui.wait_for(f"Local response {before + 1}")
    assert not mentions_graph(tui.requests[-1]["tools"])
    tui.check_exit()
    print(
        "PASS  joint goal, in-flight withdrawal, late result, compact, resume, reissue and off"
    )


if __name__ == "__main__":
    if "--compose" not in sys.argv:
        raise SystemExit("Pass --compose for the native goal test catalog.")
    with patch.object(tui, "Provider", Provider), patch.dict(RECORDS, {SEED: RULES}):
        tui.run(run)
