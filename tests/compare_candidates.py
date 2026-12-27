"""Find the surviving score among many reports after compaction and resume."""

import json
from unittest.mock import patch

import terminal as tui
from constraint_route import source
from harness import IntentProvider, RECORDS, turn
from long_project import compact, decision
from reconnect import REVIEW, saved
from review_path import event_for
from workspace import context, focus_graph, graph

RULE = "Give each participant one vote."
SEED = "Prepare an evaluation. " + RULE
REPORTS = "Add the other diagnostics."
CHANGE = "Keep each household in a single fold."
DROP = "Drop the old metric and keep the first reports."
KEEP = "Finish checking the remaining reports."
SCORE = "Compute the average across participants"
SCRIPT = {
    SEED: dict(
        decisions=[
            decision("Split by window"),
            decision("Pool window scores", 1),
            *[decision(f"Report diagnostic {i}", 2) for i in range(3, 33)],
        ],
        intents=[dict(quote=RULE, nodes=[2])],
    ),
    REPORTS: dict(
        decisions=[decision(f"Report diagnostic {i}", 2) for i in range(33, 56)]
    ),
    CHANGE: dict(decisions=[decision("Hold out households", id=1, revision=1)]),
    DROP: dict(
        decisions=[
            dict(id=2, revision=2, review="retire"),
            *[
                dict(id=i, revision=2, review="keep", depends_on=[])
                for i in range(3, 34)
            ],
        ]
    ),
    KEEP: dict(
        decisions=[
            *[
                dict(id=i, revision=3, review="keep", depends_on=[])
                for i in range(34, 55)
            ],
            decision(SCORE, id=55, revision=3),
        ]
    ),
}


def continuity(request):
    data = next(
        json.loads(item["output"])
        for item in reversed(request["input"])
        if item.get("name") == "decision_continuity"
    )
    return data


class Provider(IntentProvider):
    def arguments(self, request):
        last = request["input"][-1]
        if (
            last.get("role") == "user"
            and last["content"][0]["text"] == "Review D01\n" + REVIEW
        ):
            result = continuity(request)["intent_review"]["intents"][0]
        elif last.get("type") in ("function_call_output", "custom_tool_call_output"):
            result = tui.record_result(request)
        else:
            return super().arguments(request)
        if more := result.get("next_candidate_page"):
            return dict(
                decisions=[],
                review_id=event_for(request)["review_id"],
                candidate_page=more,
            )
        for candidate in result.get("candidates", ()):
            if candidate["decision"] == SCORE:
                return dict(
                    decisions=[],
                    intents=[
                        dict(
                            id=result["intent_id"],
                            revision=result["revision"],
                            nodes=[candidate["id"]],
                        )
                    ],
                )
        return None


def run(resume_with=None):
    inline = "--no-alt-screen" in tui.opts
    tui.start()
    tui.send("/decisions on")
    graph()
    turn(SEED)
    turn(REPORTS)
    focus_graph("End")
    tui.choose("Work from here")
    tui.wait_for("Working · D55")
    (thread,) = (tui.home / "decisions").iterdir()
    original, *details = source(thread)
    assert details == [RULE, 1, "[2]"]
    for prompt in (CHANGE, DROP, KEEP):
        turn(prompt, "D55")
    tui.wait_for("1 rule to review")
    compact()
    tui.check_exit(inline=inline)
    tui.tmux("kill-session", "-t", "test")
    if resume_with:
        tui.switch_installation(resume_with)
    tui.start("resume", thread.name)
    graph()
    tui.wait_for("Working · D55")
    current = context(turn("Check the revised score.", "D55"))
    assert current["recoverable_count"] == 1
    assert "user_intent" not in current and RULE not in json.dumps(current)
    assert [row["id"] for row in current["choices"]] == ["D55"]
    count = len(tui.requests)
    focus_graph()
    tui.choose("Review from D01")
    tui.wait_for("Eligible   D55")
    tui.wait_for("Continue review")
    assert len(tui.requests) == count and saved(thread) == [55]
    tui.key("Enter")
    tui.wait_for(f"Local response {count+4}", 15)
    opening, second, third, written = tui.requests[count:]
    evidence = continuity(opening)
    assert evidence["opened_from"] == dict(id=55, revision=4, decision=SCORE)
    assert all(row["id"] != 55 for row in evidence.get("live_context", []))
    item = evidence["intent_review"]["intents"][0]
    assert item["quote"] == RULE and item["candidate_count"] == 54
    seen = list(item["candidates"])
    assert len(seen) == 32 and 55 not in seen
    for request in (second, third):
        page = tui.record_result(request)
        assert page["intent_id"] == 1 and page["candidate_count"] == 54, page
        assert all(row["relation"] == "dependent" for row in page["candidates"])
        seen.extend(row["id"] for row in page["candidates"])
        assert "next_candidate_page" in page or request is third
    assert seen == [1, *range(3, 56)]
    assert page["candidates"][-1] == dict(
        id=55, revision=4, decision=SCORE, relation="dependent"
    )
    assert tui.record_result(written)["saved_intents"] == [dict(id=1, revision=2)]
    assert saved(thread) == [55] and source(thread) == (original, RULE, 2, "[55]")
    after = context(turn("Continue the validation analysis.", "D55"))
    assert after["choices"] == current["choices"]
    assert after["user_intent"] == [
        dict(id="I01", revision=2, nodes=["D55"], quote=RULE)
    ]
    assert "recoverable_count" not in after
    tui.check_exit(inline=inline)
    print(
        "PASS  full review compares current choices after restart and recovers the rule at D55"
    )


if __name__ == "__main__":
    resume_with = tui.resume_executable()
    with patch.object(tui, "Provider", Provider), patch.dict(RECORDS, SCRIPT):
        tui.run(lambda: run(resume_with))
