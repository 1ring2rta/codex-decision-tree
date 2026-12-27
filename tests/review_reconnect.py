"""Keep a report before its other input moves to a different policy."""

import json
import sys
from unittest.mock import patch

import implementation as project
from long_project import decision
import patch_pages
from reconnect import REVIEW, saved
from review_inputs import SUMMARY, DETAIL, record, verify_report, write_report
from review_path import event_for
import terminal as tui
from workspace import back_to_chat, context, focus_graph


SEED = "Prepare the validation report and a second policy for participant holdout."
CHANGE = "Use participant holdout and switch the output to Markdown."
MOVE = "Keep the approved rule. Switch its reference to D06."
REPORT = "Use the report policy for this validation split"
DELTA = dict(added=[6], removed=[5])


def plan(strict):
    def policy(n):
        return decision(f"Use a short summary only at {n}% accuracy or higher")

    return dict(
        decisions=[
            decision("Split by window", key=True),
            decision(REPORT, 1, 5),
            decision("Write the report in plain text"),
            decision(SUMMARY, 2, 3),
            policy(90 if strict else 95),
            policy(95 if strict else 90),
        ]
    )


def stage(request):
    # Two concurrent edits. The formatting review finishes first.
    opened = yield record(
        request,
        decision("Hold out people", id=1, revision=1, key=True),
        decision("Write the report in Markdown", id=3, revision=1),
    )
    reviews = {r["id"]: r for r in tui.record_result(opened)["reviews"]}
    assert {n: [r["id"] for r in s["review"]] for n, s in reviews.items()} == {
        1: [2],
        3: [4],
    }
    assert (
        next(r for r in reviews[3]["live_context"] if r["id"] == 2)["status"]
        == "needs_review"
    )
    confirmed = yield record(
        opened, dict(id=4, revision=2, review="keep"), review_id=reviews[3]["review_id"]
    )
    assert tui.record_result(confirmed) == dict(saved=[dict(id=4, revision=3)])
    update = {"review": "keep"} if SETTLED else {"depends_on": [1, 6]}
    staged = yield record(
        confirmed,
        dict(id=2, revision=2, **update),
        review_id=reviews[1]["review_id"],
    )
    assert tui.record_result(staged) == dict(saved=[dict(id=2, revision=3)])


def settle(request):
    assert event_for(request)["review"] == [dict(id=2, revision=3)]
    resolved = yield record(request, dict(id=2, revision=3, review="keep"))
    yield from check_receipt(resolved)


def move(request):
    initial = context(request)
    assert initial["work"] == ["D04"] and "review_cursor" not in initial
    assert initial["choices"][0]["decision"] == SUMMARY
    link = yield record(request, dict(id=2, revision=3, links=[6]))
    assert tui.record_result(link) == dict(saved=[dict(id=2, revision=4)])
    change = dict(id=2, revision=4, depends_on=[1, 6], links=[5])
    if not STRICT:
        change = decision(REPORT, 1, 6, id=2, revision=4, links=[5])
    resolved = yield record(link, change)
    yield from check_receipt(resolved)


def check_receipt(resolved):
    (receipt,) = tui.record_result(resolved)["reviews"]
    assert receipt["id"] == 2 and receipt["input_change"] == DELTA
    assert [r["id"] for r in receipt["review"]] == [4]
    listed = yield record(resolved, review_id=receipt["review_id"])
    data = tui.record_result(listed)
    assert data["input_change"] == DELTA and data["total"] == 1
    assert {r["id"] for r in data["live_context"]} == {1, 3, 6}


