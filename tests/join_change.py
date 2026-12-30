"""Merge independent branches after an upstream rule changes mid-request."""

import sys
from unittest.mock import patch

import terminal as tui
from harness import IntentProvider, RECORDS, turn
from input_change import fresh_context
from long_project import decision
from reconnect import saved
from workspace import back_to_chat, context, focus_graph, graph

REPORT = "Plan the report."
SCORES = "Create independent scoring and label checks."
RULE = "Average scores across people, giving each person equal weight."
OTHER = "Use the original labels for the audit."
FORMAT = "Use percentages in the report."
OLD = "Report the window average"
NEW = "Report the mean of the per-person scores"
SCRIPT = {
    REPORT: dict(decisions=[decision("Prepare a short report")]),
    SCORES: dict(
        decisions=[
            decision("Record one prediction per window"),
            decision("Set the score format", 2),
            decision("Audit input labels"),
        ]
    ),
}


def run(use_source):
    sys.path.insert(0, str(tui.binary.parent.parent / "plugin"))
    from board import Board

    tui.start()
    tui.send("/decisions on")
    graph()
    # Separate registrations avoid putting the score in a joint reply.
    turn(REPORT)
    turn(SCORES)
    (thread,) = (tui.home / "decisions").iterdir()
    focus_graph(command="/decision D01")
    back_to_chat()
    start = len(tui.requests)
    intent = [dict(quote=FORMAT, nodes=[1])]

    def submit(provider, request):
        step = len(tui.requests) - start
        if step == 0:
            assert context(request)["work"] == ["D01"]
            return dict(decisions=[], after_id=2)
        if step == 1:
            row = tui.record_result(request)["records"][0]
            assert row["id"] == 3 and row["revision"] == 1
            other = Board(tui.home, thread.name)
            other.record(
                dict(
                    decisions=[],
                    intents=[dict(quote=RULE, nodes=[2]), dict(quote=OTHER, nodes=[4])],
                ),
                texts=(RULE, OTHER),
                turn="another-client",
            )
            assert other.rows[3]["revision"] == 1 and RULE not in str(request["input"])
            return dict(decisions=[decision(OLD, 1, 3)], intents=intent)
        if step == 2:
            rejected = tui.record_result(request)
            assert "Nothing was saved" in rejected["error"], rejected
            assert not {"saved", "saved_intents", "decision_context"}.intersection(
                rejected
            )
            assert saved(thread) == [1]
            other = Board(tui.home, thread.name)
            assert len(other.rows) == 4 and len(other.intents) == 2
            latest = rejected["prerequisite_context"]
            assert latest["prerequisites"] == ["D03"]
            assert [r["id"] for r in latest["choices"]] == ["D03", "D02"]
            assert [i["quote"] for i in latest["user_intent"]] == [RULE]
            assert OTHER not in str(request["input"])
            if not tui.portable:
                assert tui.projection(request)["work"] == ["D01"]
            # The revised report can use the raw predictions directly.
            return dict(
                decisions=[decision(NEW, 1, 2 if use_source else 3)], intents=intent
            )
        assert step == 3
        return None

    with patch.object(IntentProvider, "arguments", submit):
        tui.send("Prepare the report using the existing score. " + FORMAT)
        tui.wait_for(f"Local response {start + 4}", 20)
    receipt = tui.record_result()
    assert receipt["saved"] == [dict(id=5, revision=1)], receipt
    assert receipt["saved_intents"] == [dict(id=3, revision=1)]
    packet = fresh_context(tui.requests[-1])
    assert packet["work"] == ["D05"] and packet["choices"][0]["decision"] == NEW
    assert {r["id"] for r in packet["choices"]} == (
        {"D05", "D01", "D02"} if use_source else {"D05", "D01", "D02", "D03"}
    )
    assert {i["quote"] for i in packet["user_intent"]} == {RULE, FORMAT}
    assert OTHER not in str(packet) and OLD not in str(packet)
    tui.check_exit()
    assert saved(thread) == [5]
    print(
        "PASS  independent branches, scoped rule before retry, one atomic join",
        "via D02" if use_source else "via D03",
    )


if __name__ == "__main__":
    use_source = "--direct-input" in sys.argv[2:]
    if use_source:
        sys.argv.remove("--direct-input")
    with patch.object(tui, "Provider", IntentProvider), patch.dict(
        RECORDS, SCRIPT, clear=True
    ):
        tui.run(lambda: run(use_source))
