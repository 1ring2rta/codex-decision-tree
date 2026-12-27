"""Reconsider a reference that no other choice cites, without leaving D01."""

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
from review_inputs import DETAIL, SUMMARY, record, run_report, verify_report
from review_path import event_for
import review_reports as reports
from review_versions import edit
import terminal as tui
from workspace import context, focus_graph


EDIT = "Hold out people. Show activity counts only if we trail a reference evaluated on held-out people."
ORIGINAL = "Reference accuracy 90% on windows from known people"
DONE = Event()


def attach(text):
    (thread,) = (tui.home / "decisions").iterdir()
    source = tui.repo / "evaluation.txt"
    source.write_text(text)
    _, _, packet = accept(thread, "D03", text, source)
    source.unlink()
    return sha256(packet.read_bytes()).hexdigest()


def replace_reference():
    group = "held-out people" if MATCH else "windows from known people"
    Provider.current = attach(f"Reference accuracy 95% on {group}")


def inspect(request, receipt, graph, *, premature=False):
    request = yield record(request, review_id=receipt)
    page = tui.record_result(request)
    pending = {row["id"]: row for row in page["records"]}
    chart = pending[4]
    assert chart["lost_results"] == [3] and "uses_results" not in chart
    while True:
        assert "agent_results" not in page
        assert "agent_results" not in context(request)
        if not (token := page.get("decision_cursor")):
            break
        request = yield record(request, decision_cursor=token)
        page = tui.record_result(request)
    target = dict(id=4, revision=chart["revision"], source=chart["lost_results"][0])
    if premature:
        request = yield record(
            request,
            dict(id=2, revision=pending[2]["revision"], review="keep"),
            decision(SUMMARY, 2, 5, id=4, revision=chart["revision"], uses_results=[3]),
            **({} if graph else dict(review_id=receipt)),
        )
        failed = tui.record_result(request)
        assert "error" in failed and "95%" not in str(failed)
        retry = failed["retry_read"]
        assert retry == dict(decisions=[], review_id=receipt, replacement_result=target)
        request = yield tui.record_call(request, str(len(tui.requests)), retry)
        print("Recovered a rejected citation using its retry_read.")
    else:
        request = yield record(request, review_id=receipt, replacement_result=target)
    return request, pending, target


def resolve(request, graph):
    assert context(request)["work"] == ["D01"]
    if graph:
        receipt = event_for(request)["review_id"]
    else:
        request = yield from edit(request)
        receipt = tui.record_result(request)["reviews"][0]["review_id"]
        # Another client returns the result while this chat review is open.
        replace_reference()
    request, pending, target = yield from inspect(
        request, receipt, graph, premature=not INTERRUPT
    )
    if INTERRUPT:
        assert "replacement_for" not in str(request["input"])
        assert "95%" not in str(request["input"])
        request = yield record(request, review_cursor="current")
        (entry,) = tui.record_result(request)["open_reviews"]
        assert entry["id"] == 1 and bool(entry.get("graph_edit")) == graph
        receipt = entry["review_id"]
        request, pending, target = yield from inspect(request, receipt, graph)
        print("Recovered the review and re-read the replacement after compaction.")
    page = tui.record_result(request)
    assert page["review_only"] and page["review_id"] == receipt
    assert page["replacement_for"] == target
    assert context(request)["work"] == ["D01"]
    assert "agent_results" not in context(request)
    assert "evaluation.txt" not in str(request["input"])
    (report,) = page["agent_results"]
    assert report["node"] == "D03"
    Provider.returned = report["packet_sha256"]
    # Only the returned summary supplies the evaluation group and score.
    match = re.fullmatch(
        r"Reference accuracy (\d+)% on held-out people", report["text"]
    )
    request, lines = yield from run_report(request, int(match[1]) if match else None)
    policy = DETAIL if "3 901/986" in lines else SUMMARY
    chart = dict(id=4, revision=pending[4]["revision"])
    update = (
        decision(policy, 2, 5, uses_results=[3], **chart)
        if match
        else dict(chart, review="keep")
    )
    request = yield record(
        request,
        dict(id=2, revision=pending[2]["revision"], review="keep"),
        update,
        **({} if graph else dict(review_id=receipt)),
    )
    assert "saved" in tui.record_result(request), tui.record_result(request)
    request = yield record(request, review_cursor="current")
    assert tui.record_result(request) == dict(open_reviews=[], review_total=0)
    DONE.set()


class Provider(patch_pages.Provider):
    def respond(self, i, item, *, pressure=False):
        if (
            INTERRUPT
            and not getattr(self.server, "pressed", False)
            and "replacement_result" in str(item)
        ):
            self.server.pressed = pressure = True
        super().respond(i, item, pressure=pressure)

    def reply(self, request):
        items = request["input"]
        if "CONTEXT CHECKPOINT COMPACTION" in str(items[-1]):
            if getattr(self.server, "pressed", False):
                lost = tui.record_result(dict(input=items[:-1]))
                assert lost["replacement_for"]["id"] == 4
                assert len(lost["agent_results"]) == 1
            return "Continue the review of the validation report."
        return super().reply(request)

    def reader(self, text, request):
        if text == reports.CHART:
            return reports.cite(request)
        if text == EDIT:
            return edit(request) if GRAPH else resolve(request, False)
        if text == "Review D01\n" + REVIEW:
            return resolve(request, True)


def run():
    project.start_project()
    (thread,) = (tui.home / "decisions").iterdir()
    original = attach(ORIGINAL)
    project.send(reports.CHART, 2)
    project.select("D01")
    if GRAPH:
        project.send(EDIT, 2)
        replace_reference()
    project.restart(thread, work="D01")
    if GRAPH:
        focus_graph("Home")
        tui.choose("Review changes")
        tui.wait_for("Lost citation   D03")
        tui.key("Enter")
    else:
        tui.send(EDIT)
    assert DONE.wait(25)
    tui.wait_for(f"Local response {len(tui.requests)}")
    assert original != Provider.returned == Provider.current
    after = context(project.send("Check the current split."))
    assert after["work"] == ["D01"] and "agent_results" not in after
    assert saved(thread) == [1]
    tui.check_exit()
    with sqlite3.connect(thread / "board.sqlite3") as db:
        rows = {
            n: json.loads(value)
            for n, value in db.execute("SELECT id,payload FROM events ORDER BY seq")
        }
    assert not any(row.get("needs_review") for row in rows.values())
    assert rows[4]["value"]["decision"] == (DETAIL if MATCH else SUMMARY)
    assert ("result_refs" in rows[4]) == MATCH
    if MATCH:
        assert list(rows[4]["result_refs"]["sources"]) == ["3"]
    verify_report(MATCH)
    print(
        f"PASS  D04 {'cited' if MATCH else 'declined'} the replacement. D01 stayed selected."
    )


if __name__ == "__main__":
    flags = ("--graph", "--match", "--interrupt-read")
    GRAPH, MATCH, INTERRUPT = (flag in sys.argv for flag in flags)
    sys.argv[:] = [a for a in sys.argv if a not in flags]
    with (
        patch.object(tui, "Provider", Provider),
        patch.object(project, "SEED", reports.SEED),
        patch.object(project, "PLAN", reports.prepare(INTERRUPT)),
    ):
        tui.run(run, patches=True)
