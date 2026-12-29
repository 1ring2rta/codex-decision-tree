"""Amend one metric and inspect both branches of real Codex requests."""

from contextlib import closing
import json
import sqlite3
from unittest.mock import patch

import terminal as tui
from harness import IntentProvider, RECORDS, messages, turn
from long_project import compact, decision
from workspace import back_to_chat, context, focus_graph, graph


SCORE = "Report participant-macro F1."
PRIVATE = "Keep raw recordings local."
INTERVALS = "Include 95% intervals."
SETUP = f"Prepare validation and test reports. {PRIVATE} {INTERVALS}"
VALIDATION = "For validation only, report window-level F1."
RELEASE = "Drop the intervals on the validation report."
SUGGESTION = "Show validation highlights only."
EDIT = SUGGESTION + " " + RELEASE
UPDATED = "Show validation highlights"
APPEND = " Check both reports again."
REPLAY = "Edit D01\n" + EDIT + APPEND
REPEAT = "Keep the existing scoring rule. " + VALIDATION
DROP = "Drop the validation-only scoring rule."
GLOBAL = "Add window-level F1 as a secondary metric on every report."
EXPAND = DROP + " " + GLOBAL
RESPONSES = {
    SETUP: dict(
        decisions=[
            decision("Export a validation table", options=[SUGGESTION]),
            decision("Export a test table"),
            decision("Publish both tables in one report", 1, 2),
        ],
        intents=[
            dict(quote=SCORE, source="history", nodes=[1, 2]),
            dict(quote=PRIVATE, project=True),
            dict(quote=INTERVALS, nodes=[1, 2]),
        ],
    ),
    VALIDATION: dict(
        decisions=[],
        intents=[
            dict(id=1, revision=1, quote=VALIDATION, nodes=[1]),
        ],
    ),
    "Edit D01\n" + EDIT: dict(
        decisions=[
            dict(id=1, revision=2, decision=UPDATED),
            dict(id=3, revision=2, review="keep"),
        ],
        intents=[
            dict(id=3, revision=1, retire=True, nodes=[1], release_quote=RELEASE),
        ],
    ),
    REPLAY: dict(decisions=[], intents=[dict(quote=SUGGESTION, project=True)]),
    SUGGESTION: dict(decisions=[], intents=[dict(quote=SUGGESTION, project=True)]),
    REPEAT: dict(
        decisions=[], intents=[dict(id=4, revision=1, quote=VALIDATION, project=True)]
    ),
    EXPAND: dict(
        decisions=[],
        intents=[
            dict(id=4, revision=1, retire=True, release_quote=DROP),
            dict(quote=GLOBAL, project=True),
        ],
    ),
}


class Provider(IntentProvider):
    def arguments(self, request):
        last = request["input"][-1]
        if last.get("type") in ("function_call_output", "custom_tool_call_output"):
            prompt = messages(request, "user")[-1]
            error = tui.record_result(request).get("error", "")
            if prompt == REPEAT:
                if "direct targets" in error and "node scope" not in error:
                    return dict(
                        decisions=[], intents=[dict(quote=VALIDATION, project=True)]
                    )
                if "node scope" in error:
                    return dict(
                        decisions=[],
                        intents=[dict(quote="report window-level F1", project=True)],
                    )
                if "independent" in error:
                    return dict(
                        decisions=[],
                        intents=[
                            dict(id=4, revision=1, retire=True, release_quote="F1")
                        ],
                    )
                return None
            if prompt == REPLAY:
                return None
            edit = RESPONSES["Edit D01\n" + EDIT]
            if "exact consecutive" in error:
                # Appending text to a suggestion is no proof of withdrawal.
                bare = dict(edit["intents"][0])
                del bare["release_quote"]
                return dict(edit, intents=[bare])
            if "requires release_quote" in error:
                return edit
        args = super().arguments(request)
        if args is RESPONSES["Edit D01\n" + EDIT]:
            # Try saving the picked text first. Only the user's appended
            # withdrawal can be quoted, and the whole batch must be retriable.
            return dict(args, intents=[dict(quote=SUGGESTION, project=True)])
        return args


def select(*keys):
    focus_graph(*keys)
    back_to_chat()


def scopes(req, expected):
    items = context(req)["user_intent"]
    actual = {item["quote"]: item.get("nodes") for item in items}
    assert actual == {PRIVATE: None, **expected} and len(items) == len(actual), items


