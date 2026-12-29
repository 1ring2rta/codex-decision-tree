"""Edit a shared input from one report before Main sees the first request."""

import json
from unittest.mock import patch

import implementation as project
import terminal as tui
from focused_review import PATH, QUOTE, SCRIPT, SEED, SIBLING, SPLIT, keep
from harness import IntentProvider, RECORDS, messages, turn
from reconnect import saved
from review_path import event_for
from stock_handoff import mentions_graph, wait_for_stock
from workspace import back_to_chat, context, focus_graph, graph

RESTATED = "Keep each household in one fold"


class Provider(IntentProvider):
    def arguments(self, request):
        last = request["input"][-1]
        if last.get("role") == "user":
            if last["content"][0]["text"] == "Edit D01\n" + SPLIT:
                return dict(decisions=[], review_id=event_for(request)["review_id"])
        elif last.get("type") in ("function_call_output", "custom_tool_call_output"):
            result = tui.record_result(request)
            if result.get("records"):
                return dict(decisions=keep(2, 6))
            if "review path" in result.get("error", ""):
                return dict(decisions=[dict(id=1, revision=2, decision=RESTATED)])
            if result.get("saved") == [dict(id=1, revision=3)]:
                return dict(decisions=[], review_cursor="current")
            if result.get("open_reviews"):
                return dict(decisions=keep(*reversed(PATH)))
        return super().arguments(request)


def run():
    tui.start()
    tui.send("/decisions on")
    graph()
    turn(SEED)
    tui.wait_for("Working · D06 + D07")
    focus_graph(command="/decision D06")
    tui.choose("Work from here")
    tui.wait_for("Working · D06")
    (thread,) = (tui.home / "decisions").iterdir()
    start = len(tui.requests)
    focus_graph(command="/decision D07")
    tui.choose("Edit an input", "D01", SPLIT)
    tui.wait_for("> D01 Random window split")
    tui.key("Enter")
    tui.wait_for("4 to review · 1 left for later")
    assert SIBLING not in tui.screen()
    tui.key("Escape")
    tui.wait_for("Enter review impact")
    assert len(tui.requests) == start and saved(thread) == [6]
    tui.key("Enter")
    tui.wait_for("Review path to D07")
    tui.key("Enter")
    tui.wait_for(f"Local response {start + 6}", 25)
    first = tui.requests[start]
    event = event_for(first)
    (repair,) = [s for s in messages(first, "developer") if "read_only_tip" in s]
    assert "review_path" in repair and "D07" not in repair and SPLIT not in repair
    assert event["action"] == "edit" and event["review_path"] == 7
    assert event["edit_source"] == "picked_suggestion" and "typed_ranges" not in event
    assert event["review_count"] == 4 and event["outside_count"] == 1
    assert [r["id"] for r in event["review"]] == PATH
    projection = context(first)
    assert projection["work"] == ["D07", "D01"]
    pending = next(item for item in projection["choices"] if item["id"] == "D01")
    assert pending["status"] == "user_edit" and pending["decision"] == SPLIT
    assert pending["edit_source"] == "picked_suggestion"
    assert "edit" not in pending and "aligned" not in pending
    continuity = next(
        json.loads(r["output"])
        for r in reversed(first["input"])
        if r.get("name") == "decision_continuity"
    )
    records, rejected, ack, recovered, accepted = map(
        tui.record_result, tui.requests[start + 1 :]
    )
    assert [r["id"] for r in records["records"]] == [1] + sorted(PATH)
    assert "review path" in rejected["error"]
    assert ack["saved"] == [dict(id=1, revision=3)]
    (item,) = recovered["open_reviews"]
    assert item["review_id"] == event["review_id"]
    assert item["review_path"] == 7 and item["review_count"] == 4
    assert item["edit"] == "reworded" and item["decision"] == RESTATED
    assert item["edit_source"] == "picked_suggestion"
    assert accepted["saved"] == [dict(id=n, revision=3) for n in reversed(PATH)]
    material = str((event, projection, continuity, records, ack, recovered, accepted))
    assert SIBLING not in material and QUOTE not in material
    tui.wait_for("Working · D06")
    project.restart(thread, work="D06")
    assert saved(thread) == [6]
    selected = context(turn("Continue the other report.", "D06"))
    assert selected["choices"][0]["review_from"] == "D01"
    split = next(item for item in selected["choices"] if item["id"] == "D01")
    assert split["edit"] == "reworded" and split["decision"] == RESTATED
    assert split["edit_source"] == "picked_suggestion"
    assert "aligned" not in split and SPLIT not in str(selected)
    assert QUOTE in str(selected)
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
    print(
        "PASS  scoped first edit, sibling stays pending through compaction, resume and stock"
    )


if __name__ == "__main__":
    root, *others = SCRIPT[SEED]["decisions"]
    seed = dict(SCRIPT[SEED], decisions=[dict(root, options=[SPLIT]), *others])
    with (
        patch.object(tui, "Provider", Provider),
        patch.dict(RECORDS, {**SCRIPT, SEED: seed}),
    ):
        tui.run(run)
