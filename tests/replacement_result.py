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
from return_result import handoff
import terminal as tui
from workspace import context, focus_graph


EDIT = "Hold out people. Show activity counts only if we trail a reference evaluated on held-out people."
ORIGINAL = "Reference accuracy 90% on windows from known people"
DONE = Event()


def attach(text, *, from_review=False):
    (thread,) = (tui.home / "decisions").iterdir()
    source = tui.repo / "evaluation.txt"
    source.write_text(text)
    args = accept(
        thread, "D03", text, source, refresh_from="D04" if from_review else None
    )
    if from_review:
        assert handoff(*args)["status"] == "current"
        plan = handoff(args[0])
        assert plan["handoff"] is None and "refresh_first" not in plan
        assert plan["blocked"][0]["id"] == "D04"
        print("D04 stayed blocked after both upstream returns and a verified recheck.")
    packet = args[-1]
    source.unlink()
    return sha256(packet.read_bytes()).hexdigest()


def replace_reference(*, from_review=False):
    group = "held-out people" if MATCH else "windows from known people"
    Provider.current = attach(
        f"Reference accuracy 95% on {group}", from_review=from_review
    )


def change_evidence():
    if INTERRUPT:
        # The long review has D13 -> D12 -> D03. Two returns make both
        # the cohort summary and the cited score stale during the review.
        (thread,) = (tui.home / "decisions").iterdir()
        accept(thread, "D12", "Obsolete cohort summary")
        accept(thread, "D13", "Corrected participant list")
    else:
        replace_reference()


def inspect(request, receipt, graph, *, premature=False, first=None):
    request = yield record(request, review_id=receipt)
    page = tui.record_result(request)
    pending = {row["id"]: row for row in page["records"]}
    chart = pending[4]
    assert chart["lost_results"] == [3] and "uses_results" not in chart
    hints = []
    while True:
        assert "agent_results" not in page
        assert "agent_results" not in context(request)
        assert "Obsolete cohort summary" not in str(page)
        hints.extend(
            item["id"] for item in page.get("choices", []) if item.get("refresh_first")
        )
        if not (token := page.get("decision_cursor")):
            break
        request = yield record(request, decision_cursor=token)
        page = tui.record_result(request)
    assert hints == ([first] if first else [])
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
        change_evidence()
    if INTERRUPT:
        (thread,) = (tui.home / "decisions").iterdir()
        for node in ("D12", "D03"):
            request, _, _ = yield from inspect(request, receipt, graph, first=node)
            missing = tui.record_result(request)
            assert missing["status"] == "unavailable" and missing["refresh_first"] == [
                node
            ]
            assert "agent_results" not in missing and context(request)["work"] == [
                "D01"
            ]
            if node == "D12":
                accept(thread, node, "Corrected cohort summary", refresh_from="D04")
            else:
                replace_reference(from_review=True)
        print(
            "Updated the cohort before the reference score while D01 stayed selected."
        )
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
            and getattr(Provider, "current", None)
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
        change_evidence()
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
