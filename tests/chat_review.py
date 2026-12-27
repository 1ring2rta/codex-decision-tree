"""Change a premise in chat, resolve part in place and finish after a restart."""

import json
from unittest.mock import patch

import terminal as tui
from harness import IntentProvider, RECORDS, turn
from long_project import (
    CONSTRAINTS,
    METRIC,
    PRIVACY,
    RESPONSES,
    SEED,
    compact,
    decision,
)
from reconnect import REVIEW
from workspace import context, focus_graph, graph

QUOTE = "Count participants in every fold."
RULES = CONSTRAINTS + " " + QUOTE
CHANGE = "Keep every participant within a single fold."
SPLIT = "Assign participants to folds"
WORK = ("D05", "D06")
BY_SITE = "Hold out entire recording sites."
KEEP_FOLDS = "Keep the number of folds for now."
NEW_SCORE = "Pool participant scores across all held-out sites."
SCRIPT = {
    SEED: RESPONSES[SEED],
    RULES: dict(
        decisions=[],
        intents=[*RESPONSES[CONSTRAINTS]["intents"], dict(quote=QUOTE, nodes=[2])],
    ),
    CHANGE: dict(decisions=[decision(SPLIT, id=1, revision=1, key=True)]),
    BY_SITE: dict(decisions=[decision(BY_SITE, id=1, revision=2)]),
    KEEP_FOLDS: dict(decisions=[dict(id=5, revision=7, review="keep")]),
    NEW_SCORE: dict(decisions=[decision(NEW_SCORE, 1, id=3, revision=4)]),
    "Review D01\n"
    + REVIEW: dict(
        decisions=[
            dict(id=5, revision=4, depends_on=[3]),
            dict(id=5, revision=5, review="keep"),
        ]
    ),
}


class ChatProvider(IntentProvider):
    def arguments(self, request):
        last = request["input"][-1]
        if last.get("type") in ("function_call_output", "custom_tool_call_output"):
            result = tui.record_result(request)
            if result.get("reviews") and result["reviews"][0]["review_count"] == 3:
                return dict(
                    review_id=result["reviews"][0]["review_id"],
                    decisions=[
                        dict(id=2, revision=2, review="retire"),
                        dict(id=3, revision=2, review="keep"),
                    ],
                )
            if result.get("intent_review") and "saved_intents" not in result:
                return dict(
                    review_id=result["intent_review"]["review_id"],
                    decisions=[],
                    intents=[dict(id=3, revision=1, nodes=[1])],
                )
        return super().arguments(request)


def choices(request, pending=(), *, revision=2):
    packet = context(request)
    assert packet["work"] == list(WORK)
    cards = {r["id"]: r for r in packet["choices"]}
    assert cards["D01"]["decision"] == SPLIT
    assert cards["D04"]["revision"] == cards["D06"]["revision"] == 1
    assert {n for n, r in cards.items() if r.get("status")} == set(pending)
    for n in pending:
        assert cards[n] == dict(
            id=n, revision=revision, status="needs_review", review_from="D01"
        )
    return cards


def chat_review():
    tui.start()
    tui.send("/decisions on")
    graph()
    turn(SEED)
    tui.wait_for("Working · D05 + D06")
    turn(RULES, *WORK)
    (thread,) = (tui.home / "decisions").iterdir()
    start = len(tui.requests)
    tui.send(CHANGE)
    tui.wait_for(f"Local response {start + 4}", 15)
    _, changed, resolved, moved = tui.requests[start:]
    (receipt,) = tui.record_result(changed)["reviews"]
    assert receipt["id"] == 1 and receipt["review_count"] == 3
    assert [r["id"] for r in receipt["review"]] == [2, 3, 5]
    if not tui.portable:
        choices(changed, ("D02", "D03", "D05"))
    detached = tui.record_result(resolved)["intent_review"]
    assert detached["review_id"] == receipt["review_id"]
    assert detached["intents"] == [
        dict(id=3, revision=1, quote=QUOTE, nodes=[2], candidates=[1])
    ], detached
    # Retiring D02 advanced the pending folds to revision 3. Moving its
    # quote to D01 reaches the folds again through D03 in a separate call.
    if not tui.portable:
        choices(resolved, ("D05",), revision=3)
    assert tui.record_result(moved)["saved_intents"] == [dict(id=3, revision=2)]
    partial = choices(turn("Check the remaining work.", *WORK), ("D05",), revision=4)
    assert "D02" not in partial and "decision" in partial["D03"]
    compact()
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")
    tui.start("resume", thread.name)
    tui.wait_for("Working · D05 + D06")
    focus_graph("Home")
    tui.choose("Review changes")
    tui.wait_for("Continue review")
    count = len(tui.requests)
    tui.key("Enter")
    tui.wait_for(f"Local response {count + 2}", 15)
    event = next(
        json.loads(item["output"])
        for item in reversed(tui.requests[count]["input"])
        if item.get("name") == "decision_event"
    )
    assert event["previous"] == "Split by window" and event["decision"] == SPLIT
    assert event["review"] == [dict(id=5, revision=4)]
    assert "error" not in tui.record_result()
    follow = turn("Continue training.", *WORK)
    final = choices(follow)
    assert set(final) == {"D01", "D03", "D04", "D05", "D06"}
    assert final["D05"]["depends_on"] == ["D03"]
    quotes = {row["quote"]: row.get("nodes") for row in context(follow)["user_intent"]}
    assert quotes == {METRIC: ["D03"], PRIVACY: None, QUOTE: ["D01"]}
    # A downstream choice may be confirmed before its parent is settled.
    # Changing that parent later must reopen the already confirmed choice.
    turn(BY_SITE, *WORK)
    turn(KEEP_FOLDS, *WORK)
    before = context(turn(NEW_SCORE, *WORK))
    cards = {r["id"]: r for r in before["choices"]}
    assert cards["D03"]["status"] == "needs_review" and "decision" in cards["D05"]
    (nested,) = tui.record_result()["reviews"]
    assert nested["id"] == 3 and [r["id"] for r in nested["review"]] == [5]
    after = context(turn("Check the folds against the scoring policy.", *WORK))
    cards = {r["id"]: r for r in after["choices"]}
    assert cards["D03"]["decision"] == NEW_SCORE
    assert cards["D05"] == dict(
        id="D05", revision=9, status="needs_review", review_from="D03"
    )
    assert cards["D06"]["revision"] == 1
    assert {r["quote"] for r in after["user_intent"]} == set(quotes)
    tui.check_exit()
    print("PASS  Chat rewrite, scoped review, quotation transfer and restart")


if __name__ == "__main__":
    with patch.object(tui, "Provider", ChatProvider), patch.dict(RECORDS, SCRIPT):
        tui.run(chat_review)
