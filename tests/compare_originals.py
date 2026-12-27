"""One early edit, two original reports and a third result that still applies."""

from collections import Counter
import csv
import json
import re
import sys
from unittest.mock import patch

import terminal as tui
from harness import IntentProvider, RECORDS, turn
from long_project import compact, decision
from validation_report import CHANGE, DATA, RULE, SPLITS
from workspace import context, focus_graph, graph, reply


SEED = "Audit the classifier's false upstairs predictions."
ASK = "Prepare the report on this path."
COMPARE = "How many of person 14's walking and downstairs windows were classified as upstairs?"
RECHECK = "Which of the original reports can we still use?"
NEEDLE = "Person 14 |"
PAIR = ("D02", "D04")
CLASSES = {"D02": ("Walking", "1"), "D04": ("Downstairs", "3")}
SCRIPT = {
    SEED: dict(
        decisions=[
            decision("Split by window", key=True),
            decision("Check walking predictions", 1),
            decision("Count the original windows once"),
            decision("Check downstairs predictions", 1),
            decision("Compare false upstairs predictions", 2, 3, 4),
        ]
    ),
    RULE: dict(decisions=[], intents=[dict(quote=RULE, nodes=[5])]),
    "Edit D01\n"
    + CHANGE: dict(
        decisions=[
            dict(id=1, revision=2, decision="Hold out people"),
            *(dict(id=n, revision=2, review="keep") for n in (2, 4, 5)),
        ]
    ),
}

with DATA.open() as stream:
    ROWS = list(csv.DictReader(stream))
COUNTS = Counter(row["actual"] for row in ROWS if row["participant"] == "14")
INVENTORY = f"Original windows for person 14 · {COUNTS['1']} walking and {COUNTS['3']} downstairs."


def report(card, method, large):
    name, actual = CLASSES[card]
    data = [row for row in ROWS if row["actual"] == actual]
    pred = method + "_prediction"
    lines = [f"{name} · {method} split"]
    for person in sorted({int(row["participant"]) for row in data}):
        rows = [r for r in data if int(r["participant"]) == person]
        misses = sum(r[pred] == "2" for r in rows)
        lines.append(f"Person {person} | {name} | {misses}/{len(rows)} called upstairs")
        if large:
            for row in rows:
                lines.append(f"Window {row['row']} | predicted {row[pred]}")
    return "\n".join(lines)


def individual(packet):
    return {
        row["nodes"][0]: row
        for row in packet.get("prior_replies", ())
        if len(row["nodes"]) == 1
    }


class Provider(IntentProvider):
    large = False
    opening = False

    def arguments(self, request):
        last = request["input"][-1]
        if last.get("role") == "user" and last["content"][0]["text"] == COMPARE:
            if tui.portable:
                return dict(decisions=[], reply_detail=dict(turns=["one", "two"]))
            Provider.opening = True
            return dict(decisions=[], compare_replies=["D02", "D03", "D04"])
        if Provider.opening:
            Provider.opening = False
            visible = individual(context(request))
            detail = dict(turns=[visible[n]["turn"] for n in PAIR])
            if self.large:
                detail["match_line"] = NEEDLE
            return dict(decisions=[], reply_detail=detail)
        return super().arguments(request)

    def answer(self, request, number):
        text = super().answer(request, number)
        last = request["input"][-1]
        if last.get("role") == "user" and last["content"][0]["text"] == ASK:
            packet = context(request)
            (card,) = packet["work"]
            if card == "D03":
                return f"{text} · {INVENTORY}"
            choices = {r["id"]: r["decision"] for r in packet["choices"]}
            return report(card, SPLITS[choices["D01"]], self.large) + "\n" + text
        return text


def select(card):
    keys = {
        "D02": ("End", "Left"),
        "D03": ("Home", "Up"),
        "D04": ("End", "Left", "Down"),
        "D05": ("End",),
    }
    focus_graph(*keys[card])
    tui.wait_for("┏◇ " + card)
    tui.choose("Work from here")
    tui.wait_for("Working · " + card)


