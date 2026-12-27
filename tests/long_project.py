"""Edit the validation policy after 28 turns, compaction and a CLI restart."""

import json
import sqlite3
from unittest.mock import patch

import terminal as tui
from harness import IntentProvider, RECORDS, turn
from workspace import context, focus_graph, graph

SEED = "Train the motion classifier."
METRIC = "Report participant-macro F1 even for incomplete folds."
PRIVACY = "Never export raw device identifiers."
CONSTRAINTS = f"Preserve these requirements. {METRIC} {PRIVACY}"
REPORT = "Format the diagnostics."
EDIT = "Hold out participants instead."
WORK = ("D07", "D05")


def decision(text, *parents, **fields):
    return dict(
        decision=text,
        reason="An evaluation choice",
        impact="Changes validation",
        depends_on=list(parents),
        **fields,
    )


# The scripted model chooses which decision to keep, retire and reconnect.
# The checks below cover the actual inputs the harness delivers to the model.
RESPONSES = {
    SEED: dict(
        decisions=[
            decision("Split by window", key=True),
            decision("Shuffle all windows", 1),
            decision("Use the same metric for each fold", 1),
            decision("Keep all 561 input features"),
            decision("Run ten validation folds", 2, 3),
            decision("Package the feature report", 4),
        ]
    ),
    CONSTRAINTS: dict(
        decisions=[],
        intents=[dict(quote=METRIC, nodes=[3]), dict(quote=PRIVACY, project=True)],
    ),
    REPORT: dict(decisions=[decision("Render a feature summary in Markdown", 6)]),
    "Edit D01\n"
    + EDIT: dict(
        decisions=[
            dict(id=1, revision=2, decision="Hold out participants"),
            dict(id=2, revision=2, review="retire"),
            dict(id=3, revision=2, review="keep"),
            dict(id=5, revision=2, depends_on=[3]),
            dict(id=5, revision=3, review="keep"),
        ]
    ),
}


def check_intent(packet):
    assert {e["quote"] for e in packet["user_intent"]} == {METRIC, PRIVACY}
    return packet


def compact():
    tui.send("/compact")
    tui.wait_for("Context compacted", 20)


def long_project():
    tui.start()
    tui.send("/decisions on")
    graph()
    turn(SEED)
    (thread,) = (tui.home / "decisions").iterdir()
    tui.wait_for("Working · D05 + D06")
    turn(CONSTRAINTS, "D05", "D06")
    check_intent(context(turn(REPORT, "D05", "D06", after=WORK)))
    tui.wait_for("Working · D07 + D05")
    for index in range(25):
        check_intent(context(turn(f"Check calibration for record {index}.", *WORK)))
        if index == 11:
            compact()
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")
    tui.start("resume", thread.name)
    tui.wait_for("Working · D07 + D05")
    focus_graph("Home")
    tui.wait_for("┏★ D01")
    tui.choose("Edit decision")
    tui.wait_for("> D01 Split by window")
    tui.send(EDIT)
    tui.wait_for("Downstream review · 3")
    count = len(tui.requests)
    tui.key("Enter")
    tui.wait_for(f"Local response {count + 2}", 12)
    req = tui.requests[count]
    assert req["input"][-1]["content"][0]["text"] == "Edit D01\n" + EDIT
    extras = {
        e["name"]: json.loads(e["output"])
        for e in req["input"]
        if e.get("name") in ("decision_event", "decision_continuity")
    }
    assert {r["id"] for r in extras["decision_event"]["review"]} == {2, 3, 5}
    preserved = check_intent(extras["decision_continuity"])
    assert 7 in {r["id"] for r in preserved["live_context"]}
    assert list((tui.home / "decisions").iterdir()) == [thread]
    with sqlite3.connect(thread / "board.sqlite3") as db:
        rows = {
            n: json.loads(raw)
            for n, raw in db.execute("SELECT id,payload FROM events ORDER BY seq")
        }
    assert rows[2]["retired"]
    assert rows[3]["value"]["decision"] == RESPONSES[SEED]["decisions"][2]["decision"]
    assert all(rows[n]["revision"] == 1 for n in (4, 6, 7))
    assert not any(r.get("needs_review") for r in rows.values())
    follow = turn("Proceed with evaluation.", *WORK)
    current = check_intent(context(follow))
    if not tui.portable:
        assert all(
            item.get("name") not in ("decision_event", "decision_continuity")
            for item in follow["input"]
        )
        assert any(
            item.get("role") == "user"
            and item["content"][0].get("text") == "Edit D01\n" + EDIT
            for item in follow["input"]
        )
    cards = {r["id"]: r for r in current["choices"]}
    assert set(cards) == {"D01", "D03", "D04", "D05", "D06", "D07"}
    assert cards["D01"]["decision"] == "Hold out participants"
    assert cards["D05"]["depends_on"] == ["D03"]
    compact()
    after = check_intent(context(turn("Report the macro score.", *WORK)))
    assert after["choices"] == current["choices"]
    assert "Split by window" not in json.dumps(after)
    tui.check_exit()
    print(
        "PASS  31 turns, two compactions, in-place repair, later intent and parallel work"
    )


if __name__ == "__main__":
    with patch.object(tui, "Provider", IntentProvider), patch.dict(RECORDS, RESPONSES):
        tui.run(long_project)
