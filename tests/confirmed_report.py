"""Review either input of a pending or confirmed report after two edits."""

import json
import sys
from unittest.mock import patch

import implementation as project
from long_project import decision
import patch_pages
from reconnect import saved
from review_inputs import record
from review_path import event_for
from stock_handoff import mentions_graph, wait_for_stock
import terminal as tui
from workspace import back_to_chat, context, focus_graph, graph

RULE = "Show the units on both axes."
EXPORT = "Remove participant IDs from the export."
SETUP = f"Set up validation. {RULE} {EXPORT}"
CHANGE = "Change the split and the reference cohort."
REPORT = "Plot sensitivity by age group"
SPLIT = "Split by participant"
COHORT = "Use the external cohort"
SCORE = "Average scores per session"
LIMIT = "Use a fixed cutoff"
SIDE = "Export predictions"
APPENDIX = "Make a separate appendix"
RETURN = "What changed for the export?"
PENDING = "--pending" in sys.argv


def setup(request):
    seed = yield record(
        request,
        decision("Split by sample"),
        decision(SCORE, 1),
        decision("Use the training cohort"),
        decision(LIMIT, 3),
        decision(SIDE, 1),
        decision(APPENDIX, 3),
        decision("Mark age in years"),
        decision(REPORT, 2, 4, 7),
        intents=[dict(quote=RULE, nodes=[8]), dict(quote=EXPORT, nodes=[5])],
    )
    assert len(tui.record_result(seed)["saved"]) == 8


def change(request):
    first = yield record(request, decision(SPLIT, id=1, revision=1))
    assert {r["id"] for r in tui.record_result(first)["reviews"][0]["review"]} == {
        2,
        5,
        8,
    }
    second = yield record(first, decision(COHORT, id=3, revision=1))
    assert {r["id"] for r in tui.record_result(second)["reviews"][0]["review"]} == {
        4,
        6,
    }
    if PENDING:
        return
    # Fetch the new revision after both edits before confirming the report.
    again = yield record(
        second, review_id=tui.record_result(first)["reviews"][0]["review_id"]
    )
    report = next(r for r in tui.record_result(again)["records"] if r["id"] == 8)
    kept = yield record(again, dict(id=8, revision=report["revision"], review="keep"))
    assert tui.record_result(kept)["saved"] == [
        dict(id=8, revision=report["revision"] + 1)
    ]


def check_input(request):
    event = event_for(request)
    source = event["id"]
    assert source in (1, 3) and event["review_path"] == 8
    if PENDING and source == 1:
        yield from finish_report(request, event)
        return
    assert event["read_only_tip"]
    expected, other = (4, SCORE) if source == 3 else (2, LIMIT)
    assert [r["id"] for r in event["review"]] == [expected]
    assert event["outside_count"] == 1
    plan = context(request)
    assert plan["work"] == ["D08", f"D{source:02}"]
    if PENDING:
        assert plan["choices"][0]["status"] == "needs_review"
        assert plan["choices"][0]["review_from"] == "D01"
    else:
        assert plan["choices"][0]["decision"] == REPORT
    assert plan["user_intent"][0]["nodes"] == ["D08"] and RULE in str(plan)
    steps = yield record(request, review_cursor="current")
    (opened,) = tui.record_result(steps)["open_reviews"]
    assert opened["review_id"] == event["review_id"]
    assert opened["read_only_tip"] and opened["review_path"] == 8
    details = yield record(steps, review_cursor=plan["review_cursor"])
    history = tui.record_result(details)
    (previous,) = history["pending"]
    assert previous["id"] == f"D{expected:02}"
    (opening,) = history["review_changes"]
    assert opening["id"] == previous["review_from"] == f"D{source:02}"
    assert opening["previous_decision"] == event["previous"]
    query = yield record(details, review_id=opened["review_id"])
    response = tui.record_result(query)
    (row,) = response["records"]
    assert row["id"] == expected and row["decision"] == previous["previous_decision"]
    intent = yield record(query, intent_cursor=response["intent_cursor"])
    assert tui.record_result(intent)["intents"][0]["nodes"] == [8]
    evidence = json.dumps(
        [event, plan, *map(tui.record_result, [steps, details, query, intent])]
    )
    for text in (EXPORT, SIDE, APPENDIX):
        assert text not in evidence
    if source == 3:
        assert other not in evidence
    if PENDING:
        assert REPORT not in evidence
    keep = dict(id=expected, revision=row["revision"], review="keep")
    mixed = yield record(
        intent, keep, dict(id=8, revision=plan["choices"][0]["revision"], review="keep")
    )
    assert "review path" in tui.record_result(mixed)["error"]
    accepted = yield record(mixed, keep)
    assert tui.record_result(accepted)["saved"] == [
        dict(id=expected, revision=row["revision"] + 1)
    ]
    closed = yield record(accepted, review_cursor="current")
    assert not tui.record_result(closed)["open_reviews"]


