"""Turn on the graph after a long project, compaction and a CLI restart."""

import json
import sqlite3
from unittest.mock import patch

import terminal as tui
from harness import IntentProvider, RECORDS, messages
from long_project import compact, decision
from workspace import back_to_chat, context, focus_graph, graph, reply

SCORE = "Score every participant equally."
LOCAL = "Keep raw features on this machine."
CURRENT = "Write the report in English."
PRIVATE = "Unrelated text outside the quotation."
ORIGINAL = f"Train the classifier. {SCORE} {PRIVATE}"
SETUP = "Continue from the existing validation plan. " + CURRENT
AGAIN = "Check the independent feature analysis."
AFTER_CLEAR = "Organize the new map."
EARLIER = dict(quote=SCORE, source="history", nodes=[1])
RESPONSES = {
    SETUP: dict(
        decisions=[
            decision("Average scores over folds", key=True),
            decision("Write a table for each fold", 1),
            decision("Keep all 561 input features"),
        ],
        intents=[
            EARLIER,
            dict(quote=LOCAL, source="history", project=True),
            dict(quote=CURRENT, nodes=[2]),
        ],
    ),
    AGAIN: dict(decisions=[], intents=[dict(EARLIER, nodes=[3])]),
    AFTER_CLEAR: dict(
        decisions=[decision("New split")], intents=[dict(EARLIER, nodes=[4])]
    ),
}


def submit(text, *work):
    before = len(tui.requests)
    tui.send(text)
    reply(before + 2, text, *work, tool=True)
    return tui.record_result()


def check_request(text, work, expected):
    count = len(tui.requests)
    tui.send(text)
    reply(count + 1, text, *work)
    packet = context(tui.requests[-1])
    assert {item["quote"] for item in packet["user_intent"]} == set(expected), packet
    assert PRIVATE not in json.dumps(packet)


def late_start():
    tui.start()
    # The first quote is beyond one 32-turn lookup page.
    for i, text in enumerate(
        [ORIGINAL]
        + [f"Inspect fold diagnostics for sample {n}." for n in range(32)]
        + [LOCAL],
        1,
    ):
        tui.send(text)
        tui.wait_for(f"Local response {i}")
        assert not tui.active(tui.requests[-1])
    compact()
    count = len(tui.requests)
    tui.send("/decisions on")
    graph()
    (thread,) = (tui.home / "decisions").iterdir()
    assert len(tui.requests) == count
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")
    tui.start("resume", thread.name)
    graph()
    assert len(tui.requests) == count
    result = submit(SETUP)
    assert len(result.get("saved_intents", [])) == 3, result
    req = tui.requests[-2]
    developer = messages(req, "developer")
    (invite,) = [s for s in developer if 'source="history"' in s]
    assert "Organize it now" in invite and "Decision tracking is ON" not in invite
    assert sum("Decision tracking is ON" in s for s in developer) == 1
    assert any(SCORE in s for s in messages(req, "user"))
    tui.wait_for("Working · D02 + D03")

    # Compare attribution to the actual earlier turn IDs, including the
    # contemporaneous quote. Read only this test's synthetic rollout.
    (rollout,) = (tui.home / "sessions").rglob("*.jsonl")
    origins = {}
    expected = {ORIGINAL: SCORE, LOCAL: LOCAL, SETUP: CURRENT}
    turn = None
    for raw in rollout.read_text().splitlines():
        event = json.loads(raw)
        payload = event["payload"]
        if event["type"] == "event_msg" and payload["type"] == "task_started":
            turn = payload["turn_id"]
        if event["type"] == "response_item" and payload.get("role") == "user":
            for part in payload["content"]:
                if quote := expected.get(part.get("text")):
                    assert turn
                    origins[quote] = turn
    assert len(set(origins.values())) == 3, origins
    dbfile = thread / "board.sqlite3"
    with sqlite3.connect(dbfile) as db:
        assert dict(db.execute("SELECT quote,turn FROM intents")) == origins
    assert PRIVATE.encode() not in dbfile.read_bytes()
    check_request("Compare the plans.", ("D02", "D03"), (LOCAL, SCORE, CURRENT))
    focus_graph("End")
    back_to_chat()
    result = submit(AGAIN, "D03")
    assert "first map" in result["error"], result
    check_request("Check the feature count.", ("D03",), (LOCAL,))
    compact()
    focus_graph("Home")
    back_to_chat()
    check_request("Revisit scoring.", ("D01",), (LOCAL, SCORE))

    # Clearing and organizing again cannot import constraints from the old map.
    tui.send("/decisions clear")
    tui.wait_for("› 1. Cancel")
    tui.key("Down", "Enter")
    tui.wait_for("No active decisions")
    tui.send("/decisions on")
    result = submit(AFTER_CLEAR)
    assert "first map" in result["error"], result
    with sqlite3.connect(dbfile) as db:
        assert db.execute("SELECT max(id) FROM events").fetchone() == (3,)
        assert dict(db.execute("SELECT quote,turn FROM intents")) == origins
    tui.check_exit()
    print(
        "PASS  late activation, original quote sources, scopes, two compactions and clear"
    )


if __name__ == "__main__":
    with patch.object(tui, "Provider", IntentProvider), patch.dict(RECORDS, RESPONSES):
        tui.run(late_start)
