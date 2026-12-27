"""Use a full review to release one obsolete path, then keep the other report."""

import sys
from unittest.mock import patch

import terminal as tui
from compare_candidates import continuity
from harness import RECORDS, turn
from long_project import compact
from reconnect import REVIEW, saved
from review_path import event_for
from shared_recovery import Provider, RULE, SCRIPT, SEED, drop, evidence, restore
from workspace import context, focus_graph, graph

PROMPT = "Review D05\n" + REVIEW


class Reviewer(Provider):
    combined = False

    def arguments(self, request):
        last = request["input"][-1]
        if last.get("role") == "user" and last["content"][0]["text"] == PROMPT:
            rule = continuity(request)["intent_review"]["intents"][0]
            return dict(
                decisions=[],
                review_id=event_for(request)["review_id"],
                candidate_page=dict(intent_id=rule["id"], former_id=6),
            )
        if last.get("type") in ("function_call_output", "custom_tool_call_output"):
            result = tui.record_result(request)
            if former := result.get("former"):
                if self.combined and former["id"] == 6:
                    return dict(
                        decisions=[],
                        review_id=event_for(request)["review_id"],
                        candidate_page=dict(intent_id=result["intent_id"], former_id=2),
                    )
                if self.combined:
                    (report,) = [
                        r["id"]
                        for r in result["candidates"]
                        if r["relation"] == "dependent"
                    ]
                    return dict(
                        decisions=[],
                        intents=[
                            dict(
                                id=result["intent_id"],
                                revision=result["revision"],
                                nodes=[report],
                                retire_nodes=[6],
                            )
                        ],
                    )
                release = dict(
                    id=result["intent_id"],
                    revision=result["revision"],
                    nodes=[former["id"]],
                    retire=True,
                )
                return dict(decisions=[], intents=[release])
        return super().arguments(request)


def run(resume_with):
    inline = "--no-alt-screen" in tui.opts
    tui.start()
    tui.send("/decisions on")
    graph()
    turn(SEED)
    (thread,) = (tui.home / "decisions").iterdir()
    original = evidence(thread)[0][0]
    drop("validation", 3, 2, 1)
    drop("test", 5, 6, 7)
    focus_graph("End")
    tui.choose("Work from here")
    tui.wait_for("Working · D07")
    count = len(tui.requests)
    focus_graph()
    tui.choose("Review from D05")
    for text in (
        "Use a window metric",
        "Score individual windows",
        RULE,
        "Continue review",
    ):
        tui.wait_for(text)
    assert len(tui.requests) == count and saved(thread) == [7]
    tui.key("Enter")
    tui.wait_for(f"Local response {count+3+int(Reviewer.combined)}", 16)
    opening, read, *additional, written = tui.requests[count:]
    review = continuity(opening)
    assert review["opened_from"]["id"] == 7
    assert review["intent_review"]["intents"][0]["nodes"] == [2, 6]
    page = tui.record_result(read)
    assert page["former"] == dict(
        id=6, revision=1, previous_decision="Score individual windows"
    ), page
    assert [r["id"] for r in page["candidates"]] == [5, 7]
    assert all(r["replaces"] == [6] for r in page["candidates"])
    assert RULE not in str(page) and "Use a window metric" not in str(page)
    result = tui.record_result(written)
    assert "intent_review" not in result
    if Reviewer.combined:
        (second,) = additional
        validation = tui.record_result(second)
        assert validation["former"]["previous_decision"] == "Use a window metric"
        assert [r["id"] for r in validation["candidates"]] == [3, 1]
        assert result["saved_intents"] == [dict(id=1, revision=2)], result
        assert evidence(thread) == [(original, RULE, 2, "[1]")]
    else:
        assert not additional
        assert result["saved_intents"] == [
            dict(id=1, revision=2, nodes=[2], pending=True, review_from=3)
        ], result
        assert evidence(thread) == [(original, RULE, 2, "[2]")]
    packet = context(turn("Finish the independent test report.", "D07"))
    assert "user_intent" not in packet and "recovery_cursor" not in packet
    assert saved(thread) == [7]
    compact()
    tui.check_exit(inline=inline)
    tui.tmux("kill-session", "-t", "test")
    if resume_with:
        tui.switch_installation(resume_with)
    tui.start("resume", thread.name)
    graph()
    tui.wait_for("Working · D07")
    focus_graph("Home")
    tui.choose("Work from here")
    tui.wait_for("Working · D01")
    if Reviewer.combined:
        validation = context(turn("Check the validation rule.", "D01"))
        assert validation["user_intent"] == [
            dict(id="I01", revision=2, quote=RULE, nodes=["D01"])
        ]
        assert "recovery_cursor" not in validation
    else:
        tui.wait_for("1 rule to review")
        restore(1, 3, 2, dict(id=1, revision=3))
        assert evidence(thread) == [(original, RULE, 3, "[1]")]
    focus_graph("End")
    tui.choose("Work from here")
    tui.wait_for("Working · D07")
    other = context(turn("Recheck the test report.", "D07"))
    assert "user_intent" not in other and "recovery_cursor" not in other
    tui.check_exit(inline=inline)
    print(
        "PASS  release test only and restore validation",
        "in one write" if Reviewer.combined else "after resume",
    )


if __name__ == "__main__":
    resume_with = tui.resume_executable()
    if "--combined" in sys.argv:
        sys.argv.remove("--combined")
        Reviewer.combined = True
    with patch.object(tui, "Provider", Reviewer), patch.dict(RECORDS, SCRIPT):
        tui.run(lambda: run(resume_with))
