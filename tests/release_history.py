"""Withdraw a shared cutoff after the CLI summarizes the earlier result."""

import json
from unittest.mock import patch

import terminal as tui
from harness import IntentProvider, RECORDS, messages, turn
from long_project import compact, decision
from workspace import context, focus_graph, graph


SEED = "Prepare the split and the feature audit."
COUNT = "Check which windows go into validation."
EARLY = "341 windows were excluded before the cutoff was set."
RULE = "Exclude windows shorter than five seconds."
DROP = "Drop the five-second cutoff for validation only."
EDIT = "Check the manifest. " + DROP + " Report counts next."
SUMMARY = "Validation and audit both exclude windows shorter than five seconds."
RESTORE = "Reinstate this for validation. " + RULE
AVERAGE = "Report every participant equally."
REDROP = "Stop filtering short windows again."
LAST = "Drop participant averaging for validation."
SCRIPT = {
    SEED: dict(
        decisions=[
            decision("Split by person", key=True),
            decision("Prepare the validation sample", 1),
            decision("Audit the raw features"),
        ]
    ),
    RULE: dict(decisions=[], intents=[dict(quote=RULE, nodes=[1, 3])]),
    EDIT: dict(
        decisions=[],
        intents=[dict(id=1, revision=1, retire=True, nodes=[1], release_quote=DROP)],
    ),
    RESTORE: dict(decisions=[], intents=[dict(quote=RULE, nodes=[1])]),
    AVERAGE: dict(decisions=[], intents=[dict(quote=AVERAGE, nodes=[1])]),
    REDROP: dict(
        decisions=[],
        intents=[dict(id=2, revision=1, retire=True, release_quote=REDROP)],
    ),
    LAST: dict(
        decisions=[], intents=[dict(id=3, revision=1, retire=True, release_quote=LAST)]
    ),
}


class Provider(IntentProvider):
    def title(self, request):
        # Supply a deliberately stale summary to the real /compact command.
        if "CONTEXT CHECKPOINT COMPACTION" in str(request["input"][-1]):
            return SUMMARY
        return super().title(request)

    def answer(self, request, number):
        response = super().answer(request, number)
        if COUNT in str(request["input"][-1]):
            return response + " " + EARLY
        return response


def work(node, *keys):
    focus_graph(*keys)
    tui.wait_for("┏◇ " + node)
    tui.choose("Work from here")
    tui.wait_for("Working · " + node)


def check_validation(request):
    # The stock summary remains intact. Only the selected graph evidence
    # should represent the withdrawal. The audit still owns the old text.
    assert SUMMARY in str(request["input"])
    assert EDIT in messages(request, "user")
    packet = context(request)
    assert packet["released_intent"] == dict(
        id="I01", nodes=["D01"], release_quote=DROP
    ), packet
    assert not packet.get("user_intent")
    assert all(s not in json.dumps(packet) for s in (RULE, EDIT, EARLY, "D03"))
    if not tui.portable:
        assert EARLY not in str(request["input"])


def release_history():
    inline = "--no-alt-screen" in tui.opts
    tui.start()
    tui.send("/decisions on")
    graph()
    turn(SEED)
    tui.wait_for("Working · D02 + D03")
    work("D02", "Home", "Right")
    turn(COUNT, "D02")
    assert EARLY in str(turn(RULE, "D02")["input"])
    turn("Confirm counts under the cutoff.", "D02")
    compact()
    turn(EDIT, "D02")
    check_validation(turn("Verify the sample.", "D02"))
    compact()
    (thread,) = (tui.home / "decisions").iterdir()
    tui.check_exit(inline=inline)
    tui.tmux("kill-session", "-t", "test")
    tui.start("resume", thread.name)
    graph()
    tui.wait_for("Working · D02")
    check_validation(turn("Recompute validation with the current rules.", "D02"))
    turn(RESTORE, "D02")
    restored = context(turn(AVERAGE, "D02"))
    assert restored["user_intent"] == [
        dict(id="I02", revision=1, nodes=["D01"], quote=RULE)
    ]
    assert not ("released_intent" in restored or "earlier_releases" in restored)
    compact()
    same = context(turn("Check the restored filter.", "D02"))
    assert [i["quote"] for i in same["user_intent"]] == [RULE, AVERAGE]
    assert DROP not in json.dumps(same)
    turn(REDROP, "D02")
    turn(LAST, "D02")
    compact()
    tui.check_exit(inline=inline)
    tui.tmux("kill-session", "-t", "test")
    tui.start("resume", thread.name)
    graph()
    tui.wait_for("Working · D02")
    data = context(turn("Check both changes after restart.", "D02"))
    assert data["released_intent"] == dict(
        id="I03", nodes=["D01"], release_quote=LAST
    ), data
    assert data["earlier_releases"] == [
        dict(id="I02", nodes=["D01"], release_quote=REDROP)
    ], data
    assert not data.get("user_intent") and DROP not in json.dumps(data)
    work("D03", "End")
    sibling = context(turn("Recompute the feature audit.", "D03"))
    assert "released_intent" not in sibling and "earlier_releases" not in sibling
    assert all(text not in str(sibling) for text in (DROP, REDROP, LAST))
    assert sibling["user_intent"] == [
        dict(id="I01", revision=2, quote=RULE, nodes=["D03"])
    ], sibling
    tui.check_exit(inline=inline)
    print(
        "PASS  reactivation and two withdrawals across four stale summaries and two resumes"
    )


if __name__ == "__main__":
    with patch.object(tui, "Provider", Provider), patch.dict(RECORDS, SCRIPT):
        tui.run(release_history)
