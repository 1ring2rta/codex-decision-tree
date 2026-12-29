"""Resume the report after a metric disappears, before or after local approval."""

import json
import sys
from unittest.mock import patch

import terminal as tui
from harness import IntentProvider, RECORDS, messages, turn
from long_project import compact, decision
from reconnect import REVIEW, saved
from review_path import event_for
from workspace import back_to_chat, context, focus_graph, graph


RULE = "Show which households entered each fold."
SEED = "Evaluate the activity classifier. " + RULE
METRIC = "Use session scores."
FOLDS = "Split by household."
CHECK = "Inspect the pending report."
REPORT = "Report confidence intervals"
SCRIPT = {
    SEED: dict(
        decisions=[
            decision("Split windows at random"),
            decision("Average window scores", 1),
            decision(REPORT, 2),
        ],
        intents=[dict(quote=RULE, nodes=[1])],
    ),
    METRIC: dict(decisions=[decision("Average session scores", 1, id=2, revision=1)]),
    FOLDS: dict(decisions=[decision("Hold out households", id=1, revision=1)]),
}


class Provider(IntentProvider):
    def arguments(self, request):
        last = request["input"][-1]
        prompt = last["content"][0]["text"] if last.get("role") == "user" else None
        if prompt == CHECK:
            return dict(decisions=[], review_cursor=context(request)["review_cursor"])
        if prompt == "Review D01\n" + REVIEW:
            pending = event_for(request)["review"]
            if pending == [dict(id=2, revision=3)]:
                return dict(decisions=[dict(id=2, revision=3, review="retire")])
            if len(pending) == 1 and pending[0]["id"] == 3:
                return dict(decisions=[dict(pending[0], review="keep", depends_on=[1])])
        return super().arguments(request)


def submit():
    count = len(tui.requests)
    tui.wait_for("Continue review")
    tui.key("Enter")
    tui.wait_for(f"Local response {count + 2}", 15)
    assert "error" not in tui.record_result(), tui.record_result()
    return tui.requests[count]


def run(resume_with=None, *, approved=False):
    inline = "--no-alt-screen" in tui.opts
    tui.start()
    tui.send("/decisions on")
    graph()
    turn(SEED)
    tui.wait_for("Working · D03")
    turn(METRIC, "D03")
    tui.wait_for("Review from D02")
    turn(FOLDS, "D03")
    (first,) = tui.record_result()["reviews"]
    assert [r["id"] for r in first["review"]] == [2]
    if approved:
        count = len(tui.requests)
        focus_graph()
        tui.choose("Accept locally")
        tui.wait_for("D03 accepted locally")
        back_to_chat()
        assert len(tui.requests) == count
        before = context(turn("Read the approved report.", "D03"))
        assert before["choices"][0]["decision"] == REPORT
        assert before["choices"][0]["revision"] == 4
        assert before["choices"][0]["aligned"] is True
        answer = f"Local response {len(tui.requests)}"
    # The new split and the later withdrawal both change D03's inputs.
    revision = 5 if approved else 4
    focus_graph("Home")
    tui.choose("Review changes")
    submit()
    (receipt,) = tui.record_result()["reviews"]
    assert receipt["review_id"] == first["review_id"]
    previous = dict(id=3, decision=REPORT, depends_on=[], retired_inputs=[2])
    if approved:
        previous["aligned"] = True
    assert receipt["review"] == [dict(previous, revision=revision)]
    if approved:
        check = turn("Inspect the report after the change.", "D03")
        assert context(check)["choices"] == [
            dict(id="D03", revision=revision, status="needs_review")
        ]
        # Portable mode leaves the host's original conversation intact.
        assert (answer in messages(check, "assistant")) == tui.portable
    compact()
    tui.check_exit(inline=inline)
    (thread,) = (tui.home / "decisions").iterdir()
    assert saved(thread) == [3]
    tui.tmux("kill-session", "-t", "test")
    if resume_with:
        tui.switch_installation(resume_with)
    tui.start("resume", thread.name)
    graph()
    tui.wait_for("Working · D03")
    tui.wait_for("Review from D01")
    count = len(tui.requests)
    tui.send(CHECK)
    tui.wait_for(f"Local response {count + 2}", 15)
    packet = context(tui.requests[count])
    assert packet["choices"] == [
        dict(id="D03", revision=revision, status="needs_review")
    ]
    page = tui.record_result()
    assert page["pending"] == [
        dict(
            id="D03",
            revision=revision,
            status="needs_review",
            previous_decision=REPORT,
            depends_on=[],
            missing_input_count=1,
            **({"aligned": True} if approved else {}),
        )
    ]
    for text in ("D01", "D02", RULE, "Hold out households", "Average session scores"):
        assert text not in json.dumps([packet, page]), text
    if approved:
        assert answer not in json.dumps(packet)

    focus_graph()
    tui.choose("Review from D01")
    tui.wait_for("D03   pending · via D02")
    request = submit()
    assert event_for(request)["review"] == [dict(id=3, revision=revision)]
    data = next(
        json.loads(item["output"])
        for item in reversed(request["input"])
        if item.get("name") == "decision_continuity"
    )
    assert data["before_review"] == [previous]
    assert tui.record_result()["saved"] == [dict(id=3, revision=revision + 1)]
    final = context(turn("Continue the report.", "D03"))
    assert [r["id"] for r in final["choices"]] == ["D03", "D01"]
    report = final["choices"][0]
    assert report["decision"] == REPORT and report["depends_on"] == ["D01"]
    assert report.get("aligned", False) == approved
    assert final["user_intent"][0]["quote"] == RULE
    assert "review_cursor" not in final and saved(thread) == [3]
    tui.check_exit(inline=inline)
    print(
        "PASS  review handoff, selection boundaries, restart and explicit reconnection"
    )


if __name__ == "__main__":
    resume_with = tui.resume_executable()
    approved = "--approved" in sys.argv
    if approved:
        sys.argv.remove("--approved")
    with patch.object(tui, "Provider", Provider), patch.dict(RECORDS, SCRIPT):
        tui.run(lambda: run(resume_with, approved=approved))