def measure(thread, method, resume_with=None):
    for card in PAIR:
        select(card)
        turn(ASK, card)
    select("D05")
    compact()
    tui.check_exit(inline="--no-alt-screen" in tui.opts)
    tui.tmux("kill-session", "-t", "test")
    if resume_with:
        tui.switch_installation(resume_with)
    tui.start("resume", thread.name)
    graph()
    tui.wait_for("Working · D05")

    start = len(tui.requests)
    tui.send(COMPARE)
    tui.wait_for(f"Local response {start+3}", 25)
    first, joined, opened = tui.requests[start:]
    assert tui.record_result(joined) == {"compared_reply_count": 3}
    receipt = {"expanded_reply_count": 2}
    if Provider.large:
        receipt["matched_line_count"] = 2
    assert tui.record_result(opened) == receipt
    packet = context(opened)
    assert packet["work"] == ["D05"]
    assert packet["choices"] == context(first)["choices"] == context(joined)["choices"]
    assert [i["quote"] for i in packet["user_intent"]] == [RULE]
    assert all(r.get("status") != "needs_review" for r in packet["choices"])
    before, after = individual(context(joined)), individual(packet)
    assert before["D03"] == after["D03"] and INVENTORY in after["D03"]["text"]
    assert json.dumps(opened["input"], ensure_ascii=False).count(INVENTORY) == 1
    scores = {}
    for card in PAIR:
        assert before[card]["turn"] == after[card]["turn"]
        table = report(card, method, Provider.large)
        (line,) = (s for s in table.splitlines() if s.startswith(NEEDLE))
        assert line not in json.dumps(joined["input"])
        assert json.dumps(opened["input"]).count(line) == 1
        text = after[card]["text"]
        assert line in text.splitlines()
        if Provider.large:
            assert len(table) > 8192 and "omitted" in text
            origins = {s["turn"]: s["lines"] for s in packet["reply_lines"]}
            assert origins[after[card]["turn"]] == [table.splitlines().index(line) + 1]
        else:
            assert table in text and "reply_lines" not in packet
        hits, count = re.search(r"(\d+)/(\d+) called upstairs", line).groups()
        scores[card] = int(hits), int(count)
    assert scores == (
        {"D02": (2, 59), "D04": (1, 45)}
        if method == "window"
        else {"D02": (59, 59), "D04": (38, 45)}
    )
    print(method, scores, "in one request, D03 and rule retained", flush=True)
    return after, packet["choices"]


def run(resume_with):
    tui.start()
    tui.send("/decisions on")
    graph()
    turn(SEED)
    tui.wait_for("Working · D05")
    if tui.portable:
        start = len(tui.requests)
        tui.send(COMPARE)
        reply(start + 2, COMPARE, "D05", tool=True)
        assert "reply_detail" in tui.record_result()["error"]
        assert "prior_replies" not in context(tui.requests[-1])
        tui.check_exit(inline="--no-alt-screen" in tui.opts)
        print("PASS  portable adapter declines a joint detail read")
        return

    turn(RULE, "D05")
    select("D03")
    turn(ASK, "D03")
    (thread,) = (tui.home / "decisions").iterdir()
    initial, choices = measure(thread, "window", resume_with)
    focus_graph("Home")
    tui.choose("Edit decision")
    tui.wait_for("> D01 Split by window")
    tui.send(CHANGE)
    tui.wait_for("Downstream review · 3")
    start = len(tui.requests)
    tui.key("Enter")
    tui.wait_for(f"Local response {start+2}")
    assert "error" not in tui.record_result()
    tui.key("Escape")
    tui.wait_for("Working · D05")

    # Neither original belongs to the revised split, even if both decisions
    # were retained. The independent denominator keeps its exact source turn.
    stale = [initial[n]["turn"] for n in PAIR]
    RECORDS[RECHECK] = dict(decisions=[], reply_detail=dict(turns=stale))
    start = len(tui.requests)
    tui.send(RECHECK)
    reply(start + 2, RECHECK, "D05", tool=True)
    assert "reply_detail" in tui.record_result()["error"]
    for request in tui.requests[start:]:
        selected = individual(context(request))
        assert selected["D03"] == initial["D03"]
        assert set(PAIR).isdisjoint(selected)
        # Codex retains the previous tool arguments, including the literal
        # search term. No matching row or old report should remain.
        for item in request["input"]:
            text = json.dumps(item, ensure_ascii=False)
            if NEEDLE in text:
                assert item["type"] in ("function_call", "custom_tool_call")
                assert "match_line" in text
            assert not re.search(r"Person 14 [|] (Walking|Downstairs) [|]", text)
            assert "· window split" not in text

    revised, new_choices = measure(thread, "person")
    assert revised["D03"] == initial["D03"]
    assert all(revised[n]["turn"] != initial[n]["turn"] for n in PAIR)
    for card in PAIR:
        old = next(
            s for s in initial[card]["text"].splitlines() if s.startswith(NEEDLE)
        )
        assert old not in json.dumps(tui.requests[-1]["input"])

    def compatible(records):
        return {
            r["id"]: (r["decision"], r.get("depends_on"))
            for r in records
            if r["id"] != "D01"
        }

    assert compatible(choices) == compatible(new_choices)
    assert list((tui.home / "decisions").iterdir()) == [thread]
    tui.check_exit(inline="--no-alt-screen" in tui.opts)
    print("PASS  3 to 97 of 104, same thread and denominator, old reports excluded")


if __name__ == "__main__":
    resume = tui.resume_executable()
    if "--large" in sys.argv:
        Provider.large = True
        sys.argv.remove("--large")
    with patch.object(tui, "Provider", Provider), patch.dict(RECORDS, SCRIPT):
        tui.run(lambda: run(resume))
