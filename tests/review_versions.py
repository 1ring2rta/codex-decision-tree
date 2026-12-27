"""Two decisions, one source ID, and an unchanged score on a different cohort."""

from hashlib import sha256
import json
import sqlite3
import sys
from threading import Event
from unittest.mock import patch

import implementation as project
from indirect_result import accept
from long_project import decision
from reconnect import REVIEW, saved
from review_inputs import change, record
from review_path import event_for
import review_reports as reports
import terminal as tui
from workspace import context, focus_graph


CHANGE = (
    "Hold out people. Keep the comparison only if its original reference still applies."
)
ARCHIVE = "Record the current reference in the methods appendix."
SCORE = "Reference accuracy 90%"
DONE = Event()


def edit(request):
    request = yield change(request)
    (event,) = tui.record_result(request)["reviews"]
    assert event["id"] == 1
    chart = next(r for r in event["review"] if r["id"] == 4)
    assert chart["uses_results"] == [3] and "lost_results" not in chart
    return request


def appendix(request):
    packet = context(request)
    (report,) = packet["agent_results"]
    assert report["node"] == "D03"
    current = next(r for r in packet["choices"] if r["id"] == "D05")
    update = decision(
        "Archive the current reference",
        *(int(n[1:]) for n in current["depends_on"]),
        id=5,
        revision=current["revision"],
        uses_results=[3],
    )
    request = yield record(request, update)
    assert tui.record_result(request).get("saved") == [
        dict(id=5, revision=2)
    ], tui.record_result(request)


def write(request, chart, report):
    # The decision about publishing the comparison must depend on the
    # citation on D04. The reference text is identical in both runs.
    source = int(report["node"][1:])
    if source in chart.get("lost_results", ()):
        assert "uses_results" not in chart
        comparison = ""
    else:
        assert chart["uses_results"] == [source] and "lost_results" not in chart
        comparison = report["text"]
    program = f"""import csv
from pathlib import Path

with open("predictions.csv") as stream:
    rows = list(csv.DictReader(stream))
hits = sum(r["actual"] == r["person_prediction"] for r in rows)
lines = [f"{{hits}}/{{len(rows)}}"]
reference = {comparison!r}
if reference:
    lines.append(reference)
Path("report.txt").write_text("\\n".join(lines))
print(*lines, sep="\\n")
"""
    request = yield project.tool(
        request, "apply_patch", project.write_file("report.py", program)
    )
    request = yield project.tool(request, "exec_command", "python3 -B report.py")
    assert "6900/7352" in project.output(request)
    return request, comparison


def resolve(request):
    assert context(request)["work"] == ["D01"]
    receipt = event_for(request)["review_id"]
    continuity = next(
        json.loads(r["output"])
        for r in reversed(request["input"])
        if r.get("name") == "decision_continuity"
    )
    early = next(r for r in continuity["before_review"] if r["id"] == 4)
    assert early.get("lost_results" if REPLACE else "uses_results") == [3]
    request = yield record(request, review_id=receipt)
    if LONG:
        token = tui.record_result(request)["decision_cursor"]
        request = yield record(request, decision_cursor=token)
        assert token not in str(request["input"]) and SCORE not in str(request["input"])
        request = yield record(request, review_cursor="current")
        (entry,) = tui.record_result(request)["open_reviews"]
        assert entry["id"] == 1 and entry["graph_edit"]
        request = yield record(request, review_id=entry["review_id"])
    page = tui.record_result(request)
    pending = {r["id"]: r for r in page["records"]}
    inputs = list(page.get("live_context", ()))
    answers = []
    while True:
        assert "agent_results" not in context(request)
        assert "cohort.csv" not in str(request["input"])
        answers.extend(page.get("agent_results", ()))
        if not (token := page.get("decision_cursor")):
            break
        request = yield record(request, decision_cursor=token)
        page = tui.record_result(request)
        inputs.extend(page["choices"])
    appendix = next(r for r in inputs if r["id"] in (5, "D05"))
    assert appendix["uses_results"] in ([3], ["D03"])
    assert "lost_results" not in appendix
    (report,) = answers
    assert report["text"] == SCORE and report["node"] == "D03"
    Provider.returned = report["packet_sha256"]
    chart = pending[4]
    request, comparison = yield from write(request, chart, report)
    target = dict(id=4, revision=chart["revision"])
    update = (
        dict(target, review="keep")
        if comparison
        else decision("Publish only the measured score", 2, 5, **target)
    )
    request = yield record(
        request,
        dict(id=2, revision=pending[2]["revision"], review="keep"),
        update,
    )
    assert "saved" in tui.record_result(request), tui.record_result(request)
    DONE.set()


class Provider(reports.Provider):
    def reader(self, text, request):
        if text == CHANGE:
            return edit(request)
        if text == ARCHIVE:
            return appendix(request)
        if text == "Review D01\n" + REVIEW:
            return resolve(request)
        return super().reader(text, request)


def run():
    project.start_project()
    (thread,) = (tui.home / "decisions").iterdir()
    source = tui.repo / "cohort.csv"
    source.write_text("participant\n1\n2\n")
    _, _, packet = accept(thread, "D03", SCORE, source)
    original = sha256(packet.read_bytes()).hexdigest()
    project.send(reports.CHART, 2)
    project.send(CHANGE, 2)
    if REPLACE:
        source.write_text("participant\n3\n4\n")
        _, _, packet = accept(thread, "D03", SCORE, source)
    current = sha256(packet.read_bytes()).hexdigest()
    assert (original != current) == REPLACE
    source.unlink()
    project.send(ARCHIVE, 2)
    project.select("D01")
    project.restart(thread, work="D01")
    focus_graph("Home")
    tui.choose("Review changes")
    tui.wait_for("Continue review")
    if REPLACE:
        tui.wait_for("Lost citation   D03")
    else:
        assert "Lost citation" not in tui.screen()
    tui.key("Enter")
    assert DONE.wait(25)
    tui.wait_for(f"Local response {len(tui.requests)}")
    assert Provider.returned == current
    assert saved(thread) == [1]
    tui.check_exit()
    with sqlite3.connect(thread / "board.sqlite3") as db:
        rows = {
            n: json.loads(value)
            for n, value in db.execute("SELECT id,payload FROM events ORDER BY seq")
        }
    assert not any(row.get("needs_review") for row in rows.values())
    assert list(rows[5]["result_refs"]["sources"]) == ["3"]
    assert ("result_refs" in rows[4]) == (not REPLACE)
    if not REPLACE:
        assert rows[4]["result_refs"] == rows[5]["result_refs"]
    expected = ["6900/7352"] + ([] if REPLACE else [SCORE])
    assert (tui.repo / "report.txt").read_text().splitlines() == expected
    print(
        f"PASS  D04 comparison {'removed' if REPLACE else 'retained'}. D05 cites D03. D01 stayed selected."
    )


if __name__ == "__main__":
    LONG = "--interrupt-read" in sys.argv
    REPLACE = "--replace" in sys.argv
    sys.argv[:] = [a for a in sys.argv if a not in ("--replace", "--interrupt-read")]
    with (
        patch.object(tui, "Provider", Provider),
        patch.object(project, "SEED", reports.SEED),
        patch.object(project, "PLAN", reports.prepare(LONG)),
        patch.object(reports, "INTERRUPT", LONG, create=True),
    ):
        tui.run(run, patches=True)
