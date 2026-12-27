"""A locally approved report can recover its user rule after losing its metric."""

import json
from unittest.mock import patch

import terminal as tui
from constraint_route import source
from harness import IntentProvider, RECORDS, turn
from long_project import compact, decision
from reconnect import saved
from workspace import back_to_chat, context, focus_graph, graph


RULE = "Weight every participant equally."
SEED = "Prepare the validation report. " + RULE
CHANGE = "Keep households in one fold."
DROP = "Drop the window metric."
CHECK = "Check the report against the original weighting rule."
REPORT = "Report confidence intervals"
SCRIPT = {
    SEED: dict(
        decisions=[
            decision("Split by window"),
            decision("Average all window scores", 1),
            decision(REPORT, 2),
        ],
        intents=[dict(quote=RULE, nodes=[2])],
    ),
    CHANGE: dict(decisions=[decision("Hold out households", id=1, revision=1)]),
    DROP: dict(decisions=[dict(id=2, revision=2, review="retire")]),
}


class Provider(IntentProvider):
    def arguments(self, request):
        last = request["input"][-1]
        if last.get("role") == "user" and last["content"][0]["text"] == CHECK:
            return dict(
                decisions=[], recovery_cursor=context(request)["recovery_cursor"]
            )
        if last.get("type") in ("function_call_output", "custom_tool_call_output"):
            page = tui.record_result(request)
            if ticket := page.get("restore_cursor"):
                return dict(
                    decisions=[],
                    intents=[dict(id=1, revision=1, nodes=[3])],
                    restore_cursor=ticket,
                )
        return super().arguments(request)


def run(resume_with=None):
    inline = "--no-alt-screen" in tui.opts
    tui.start()
    tui.send("/decisions on")
    graph()
    turn(SEED)
    tui.wait_for("Working · D03")
    (thread,) = (tui.home / "decisions").iterdir()
    original, *details = source(thread)
    assert details == [RULE, 1, "[2]"]
    turn(CHANGE, "D03")
    turn(DROP, "D03")
    tui.wait_for("Review from D01")
    pending = context(turn("Check the pending report.", "D03"))
    assert "recovery_cursor" not in pending and "review_cursor" in pending
    focus_graph()
    tui.choose("Accept locally")
    tui.wait_for("D03 accepted locally")
    back_to_chat()
    compact()
    tui.check_exit(inline=inline)
    tui.tmux("kill-session", "-t", "test")
    if resume_with:
        tui.switch_installation(resume_with)
    tui.start("resume", thread.name)
    graph()
    tui.wait_for("Working · D03")
    tui.wait_for("1 rule to review")
    count = len(tui.requests)
    focus_graph()
    tui.choose("Review from D01")
    tui.wait_for("Continue review")
    tui.wait_for(RULE)
    tui.key("Escape")
    tui.wait_for("↑↓←→ Move")
    back_to_chat()
    assert len(tui.requests) == count and saved(thread) == [3]
    assert source(thread) == (original, RULE, 1, "[2]")

    tui.send(CHECK)
    tui.wait_for(f"Local response {count+3}", 15)
    before, read, write = tui.requests[count:]
    packet = context(before)
    assert packet["recoverable_count"] == 1 and "recovery_cursor" in packet
    assert "restore_cursor" not in packet and "user_intent" not in packet
    assert "review_cursor" not in packet and RULE not in json.dumps(packet)
    assert packet["choices"][0]["decision"] == REPORT
    page = tui.record_result(read)
    assert page["recoverable"] == [
        dict(id=1, revision=1, previous_quote=RULE, candidates=[3])
    ], page
    for hidden in ("D01", "D02", "Hold out households", "Average all window scores"):
        assert hidden not in json.dumps([packet, page]), hidden
    assert tui.record_result(write)["saved_intents"] == [dict(id=1, revision=2)]
    assert source(thread) == (original, RULE, 2, "[3]")
    selected = context(turn("Finish the report.", "D03"))
    if not tui.portable:
        assert context(write)["user_intent"] == selected["user_intent"]
    assert selected["user_intent"] == [
        dict(id="I01", revision=2, quote=RULE, nodes=["D03"])
    ]
    assert "recovery_cursor" not in selected and "recoverable_count" not in selected
    assert selected["choices"] == packet["choices"] and saved(thread) == [3]
    tui.check_exit(inline=inline)
    print("PASS  approved report, local review, scoped read and explicit rule recovery")


if __name__ == "__main__":
    resume_with = tui.resume_executable()
    with patch.object(tui, "Provider", Provider), patch.dict(RECORDS, SCRIPT):
        tui.run(lambda: run(resume_with))