def finish_report(request, event):
    # After resuming, D08 still belongs to D01. D04 was checked under D03.
    assert "read_only_tip" not in event
    assert [r["id"] for r in event["review"]] == [8, 2]
    assert event["outside_count"] == 1
    plan = context(request)
    assert plan["work"] == ["D08", "D01"]
    assert plan["choices"][0]["review_from"] == "D01"
    assert LIMIT in str(plan) and RULE in str(plan)
    history = yield record(request, review_cursor=plan["review_cursor"])
    data = tui.record_result(history)
    assert [r["previous_decision"] for r in data["pending"]] == [SCORE, REPORT]
    assert [r["id"] for r in data["review_changes"]] == ["D01"]
    assert EXPORT not in str((event, plan, data))
    page = yield record(history, review_id=event["review_id"])
    rows = tui.record_result(page)["records"]
    assert [r["id"] for r in rows] == [2, 8]
    batch = [dict(id=r["id"], revision=r["revision"], review="keep") for r in rows]
    kept = yield record(page, *batch)
    assert [r["id"] for r in tui.record_result(kept)["saved"]] == [2, 8]
    closed = yield record(kept, review_cursor="current")
    assert not tui.record_result(closed)["open_reviews"]


def inspect_export(request):
    # Ordinary work after compaction cannot take over either earlier review.
    plan = context(request)
    assert plan["work"] == ["D05"] and plan["choices"][1]["decision"] == SPLIT
    assert EXPORT in str(plan) and "Split by sample" not in str(plan)
    current = yield record(request, review_cursor="current")
    assert tui.record_result(current) == dict(open_reviews=[], review_total=0)
    result = yield record(current, review_cursor=plan["review_cursor"])
    data = tui.record_result(result)
    assert (
        data["pending_total"] == 1 and data["pending"][0]["previous_decision"] == SIDE
    )
    assert data["review_changes"] == [
        dict(
            id="D01",
            revision=2,
            previous_revision=1,
            previous_decision="Split by sample",
        )
    ]
    for text in (RULE, APPENDIX, REPORT, SCORE, COHORT, "review_id", "work_cursor"):
        assert text not in str((plan, data))


class Provider(patch_pages.Provider):
    def reader(self, text, request):
        if text == SETUP:
            return setup(request)
        if text == CHANGE:
            return change(request)
        if text == RETURN:
            return inspect_export(request)
        if text and text.startswith(("Review D01\n", "Review D03\n")):
            return check_input(request)


def review(thread, *edits):
    count = len(tui.requests)
    focus_graph("End")
    tui.wait_for("┏◇ D08")
    tui.choose("Review this path", *edits)
    finish = PENDING and not edits
    if finish:
        tui.wait_for("2 to review · 1 left for later")
    else:
        tui.wait_for("D08   Read-only")
        tui.wait_for("1 to review · 1 left for later")
    if PENDING and not finish:
        tui.wait_for("Pending under D01")
        assert REPORT not in tui.screen()
    else:
        assert REPORT in tui.screen()
    tui.wait_for("Enter Review this path")
    assert SIDE not in tui.screen() and APPENDIX not in tui.screen()
    tui.key("Enter")
    tui.wait_for(f"Local response {count + (5 if finish else 8)}", 20)
    assert saved(thread) == [5]
    tui.wait_for("Working · D05")


def run():
    tui.start()
    tui.send("/decisions on")
    graph()
    project.send(SETUP, 2)
    tui.wait_for("Working · D05 + D06 + D08")
    focus_graph()
    tui.wait_for("┏◇ D05")
    tui.choose("Work from D05 only")
    tui.wait_for("Working · D05")
    (thread,) = (tui.home / "decisions").iterdir()
    assert saved(thread) == [5]
    project.send(CHANGE, 3 if PENDING else 5)
    project.restart(thread, work="D05")
    count = len(tui.requests)
    focus_graph("End")
    tui.choose("Review this path")
    tui.wait_for("D01   " + SPLIT)
    tui.wait_for("D03   " + COHORT)
    tui.key("Escape", "Escape")
    back_to_chat()
    assert saved(thread) == [5] and len(tui.requests) == count
    review(thread, "D03")
    project.restart(thread, work="D05")
    review(thread)
    project.restart(thread, work="D05")
    packet = context(project.send(RETURN, 3))
    assert EXPORT in str(packet) and RULE not in str(packet)
    assert packet["choices"][0]["review_from"] == "D01"
    assert saved(thread) == [5]
    focus_graph("End")
    tui.wait_for("┏◇ D08")
    tui.key("Enter")
    tui.wait_for("Edit decision")
    assert "Review this path" not in tui.screen()
    tui.key("Escape")
    back_to_chat()
    assert saved(thread) == [5]
    preview = context(project.send("Which axes should have units?"))
    assert RULE in str(preview) and EXPORT not in str(preview)
    assert preview["work"] == ["D08"]
    tui.send("/decisions off")
    wait_for_stock(thread)
    assert not mentions_graph(project.send("Continue with the original CLI.")["tools"])
    tui.check_exit()
    state = "pending" if PENDING else "kept"
    print(
        f"PASS  {state} report, two scoped reviews, three resumes, original export and stock CLI"
    )


if __name__ == "__main__":
    if PENDING:
        sys.argv.remove("--pending")
    with patch.object(tui, "Provider", Provider):
        tui.run(run)
