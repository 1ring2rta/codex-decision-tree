"""Change an input between a real CLI request and Main's decision write."""

import json
import sys
from unittest.mock import patch

import terminal as tui
from harness import IntentProvider, turn
from long_project import decision
from reconnect import saved
from return_result import assignment
from stock_handoff import mentions_graph, wait_for_stock
from workspace import back_to_chat, context, focus_graph, graph


SEED = "Review the validation accuracy and the label audit."
RULE = "Keep the report anonymous."
ASK = "Draft the report from the current evidence. " + RULE
SCORE = "The participant average is 93.79%."
REVISED = "Leave the score column empty until the analysis is rerun"
SCRIPT = {
    SEED: dict(
        decisions=[
            decision("Split by participant"),
            decision("Weight all participants equally", 1),
            decision("Interpret the score", 2, key=True),
            decision("Audit labels separately", 1, links=[2]),
        ]
    )
}


def fresh_context(request):
    if tui.portable:
        return tui.record_result(request)["decision_context"]
    return tui.projection(request)


def seed(thread, packet):
    """Return evidence between two writes in the very first chat turn."""
    choices = SCRIPT[SEED]["decisions"]

    def submit(provider, request):
        step = len(tui.requests)
        if step == 0:
            return dict(decisions=choices[:2])
        if step == 1:
            current = fresh_context(request)
            assert current["work"] == ["D02"] and "agent_results" not in current
            result = assignment(thread, "D02", "--attach", packet("D02"), text=SCORE)
            assert result["status"] == "attached"
            return dict(decisions=[decision("Omit the missing score", 2)])
        if step == 2:
            stale = tui.record_result(request)
            assert "Inputs changed" in stale["error"] and "saved" not in stale
            current = fresh_context(request)
            assert current["work"] == ["D02"]
            assert current["agent_results"][0]["text"] == SCORE
            cursor = dict(work_cursor=stale["work_cursor"]) if tui.portable else {}
            return dict(decisions=choices[2:], **cursor)
        return None

    with patch.object(IntentProvider, "arguments", submit):
        tui.send(SEED)
        tui.wait_for("Local response 4", 20)
    assert fresh_context(tui.requests[-1])["work"] == ["D03", "D04"]
    tui.wait_for("Working · D03 + D04")


def run():
    tui.start()
    tui.send("/decisions on")
    graph()
    (thread,) = (tui.home / "decisions").iterdir()

    def packet(node):
        path = tui.home / (node + ".json")
        path.write_text(json.dumps(assignment(thread, node, "--for", node)))
        return path

    seed(thread, packet)
    score, audit = packet("D02"), packet("D04")
    focus_graph("Home")
    tui.wait_for("┏◇ D01")
    tui.choose("Explore project", "Next key decision")
    tui.wait_for("┏★ D03")
    back_to_chat()
    start = len(tui.requests)
    rules = [dict(quote=RULE, nodes=[3])]

    def submit(provider, request):
        step = len(tui.requests) - start
        if step == 0:
            assert SCORE in str(context(request))
            result = assignment(thread, "D02", "--detach", score)
            assert result["status"] == "detached"
            return dict(
                decisions=[
                    decision("Start the chart at 93%", 3),
                    decision("Highlight scores above 93%", 3),
                ],
                intents=rules,
            )
        if step == 1:
            rejected = tui.record_result(request)
            assert "Inputs changed" in rejected["error"], rejected
            assert not {"saved", "saved_intents"}.intersection(rejected)
            assert saved(thread) == [3]
            if tui.portable:
                fresh = rejected["decision_context"]
                cursor = dict(work_cursor=rejected["work_cursor"])
            else:
                fresh, cursor = tui.projection(request), {}
            assert fresh["work"] == ["D03"] and SCORE not in str(fresh)
            assert "user_intent" not in fresh
            assert {r["id"]: r.get("result_status") for r in fresh["choices"]} == {
                "D03": None,
                "D02": "withdrawn",
                "D01": None,
            }
            # This concurrent update has only a navigation link to the score.
            other = assignment(thread, "D04", "--attach", audit, text="Labels checked.")
            assert other["status"] == "attached"
            return dict(decisions=[decision(REVISED, 3)], intents=rules, **cursor)
        return None

    with patch.object(IntentProvider, "arguments", submit):
        tui.send(ASK)
        tui.wait_for(f"Local response {start + 3}", 20)
    result = tui.record_result()
    assert result["saved"] == [dict(id=5, revision=1)], result
    assert result["saved_intents"] == [dict(id=1, revision=1)]
    tui.wait_for("Working · D05")
    tui.check_exit()
    assert saved(thread) == [5]
    tui.tmux("kill-session", "-t", "test")
    tui.start("resume", thread.name)
    graph()
    packet = context(turn("Inspect the report after restart.", "D05"))
    assert packet["choices"][0]["decision"] == REVISED
    assert packet["user_intent"][0]["quote"] == RULE
    assert "agent_results" not in packet and SCORE not in str(packet)
    tui.send("/decisions off")
    wait_for_stock(thread)
    count = len(tui.requests)
    tui.send("Continue in the same conversation.")
    tui.wait_for(f"Local response {count + 1}")
    assert not mentions_graph(tui.requests[-1]["tools"])
    tui.check_exit()
    print(
        "PASS  first-turn refresh, stale batch rejected, independent write, resume and off"
    )


if __name__ == "__main__":
    if "--compose" not in sys.argv:
        raise SystemExit("Pass --compose for the native tool catalog.")
    with patch.object(tui, "Provider", IntentProvider):
        tui.run(run)
