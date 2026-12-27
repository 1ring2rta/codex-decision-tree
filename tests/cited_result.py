"""A measurement changes after Main has saved two choices on the same path."""

import json
from unittest.mock import patch

import terminal as tui
from harness import IntentProvider, RECORDS, turn
from input_change import RULE, SCORE, SCRIPT, SEED
from long_project import compact, decision
from reconnect import REVIEW, saved
from return_result import assignment
from review_path import event_for
from stock_handoff import mentions_graph, wait_for_stock
from workspace import back_to_chat, context, focus_graph, graph

ASK = "Pick the axis from the measured score. " + RULE
REBIND = "Try to use the local result for the shared chart."
JOIN = "Add a new chart using this checkout's score and the other scale."
AXIS = "Center the chart at 93.79%."
FORMAT = "Use vector graphics for charts"
REPAIR = "Show the full percentage range"
WORK = ("D05", "D06")
WRITES = {
    **SCRIPT,
    ASK: dict(
        decisions=[
            decision(AXIS, 3, key=True, uses_results=[2]),
            decision(FORMAT, 3),
        ],
        intents=[dict(quote=RULE, nodes=[3])],
    ),
    "Review D05\n" + REVIEW: dict(decisions=[decision(REPAIR, 3, id=5, revision=2)]),
}


def inspect(prompt):
    data = context(turn(prompt, *WORK))
    assert data["user_intent"][0]["quote"] == RULE
    axis, style = data["choices"][:2]
    assert style["revision"] == 1 and style["decision"] == FORMAT
    assert "uses_results" not in style
    return data, axis


def switch_directory(thread, source):
    """The thread is shared. Result versions belong to the working directory."""
    elsewhere = tui.root / "second checkout"
    elsewhere.mkdir()
    (elsewhere / ".git").mkdir()
    with (tui.home / "config.toml").open("a") as config:
        config.write(f'\n[projects."{elsewhere}"]\ntrust_level = "trusted"\n')

    def resume(path):
        tui.check_exit()
        tui.tmux("kill-session", "-t", "test")
        tui.start("--cd", str(path), "resume", thread.name)
        graph()
        assert saved(thread) == [5, 6]

    resume(elsewhere)
    for prompt in ("Check the second directory.", "Check its local result."):
        data, axis = inspect(prompt)
        assert axis == dict(
            id="D05",
            revision=1,
            status="unavailable",
            reason="other_workspace",
            workspace_source=True,
        ), data
        assert "93.79%" not in str(data) and "review_cursor" not in data
        if "agent_results" in data:
            assert data["agent_results"][0]["text"] == "Local 88%."
        else:
            with patch.object(tui, "repo", elsewhere):
                assignment(thread, "D05", "--for", "D05", success=False)
                sent = tui.home / "second.json"
                sent.write_text(json.dumps(assignment(thread, "D02", "--for", "D02")))
                assert (
                    assignment(thread, "D02", "--attach", sent, text="Local 88%.")[
                        "status"
                    ]
                    == "attached"
                )
    assert "Local 88%." in str(data)
    with patch.dict(
        RECORDS,
        {
            REBIND: dict(
                decisions=[
                    decision("Write a local note", 6),
                    decision(
                        "Center the chart at 88%.",
                        3,
                        id=5,
                        revision=1,
                        uses_results=[2],
                    ),
                ]
            ),
            JOIN: dict(
                decisions=[
                    decision("Local scratch work", 6),
                    decision("Combine both scales", 5, 6, uses_results=[2]),
                ]
            ),
        },
    ):
        for prompt, message in (
            (REBIND, "original working directory"),
            (JOIN, "cannot depend on unavailable D05"),
        ):
            count = len(tui.requests)
            tui.send(prompt)
            tui.wait_for(f"Local response {count + 2}")
            assert message in tui.record_result()["error"]
    assert saved(thread) == [5, 6]
    print("Rejected the cross-directory join. D05 and D06 stayed selected.")
    resume(tui.repo)
    restored, axis = inspect("Check the original directory.")
    assert "workspace_source" not in axis
    assert restored["choices"] == source["choices"]
    assert restored["agent_results"] == source["agent_results"]
    assert "Local 88%." not in str(restored)


def start_report():
    tui.start()
    tui.send("/decisions on")
    graph()
    turn(SEED)
    tui.wait_for("Working · D03 + D04")
    (thread,) = (tui.home / "decisions").iterdir()
    return thread


def save_chart():
    focus_graph("Home")
    tui.wait_for("┏◇ D01")
    tui.choose("Explore project", "Next key decision")
    tui.wait_for("┏★ D03")
    back_to_chat()
    first = context(turn(ASK, "D03", after=WORK))
    assert first["agent_results"][0]["text"] == SCORE
    data, axis = inspect("Check the chart choices.")
    assert axis["uses_results"] == ["D02"] and axis["decision"] == AXIS
    assert "result_refs" not in str(data)
    return data


def repair(thread):
    def pending(prompt):
        data, axis = inspect(prompt)
        assert axis["revision"] == 2 and axis["status"] == "needs_review"
        assert axis["review_reason"] == "result_changed"
        assert any(r.get("result_status") == "withdrawn" for r in data["choices"])
        assert "93.79%" not in str(data) and "review_cursor" in data

    pending("Inspect the report after withdrawal.")
    compact()
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")
    tui.start("resume", thread.name)
    graph()
    pending("Inspect the report after restart.")
    assert saved(thread) == [5, 6]
    count = len(tui.requests)
    focus_graph("Home")
    for node in ("D03", "D05"):
        tui.choose("Explore project", "Next key decision")
        tui.wait_for("┏★ " + node)
    tui.choose("Review changes")
    tui.wait_for("The cited result changed")
    tui.wait_for("Continue review")
    tui.key("Enter")
    tui.wait_for(f"Local response {count + 2}", 20)
    event = event_for(tui.requests[count])
    assert event["input_change"] == dict(changed_results=[2])
    assert event["review"] == [dict(id=5, revision=2)]
    assert tui.record_result()["saved"] == [dict(id=5, revision=3)]
    final, axis = inspect("Use the revised chart.")
    assert axis["decision"] == REPAIR and "uses_results" not in axis
    assert "review_cursor" not in final and "93.79%" not in str(final)
    assert saved(thread) == [5, 6]
    tui.send("/decisions off")
    wait_for_stock(thread)
    count = len(tui.requests)
    tui.send("Continue in chat.")
    tui.wait_for(f"Local response {count + 1}")
    assert not mentions_graph(tui.requests[-1]["tools"])
    tui.check_exit()


def run():
    thread = start_report()
    sent = tui.home / "assignment.json"

    def packet():
        sent.write_text(json.dumps(assignment(thread, "D02", "--for", "D02")))
        return sent

    assert (
        assignment(thread, "D02", "--attach", packet(), text=SCORE)["status"]
        == "attached"
    )
    data = save_chart()
    switch_directory(thread, data)
    assert assignment(thread, "D02", "--detach", packet())["status"] == "detached"
    repair(thread)
    print("PASS  saved citations, selective review, compact, resume, repair and off")


if __name__ == "__main__":
    with patch.object(tui, "Provider", IntentProvider), patch.dict(RECORDS, WRITES):
        tui.run(run)
