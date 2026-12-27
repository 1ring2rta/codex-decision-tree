"""Change a report using the unchanged reporting policy on a second branch."""

import json
import re
import sqlite3
import sys
from threading import Event
from unittest.mock import patch

import implementation as project
from long_project import compact, decision
import patch_pages
from reconnect import REVIEW
import terminal as tui
from validation_report import VALUES
from workspace import context, focus_graph, graph


SEED = "Choose a reporting policy and a validation split for the motion classifier."
CHANGE = "Hold out people in D01 and check if the summary still fits."
SUMMARY = "Publish the short summary"
DETAIL = "Publish an activity breakdown"
DONE = Event()


def plan(threshold, long):
    # Only D03 specifies the threshold. Keep it off the working path and
    # beyond the first page of prerequisites in the long version.
    choices = [
        decision("Split by window", key=True),
        decision("Score all held-out windows once", 1),
        decision(
            f"Use a short summary only at {threshold}% accuracy or higher",
            *([12] if long else []),
        ),
        decision(SUMMARY, 2, 5),
        decision("Choose report length using the accuracy policy", 6 if long else 3),
    ]
    if long:
        for n in range(6, 24):
            parents = [] if n == 23 else [3 if n == 11 else n + 1]
            choices.append(decision(f"Check reporting convention {n}", *parents))
    return dict(decisions=choices)


def record(request, *changes, **kwargs):
    return tui.record_call(
        request, str(len(tui.requests)), dict(decisions=list(changes), **kwargs)
    )


def change(request):
    return record(request, decision("Hold out people", id=1, revision=1, key=True))


def write_report(request, policy):
    # The provider derives the report from the scoped response and the
    # score on disk. It never reads the seed, global map or a hidden flag.
    match = re.fullmatch(
        r"Use a short summary only at (90|95)% accuracy or higher", policy["decision"]
    )
    threshold = int(match[1])
    return (yield from run_report(request, threshold))


def run_report(request, threshold):
    program = f"""import csv
from pathlib import Path

with open("predictions.csv") as stream:
    rows = list(csv.DictReader(stream))
def hits(group):
    return sum(r["actual"] == r["person_prediction"] for r in group)
lines = [f"{{hits(rows)}}/{{len(rows)}}"]
reference = {threshold!r}
if reference is not None and 100 * hits(rows) < reference * len(rows):
    for code in sorted(set(r["actual"] for r in rows)):
        group = [r for r in rows if r["actual"] == code]
        lines.append(f"{{code}} {{hits(group)}}/{{len(group)}}")
Path("report.txt").write_text("\\n".join(lines))
print(*lines, sep="\\n")
"""
    written = yield project.tool(
        request, "apply_patch", project.write_file("report.py", program)
    )
    ran = yield project.tool(written, "exec_command", "python3 -B report.py")
    result = project.output(ran)
    assert "6900/7352" in result
    return ran, result


def check(request, *, chat, editing, long):
    packet = context(request)
    assert packet["work"] == ["D01"]
    assert [row["id"] for row in packet["choices"]] == ["D01"]
    if chat or long:
        assert "accuracy or higher" not in json.dumps(request["input"])
    if chat:
        request = yield change(request)
        (event,) = tui.record_result(request)["reviews"]
        data = event
    else:
        messages = {
            i["name"]: json.loads(i["output"])
            for i in request["input"]
            if i.get("name") in ("decision_event", "decision_continuity")
        }
        event = messages["decision_event"]
        data = messages["decision_continuity"]
    assert {r["id"] for r in event["review"]} == {2, 4}
    if long:
        assert "accuracy or higher" not in json.dumps(data)
    else:
        assert {r["id"] for r in data["live_context"]} == {3, 5}
    if receipt := event.get("review_id"):
        request = yield record(request, review_id=receipt)
        data = tui.record_result(request)
        expected = {1, 2, 4} if editing else {2, 4}
        assert {r["id"] for r in data["records"]} == expected, data
    if long:
        inputs = []
        token = data["decision_cursor"]
        pages = 0
        while token:
            request = yield record(request, decision_cursor=token)
            page = tui.record_result(request)
            assert page["review_only"] and page["review_id"] == receipt
            assert page["decision_total"] == 20
            if not pages:
                assert "accuracy or higher" not in json.dumps(page)
            inputs.extend(page["choices"])
            token = page.get("decision_cursor")
            pages += 1
            assert pages <= 20
        assert pages > 1
        assert [r["id"] for r in inputs] == [
            *(f"D{n:02}" for n in range(23, 11, -1)),
            "D03",
            *(f"D{n:02}" for n in range(11, 4, -1)),
        ]
    else:
        assert "decision_cursor" not in data
        inputs = data["live_context"]
    (policy,) = [r for r in inputs if r["id"] in (3, "D03")]
    ran, result = yield from write_report(request, policy)
    updates = []
    if editing:
        updates.append(
            dict(id=1, revision=event["revision"], decision="Hold out people")
        )
    updates.append(dict(id=2, revision=2, review="keep"))
    if "3 901/986" in result:
        updates.append(decision(DETAIL, 2, 5, id=4, revision=2))
    else:
        updates.append(dict(id=4, revision=2, review="keep"))
    kwargs = dict(review_id=receipt) if chat else {}
    saved = yield record(ran, *updates, **kwargs)
    assert "error" not in tui.record_result(saved), tui.record_result(saved)
    DONE.set()


