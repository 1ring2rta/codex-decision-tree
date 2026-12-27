"""Use an accepted comparison score from another branch after compact and resume."""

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
from reconnect import saved
from review_inputs import (
    DETAIL,
    SUMMARY,
    change,
    plan,
    record,
    run_report,
    verify_report,
)
import terminal as tui
from workspace import context, focus_graph


SEED = "Compare the activity classifier with the reference model."
CHART = "Base the summary on the accepted reference score."
EDIT = "Hold out people instead. Show activity counts if we trail the reference."
DONE = Event()


def prepare(long):
    # The experimental condition appears only in the accepted worker answer.
    rows = plan(90, long)["decisions"]
    rows[2]["decision"] = "Evaluate the reference model"
    rows[3]["decision"] = "Prepare the validation summary"
    rows[4]["decision"] = "Compare the validation score with the reference"
    return dict(decisions=rows)


def cite(request):
    (report,) = context(request)["agent_results"]
    assert report["node"] == "D03"
    saved_choice = yield record(
        request, decision(SUMMARY, 2, 5, id=4, revision=1, uses_results=[3])
    )
    assert tui.record_result(saved_choice)["saved"] == [dict(id=4, revision=2)]


def compare(request, *, graph):
    assert context(request)["work"] == ["D01"]
    # Portable mode leaves the host's older D04 message in chat. Nothing
    # from that message is part of the current D01 projection.
    previous = [row for row in request["input"] if "Reference accuracy" in str(row)]
    if tui.portable:
        (earlier,) = previous
        assert earlier.get("name") == "decision_context"
        assert json.loads(earlier["output"])["work"] == ["D04"]
    else:
        assert not previous
    assert "agent_results" not in context(request)
    if graph:
        (event,) = [
            json.loads(row["output"])
            for row in request["input"]
            if row.get("name") == "decision_event"
        ]
    else:
        request = yield change(request)
        (event,) = tui.record_result(request)["reviews"]
    if INTERRUPT:
        request = yield record(request, review_id=event["review_id"])
        old = tui.record_result(request)["decision_cursor"]
        request = yield record(request, decision_cursor=old)
        assert old not in str(request["input"])
        assert not any("Reference accuracy" in str(i) for i in request["input"])
        if not graph:
            assert not any(
                "review_id" in str(item)
                for item in request["input"]
                if item.get("role") != "developer"
            )
        yield from recover(request)
    else:
        yield from resolve(request, event, graph)


def recover(request):
    # The original receipt, cursor and score are unavailable to this reader.
    request = yield record(request, review_cursor="current")
    recovered = tui.record_result(request)
    (entry,) = recovered["open_reviews"]
    assert entry["id"] == 1 and "Reference accuracy" not in str(recovered)
    assert entry["decision"] == (EDIT if entry.get("graph_edit") else "Hold out people")
    print("Recovered this turn's one open review after losing the report page.")
    yield from resolve(request, entry, entry.get("graph_edit", False))


def resolve(request, event, graph):
    receipt = event["review_id"]
    request = yield record(request, review_id=receipt)
    page = tui.record_result(request)
    rows = {r["id"]: r for r in page["records"]}
    assert rows[4]["uses_results"] == [3]
    reports = []
    inputs = list(page.get("live_context", ()))
    seen = set()
    while True:
        assert "agent_results" not in context(request)
        assert "reference.txt" not in str(request["input"])
        if page.get("agent_results"):
            assert page["review_only"] and page["review_id"] == receipt
            reports.extend(page["agent_results"])
        if not (token := page.get("decision_cursor")):
            break
        assert token not in seen
        seen.add(token)
        request = yield record(request, decision_cursor=token)
        page = tui.record_result(request)
        inputs.extend(page["choices"])
    assert len(inputs) == (20 if LONG else 2)
    assert len(seen) >= 2 if LONG else not seen
    (report,) = reports
    assert set(report) == {"node", "text", "packet_sha256"} and report["node"] == "D03"
    Provider.returned = report
    # The code-writing step uses the scoped response alone. The score file
    # used by the worker is already gone.
    reference = int(re.fullmatch(r"Reference accuracy (\d+)%", report["text"])[1])
    request, output = yield from run_report(request, reference)
    choice = DETAIL if "3 901/986" in output else SUMMARY
    changes = [
        dict(id=2, revision=rows[2]["revision"], review="keep"),
        decision(choice, 2, 5, id=4, revision=rows[4]["revision"], uses_results=[3]),
    ]
    if graph:
        changes.insert(
            0, dict(id=1, revision=event["revision"], decision="Hold out people")
        )
    result = yield record(
        request, *changes, **({} if graph else dict(review_id=receipt))
    )
    assert "saved" in tui.record_result(result), tui.record_result(result)
    if INTERRUPT:
        result = yield record(result, review_cursor="current")
        assert tui.record_result(result) == dict(open_reviews=[], review_total=0)
    print(
        f"Read one D03 report with {len(seen)} prerequisite pages. Saved the choice to {choice.lower()}."
    )
    DONE.set()


