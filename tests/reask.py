"""Revisit a nested question after a split changes. Inspect actual model inputs."""

import json
import sqlite3
import sys
from contextlib import closing
from unittest.mock import patch

import terminal as tui
from harness import RECORDS, messages, turn
from long_project import compact
from reconnect import saved
from reply_inheritance import (
    ASK,
    CHANGE,
    LABELS,
    PAIR,
    Provider,
    RULE,
    SCRIPT,
    SEED,
    SPLIT,
    choose,
)
from stock_handoff import BEFORE, check_stock_turn
from workspace import back_to_chat, context, focus_graph, graph


QUESTION = "How should I generate a row ID?"
ORIGINAL = "Use the recording ID."
UPDATED = "Use the participant ID."
RETRY = "Ask C01 + D02\n" + QUESTION
REWIND = "--rewind" in sys.argv


def ask(card, question):
    focus_graph(command="/decision " + card)
    tui.choose("More actions", "Ask once")
    tui.wait_for("Ask · " + card.replace("+", " + "))
    start = len(tui.requests)
    tui.send(question)
    tui.wait_for(f"Local response {start + 1}")
    tui.wait_for("/decision Graph")
    assert len(tui.requests) == start + 1
    return tui.requests[start]


def rewind():
    # The stock transcript browser restores the two-line Ask prompt.
    tui.wait_for("Ask Codex to do anything")
    tui.key("Escape", "Escape")
    tui.wait_for("Browsing transcript")
    tui.key("Enter")
    tui.wait_for("Conversation reverted to this point", 20)
    tui.wait_for("Ask C01 + D02")
    tui.key("End", "C-u", "BSpace", "C-u")
    tui.wait_for("Ask Codex to do anything")
    focus_graph(command="/decision C02")
    tui.key("Enter")
    tui.wait_for("Outdated · D02 context changed")
    tui.key("Escape")
    tui.choose("Explore project", "View details")
    tui.wait_for("Earlier answer")
    tui.wait_for(ORIGINAL)
    assert UPDATED not in tui.screen().split("Esc Back")[0]
    tui.key("Escape")
    back_to_chat()


def run():
    tui.start()
    tui.send("/decisions on")
    graph()
    turn(SEED)
    tui.wait_for("Working · D01 + D02")
    (thread,) = (tui.home / "decisions").iterdir()
    choose("D01")
    turn(RULE, "D01")
    if tui.portable:
        ask("D01+D02", ASK)
    else:
        # The original question had just one target. A visible joint answer
        # supplied the other source, which the host can verify in native mode.
        choose("D01+D02")
        turn(PAIR, "D01", "D02")
        request = ask("D01", ASK)
        assert LABELS[PAIR] in messages(request, "assistant")[-1]
    compact()
    ask("C01", QUESTION)
    choose("D02")
    turn(CHANGE, "D02")
    compact()
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")
    tui.start("resume", thread.name)
    tui.wait_for("Working · D02")

    focus_graph(command="/decision C02")
    start = len(tui.requests)
    tui.choose("Ask again")
    tui.wait_for("From      C01")
    tui.wait_for("Also use  D02")
    tui.wait_for("Changed   D02")
    tui.wait_for(QUESTION)
    assert ORIGINAL not in tui.screen().split("Esc Cancel")[0]
    tui.key("Escape")
    tui.wait_for("Esc Chat")
    assert len(tui.requests) == start and saved(thread) == [2]
    tui.choose("Ask again")
    tui.wait_for("Esc Cancel", also=("Ask Codex to do anything",))
    tui.key("Enter")
    tui.wait_for(f"Local response {start + 1}")
    tui.wait_for("/decision Graph")
    assert len(tui.requests) == start + 1
    req = tui.requests[-1]
    packet = context(req)
    assert messages(req, "user")[-1] == RETRY
    assert packet["work"] == ["C01", "D02"]
    assert {item["id"] for item in packet["choices"]} == {"D01", "D02"}
    assert SPLIT in str(packet) and RULE in str(packet)
    (parent,) = packet["material"]
    assert parent["question"] == ASK and parent["reply_status"] == "outdated"
    assert "reply" not in parent and ORIGINAL not in str(packet)
    assert saved(thread) == [2]
    with closing(sqlite3.connect(thread / "board.sqlite3")) as db:
        assert db.execute(
            "SELECT id,parent,also FROM components ORDER BY id"
        ).fetchall() == [(1, 1, "[2]" if tui.portable else "[]"), (2, -1, "[]")]
    focus_graph(command="/decision C02")
    tui.key("Enter")
    tui.wait_for(UPDATED)
    assert "Ask again" not in tui.screen().split("Esc Map")[0]
    tui.key("Escape")
    tui.choose("Explore project", "View details")
    tui.wait_for("Earlier answer")
    tui.wait_for(ORIGINAL)
    tui.key("Escape")
    back_to_chat()
    if REWIND:
        rewind()
    compact()
    choose("C02")
    last = turn(BEFORE, "C02")
    view = context(last)
    assert [r["id"] for r in view["choices"]] == ["D01"]
    current, previous = view["material"]
    assert current["id"] == "C02"
    if REWIND:
        assert current["reply_status"] == "outdated"
        assert "reply" not in current and UPDATED not in str(view)
    else:
        assert UPDATED in current["reply"]
    assert previous["id"] == "C01" and previous["reply_status"] == "outdated"
    assert ORIGINAL not in json.dumps(view if tui.portable else last["input"])
    assert SPLIT not in str(view)
    history = {
        item["id"]: item
        for request in tui.requests
        for item in request["input"]
        if item.get("id")
    }
    tui.send("/decisions off")
    check_stock_turn(thread, history, "Continue with the stock CLI.")
    print(
        "PASS  re-asked in place with current sources, compacted and returned to stock"
    )


if __name__ == "__main__":
    if REWIND:
        sys.argv.remove("--rewind")
    with patch.object(tui, "Provider", Provider), patch.dict(
        RECORDS, SCRIPT, clear=True
    ), patch.dict(
        LABELS,
        {
            "Ask D01 + D02\n" + ASK: LABELS["Ask D01\n" + ASK],
            "Ask C01\n" + QUESTION: ORIGINAL,
            RETRY: UPDATED,
        },
    ):
        tui.run(run)
