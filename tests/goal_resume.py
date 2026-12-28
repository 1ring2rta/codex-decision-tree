"""Real CLI goal restart with a private tmux session and a loopback provider."""

from contextlib import closing
import json
import sqlite3
import sys
import time
from unittest.mock import patch

import terminal as tui
from harness import CSV, PROJECT, RECORDS, IntentProvider
from workspace import back_to_chat, click, context, focus_graph, graph, reply


WORK = ["D06", "D07"]
SEED = "Start the export. " + PROJECT
ORDER = "Sort the tag index and schema by ID."
SCHEMA = "Sort the schema by name instead."
FIRST = dict(
    decisions=[tui.fixture],
    intents=[
        dict(quote=CSV, nodes=[1], source="history"),
        dict(quote=PROJECT, project=True),
    ],
)
EXPORT = dict(decisions=tui.graph_choices(), intents=[dict(quote=ORDER, nodes=[6, 7])])
AMEND = dict(decisions=[], intents=[dict(id=3, revision=1, quote=SCHEMA, nodes=[7])])


class ResumeProvider(IntentProvider):
    """Call the tool before ordinary chat can activate it after a restart."""

    calls = []

    def arguments(self, request):
        if self.calls:
            return self.calls.pop(0)
        return super().arguments(request)


def check_constraints(packet):
    assert packet["work"] == WORK
    assert sorted(packet["user_intent"], key=lambda row: row["id"]) == [
        dict(id="I01", revision=1, quote=CSV, nodes=["D01"]),
        dict(id="I02", revision=1, quote=PROJECT, project=True),
        dict(id="I03", revision=2, quote=ORDER, nodes=["D06"]),
        dict(id="I04", revision=1, quote=SCHEMA, nodes=["D07"]),
    ]


def goal_id(thread, status):
    with closing(
        sqlite3.connect(f"file:{tui.home}/goals_1.sqlite?mode=ro", uri=True)
    ) as db:
        (row,) = db.execute("SELECT thread_id, goal_id, status FROM thread_goals")
    assert row[0] == thread.name and row[2] == status, row
    return row[1]


def leave_paused(thread, goal):
    # The direct stock handoff can paint the picker before startup has
    # finished. Wait for the same settled frame as a fresh terminal launch.
    tui.wait_for("2. Leave paused")
    time.sleep(0.6)
    assert "Resume paused goal?" in tui.screen() and not tui.cursor()[2]
    tui.key("2")
    tui.wait_for("Goal paused (/goal resume)")
    assert goal_id(thread, "paused") == goal


def pause_and_finish(thread, number, choices):
    # The provider holds the continuation so the pause cannot race its reply.
    assert tui.waiting.wait(12), "No goal continuation"
    assert len(tui.requests) == number
    goal = goal_id(thread, "active")
    request = tui.requests[-1]
    assert "Continue working toward the active thread goal" in json.dumps(
        request["input"]
    )
    if not tui.portable:
        packet = tui.projection(request)
        check_constraints(packet)
        assert [item["id"] for item in packet["choices"]] == choices
    tui.send("/goal pause")
    tui.wait_for("Goal paused (/goal resume)")
    assert goal_id(thread, "paused") == goal
    tui.hold.set()
    tui.wait_for(f"Local response {number}")
    return goal