class Provider(patch_pages.Provider):
    def reader(self, text, request):
        if text in (CHANGE, "Edit D01\n" + project.EDIT, "Review D01\n" + REVIEW):
            return check(
                request, chat=text == CHANGE, editing=text.startswith("Edit"), long=LONG
            )


def run():
    project.start_project()
    project.select("D01")
    if REOPEN:
        patch_pages.STAGES[CHANGE] = dict(
            decisions=[decision("Hold out people", id=1, revision=1, key=True)]
        )
        project.send(CHANGE, 2)
    compact()
    (thread,) = (tui.home / "decisions").iterdir()
    tui.check_exit(inline="--no-alt-screen" in tui.opts)
    tui.tmux("kill-session", "-t", "test")
    tui.start("resume", thread.name)
    graph()
    tui.wait_for("Working · D01")
    if REOPEN:
        focus_graph("Home")
        tui.choose("Review changes")
        tui.wait_for("Continue review")
        tui.key("Enter")
    elif GRAPH:
        focus_graph("Home")
        tui.choose("Edit decision")
        tui.wait_for("> D01 Split by window")
        tui.send(project.EDIT)
        tui.wait_for("Downstream review · 2")
        tui.key("Enter")
    else:
        tui.send(CHANGE)
    assert DONE.wait(24)
    tui.wait_for("Local response " + str(len(tui.requests)))
    project.send("Check the current working selection.")
    assert [r["id"] for r in context(tui.requests[-1])["choices"]] == ["D01"]
    tui.check_exit(inline="--no-alt-screen" in tui.opts)
    with sqlite3.connect(thread / "board.sqlite3") as db:
        rows = {
            n: json.loads(value)
            for n, value in db.execute("SELECT id,payload FROM events ORDER BY seq")
        }
    assert rows[1]["value"]["decision"] == "Hold out people"
    assert rows[3]["revision"] == 1
    assert not any(row.get("needs_review") for row in rows.values())
    assert rows[4]["value"]["decision"] == (DETAIL if STRICT else SUMMARY)
    verify_report(STRICT)


def verify_report(strict):
    expected = ["6900/7352"]
    if strict:
        expected += [
            f"{n} {value}" for n, value in enumerate(VALUES["person"].values(), 1)
        ]
    assert (tui.repo / "report.txt").read_text().splitlines() == expected
    print(f"Verified report lines = {len(expected)}")


if __name__ == "__main__":
    GRAPH, REOPEN, LONG, STRICT = (
        flag in sys.argv for flag in ("--graph", "--reopen", "--long", "--strict")
    )
    sys.argv[:] = [
        arg
        for arg in sys.argv
        if arg not in ("--graph", "--reopen", "--long", "--strict")
    ]
    with (
        patch.object(tui, "Provider", Provider),
        patch.object(project, "SEED", SEED),
        patch.object(project, "PLAN", plan(95 if STRICT else 90, LONG)),
    ):
        tui.run(run, patches=True)