def repair(request):
    event = event_for(request)
    assert event["decision"] == event["previous"] == REPORT
    assert event["input_change"] == DELTA
    assert event["review"] == [dict(id=4, revision=4)]
    packet = context(request)
    assert packet["work"] == ["D02"]
    choices = {r["id"]: r for r in packet["choices"]}
    assert set(choices) == {"D01", "D02", "D06"}
    assert choices["D02"]["depends_on"] == ["D01", "D06"]
    ran, output = yield from write_report(request, choices["D06"])
    if "3 901/986" in output:
        change = decision(DETAIL, 2, 3, id=4, revision=4)
    else:
        change = dict(id=4, revision=4, review="keep")
    final = yield record(ran, change)
    assert tui.record_result(final) == dict(saved=[dict(id=4, revision=5)])


class Provider(patch_pages.Provider):
    def reader(self, text, request):
        if text == CHANGE:
            return stage(request)
        if text == MOVE:
            return move(request)
        if text == "Review D01\n" + REVIEW:
            return settle(request)
        if text == "Review D02\n" + REVIEW:
            return repair(request)


def continue_review(calls):
    count = len(tui.requests)
    tui.wait_for("Continue review")
    tui.key("Enter")
    tui.wait_for(f"Local response {count+calls}", 20)
    assert len(tui.requests) == count + calls


def run():
    project.start_project()
    focus_graph("Home", "Right", "Right")
    tui.wait_for("┏◇ D04")
    tui.choose("Work from here")
    tui.wait_for("Working · D04")
    project.send(CHANGE, 4)
    (thread,) = (tui.home / "decisions").iterdir()
    initial = context(
        project.send("Check the report before confirming the new inputs.")
    )
    assert initial["work"] == ["D04"]
    assert initial["choices"][0]["decision"] == SUMMARY
    project.restart(thread)
    if SETTLED:
        project.send(MOVE, 4)
        print(
            "D02 changed its inputs after confirmation. A navigation link opened no review."
        )
    elif LOCAL:
        count = len(tui.requests)
        focus_graph("Home", "Right")
        tui.wait_for("┏◇ D02")
        tui.choose("Accept locally")
        tui.wait_for("D02 accepted locally · 1 to review")
        back_to_chat()
        assert len(tui.requests) == count
    else:
        focus_graph("Home")
        tui.choose("Review changes")
        continue_review(3)
    assert saved(thread) == [4]
    project.restart(thread)
    tui.wait_for("Review from D02")
    pending = context(project.send("Is the report still valid?"))
    assert pending["work"] == ["D04"]
    assert pending["choices"][0] == dict(
        id="D04", revision=4, status="needs_review", review_from="D02"
    )
    assert SUMMARY not in json.dumps(pending["choices"])
    focus_graph()
    tui.choose("Review from D02")
    tui.wait_for("Inputs changed")
    tui.wait_for(f"Removed   D05   Use a short summary only at {90 if STRICT else 95}%")
    tui.wait_for(f"Added   D06   Use a short summary only at {95 if STRICT else 90}%")
    continue_review(4)
    final = context(project.send("Continue from the report."))
    assert final["work"] == ["D04"] and saved(thread) == [4]
    selected = {r["id"]: r for r in final["choices"]}
    assert "review_cursor" not in final
    assert set(selected) == {"D01", "D02", "D03", "D04", "D06"}
    assert selected["D04"]["decision"] == (DETAIL if STRICT else SUMMARY)
    assert selected["D02"]["decision"] == REPORT
    assert selected["D06"]["revision"] == 1
    verify_report(STRICT)
    tui.check_exit(inline="--no-alt-screen" in tui.opts)
    kind = "settled" if SETTLED else "staged"
    print(f"PASS  earlier report rechecked after a {kind} input change and two resumes")


if __name__ == "__main__":
    options = ("--strict", "--local", "--settled")
    STRICT, LOCAL, SETTLED = (arg in sys.argv for arg in options)
    sys.argv[:] = [a for a in sys.argv if a not in options]
    with (
        patch.object(tui, "Provider", Provider),
        patch.object(project, "SEED", SEED),
        patch.object(project, "PLAN", plan(STRICT)),
    ):
        tui.run(run, patches=True)
