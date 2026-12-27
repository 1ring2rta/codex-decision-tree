"""Recover a shared rule one report at a time across a real CLI restart."""

from contextlib import closing
import sqlite3
from unittest.mock import patch

import terminal as tui
from harness import IntentProvider, RECORDS, turn
from long_project import compact, decision
from reconnect import saved
from workspace import back_to_chat, context, focus_graph, graph


RULE = "Count each participant once in each report."
SEED = "Prepare validation and test reports. " + RULE
CHECK = "Restore the weighting rule on this report."
SCRIPT = {
    SEED: dict(
        decisions=[
            decision("Report validation intervals", 2),
            decision("Use a window metric", 3, links=[4]),
            decision("Random validation split"),
            decision("Publish a data dictionary"),
            decision("Random test split"),
            decision("Score individual windows", 5),
            decision("Report test intervals", 6),
        ],
        intents=[dict(quote=RULE, nodes=[2, 6])],
    )
}


class Provider(IntentProvider):
    def arguments(self, request):
        last = request["input"][-1]
        if last.get("role") == "user" and last["content"][0]["text"] == CHECK:
            return dict(
                decisions=[], recovery_cursor=context(request)["recovery_cursor"]
            )
        if last.get("type") in ("function_call_output", "custom_tool_call_output"):
            page = tui.record_result(request)
            if ticket := page.get("restore_cursor"):
                (item,) = page["recoverable"]
                report = 1 if 1 in item["candidates"] else 7
                return dict(
                    decisions=[],
                    restore_cursor=ticket,
                    intents=[
                        dict(id=item["id"], revision=item["revision"], nodes=[report])
                    ],
                )
        return super().arguments(request)


def drop(name, plan, metric, report):
    edit = f"Split {name} by household."
    withdraw = f"Drop window weighting in {name} and keep its report."
    RECORDS[edit] = dict(
        decisions=[decision(f"Hold out households for {name}", id=plan, revision=1)]
    )
    RECORDS[withdraw] = dict(
        decisions=[
            dict(id=metric, revision=2, review="retire"),
            dict(id=report, revision=2, review="keep", depends_on=[plan]),
        ]
    )
    turn(edit)
    turn(withdraw)


def evidence(thread):
    with closing(sqlite3.connect(thread / "board.sqlite3")) as db:
        return db.execute(
            "SELECT turn,quote,revision,nodes FROM intents WHERE quote IS NOT NULL ORDER BY id"
        ).fetchall()


def restore(report, plan, revision, expected):
    count = len(tui.requests)
    tui.send(CHECK)
    tui.wait_for(f"Local response {count+3}", 15)
    before, read, write = tui.requests[count:]
    packet = context(before)
    node = f"D{report:02}"
    assert packet["work"] == [node]
    assert packet["recoverable_count"] == 1 and "user_intent" not in packet
    assert {r["id"] for r in packet["choices"]} == {node, f"D{plan:02}"}
    page = tui.record_result(read)
    (item,) = page["recoverable"]
    assert set(item.pop("candidates")) == {report, plan}, item
    assert item == dict(id=1, revision=revision, previous_quote=RULE), item
    assert tui.record_result(write)["saved_intents"] == [expected]
    current = context(turn(f"Finish report {report}.", node))
    assert "recovery_cursor" not in current
    assert current["user_intent"] == [
        dict(
            id=f"I{expected['id']:02}",
            revision=expected["revision"],
            quote=RULE,
            nodes=[node],
        )
    ]
    if not tui.portable:
        assert context(write)["user_intent"] == current["user_intent"]


def run(resume_with=None):
    inline = "--no-alt-screen" in tui.opts
    tui.start()
    tui.send("/decisions on")
    graph()
    turn(SEED)
    (thread,) = (tui.home / "decisions").iterdir()
    origin = evidence(thread)[0][0]
    drop("validation", 3, 2, 1)
    drop("test", 5, 6, 7)
    focus_graph("Home")
    tui.choose("Work from here")
    tui.wait_for("Working · D01")
    count = len(tui.requests)
    focus_graph()
    tui.choose("Review from D05")
    tui.wait_for(RULE)
    tui.wait_for("D02  →  D01  D03")
    tui.wait_for("D06  →  D05  D07")
    tui.key("Escape")
    tui.wait_for("↑↓←→ Move")
    back_to_chat()
    assert len(tui.requests) == count and saved(thread) == [1]
    assert evidence(thread) == [(origin, RULE, 1, "[2, 6]")]
    restore(1, 3, 1, dict(id=2, revision=1, pending=True))
    assert evidence(thread) == [(origin, RULE, 2, "[6]"), (origin, RULE, 1, "[1]")]
    compact()
    tui.check_exit(inline=inline)
    tui.tmux("kill-session", "-t", "test")
    if resume_with:
        tui.switch_installation(resume_with)
    tui.start("resume", thread.name)
    graph()
    tui.wait_for("Working · D01")
    focus_graph("End")
    tui.choose("Work from here")
    tui.wait_for("Working · D07")
    restore(7, 5, 2, dict(id=1, revision=3))
    assert evidence(thread) == [(origin, RULE, 3, "[7]"), (origin, RULE, 1, "[1]")]
    assert saved(thread) == [7]
    tui.check_exit(inline=inline)
    print(
        "PASS  both reports recover one original quotation across compaction and resume"
    )


if __name__ == "__main__":
    resume_with = tui.resume_executable()
    with patch.object(tui, "Provider", Provider), patch.dict(RECORDS, SCRIPT):
        tui.run(lambda: run(resume_with))
