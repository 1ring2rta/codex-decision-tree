"""Resume at a pending tip. Inspect its path and reopen the full edit in place."""

import json
from unittest.mock import patch

import terminal as tui
from harness import IntentProvider, RECORDS, turn
from long_project import compact, decision
from reconnect import REVIEW
from workspace import back_to_chat, context, focus_graph, graph

QUOTE = "Include a count for each household."
SEED = "Set up the participant analysis. " + QUOTE
CHANGE = "Switch to a household split."
SPLIT = "Assign whole households to folds"
CHECK = "Which validation choices need another look?"
KEEP = "Keep the interval report while we check the scoring rule."
SIBLING = "Export the outdated baseline"
SCRIPT = {
    SEED: dict(
        decisions=[
            decision("Random window split", key=True),
            decision("Include all raw windows", 1),
            decision("Estimate independent errors", 2),
            decision("Create a label index"),
            decision("Compute per-session scores", 3),
            decision(SIBLING, 1),
            decision("Publish score intervals", 5, 4),
        ],
        intents=[dict(quote=QUOTE, nodes=[6])],
    ),
    CHANGE: dict(decisions=[decision(SPLIT, id=1, revision=1)]),
    KEEP: dict(decisions=[dict(id=7, revision=2, review="keep")]),
}


def event_for(request):
    return next(
        json.loads(r["output"])
        for r in reversed(request["input"])
        if r.get("name") == "decision_event"
    )


class Provider(IntentProvider):
    def arguments(self, request):
        last = request["input"][-1]
        prompt = last["content"][0]["text"] if last.get("role") == "user" else None
        if prompt == CHECK:
            return dict(
                decisions=[],
                review_cursor=context(request).get("review_cursor", "missing"),
            )
        if prompt == "Review D01\n" + REVIEW:
            if event_for(request)["review"]:
                return dict(
                    decisions=[
                        dict(id=2, revision=2, review="keep"),
                        dict(id=3, revision=2, review="keep"),
                        decision("Weight households equally", 3, id=5, revision=2),
                        dict(id=6, revision=2, review="retire"),
                    ]
                )
            return dict(decisions=[], intents=[dict(id=1, revision=1, nodes=[1])])
        if last.get("type") in ("function_call_output", "custom_tool_call_output"):
            for receipt in tui.record_result(request).get("reviews", ()):
                if receipt["id"] == 5:
                    return dict(
                        review_id=receipt["review_id"],
                        decisions=[dict(id=7, revision=4, review="keep")],
                    )
        return super().arguments(request)


def review_path():
    tui.start()
    tui.send("/decisions on")
    graph()
    turn(SEED)
    tui.wait_for("Working · D06 + D07")
    focus_graph("End")
    tui.choose("Work from here")
    tui.wait_for("Working · D07")
    turn(CHANGE, "D07")
    compact()
    tui.check_exit()
    (thread,) = (tui.home / "decisions").iterdir()
    tui.tmux("kill-session", "-t", "test")
    tui.start("resume", thread.name)
    graph()
    tui.wait_for("Working · D07")
    count = len(tui.requests)
    tui.send(CHECK)
    tui.wait_for(f"Local response {count + 2}", 15)
    selected = context(tui.requests[count])
    assert selected["work"] == ["D07"]
    markers = [r for r in selected["choices"] if r.get("status") == "needs_review"]
    assert {r["id"] for r in markers} == {"D02", "D03", "D05", "D07"}
    assert all(r["review_from"] == "D01" and "decision" not in r for r in markers)
    assert "Publish score intervals" not in json.dumps(selected)
    result = tui.record_result()
    assert result["pending_total"] == 4 and "review_cursor" not in result, result
    assert [r["id"] for r in result["pending"]] == ["D02", "D03", "D05", "D07"]
    assert result["pending"][-1]["previous_decision"] == "Publish score intervals"
    assert result["pending"][-1]["depends_on"] == ["D05", "D04"]
    assert result["review_changes"] == [
        dict(
            id="D01",
            revision=2,
            previous_revision=1,
            previous_decision="Random window split",
        )
    ]
    assert SIBLING not in json.dumps([selected, result])
    assert "D06" not in json.dumps([selected, result])
    assert QUOTE not in json.dumps([selected, result])
    assert context(tui.requests[-1])["review_cursor"] == selected["review_cursor"]

    tui.tmux("resize-window", "-t", "test", "-x", "90", "-y", "32")
    tui.wait_for("Review from D01")
    assert "Working · D07" in tui.screen()
    count = len(tui.requests)
    focus_graph()
    tui.wait_for("┏◇ D07")
    tui.choose("More actions", "Review from D01")
    tui.wait_for("Downstream review · 5")
    tui.wait_for("Continue review")
    assert SIBLING in tui.screen() and "Random window split" in tui.screen()
    tui.key("Escape")
    tui.wait_for("┏◇ D07")
    back_to_chat()
    assert "Working · D07" in tui.screen()
    assert len(tui.requests) == count
    turn(KEEP, "D07")
    count = len(tui.requests)
    focus_graph()
    tui.choose("Review from D01")
    tui.wait_for("Continue review")
    tui.key("Enter")
    tui.wait_for(f"Local response {count + 3}", 15)
    event = event_for(tui.requests[count])
    assert event["id"] == 1 and event["action"] == "review"
    assert {r["id"] for r in event["review"]} == {2, 3, 5, 6}
    # The new unit of scoring changes the already kept interval report.
    nested = tui.record_result(tui.requests[count + 1])
    assert nested["reviews"][0]["review"][0]["id"] == 7
    assert nested["intent_review"]["intents"][0]["quote"] == QUOTE
    assert tui.record_result()["saved"] == [dict(id=7, revision=5)]
    tui.tmux("resize-window", "-t", "test", "-x", "148", "-y", "38")
    tui.wait_for("Working · D07")
    # No pending choices remain. A quote from the retired sibling still
    # needs an explicit review before Main may move it to the shared input.
    tui.wait_for("Review constraints · D01")
    focus_graph()
    tui.choose("Review from D01")
    tui.wait_for(QUOTE)
    count = len(tui.requests)
    tui.key("Enter")
    tui.wait_for(f"Local response {count + 2}", 15)
    assert event_for(tui.requests[count])["review"] == []
    assert tui.record_result()["saved_intents"] == [dict(id=1, revision=2)]
    final = context(turn("Prepare the final report.", "D07"))
    assert "review_cursor" not in final and SIBLING not in json.dumps(final)
    assert final["user_intent"] == [
        dict(id="I01", revision=2, nodes=["D01"], quote=QUOTE)
    ]
    assert all("decision" in r and "review_from" not in r for r in final["choices"])
    assert final["choices"][0]["decision"] == "Publish score intervals"
    assert list((tui.home / "decisions").iterdir()) == [thread]
    tui.check_exit()
    print(
        "PASS  Read only the selected path, reopen its full review and return to the same tip"
    )


if __name__ == "__main__":
    with patch.object(tui, "Provider", Provider), patch.dict(RECORDS, SCRIPT):
        tui.run(review_path)
