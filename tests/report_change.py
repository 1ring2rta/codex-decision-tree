"""Change the reference after a chart was approved, then resume at the split."""

from hashlib import sha256
import json
import re
import sqlite3
import sys
from threading import Event
from unittest.mock import patch

import implementation as project
from indirect_result import accept
from long_project import decision
import patch_pages
from reconnect import REVIEW, saved
from replacement_result import attach
from review_inputs import DETAIL, SUMMARY, record, run_report, verify_report
from review_path import event_for
import review_reports as reports
from review_versions import edit
import terminal as tui
from workspace import context, focus_graph


RULE = "Show all six activities if the classifier trails the reference"
EDIT = "Hold out people. Check the report against the reference from the new run."
REFERENCE = "Reference accuracy 90% on held-out people"
DELTA = dict(replaced_results=[3])
READY = Event()
DONE = Event()


def cite(request):
    assert context(request)["agent_results"][0]["text"] == REFERENCE
    request = yield record(
        request,
        decision(RULE, 2, 5, id=4, revision=1, key=True, uses_results=[3]),
        decision(SUMMARY, 4),
        decision("Name the reference in the caption", 4),
        decision("Use a single line", 6),
    )
    assert [r["id"] for r in tui.record_result(request)["saved"]] == [4, 6, 7, 8]


def replace_reference(thread):
    # The second assignment changes the verified input even in the control
    # that returns exactly the same score and text.
    path = tui.repo / "new-run.txt"
    path.write_text("Second evaluation")
    text = REFERENCE if SAME_SCORE else REFERENCE.replace("90%", "95%")
    _, _, packet = accept(thread, "D03", text, path)
    path.unlink()
    return sha256(packet.read_bytes()).hexdigest()


def stage(request):
    assert context(request)["work"] == ["D01"]
    if GRAPH:
        receipt = event_for(request)["review_id"]
    else:
        request = yield from edit(request)
        receipt = tui.record_result(request)["reviews"][0]["review_id"]
        Provider.current = replace_reference(Provider.thread)
    scope = {} if GRAPH else dict(review_id=receipt)
    request = yield record(request, review_id=receipt)
    page = tui.record_result(request)
    rows = {r["id"]: r for r in page["records"]}
    assert rows[4]["lost_results"] == [3] and "agent_results" not in page
    assert rows[4]["decision"] == RULE

    def keep(n):
        return dict(id=n, revision=rows[n]["revision"], review="keep")

    # The table and layout have already been accepted. The caption is
    # pending in the original review and a client still has its old version.
    late = keep(7)
    request = yield record(request, keep(2), keep(6), keep(8), **scope)
    assert "saved" in tui.record_result(request)
    request = yield record(
        request,
        review_id=receipt,
        replacement_result=dict(id=4, revision=rows[4]["revision"], source=3),
    )
    (candidate,) = tui.record_result(request)["agent_results"]
    assert candidate["packet_sha256"] == Provider.current
    request = yield record(
        request,
        decision(RULE, 2, 5, id=4, revision=rows[4]["revision"], uses_results=[3]),
        **scope,
    )
    (review,) = tui.record_result(request)["reviews"]
    assert review["id"] == 4 and review["input_change"] == DELTA
    assert [r["id"] for r in review["review"]] == [6, 8]
    request = yield record(request, late, **scope)
    refused = tui.record_result(request)
    assert "Stale decision D07" in refused["error"]
    assert refused["retry_read"]["review_id"] == receipt
    page = refused["current_review"]
    (caption,) = page["records"]
    assert caption["id"] == 7 and caption["revision"] > late["revision"]
    assert page["agent_results"] == [candidate]
    request = yield record(request, dict(late, revision=caption["revision"]), **scope)
    assert "saved" in tui.record_result(request)
    request = yield record(request, review_cursor="current")
    (entry,) = tui.record_result(request)["open_reviews"]
    assert (entry["id"], entry["review_count"]) == (4, 2)
    assert "agent_results" not in context(request)
    print("D06 and D08 reopened. D07 rejected an old confirmation and stayed with D01.")
    READY.set()


