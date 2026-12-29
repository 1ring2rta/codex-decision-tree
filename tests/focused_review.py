"""One pending branch, one unchanged review, and a different saved position."""

import json
from unittest.mock import patch

import implementation as project
import terminal as tui
from harness import IntentProvider, RECORDS, messages, turn
from long_project import decision
from reconnect import saved
from review_path import CHANGE, QUOTE, SEED, SPLIT, event_for
from stock_handoff import mentions_graph, wait_for_stock
from workspace import back_to_chat, click, context, focus_graph, graph

PATH = [7, 5, 3, 2]
SIBLING = "Export baseline predictions"
SCRIPT = {
    SEED: dict(
        decisions=[
            decision("Random window split", key=True),
            decision("Filter incomplete trials", 1),
            decision("Average scores per person", 2),
            decision("Use a fixed label order"),
            decision("Bootstrap by household", 3),
            decision(SIBLING, 1),
            decision("Report score intervals", 5, 4),
        ],
        intents=[dict(quote=QUOTE, nodes=[6])],
    ),
    CHANGE: dict(decisions=[decision(SPLIT, id=1, revision=1)]),
}


def keep(*numbers):
    return [dict(id=n, revision=2, review="keep") for n in numbers]


class Provider(IntentProvider):
    def arguments(self, request):
        last = request["input"][-1]
        if last.get("role") == "user":
            if last["content"][0]["text"].startswith("Review D01\n"):
                return dict(decisions=[], review_cursor="current")
        elif last.get("type") in ("function_call_output", "custom_tool_call_output"):
            result = tui.record_result(request)
            if result.get("open_reviews"):
                return dict(
                    decisions=[], review_id=result["open_reviews"][0]["review_id"]
                )
            if result.get("records"):
                return dict(decisions=keep(2, 6))
            if "review path" in result.get("error", ""):
                return dict(decisions=keep(*reversed(PATH)))
        return super().arguments(request)


def run():
    tui.start()
    tui.send("/decisions on")
    graph()
    turn(SEED)
    tui.wait_for("Working · D06 + D07")
    focus_graph("Home", "Right", "Down")
    tui.choose("Work from here")
    tui.wait_for("Working · D06")
    turn(CHANGE, "D06")
    (thread,) = (tui.home / "decisions").iterdir()
    project.restart(thread, work="D06")
    assert saved(thread) == [6]

    start = len(tui.requests)
    focus_graph("End")
    tui.wait_for("┏◇ D07")
    tui.choose("Review this path")
    tui.wait_for("4 to review · 1 left for later")
    assert SIBLING not in tui.screen()
    tui.key("Escape")
    tui.wait_for("┏◇ D07")
    assert len(tui.requests) == start
    back_to_chat()
    # Both results await the same edit. Only D07 goes through D05.
    focus_graph(command="/decision D06+D07")
    click("Preview")
    click("↳ D05")
    tui.wait_for("Enter Review D01", also=("For D07",))
    tui.key("Enter")
    tui.wait_for("4 to review · 1 left for later")
    tui.key("Escape")
    tui.wait_for("Enter Review D01", also=("For D07",))
    assert len(tui.requests) == start and saved(thread) == [6]
    tui.key("Enter")
    tui.wait_for("Enter Review this path")
    assert SIBLING not in tui.screen() and len(tui.requests) == start
    tui.key("Enter")
    tui.wait_for(f"Local response {start + 5}", 20)
    request = tui.requests[start]
    event = event_for(request)
    assert event["review_path"] == 7 and event["outside_count"] == 1
    assert [r["id"] for r in event["review"]] == PATH
    projection = context(request)
    assert projection["work"] == ["D07", "D01"], projection
    continuity = next(
        json.loads(r["output"])
        for r in reversed(request["input"])
        if r.get("name") == "decision_continuity"
    )
    recovered, records, rejected, accepted = map(
        tui.record_result, tui.requests[start + 1 :]
    )
    (item,) = recovered["open_reviews"]
    assert item["review_id"] == event["review_id"]
    assert item["review_path"] == 7 and item["review_count"] == 4
    assert [r["id"] for r in records["records"]] == sorted(PATH)
    evidence = json.dumps([projection, event, continuity, records, recovered])
    assert SIBLING not in evidence and QUOTE not in evidence, evidence
    assert "review path" in rejected["error"]
    assert accepted["saved"] == [dict(id=n, revision=3) for n in reversed(PATH)]
    tui.wait_for("Working · D06")
    assert saved(thread) == [6]
    other = turn("Read the export rule.", "D06")
    assert QUOTE in str(context(other))
    # In portable mode the official CLI still owns the entire transcript.
    assert (
        f"Local response {start + 5}" in messages(other, "assistant")
    ) == tui.portable
    project.restart(thread, work="D06")
    selected = context(turn("Inspect the other report.", "D06"))
    assert selected["choices"][0]["review_from"] == "D01"
    focus_graph()
    tui.choose("Review from D01")
    tui.wait_for("Continue review")
    assert SIBLING in tui.screen()
    tui.key("Escape")
    back_to_chat()
    tui.send("/decisions off")
    wait_for_stock(thread)
    assert not mentions_graph(project.send("Continue outside the graph.")["tools"])
    tui.check_exit()
    print("PASS  scoped review, rejected sibling write, saved work and stock handoff")


if __name__ == "__main__":
    with patch.object(tui, "Provider", Provider), patch.dict(RECORDS, SCRIPT):
        tui.run(run)
