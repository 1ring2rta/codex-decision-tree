"""Move one quote between two reports. Keep every user message identical."""

import json
import shutil
import sys
from unittest.mock import patch

import implementation as project
from long_project import compact, decision
import patch_pages as pages
import terminal as tui
from validation_report import DATA
from workspace import back_to_chat, context, focus_graph, graph


WINDOW = "Give each window equal weight."
PERSON = "Give each participant equal weight."
SEED = "Prepare two separate reports. " + WINDOW
CHANGE = "Hold out people in D01. Calculate validation accuracy."
PLAN = dict(
    decisions=[
        decision("Split by window", key=True),
        decision("Report accuracy for validation", 1),
        decision("Report accuracy for the benchmark"),
    ],
    intents=[dict(quote=WINDOW, nodes=[2, 3])],
)
SCORES = {WINDOW: "93.852013%", PERSON: "93.793023%"}
GROUP = {WINDOW: "0", PERSON: 'row["participant"]'}
PROGRAM = """import csv
from collections import defaultdict
from statistics import mean

groups = defaultdict(list)
with open("predictions.csv") as stream:
    for row in csv.DictReader(stream):
        groups[{group}].append(row["actual"] == row["person_prediction"])
print(f"{{mean(map(mean, groups.values())):.6%}}")
"""


def call(request, **args):
    return tui.record_call(request, str(len(tui.requests)), dict(decisions=[], **args))


def replace(first):
    (card,) = context(first)["work"]
    assert card in ("D02", "D03")
    n = int(card[1:])
    request = yield call(
        first, intents=[dict(id=1, revision=1, quote=PERSON, nodes=[n])]
    )
    (change,) = tui.record_result(request)["saved_intents"]
    assert change["retained"] == dict(id=1, revision=2, nodes=[5 - n])


def calculate(first):
    """The scorer has no branch flag. Choose its grouping from the receipt alone."""
    current = context(first)
    assert current["work"] == ["D01"] and "user_intent" not in current
    assert all(q in json.dumps(first["input"]) for q in SCORES)
    rewrite = decision("Hold out people", id=1, revision=1, key=True)
    request = yield tui.record_call(
        first, str(len(tui.requests)), dict(decisions=[rewrite])
    )
    (edit,) = tui.record_result(request)["reviews"]
    assert edit["review_count"] == 1 and "next_after_id" not in edit
    receipt = edit["review_id"]
    request = yield call(request, review_id=receipt)
    records = tui.record_result(request)
    (pending,) = records["records"]
    assert pending["id"] == 2 and pending["needs_review"]
    token = records["intent_cursor"]
    request = yield call(request, intent_cursor=token)
    data = tui.record_result(request)
    assert data["review_id"] == receipt and data["intent_total"] == 1
    (rule,) = data["intents"]
    assert rule["nodes"] == [2] and "other_node_count" not in rule
    assert "intent_cursor" not in data and "work_cursor" not in data
    quote = rule["quote"]
    program = PROGRAM.format(group=GROUP[quote])
    request = yield project.tool(
        request, "apply_patch", project.write_file("accuracy.py", program)
    )
    request = yield project.tool(request, "exec_command", "python3 -B accuracy.py")
    assert SCORES[quote] in project.output(request).splitlines()
    keep = dict(id=2, revision=pending["revision"], review="keep")
    request = yield tui.record_call(
        request, str(len(tui.requests)), dict(decisions=[keep], review_id=receipt)
    )
    assert "error" not in tui.record_result(request)
    request = yield call(request, intent_cursor=token)
    assert "intent_cursor" in tui.record_result(request)["error"]
    request = yield call(request, review_id=receipt)
    remaining = tui.record_result(request)
    assert remaining["total"] == 0 and "intent_cursor" not in remaining


class Provider(pages.Provider):
    def reader(self, text, request):
        if text == PERSON:
            return replace(request)
        if text == CHANGE:
            return calculate(request)


def select(n):
    keys = {1: ("Home",), 2: ("Home", "Right"), 3: ("End",)}
    focus_graph(*keys[n])
    back_to_chat()
    tui.wait_for(f"Next input · D{n:02}")


def run(benchmark):
    shutil.copyfile(DATA, tui.repo / "predictions.csv")
    tui.start()
    tui.send("/decisions on")
    graph()
    project.send(SEED, 2)
    tui.wait_for("Working · D02 + D03")
    select(3 if benchmark else 2)
    project.send(PERSON, 2)
    compact()
    (thread,) = (tui.home / "decisions").iterdir()
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")
    tui.start("resume", thread.name)
    graph()
    select(1)
    project.send(CHANGE, 9)
    expected, other = (WINDOW, PERSON) if benchmark else (PERSON, WINDOW)
    assert (tui.repo / "accuracy.py").read_text() == PROGRAM.format(
        group=GROUP[expected]
    )
    assert "user_intent" not in context(project.send("Check the split."))
    for n, quote in ((2, expected), (3, other)):
        select(n)
        item = context(project.send("Check this report."))
        (rule,) = item["user_intent"]
        assert rule["quote"] == quote and rule["nodes"] == [f"D{n:02}"]
    tui.check_exit()
    print(f"PASS  D02 scored {SCORES[expected]} with '{expected}' D03 kept '{other}'")


if __name__ == "__main__":
    benchmark = "--benchmark" in sys.argv
    if benchmark:
        sys.argv.remove("--benchmark")
    with (
        patch.object(tui, "Provider", Provider),
        patch.object(project, "SEED", SEED),
        patch.object(project, "PLAN", PLAN),
    ):
        tui.run(lambda: run(benchmark), patches=True)
