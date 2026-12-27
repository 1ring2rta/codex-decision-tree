"""Compare 21 compacted reports at a join, using only the current model input."""

import csv
import json
import re
from unittest.mock import patch

import terminal as tui
from harness import IntentProvider, RECORDS, turn
from long_project import compact, decision
from validation_report import DATA
from workspace import context, focus_graph, graph, reply


SEED = "Audit errors on downstairs examples by participant."
ASK = "Read the participant report."
SCAN = "Which two participants contributed the most errors? Compare their counts."
DIRECT = "Compare the reports for participants 14 and 25."
OTHER = "Check whether the comparison is still available from this branch."


def reports():
    with DATA.open() as stream:
        rows = [r for r in csv.DictReader(stream) if r["actual"] == "3"]
    people = sorted({(int(r["person_fold"]), int(r["participant"])) for r in rows})
    assert len(rows) == 986 and len(people) == 21
    choices = [decision("Hold out people", key=True)]
    scores = {}
    for n, (fold, person) in enumerate(people, 2):
        group = [r for r in rows if int(r["participant"]) == person]
        misses = sum(r["person_prediction"] != "3" for r in group)
        scores[f"D{n:02}"] = (person, misses, len(group))
        choices.append(decision(f"Check participant {person} on fold {fold}", 1))
    choices.append(decision("Find the two largest contributions", *range(2, 23)))
    return choices, scores


CHOICES, SCORES = reports()


def results(packet):
    """Read only what actually reached the model, including source and turn."""
    found = {}
    for row in packet.get("prior_replies", ()):
        match = re.search(r"Participant (\d+) missed (\d+) of (\d+)", row["text"])
        if match:
            (node,) = row["nodes"]
            assert node not in found
            found[node] = (tuple(map(int, match.groups())), row["turn"])
    return found


def leaders(found):
    return sorted(found, key=lambda n: found[n][0][1], reverse=True)[:2]


class Provider(IntentProvider):
    scanning = False

    def arguments(self, request):
        last = request["input"][-1]
        if last.get("role") == "user" and last["content"][0]["text"] == SCAN:
            Provider.scanning = True
        if Provider.scanning:
            packet = context(request)
            token = packet.get("reply_cursor")
            if token and len(tui.requests) < 35:
                # No saved winners or scores. At each step the model can
                # see only the current excerpts, just as after a cache miss.
                seen = results(packet)
                return dict(
                    decisions=[],
                    reply_cursor=token,
                    compare_replies=[seen[n][1] for n in leaders(seen)],
                )
            Provider.scanning = False
        return super().arguments(request)

    def answer(self, request, number):
        text = super().answer(request, number)
        last = request["input"][-1]
        if last.get("role") == "user" and last["content"][0]["text"] == ASK:
            person, misses, total = SCORES[context(request)["work"][0]]
            return f"{text} · Participant {person} missed {misses} of {total} downstairs windows."
        return text


def select(n):
    if n == 23:
        focus_graph("End")
    elif n == 2:
        focus_graph("Home", "Right")
        start = int(re.search(r"┏◇ D(\d+)", tui.screen())[1])
        if start > n:
            tui.key(*(["Up"] * (start - n)))
    else:
        focus_graph("Down")
    card = f"D{n:02}"
    tui.wait_for("┏◇ " + card)
    tui.choose("Work from here")
    tui.wait_for("Working · " + card)
    return card


def check(request):
    packet = context(request)
    found = results(packet)
    assert all(SCORES[node] == score for node, (score, _) in found.items())
    # Count the entire serialized model input. No second copy in tool
    # outputs, ordinary messages or an earlier request's graph projection.
    assert json.dumps(request["input"]).count("downstairs windows.") == len(found)
    return found


def run(resume_with):
    inline = "--no-alt-screen" in tui.opts
    tui.start()
    tui.send("/decisions on")
    graph()
    turn(SEED)
    (thread,) = (tui.home / "decisions").iterdir()
    tui.wait_for("Working · D23")
    if tui.portable:
        start = len(tui.requests)
        tui.send(DIRECT)
        reply(start + 2, DIRECT, "D23", tool=True)
        assert "compare_replies" in tui.record_result()["error"]
        assert "prior_replies" not in context(tui.requests[-1])
        tui.check_exit(inline=inline)
        print("PASS  portable adapter refuses a private reply comparison")
        return

    for n in range(2, 23):
        turn(ASK, select(n))
    select(23)
    compact()
    tui.check_exit(inline=inline)
    tui.tmux("kill-session", "-t", "test")
    if resume_with:
        tui.switch_installation(resume_with)
    tui.start("resume", thread.name)
    graph()
    tui.wait_for("Working · D23")

    start = len(tui.requests)
    tui.send(SCAN)
    tui.wait_for(f"Local response {start+3}", 25)
    initial, first, second = tui.requests[start:]
    choices = context(initial)["choices"]
    assert len(choices) == 23
    views = []
    for request in (initial, first, second):
        packet = context(request)
        assert packet["work"] == ["D23"] and packet["choices"] == choices
        seen = check(request)
        if views:
            previous = views[-1]
            assert all(seen[n] == previous[n] for n in leaders(previous))
            assert tui.record_result(request)["compared_reply_count"] == 2
        views.append(seen)
    assert set().union(*views) == SCORES.keys()
    assert not {"D09", "D03"} & views[0].keys()
    assert "D09" in views[1] and "D03" not in views[1]
    assert "reply_cursor" not in context(second)
    assert leaders(views[2]) == ["D09", "D03"]
    best = {node: views[2][node] for node in leaders(views[2])}
    assert [score for score, _ in best.values()] == [(14, 38, 45), (25, 31, 58)]
    assert sum(score[1] for score in SCORES.values()) == 85

    # A fresh turn can go straight to both cards without walking the stream.
    turn(DIRECT, "D23")
    before, after = tui.requests[-2:]
    assert check(before) == views[0]
    assert check(after) == {**views[0], **best}
    assert tui.record_result(after) == dict(compared_reply_count=2)
    assert context(before)["reply_cursor"] == context(after)["reply_cursor"]

    select(2)
    start = len(tui.requests)
    tui.send(OTHER)
    reply(start + 2, OTHER, "D02", tool=True)
    assert "compare_replies" in tui.record_result()["error"]
    for request in tui.requests[start:]:
        assert set(check(request)) == {"D02"}
    tui.check_exit(inline=inline)
    print(
        "PASS  21 reports, 69 of 85 errors on two cards, direct comparison and D02 isolation"
    )


if __name__ == "__main__":
    resume = tui.resume_executable()
    pair = dict(decisions=[], compare_replies=["D09", "D03"])
    script = {SEED: dict(decisions=CHOICES), DIRECT: pair, OTHER: pair}
    with patch.object(tui, "Provider", Provider), patch.dict(RECORDS, script):
        tui.run(lambda: run(resume))