def resolve(request):
    event = event_for(request)
    assert event["previous"] == event["decision"] == RULE
    assert event["input_change"] == DELTA
    assert [r["id"] for r in event["review"]] == [6, 8]
    request = yield record(request, review_id=event["review_id"])
    page = tui.record_result(request)
    assert page["input_change"] == DELTA
    assert "new-run.txt" not in str(page)
    (report,) = page["agent_results"]
    assert report["node"] == "D03" and report["packet_sha256"] == Provider.current
    # Base the generated report only on the freshly delivered summary.
    threshold = int(
        re.fullmatch(r"Reference accuracy (\d+)% on held-out people", report["text"])[1]
    )
    request, lines = yield from run_report(request, threshold)
    table, layout = page["records"]
    assert (table["id"], layout["id"]) == (6, 8)
    if "3 901/986" in lines:
        updates = [
            decision(DETAIL, 4, id=6, revision=table["revision"]),
            decision("Use a seven-line table", 6, id=8, revision=layout["revision"]),
        ]
    else:
        updates = [
            dict(id=r["id"], revision=r["revision"], review="keep")
            for r in (table, layout)
        ]
    request = yield record(request, *updates)
    assert "saved" in tui.record_result(request) and "reviews" not in tui.record_result(
        request
    )
    DONE.set()


class Provider(patch_pages.Provider):
    def reader(self, text, request):
        if text == reports.CHART:
            return cite(request)
        if text == EDIT:
            return edit(request) if GRAPH else stage(request)
        if text == "Review D01\n" + REVIEW:
            return stage(request)
        if text == "Review D04\n" + REVIEW:
            return resolve(request)


def wait_for_reply(done):
    assert done.wait(25)
    tui.wait_for(f"Local response {len(tui.requests)}")


def run():
    project.start_project()
    (thread,) = (tui.home / "decisions").iterdir()
    Provider.thread = thread
    original = attach(REFERENCE)
    project.send(reports.CHART, 2)
    project.select("D01")
    if GRAPH:
        project.send(EDIT, 2)
        Provider.current = replace_reference(thread)
        project.restart(thread, work="D01")
        focus_graph("Home")
        tui.choose("Review changes")
        tui.wait_for("Lost citation   D03")
        tui.key("Enter")
    else:
        tui.send(EDIT)
    wait_for_reply(READY)
    assert original != Provider.current and saved(thread) == [1]
    project.restart(thread, work="D01")
    focus_graph("Home")
    tui.choose("Explore project", "Next key decision")
    tui.wait_for("┏★ D04")
    tui.choose("Review changes")
    tui.wait_for("Replaced report   D03")
    tui.key("Enter")
    wait_for_reply(DONE)
    after = context(project.send("Continue at the validation split."))
    assert after["work"] == ["D01"] and "agent_results" not in after
    assert saved(thread) == [1]
    tui.check_exit()
    with sqlite3.connect(thread / "board.sqlite3") as db:
        rows = {
            n: json.loads(body)
            for n, body in db.execute("SELECT id,payload FROM events ORDER BY seq")
        }
    assert not any(r.get("needs_review") for r in rows.values())
    assert rows[4]["value"]["decision"] == RULE
    assert rows[6]["value"]["decision"] == (SUMMARY if SAME_SCORE else DETAIL)
    verify_report(not SAME_SCORE)
    print(
        "PASS  D04 kept the rule. The replacement reached the report after resume at D01."
    )


if __name__ == "__main__":
    flags = ("--graph", "--same-score")
    GRAPH, SAME_SCORE = (flag in sys.argv for flag in flags)
    sys.argv[:] = [a for a in sys.argv if a not in flags]
    with (
        patch.object(tui, "Provider", Provider),
        patch.object(project, "SEED", reports.SEED),
        patch.object(project, "PLAN", reports.prepare(False)),
    ):
        tui.run(run, patches=True)