def replay_edit():
    # Recall the graph edit into the native composer and append a note.
    tui.wait_for("Ask Codex to do anything")
    tui.key("Escape")
    tui.key("Escape")
    tui.wait_for("Browsing transcript")
    tui.key("Left", "Left", "Enter")
    tui.wait_for("Conversation reverted to this point", 20)
    tui.wait_for("› Edit D01")
    count = len(tui.requests)
    tui.key("C-e")
    tui.send(APPEND)
    tui.wait_for(f"Local response {count + 2}")
    assert messages(tui.requests[count], "user")[-1] == REPLAY
    developer = messages(tui.requests[count], "developer")
    assert sum("Decision tracking is ON" in s for s in developer) == 1
    (replay,) = [s for s in developer if "Do not quote this message" in s]
    assert "Decision tracking is ON" not in replay
    assert not any("typed_ranges" in s for s in developer)
    assert "exact consecutive" in tui.record_result()["error"]

    # The withdrawal was rewound. Neither the old choice nor the new note
    # gives the replay permission to change the restored rules.
    select("End")
    restored = {VALIDATION: ["D01"], SCORE: ["D02"], INTERVALS: ["D01", "D02"]}
    scopes(turn("Inspect both reports again.", "D03"), restored)
    turn(SUGGESTION, "D03")
    scopes(turn("Confirm the report rules.", "D03"), {**restored, SUGGESTION: None})


def check_project_scope():
    select("Home")
    count = len(tui.requests)
    tui.send(REPEAT)
    tui.wait_for(f"Local response {count + 5}")
    assert "direct targets" in tui.record_result(tui.requests[count + 1])["error"]
    assert "node scope" in tui.record_result(tui.requests[count + 2])["error"]
    assert "independent" in tui.record_result(tui.requests[count + 3])["error"]
    assert "previous rule" in tui.record_result()["error"]
    select("Home", "Down")
    test = {SCORE: ["D02"], INTERVALS: ["D01", "D02"], SUGGESTION: None}
    scopes(turn("Verify test scoring.", "D02"), test)

    select("Home")
    turn(EXPAND, "D01")
    assert tui.record_result()["saved_intents"] == [
        dict(id=4, revision=2),
        dict(id=6, revision=1),
    ]
    select("Home", "Down")
    request = turn("Read the new test metrics.", "D02")
    scopes(request, {**test, GLOBAL: None})
    assert "released_intent" not in context(request)
    select("Home")
    validation = turn("Read the new validation metrics.", "D01")
    scopes(validation, {INTERVALS: ["D01", "D02"], SUGGESTION: None, GLOBAL: None})
    assert context(validation)["released_intent"] == dict(
        id="I04", nodes=["D01"], release_quote=DROP
    )


