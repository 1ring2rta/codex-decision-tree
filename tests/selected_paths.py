"""Edit two outputs together, resume their review and leave a third branch alone."""

import json
import sys
from unittest.mock import patch

import implementation as project
import terminal as tui
from focused_review import keep
from harness import IntentProvider, RECORDS, messages, turn
from long_project import decision
from reconnect import saved
from review_path import event_for
from stock_handoff import mentions_graph, wait_for_stock
from workspace import click, context, focus_graph, graph


SHARED = "Use one validation split for both reports."
LATER = "Export just the monthly totals."
SEED = f"Build the validation reports. {SHARED} {LATER}"
EDIT = "Hold out complete sites"
OUTPUTS = "/decision D04+D06"
WORK = ["D04", "D06", "D01"]
SEPARATE = "Export the monthly baseline"
INDEPENDENT = "Use a separate release checklist"
PLAN = dict(
    decisions=[
        decision("Split by sample", key=True),
        decision("Make seven folds", 1),
        decision("Average the held-out scores", 2),
        decision("Publish accuracy", 3),
        decision("Count sites in multiple folds", 2),
        decision("Publish the overlap check", 5),
        decision(SEPARATE, 1),
        decision(INDEPENDENT),
    ],
    intents=[dict(quote=SHARED, nodes=[4, 6]), dict(quote=LATER, nodes=[7])],
)


class Provider(IntentProvider):
    def arguments(self, request):
        last = request["input"][-1]
        if last.get("role") == "user":
            text = last["content"][0]["text"]
            if text == "Edit D01\n" + EDIT or text.startswith("Review D01\n"):
                return dict(decisions=[], review_cursor="current")
        elif last.get("type") in ("function_call_output", "custom_tool_call_output"):
            result = tui.record_result(request)
            if result.get("open_reviews"):
                (opened,) = result["open_reviews"]
                return dict(decisions=[], review_id=opened["review_id"])
            if result.get("records"):
                return dict(decisions=keep(3, 7))
            if "review path" in result.get("error", ""):
                if event_for(request)["action"] == "edit":
                    return dict(
                        decisions=[
                            dict(id=1, revision=2, decision=EDIT),
                            *keep(2, 3, 4),
                        ]
                    )
                return dict(decisions=keep(5, 6))
        return super().arguments(request)


def check_turn(start, *, edit):
    tui.wait_for(f"Local response {start+5}", 25)
    first, *rest = tui.requests[start:]
    opened, records, refused, saved_items = map(tui.record_result, rest)
    event, plan = event_for(first), context(first)
    developer = messages(first, "developer")
    assert sum("Decision tracking is ON" in s for s in developer) == 1
    # Both actions use the same instructions. Only the event identifies the
    # targets and tells Main which target became read-only after the restart.
    (repair,) = [s for s in developer if "read_only_targets" in s]
    assert "review_targets" in repair and "Decision tracking is ON" not in repair
    assert all(value not in repair for value in ("D01", "D04", "D06", EDIT))
    continuity = next(
        json.loads(item["output"])
        for item in reversed(first["input"])
        if item.get("name") == "decision_continuity"
    )
    assert plan["work"] == WORK
    assert plan["user_intent"] == continuity["user_intent"]
    assert plan["user_intent"][0]["nodes"] == WORK[:2]
    assert event["action"] == ("edit" if edit else "review")
    assert event["outside_count"] == 1
    assert [r["id"] for r in event["review"]] == ([4, 6, 3, 5, 2] if edit else [6, 5])
    (item,) = opened["open_reviews"]
    assert item["review_id"] == event["review_id"]
    if not edit:
        split = next(row for row in plan["choices"] if row["id"] == "D01")
        for source in (event, item, split):
            assert source["edit"] == "as_submitted" and source["decision"] == EDIT
            assert "aligned" not in source
    for row in (event, item):
        assert row["review_targets"] == [4, 6]
        assert row.get("read_only_targets", []) == ([] if edit else [4])
    assert [r["id"] for r in records["records"]] == (
        [1, 2, 3, 4, 5, 6] if edit else [5, 6]
    )
    assert "review path" in refused["error"]
    assert [r["id"] for r in saved_items["saved"]] == ([1, 2, 3, 4] if edit else [5, 6])
    evidence = str((event, plan, continuity, opened, records, saved_items))
    assert SHARED in evidence and SEPARATE not in evidence and LATER not in evidence
    assert INDEPENDENT not in evidence
    return item["review_id"]


