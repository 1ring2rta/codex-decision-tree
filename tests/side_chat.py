"""Exercise native title generation and a side chat alongside a pending selection."""

import json
import sqlite3

import terminal as tui
from steer import pause_request
from stock_handoff import BEFORE, check_stock_turn, mentions_graph
from workspace import graph, reply


TITLE = "Review export options"
QUESTION = "What is a delimiter?"
titles = []


class SideProvider(tui.Provider):
    def title(self, request):
        titles.append(request)
        return json.dumps({"title": TITLE})


def side_chat():
    tui.start()
    tui.send("/decisions on")
    graph()
    tui.send("create-item")
    reply(2, "create-item", tool=True)
    tui.wait_for(TITLE)
    assert len(titles) == 1
    assert "create-item" in json.dumps(titles[0]["input"])
    assert not mentions_graph(titles[0])
    tui.send("graph-fixture")
    reply(4, "graph-fixture", "D01", tool=True, after=("D06", "D07"))
    tui.wait_for("Working · D06 + D07")
    (parent,) = (tui.home / "decisions").iterdir()

    # Keep Main busy on D06 + D07 while preparing D01 for the next input.
    pause_request("D06", "D07")
    tui.send("/side " + QUESTION)
    tui.wait_for("Local response 6")
    side = tui.requests[-1]
    assert not mentions_graph(side["tools"])
    assert side["input"][-1]["content"][0]["text"] == QUESTION
    # Codex forks existing history. No fresh data belongs after its boundary.
    boundary = next(
        i
        for i, item in enumerate(side["input"])
        if "Side conversation boundary" in json.dumps(item)
    )
    assert not mentions_graph(side["input"][boundary:])
    tui.wait_for("Close the side chat")
    tui.send("/decisions off")
    tui.wait_for("Unrecognized command")
    assert not (parent / "stock").exists() and len(tui.requests) == 6
    tui.key("End", "C-u")
    tui.wait_for("Ask a follow-up question")
    tui.hold.set()
    tui.wait_for("Local response 5")
    tui.key("C-c")
    tui.wait_for("Next input · D01")
    tui.wait_for("Working · D06 + D07")
    assert list((tui.home / "decisions").iterdir()) == [parent]
    tui.type_text("/dec")
    tui.wait_for("focus graph · Enter")
    tui.key("C-u")
    tui.send(BEFORE)
    assert reply(7, BEFORE, "D01") == ["D01"]
    main = tui.requests[-1]
    assert mentions_graph(main["tools"])
    assert QUESTION not in json.dumps(main["input"])
    tui.wait_for("Working · D01")
    with sqlite3.connect(parent / "board.sqlite3") as db:
        owners = {
            excerpt: set(json.loads(nodes))
            for excerpt, nodes in db.execute("SELECT excerpt, owners FROM turn_sources")
        }
    assert owners["Local response 5"] == {"6", "7"}
    assert "Local response 6" not in owners
    assert owners["Local response 7"] == {"1"}
    history = {item["id"]: item for item in main["input"] if item.get("id")}
    tui.send("/decisions off")
    check_stock_turn(
        parent, history, "Check the main thread after closing the side chat."
    )
    print("PASS  native title, concurrent side chat, reply owners and stock handoff")


if __name__ == "__main__":
    tui.Provider = SideProvider
    tui.run(side_chat)
