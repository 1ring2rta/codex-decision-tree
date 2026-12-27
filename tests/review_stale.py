"""Reassess a report after a second review changes its scoring policy."""

import sys
from unittest.mock import patch

import implementation as project
from long_project import decision
import patch_pages
from reconnect import REVIEW, saved
from review_inputs import DETAIL, SUMMARY, record, verify_report, write_report
from review_path import event_for
from review_reconnect import CHANGE, REPORT, SEED, continue_review, plan
import terminal as tui
from workspace import back_to_chat, context, focus_graph

EDIT = "Apply the current reporting threshold for participant holdout."


def resolve(request, previous, receipt, *, graph):
    # Simulate a delayed response to the first read. No revision or policy
    # for the retry comes from the seed or from the on-disk database.
    scope = {} if graph else dict(review_id=receipt)
    failed = yield record(request, dict(previous, review="keep"), **scope)
    conflict = tui.record_result(failed)
    assert "Stale decision D04" in conflict["error"] and "saved" not in conflict
    assert conflict["retry_read"] == dict(decisions=[], review_id=receipt, after_id=3)
    page = conflict["current_review"]
    (report,) = page["records"]
    assert report["id"] == 4 and report["revision"] == 3
    assert report["needs_review"] and report["decision"] == SUMMARY
    inputs = {r["id"]: r for r in page["live_context"]}
    assert set(inputs) == {1, 2, 6}
    assert inputs[2]["depends_on"] == [1, 6]
    ran, output = yield from write_report(failed, inputs[6])
    target = dict(id=report["id"], revision=report["revision"])
    update = (
        decision(DETAIL, 2, 3, **target)
        if "3 901/986" in output
        else dict(target, review="keep")
    )
    settled = yield record(ran, update, **scope)
    assert tui.record_result(settled) == dict(saved=[dict(id=4, revision=4)])


def start(request):
    opened = yield record(
        request,
        decision("Hold out people", id=1, revision=1, key=True),
        decision("Write the report in Markdown", id=3, revision=1),
    )
    receipts = {r["id"]: r["review_id"] for r in tui.record_result(opened)["reviews"]}
    listed = yield record(opened, review_id=receipts[3])
    data = tui.record_result(listed)
    (report,) = data["records"]
    assert report["id"] == 4 and report["revision"] == 2
    assert next(i for i in data["live_context"] if i["id"] == 2) == dict(
        id=2, revision=2, status="needs_review"
    )
    previous = dict(id=4, revision=report["revision"])
    update = dict(id=2, revision=2, depends_on=[1, 6])
    if not GRAPH:
        update["review"] = "keep"
    changed = yield record(listed, update, review_id=receipts[1])
    assert tui.record_result(changed) == dict(saved=[dict(id=2, revision=3)])
    if GRAPH:
        Provider.earlier = previous, receipts[3]
    else:
        yield from resolve(changed, previous, receipts[3], graph=False)


def acknowledge(request):
    event = event_for(request)
    assert event["review"] == [] and event["previous"] == REPORT
    saved = yield record(request, dict(id=2, revision=event["revision"], decision=EDIT))
    assert tui.record_result(saved) == dict(saved=[dict(id=2, revision=5)])


class Provider(patch_pages.Provider):
    def reader(self, text, request):
        if text == CHANGE:
            return start(request)
        if text == "Edit D02\n" + EDIT:
            return acknowledge(request)
        if text == "Review D03\n" + REVIEW:
            assert event_for(request)["review"] == [dict(id=4, revision=3)]
            return resolve(request, *self.earlier, graph=True)


def run():
    project.start_project()
    focus_graph("Home", "Right", "Right")
    tui.wait_for("┏◇ D04")
    tui.choose("Work from here")
    tui.wait_for("Working · D04")
    project.send(CHANGE, 4 if GRAPH else 8)
    (thread,) = (tui.home / "decisions").iterdir()
    if GRAPH:
        project.restart(thread)
        count = len(tui.requests)
        focus_graph("Home", "Right")
        tui.wait_for("┏◇ D02")
        if MANUAL:
            tui.choose("Edit decision")
            tui.wait_for("> D02 " + REPORT)
            tui.send(EDIT)
            tui.wait_for("Downstream review · 0")
            tui.wait_for("Other open reviews · 1")
            tui.wait_for("D04   Review from D03")
            assert len(tui.requests) == count
            tui.key("Enter")
            tui.wait_for(f"Local response {count + 2}", 15)
        else:
            tui.choose("Accept locally")
            tui.wait_for("D02 accepted locally")
            back_to_chat()
            assert len(tui.requests) == count
        project.restart(thread)
        tui.wait_for("Review from D03")
        focus_graph()
        tui.choose("Review from D03")
        continue_review(5)
    project.restart(thread)
    final = context(project.send("Continue from the report."))
    assert final["work"] == ["D04"] and saved(thread) == [4]
    choices = {r["id"]: r for r in final["choices"]}
    assert set(choices) == {"D01", "D02", "D03", "D04", "D06"}
    assert choices["D02"]["decision"] == (EDIT if MANUAL else REPORT)
    assert choices["D04"]["decision"] == (DETAIL if STRICT else SUMMARY)
    assert choices["D04"]["revision"] == 4 and "review_cursor" not in final
    verify_report(STRICT)
    tui.check_exit(inline="--no-alt-screen" in tui.opts)
    print("PASS  stale approval rejected and the same review used the current policy")


if __name__ == "__main__":
    MANUAL, STRICT = "--edit" in sys.argv, "--strict" in sys.argv
    GRAPH = MANUAL or "--graph" in sys.argv
    sys.argv[:] = [s for s in sys.argv if s not in ("--graph", "--edit", "--strict")]
    with (
        patch.object(tui, "Provider", Provider),
        patch.object(project, "SEED", SEED),
        patch.object(project, "PLAN", plan(STRICT)),
    ):
        tui.run(run, patches=True)