def run(*, working=False):
    tui.start()
    tui.send("/decisions on")
    graph()
    turn(SEED)
    (thread,) = (tui.home / "decisions").iterdir()
    focus_graph(command=OUTPUTS if working else "/decision D07")
    tui.choose("Work from 2 cards" if working else "Work from here")
    work = "D04 + D06" if working else "D07"
    position = [4, 6] if working else [7]
    command = "/decision" if working else OUTPUTS
    tui.wait_for("Working · " + work)
    start = len(tui.requests)
    if working:
        focus_graph(command=command)
        tui.choose("Edit a shared input", "D01")
    else:
        # The first card in the preview does not use this input.
        focus_graph(command="/decision D08+D04+D06")
        click("Preview")
        click("↳ D01")
        tui.wait_for("Enter Edit D01", also=("Review D04 + D06",))
        tui.key("Enter")
        tui.wait_for("Review paths to D04 + D06")
        tui.key("Escape")
        tui.wait_for("Enter Edit D01", also=("D08 + D04 + D06",))
        tui.key("Enter")
    tui.wait_for("Review paths to D04 + D06")
    tui.send(EDIT)
    tui.wait_for("5 to review · 1 left for later")
    assert SEPARATE not in tui.screen() and saved(thread) == position
    tui.key("Escape")
    tui.wait_for("Enter review impact")
    assert len(tui.requests) == start
    tui.key("Enter")
    tui.wait_for("5 to review · 1 left for later")
    tui.key("Enter")
    receipt = check_turn(start, edit=True)
    project.restart(thread, work=work)
    assert saved(thread) == position
    start = len(tui.requests)
    focus_graph(command=command)
    tui.choose("Zoom out")
    tui.wait_for("2 to review · 1 for later")
    click("2 to review ·")
    tui.wait_for("2 to review · 1 left for later")
    assert len(tui.requests) == start and saved(thread) == position
    tui.key("Escape")
    tui.wait_for("2 to review · 1 for later")
    if working:
        click("2 to review ·")
    else:
        tui.choose("Review selected paths")
    tui.wait_for("D04   Read-only")
    tui.wait_for("2 to review · 1 left for later")
    assert SEPARATE not in tui.screen() and len(tui.requests) == start
    tui.key("Enter")
    assert check_turn(start, edit=False) == receipt
    tui.wait_for("Working · " + work)
    assert saved(thread) == position
    if working:
        assert "Next input" not in tui.screen()
        focus_graph(command="/decision D07")
        tui.choose("Work from here")
        tui.wait_for("Working · D07")
    other = context(turn("Continue the export.", "D07"))
    assert other["choices"][0]["review_from"] == "D01"
    assert (
        next(row for row in other["choices"] if row["id"] == "D01")["edit"]
        == "as_submitted"
    )
    assert LATER in str(other) and SHARED not in str(other)
    tui.send("/decisions off")
    wait_for_stock(thread)
    assert not mentions_graph(project.send("Continue in this thread.")["tools"])
    tui.check_exit()
    print("PASS  joined paths, one change, read-only output, pending sibling and stock")


if __name__ == "__main__":
    working = "--working" in sys.argv
    if working:
        sys.argv.remove("--working")
    with patch.object(tui, "Provider", Provider), patch.dict(RECORDS, {SEED: PLAN}):
        tui.run(lambda: run(working=working))
