"""Replay the UCI HAR predictions on both sides of a D01 edit in one native thread."""

import csv
from fractions import Fraction
import json
from pathlib import Path
import re
from unittest.mock import patch

import terminal as tui
from harness import RECORDS, IntentProvider, turn
from long_project import compact, decision
from workspace import focus_graph, graph, reply, context


DATA = Path(__file__).resolve().parents[1] / "docs/validation/predictions.csv"
ACTIVITIES = ("Walking", "Upstairs", "Downstairs", "Sitting", "Standing", "Lying down")
SEED = "Check which activity the validation run misses most often."
RULE = "Count every held-out window once."
ASK = "Report class recall."
REPORT = "Which activity has the lowest recall?"
CHANGE = "Hold out people instead."
SPLITS = {"Split by window": "window", "Hold out people": "person"}
SCRIPT = {
    SEED: dict(
        decisions=[
            decision("Split by window", key=True),
            *(decision("Check recall for " + name, 1) for name in ACTIVITIES),
            decision("Compare recall across activities", *range(2, 8)),
        ]
    ),
    RULE: dict(decisions=[], intents=[dict(quote=RULE, nodes=[8])]),
    "Edit D01\n"
    + CHANGE: dict(
        decisions=[
            dict(id=1, revision=2, decision="Hold out people"),
            *(dict(id=n, revision=2, review="keep") for n in range(2, 9)),
        ]
    ),
}


def recalls():
    with DATA.open() as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 7352
    scores = {}
    for method in SPLITS.values():
        scores[method] = {}
        for code, activity in enumerate(ACTIVITIES, 1):
            samples = [r for r in rows if r["actual"] == str(code)]
            hits = sum(r[method + "_prediction"] == r["actual"] for r in samples)
            scores[method][activity] = f"{hits}/{len(samples)}"
    return scores


VALUES = recalls()


def results(packet):
    """Read scores from the projection without access to the branch order."""
    choices = {r["id"]: r["decision"] for r in packet["choices"]}
    scores = {}
    for row in packet.get("prior_replies", ()):
        if match := re.search(r"\b(\d+/\d+) correct\.", row["text"]):
            (node,) = row["nodes"]
            name = choices[node].removeprefix("Check recall for ")
            assert name in ACTIVITIES and name not in scores
            scores[name] = match[1]
    return scores


class Provider(IntentProvider):
    def arguments(self, request):
        last = request["input"][-1]
        if last.get("role") == "user" and last["content"][0]["text"] == REPORT:
            return dict(
                decisions=[],
                reply_cursor=context(request).get("reply_cursor", "missing"),
            )
        return super().arguments(request)

    def answer(self, request, number):
        text = super().answer(request, number)
        last = request["input"][-1]
        if last.get("role") == "user" and last["content"][0]["text"] == ASK:
            packet = context(request)
            choices = {v["id"]: v["decision"] for v in packet["choices"]}
            split = SPLITS[choices["D01"]]
            name = choices[packet["work"][0]].removeprefix("Check recall for ")
            return f"{text} · {VALUES[split][name]} correct."
        return text


def select(n):
    if n == 8:
        focus_graph("End")
    else:
        focus_graph("Home", "Right")
        # The horizontal edge can land in the middle of the six peers.
        match = re.search(r"┏◇ D0([2-7])", tui.screen())
        assert match
        current = int(match[1])
        if n != current:
            tui.key(*(["Up" if current > n else "Down"] * abs(current - n)))
    tui.wait_for(f"┏◇ D{n:02}")
    tui.choose("Work from here")
    tui.wait_for(f"Working · D{n:02}")


def measure(method, thread):
    for n in range(2, 8):
        select(n)
        turn(ASK, f"D{n:02}")
    select(8)
    compact()
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")
    tui.start("resume", thread.name)
    graph()
    tui.wait_for("Working · D08")
    start = len(tui.requests)
    tui.send(REPORT)
    reply(start + 2, REPORT, "D08", tool=True)
    receipt = tui.record_result()
    first, last = tui.requests[-2:]
    initial, full = map(context, (first, last))
    assert "error" not in receipt, receipt
    assert initial["choices"] == full["choices"]
    assert [r["quote"] for r in full["user_intent"]] == [RULE]
    assert all(r.get("status") != "needs_review" for r in full["choices"])
    assert len(initial["prior_replies"]) == 3
    assert "reply_cursor" not in full
    partial, complete = results(initial), results(full)
    assert set(partial) == {"Standing", "Lying down"}
    assert complete == VALUES[method]
    worst = min(complete, key=lambda n: Fraction(complete[n]))
    assert worst not in partial
    assert worst == ("Sitting" if method == "window" else "Downstairs")
    body = json.dumps(last["input"])
    for value in complete.values():
        assert body.count(value + " correct.") == 1
    if method == "person":
        assert all(v + " correct." not in body for v in VALUES["window"].values())
    print(method, worst, complete[worst], f"across {len(complete)} activities")
    return {row["id"]: row for row in full["choices"]}


def run():
    tui.start()
    tui.send("/decisions on")
    graph()
    turn(SEED)
    tui.wait_for("Working · D08")
    turn(RULE, "D08")
    (thread,) = (tui.home / "decisions").iterdir()
    before = measure("window", thread)
    focus_graph("Home")
    tui.wait_for("┏★ D01")
    tui.choose("Edit decision")
    tui.wait_for("> D01 Split by window")
    tui.send(CHANGE)
    tui.wait_for("Downstream review · 7")
    i = len(tui.requests)
    tui.key("Enter")
    tui.wait_for(f"Local response {i+2}")
    assert "error" not in tui.record_result()
    tui.key("Escape")
    tui.wait_for("Working · D08")
    follow = turn("Which checks need a fresh measurement?", "D08")
    packet = context(follow)
    assert not results(packet) and "reply_cursor" not in packet
    assert all(
        v + " correct." not in json.dumps(follow["input"])
        for v in VALUES["window"].values()
    )
    after = measure("person", thread)
    assert before.keys() == after.keys()
    for node in before.keys() - {"D01"}:
        assert before[node]["decision"] == after[node]["decision"]
        assert before[node]["depends_on"] == after[node]["depends_on"]
    assert list((tui.home / "decisions").iterdir()) == [thread]
    tui.check_exit()
    print(
        "PASS  preserved checks and rule, new scores, same thread through two restarts"
    )


if __name__ == "__main__":
    with patch.object(tui, "Provider", Provider), patch.dict(RECORDS, SCRIPT):
        tui.run(run)