def branch_intent():
    tui.start()
    tui.send(SCORE)
    tui.wait_for("Local response 1")
    tui.send("/decisions on")
    graph()
    turn(SETUP)
    tui.wait_for("Working · D03")
    (thread,) = (tui.home / "decisions").iterdir()
    with closing(sqlite3.connect(thread / "board.sqlite3")) as db:
        original = dict(db.execute("SELECT id,turn FROM intents"))
    assert original[1] != original[2] == original[3]
    select("Home", "Down")
    test = turn("Inspect test scores.", "D02")
    both = ["D01", "D02"]
    scopes(test, {SCORE: both, INTERVALS: both})
    steady = f"Local response {len(tui.requests)}"
    select("Home")
    turn("Inspect validation scores.", "D01")
    previous = f"Local response {len(tui.requests)}"
    select("End")
    turn("Compare the two tables.", "D03")
    old_merge = f"Local response {len(tui.requests)}"

    select("Home")
    turn(VALIDATION, "D01")
    assert tui.record_result()["saved_intents"] == [
        dict(id=4, revision=1, retained=dict(id=1, revision=2, nodes=[2])),
    ]
    if not tui.portable:
        scopes(tui.requests[-1], {VALIDATION: ["D01"], INTERVALS: both})
    select("End")
    merged = turn("Regenerate the combined report.", "D03")
    scopes(merged, {SCORE: ["D02"], VALIDATION: ["D01"], INTERVALS: both})
    tui.wait_for("D01  For validation only")
    tui.wait_for("D02  " + SCORE)
    tui.wait_for("D01+D02  " + INTERVALS)
    replies = messages(merged, "assistant")
    assert steady in replies
    assert (previous in replies) == tui.portable
    assert (old_merge in replies) == tui.portable
    assert all(text in messages(merged, "user") for text in (SCORE, SETUP, VALIDATION))
    compact()
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")
    tui.start("resume", thread.name)
    tui.wait_for("Working · D03")
    select("Home", "Down")
    test = turn("Resume the test report.", "D02")
    scopes(test, {SCORE: ["D02"], INTERVALS: both})
    if not tui.portable:
        replies = context(test)["prior_replies"]
        recalled = [r["text"] for r in replies]
        assert all(r["nodes"] == ["D02"] for r in replies), replies
        assert (
            steady in recalled
            and previous not in recalled
            and old_merge not in recalled
        ), recalled
    focus_graph("Home")
    tui.choose("Edit decision", SUGGESTION)
    tui.wait_for("> D01 Export a validation table")
    count = len(tui.requests)
    tui.send(" " + RELEASE)
    tui.wait_for("Downstream review · 1")
    assert len(tui.requests) == count
    tui.key("Enter")
    tui.wait_for(f"Local response {count + 4}")
    tui.wait_for("Working · D02")
    request = tui.requests[count]
    developer = messages(request, "developer")
    assert sum("Decision tracking is ON" in s for s in developer) == 1
    (repair,) = [s for s in developer if "typed_ranges" in s]
    assert "Decision tracking is ON" not in repair and EDIT not in repair
    assert not any("Do not quote this message" in s for s in developer)
    assert "exact consecutive" in tui.record_result(tui.requests[count + 1])["error"]
    assert (
        "requires release_quote" in tui.record_result(tui.requests[count + 2])["error"]
    )
    event = next(
        json.loads(item["output"])
        for item in reversed(request["input"])
        if item.get("name") == "decision_event"
    )
    assert event["review"] == [dict(id=3, revision=2)], event
    assert event["edit_source"] == "edited_suggestion"
    assert event["typed_ranges"] == [[len(SUGGESTION), len(EDIT)]]
    scopes(request, {VALIDATION: ["D01"], INTERVALS: both})
    assert tui.record_result()["saved_intents"] == [dict(id=3, revision=2, nodes=[2])]
    if not tui.portable:
        scopes(tui.requests[-1], {VALIDATION: ["D01"]})
    select("Home")
    scopes(turn("Check the validation output.", "D01"), {VALIDATION: ["D01"]})
    select("End")
    scopes(
        turn("Check both reports.", "D03"),
        {
            VALIDATION: ["D01"],
            SCORE: ["D02"],
            INTERVALS: ["D02"],
        },
    )
    tui.wait_for("D02  " + INTERVALS)
    assert "D01+D02  " + INTERVALS not in tui.screen()
    count = len(tui.requests)
    focus_graph("End")
    tui.choose("Explore project", "View details")
    tui.wait_for("User rule  I03 · D02", also=("Withdrawn  I03 · D01", RELEASE))
    context_view = tui.screen().split("Esc Back")[0]
    assert context_view.count(INTERVALS) == 1 and context_view.count(RELEASE) == 1
    tui.key("Escape")
    tui.wait_for("Esc Chat")
    back_to_chat()
    assert len(tui.requests) == count
    with closing(sqlite3.connect(thread / "board.sqlite3")) as db:
        current = dict(db.execute("SELECT id,turn FROM intents"))
        assert current.pop(4) not in original.values()
        assert current == original
        assert db.execute("SELECT COUNT(*) FROM events WHERE id=2").fetchone() == (1,)
        rows = {
            n: json.loads(row)
            for n, row in db.execute("SELECT id,payload FROM events ORDER BY seq")
        }
        assert rows[1]["value"]["decision"] == UPDATED
        assert rows[1]["edit_source"] == "edited_suggestion"
        assert not rows[3].get("needs_review")
        assert set(rows) == {1, 2, 3}
    replay_edit()
    check_project_scope()
    tui.check_exit()
    print(
        "PASS  branch-specific replacement and release, joined context, evidence, compaction, resume and replay"
    )


if __name__ == "__main__":
    with patch.object(tui, "Provider", Provider), patch.dict(RECORDS, RESPONSES):
        tui.run(branch_intent)