class Provider(patch_pages.Provider):
    def respond(self, i, item, *, pressure=False):
        if (
            INTERRUPT
            and not getattr(self.server, "pressed", False)
            and getattr(self.server, "reader", None)
            and "decision_cursor" in str(item)
        ):
            self.server.pressed = pressure = True
        super().respond(i, item, pressure=pressure)

    def reply(self, request):
        items = request["input"]
        if "CONTEXT CHECKPOINT COMPACTION" in str(items[-1]):
            if getattr(self.server, "pressed", False):
                lost = tui.record_result(dict(input=items[:-1]))
                assert len(lost["agent_results"]) == 1
            return "You were checking the validation report. Continue the open review."
        return super().reply(request)

    def reader(self, text, request):
        if text == CHART:
            return cite(request)
        if text in (EDIT, "Edit D01\n" + EDIT):
            return compare(request, graph=text != EDIT)


def run():
    project.start_project()
    (thread,) = (tui.home / "decisions").iterdir()
    source = tui.repo / "reference.txt"
    text = f"Reference accuracy {95 if STRICT else 90}%"
    source.write_text(text)
    _, _, packet = accept(thread, "D03", text, source)
    source.unlink()
    project.send(CHART, 2)
    project.select("D01")
    project.restart(thread, work="D01")
    if GRAPH:
        focus_graph("Home")
        tui.choose("Edit decision")
        tui.wait_for("> D01 Split by window")
        tui.send(EDIT)
        tui.wait_for("Downstream review · 2")
        tui.key("Enter")
    else:
        tui.send(EDIT)
    assert DONE.wait(25)
    tui.wait_for(f"Local response {len(tui.requests)}")
    packet_after = context(project.send("Check the current split."))
    assert packet_after["work"] == ["D01"] and "agent_results" not in packet_after
    assert saved(thread) == [1]
    tui.check_exit()
    with sqlite3.connect(thread / "board.sqlite3") as db:
        rows = {
            n: json.loads(value)
            for n, value in db.execute("SELECT id,payload FROM events ORDER BY seq")
        }
    assert rows[3]["revision"] == 1
    assert not any(row.get("needs_review") for row in rows.values())
    assert rows[4]["value"]["decision"] == (DETAIL if STRICT else SUMMARY)
    assert list(rows[4]["result_refs"]["sources"]) == ["3"]
    assert Provider.returned == dict(
        node="D03", text=text, packet_sha256=sha256(packet.read_bytes()).hexdigest()
    )
    verify_report(STRICT)
    print("PASS  original citation reached the review. D01 stayed selected.")


if __name__ == "__main__":
    flags = ("--graph", "--long", "--strict", "--interrupt-read")
    GRAPH, LONG, STRICT, INTERRUPT = (arg in sys.argv for arg in flags)
    LONG = LONG or INTERRUPT
    sys.argv[:] = [arg for arg in sys.argv if arg not in flags]
    with (
        patch.object(tui, "Provider", Provider),
        patch.object(project, "SEED", SEED),
        patch.object(project, "PLAN", prepare(LONG)),
    ):
        tui.run(run, patches=True)