def goal_resume(resume_with=None):
    tui.start()
    # Recover a historical constraint and a project rule. Split a third
    # rule between two branches before pausing and resuming the goal.
    tui.send(CSV)
    tui.wait_for("Local response 1")
    assert not tui.active(tui.requests[-1])
    tui.send("/decisions on")
    graph()
    tui.send(SEED)
    reply(3, SEED, tool=True)
    assert "saved_intents" in tui.record_result()
    tui.send(ORDER)
    reply(5, ORDER, "D01", tool=True, after=WORK)
    tui.wait_for("Working · D06 + D07")
    tui.send(SCHEMA)
    reply(7, SCHEMA, *WORK, tool=True)
    assert tui.record_result()["saved_intents"] == [
        dict(id=4, revision=1, retained=dict(id=3, revision=2, nodes=[6]))
    ]
    # Portable mode adds the work selection on ordinary chat requests.
    tui.send("Check the export")
    choices = reply(8, "Check the export", *WORK)
    check_constraints(context(tui.requests[-1]))
    assert set(choices) == {f"D{n:02}" for n in range(1, 8)}
    (thread,) = (tui.home / "decisions").iterdir()
    # A local preview is reserved for the next ordinary input. Neither
    # creating a goal nor an automatic continuation should consume it.
    focus_graph("Home")
    back_to_chat()
    tui.wait_for("Next input · D01")
    tui.send("/goal native-goal-probe")
    goal = pause_and_finish(thread, 10, choices)
    tui.wait_for("Working · D06 + D07")
    tui.wait_for("Next input · D01")
    tui.check_exit()
    receipt = tui.tmux("capture-pane", "-p", "-J", "-t", "test")
    assert "Disconnected. No turn is running." in receipt
    assert f"resume {thread.name}" in receipt
    tui.tmux("kill-session", "-t", "test")

    if resume_with:
        tui.switch_installation(resume_with)
    tui.start("resume", thread.name)
    graph()
    tui.wait_for("Working · D06 + D07")
    # Leave the goal paused so Enter submits a literal slash command instead
    # of accepting the default action in the native resume picker.
    leave_paused(thread, goal)
    assert len(tui.requests) == 10
    # Resume directly, without sending a normal turn/start first.
    ResumeProvider.calls = [dict(decisions=[])]
    tui.hold.clear()
    tui.waiting.clear()
    tui.send("/goal resume")
    assert pause_and_finish(thread, 12, choices) == goal
    assert len(tui.record_result()["records"]) == 7
    tui.send("Check the export again")
    assert reply(13, "Check the export again", *WORK) == choices
    check_constraints(context(tui.requests[-1]))
    # A portable goal has no fresh selection. It can still record an explicit
    # dependency without inheriting the previous Working cards or the preview.
    focus_graph()
    click("D07")
    tui.wait_for("┏◇ D07")
    back_to_chat()
    tui.wait_for("Next input · D07")
    extra = dict(
        tui.fixture, decision="Keep unmatched rows in an appendix", depends_on=[2]
    )
    ResumeProvider.calls = [
        dict(decisions=[extra]) if tui.portable else dict(decisions=[], after_id=6)
    ]
    tui.hold.clear()
    tui.waiting.clear()
    tui.type_text("/goal resume")
    _, y, visible = tui.cursor()
    assert visible and tui.screen().splitlines()[y].strip() == "› /goal resume"
    tui.key("Enter")
    assert pause_and_finish(thread, 15, choices) == goal
    if tui.portable:
        assert tui.record_result()["saved"] == [dict(id=8, revision=1)]
        with closing(sqlite3.connect(thread / "board.sqlite3")) as db:
            (raw,) = db.execute("SELECT payload FROM events WHERE id=8").fetchone()
            row = json.loads(raw)
            assert row["value"]["depends_on"] == [2] and not row.get("derived_from")
    else:
        assert len(tui.record_result()["records"]) == 1
    tui.wait_for("Working · D06 + D07")
    tui.wait_for("Next input · D07")
    tui.send("Inspect the schema")
    assert reply(16, "Inspect the schema", "D07") == ["D07"]
    latest = context(tui.requests[-1])
    assert sorted(latest["user_intent"], key=lambda row: row["id"]) == [
        dict(id="I02", revision=1, quote=PROJECT, project=True),
        dict(id="I04", revision=1, quote=SCHEMA, nodes=["D07"]),
    ]
    tui.wait_for("Working · D07")
    tui.check_exit()
    (rollout,) = (tui.home / "sessions").rglob("*.jsonl")
    assert thread.name in rollout.name
    for line in rollout.read_text().splitlines():
        event = json.loads(line)
        if event["type"] == "event_msg":
            assert event["payload"]["type"] != "turn_aborted"
    print(
        "PASS  same goal and thread after Ctrl+D, direct tool access, shared and revised branch constraints, pending previews across /goal resume, no aborted turns"
    )


if __name__ == "__main__":
    if "--compose" not in sys.argv:
        raise SystemExit(
            "Usage: python3 tests/goal_resume.py bin/codex --compose [--portable | --resume-with OTHER_CLI]"
        )
    resume_with = tui.resume_executable()
    if resume_with and "--portable" in sys.argv:
        raise SystemExit("Both installations need native composition for this test.")
    with patch.object(tui, "Provider", ResumeProvider), patch.dict(
        RECORDS, {SEED: FIRST, ORDER: EXPORT, SCHEMA: AMEND}
    ):
        tui.run(lambda: goal_resume(resume_with))
