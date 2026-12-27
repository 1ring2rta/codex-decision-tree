"""Find a class from the conclusion, then inspect its per-person errors."""

from collections import Counter
from contextlib import closing
import csv
from fractions import Fraction
import json
import sqlite3
from unittest.mock import patch

import terminal as tui
from harness import IntentProvider, RECORDS, turn
from long_project import compact
from validation_report import (
    ACTIVITIES,
    ASK,
    DATA,
    SCRIPT,
    SEED,
    VALUES,
    results,
    select,
)
from workspace import context, graph, reply


REPORT = "Which activity had the lowest recall? Check the errors by participant."
OTHER = "Check the same read after leaving the comparison."
DETAIL = "Person 14 | fold 3 | 45 windows | 38 errors | predicted Upstairs 38 times"


def breakdown():
    with DATA.open() as src:
        rows = list(csv.DictReader(src))
    reports = {}
    for code, name in enumerate(ACTIVITIES, 1):
        samples = [r for r in rows if int(r["actual"]) == code]
        lines = [name + " · held-out predictions by person"]
        for who in sorted({int(r["participant"]) for r in samples}):
            group = [r for r in samples if int(r["participant"]) == who]
            (fold,) = {r["person_fold"] for r in group}
            wrong = Counter(
                int(r["person_prediction"])
                for r in group
                if r["actual"] != r["person_prediction"]
            )
            errors = "1 error" if wrong.total() == 1 else f"{wrong.total()} errors"
            lines.append(
                f"Person {who} | fold {fold} | {len(group)} windows | {errors}"
                + "".join(
                    f" | predicted {ACTIVITIES[n-1]} "
                    + ("once" if count == 1 else f"{count} times")
                    for n, count in sorted(wrong.items())
                )
            )
        reports[name] = "\n".join(lines)
    return reports


REPORTS = breakdown()


def selected(request):
    scores = results(context(request))
    name = min(scores, key=lambda k: Fraction(scores[k]))
    (row,) = (
        r
        for r in context(request)["prior_replies"]
        if r["text"].startswith(name + " ·")
    )
    return row


class Provider(IntentProvider):
    expanding = False

    def arguments(self, request):
        last = request["input"][-1]
        if last.get("role") == "user" and last["content"][0]["text"] == REPORT:
            if tui.portable:
                return dict(decisions=[], reply_detail="unavailable")
            Provider.expanding = True
            return dict(decisions=[], reply_cursor=context(request)["reply_cursor"])
        if Provider.expanding:
            Provider.expanding = False
            return dict(decisions=[], reply_detail=selected(request)["turn"])
        return super().arguments(request)

    def answer(self, request, number):
        text = super().answer(request, number)
        last = request["input"][-1]
        if last.get("role") == "user" and last["content"][0]["text"] == ASK:
            packet = context(request)
            choices = {v["id"]: v["decision"] for v in packet["choices"]}
            assert choices["D01"] == "Hold out people"
            name = choices[packet["work"][0]].removeprefix("Check recall for ")
            return f"{REPORTS[name]}\n{text} · {VALUES['person'][name]} correct."
        return text


def run(resume_with):
    inline = "--no-alt-screen" in tui.opts
    tui.start()
    tui.send("/decisions on")
    graph()
    turn(SEED)
    (thread,) = (tui.home / "decisions").iterdir()
    for n in range(2, 8):
        select(n)
        turn(ASK, f"D{n:02}")
    select(8)
    compact()
    tui.check_exit(inline=inline)
    tui.tmux("kill-session", "-t", "test")
    with closing(sqlite3.connect(thread / "board.sqlite3")) as db:
        samples = [
            row[0]
            for row in db.execute(
                "SELECT excerpt FROM turn_sources WHERE reply_ref IS NOT NULL"
            )
        ]
    assert len(samples) == 6
    assert all(len(s) <= 400 and "omitted" in s and "correct." in s for s in samples)
    assert not any(DETAIL in s for s in samples)
    if resume_with:
        tui.switch_installation(resume_with)
    tui.start("resume", thread.name)
    graph()
    tui.wait_for("Working · D08")
    start = len(tui.requests)
    tui.send(REPORT)
    if tui.portable:
        reply(start + 2, REPORT, "D08", tool=True)
        assert "reply_detail" in tui.record_result()["error"]
        assert "prior_replies" not in context(tui.requests[-1])
        tui.check_exit(inline=inline)
        print("PASS  six bounded excerpts and portable refusal")
        return

    tui.wait_for(f"Local response {start+3}", 20)
    first, joined, opened = tui.requests[start:]
    assert len(results(context(first))) < 6
    assert results(context(joined)) == results(context(opened)) == VALUES["person"]
    before, after = selected(joined), selected(opened)
    assert before["turn"] == after["turn"] and after["nodes"] == ["D04"]
    assert DETAIL not in json.dumps(joined["input"])
    assert REPORTS["Downstairs"] in after["text"]
    assert json.dumps(opened["input"]).count(DETAIL) == 1
    assert tui.record_result(opened) == dict(reply_part=1)
    assert context(joined)["choices"] == context(opened)["choices"]
    assert context(opened)["work"] == ["D08"]

    select(2)
    RECORDS[OTHER] = dict(decisions=[], reply_detail=before["turn"])
    start = len(tui.requests)
    tui.send(OTHER)
    reply(start + 2, OTHER, "D02", tool=True)
    assert "reply_detail" in tui.record_result()["error"]
    for req in tui.requests[start:]:
        assert DETAIL not in json.dumps(req["input"])
        assert "Downstairs" not in results(context(req))
    tui.check_exit(inline=inline)
    print(
        "PASS  D04 Downstairs 901/986, person 14 missed 38 of 45 windows, D02 isolated"
    )


if __name__ == "__main__":
    batch = SCRIPT[SEED]["decisions"]
    seed = dict(decisions=[dict(batch[0], decision="Hold out people"), *batch[1:]])
    resume = tui.resume_executable()
    with patch.object(tui, "Provider", Provider), patch.dict(RECORDS, {SEED: seed}):
        tui.run(lambda: run(resume))
