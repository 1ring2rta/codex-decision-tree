"""Restore three reports' inputs when two reviews join across a restart."""

import sys
from unittest.mock import patch

import terminal as tui
from harness import IntentProvider, RECORDS, turn
from long_project import compact, decision
from reconnect import saved
from workspace import context, graph


RULE = "Give each participant the same total weight."
SEED = "Prepare three reports. " + RULE
METRIC = "Use macro F1 for the intervals."
SPLIT = "Hold out participants instead of windows."
NEXT = "Draft an updated sampling plan."
SCRIPT = {
    SEED: dict(
        decisions=[
            decision("Split by window"),
            decision("Score accuracy", 1),
            decision("Estimate confidence intervals", 2, 6),
            decision("Plot class balance", 1, 5),
            decision("Freeze the class map"),
            decision("Sample participants"),
            decision("Write the validation report", 1, 8),
            decision("Report fold sizes"),
        ],
        intents=[dict(quote=RULE, nodes=[6])],
    ),
    METRIC: dict(decisions=[decision("Score macro F1", 1, id=2, revision=1)]),
    SPLIT: dict(decisions=[decision("Split by participant", id=1, revision=1)]),
    NEXT: dict(decisions=[decision("Resample whole participants", 6)]),
}
for n in (2, 3, 4, 7):
    SCRIPT[f"Retire D{n:02d}."] = dict(
        decisions=[dict(id=n, revision=3 if n in (2, 3) else 2, review="retire")]
    )


def check_inputs(packet):
    assert packet["work"] == ["D06", "D01", "D05", "D08"], packet
    assert {r["id"] for r in packet["choices"]} == set(packet["work"])
    assert packet["user_intent"] == [
        dict(id="I01", revision=1, quote=RULE, nodes=["D06"])
    ]


def run(late, resume_with):
    inline = "--no-alt-screen" in tui.opts
    tui.start()
    tui.send("/decisions on")
    graph()
    turn(SEED)
    (thread,) = (tui.home / "decisions").iterdir()
    tui.wait_for("Working · D03 + D04 + D07")
    turn(METRIC)
    turn(SPLIT)
    turn("Retire D03.")
    tui.wait_for("Working · D04 + D07")
    assert "user_intent" not in context(turn("Retire D04."))
    tui.wait_for("Working · D07")
    if late:
        turn("Retire D07.")
        tui.wait_for("Working · D01 + D05 + D08")
    compact()
    tui.check_exit(inline=inline)
    assert saved(thread) == ([1, 5, 8] if late else [7])
    tui.tmux("kill-session", "-t", "test")
    if resume_with:
        tui.switch_installation(resume_with)
    tui.start("resume", thread.name)
    graph()
    before = context(turn("Retire D02."))
    assert before["work"] == (["D01", "D05", "D08"] if late else ["D07"])
    assert "user_intent" not in before, before
    if not late:
        assert saved(thread) == [7]
        assert "user_intent" not in context(turn("Retire D07."))
    if not tui.portable:
        check_inputs(tui.projection(tui.requests[-1]))
    tui.wait_for("Working · D06 + D01 + D05 + D08")
    assert saved(thread) == [6, 1, 5, 8], saved(thread)
    check_inputs(context(turn(NEXT)))
    tui.wait_for("Working · D09 + D01 + D05 + D08")
    turn("Check all reports.", "D09", "D01", "D05", "D08")
    tui.check_exit(inline=inline)
    assert saved(thread) == [9, 1, 5, 8]
    print("PASS  merged reviews recover three paths and the original sampling rule")


if __name__ == "__main__":
    late = "--late" in sys.argv
    if late:
        sys.argv.remove("--late")
    resume_with = tui.resume_executable()
    with patch.object(tui, "Provider", IntentProvider), patch.dict(RECORDS, SCRIPT):
        tui.run(lambda: run(late, resume_with))
