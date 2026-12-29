"""Real Codex steering, editable queue and graph selection in an isolated tmux."""

import json
import sqlite3

import terminal as tui
from workspace import back_to_chat, context, focus_graph, reply


def pause_request(*work):
    tui.hold.clear()
    tui.waiting.clear()
    tui.send("wait-for-steer Initial report")
    assert tui.waiting.wait(5)
    assert context(tui.requests[-1])["work"] == list(work)
    focus_graph("Home")
    back_to_chat()
    tui.wait_for("Next input · D01")


def check_saved(thread, number, origin, *work, independent=False):
    with sqlite3.connect(thread / "board.sqlite3") as db:
        (raw,) = db.execute(
            "SELECT payload FROM events WHERE id=? ORDER BY seq DESC LIMIT 1", (number,)
        ).fetchone()
        row = json.loads(raw)
        assert row.get("derived_from") == [origin], row
        (nodes,) = db.execute("SELECT nodes FROM working").fetchone()
        assert json.loads(nodes) == list(work), nodes
        if not tui.portable:
            owners, targets = db.execute(
                "SELECT owners,targets FROM turn_sources ORDER BY rowid DESC LIMIT 1"
            ).fetchone()
            actual = set(map(int, json.loads(owners)))
            (first,) = db.execute(
                "SELECT owners FROM turn_sources ORDER BY rowid LIMIT 1"
            ).fetchone()
            basis = {"1": json.loads(first)["1"]}
            if independent:
                # The consumed steer started on D01. It supplied a version
                # for validation, but only D08 received the new answer.
                assert actual == set(work), owners
                assert json.loads(targets) == dict(
                    nodes={str(n): n for n in work},
                    evidence={str(n): basis for n in work},
                )
            else:
                # The queued follow-up received D08's earlier answer. Its
                # D01 input follows the answer without becoming an owner.
                assert actual == {origin, *work}, owners
                assert json.loads(targets) == dict(
                    nodes={str(n): n for n in (origin, *work)},
                    evidence={str(origin): basis},
                )


def steer():
    tui.start()
    # Turning on tracking after turn/started must still associate the first
    # local instruction with the already-running turn.
    tui.send("wait-for-steer Check the export")
    assert tui.waiting.wait(5)
    tui.send("/decisions on")
    tui.send("create-item")
    tui.wait_for("Messages to be submitted")
    tui.hold.set()
    reply(3, "create-item", tool=True)
    tui.wait_for("Working · D01")
    tui.send("graph-fixture")
    tui.wait_for("Working · D06 + D07")
    (thread,) = (tui.home / "decisions").iterdir()

    # Enter submits a steer. It can wait for a running tool. Moving the
    # cursor meanwhile must not change this request or the submitted steer.
    pause_request("D06", "D07")
    followup = "derived-fixture Separate followup"
    tui.send(followup)
    tui.wait_for("Messages to be submitted")
    focus_graph("End")
    back_to_chat()
    tui.wait_for("Next input · D07")
    assert "Working · D06 + D07" in tui.screen()
    assert len(tui.requests) == 6
    tui.hold.set()
    reply(8, followup, "D01", tool=True, after=("D08",))
    tui.wait_for("Working · D08")
    tui.wait_for("Next input · D07")
    check_saved(thread, 8, 1, 8, independent=True)
    text = "Use the newer preview"
    tui.send(text)
    reply(9, text, "D07")
    tui.wait_for("Working · D07")

    # Tab keeps the message editable inside Codex. Only when Codex sends
    # the queued message does the adapter see a turn/start and its preview.
    pause_request("D07")
    queued = "fork-work-fixture Create two deliverables"
    tui.type_text(queued)
    tui.key("Tab")
    tui.wait_for("Queued follow-up inputs")
    focus_graph("End")
    back_to_chat()
    tui.wait_for("Next input · D08")
    assert "Working · D07" in tui.screen()
    assert len(tui.requests) == 10
    tui.hold.set()
    reply(12, queued, "D08", tool=True, after=("D09", "D10"))
    tui.wait_for("Working · D09 + D10")
    check_saved(thread, 9, 8, 9, 10)
    check_saved(thread, 10, 8, 9, 10)

    # Several steers can reach the same model request. Preserve both user
    # messages in order, and select the last explicitly chosen path.
    pause_request("D09", "D10")
    first = "Check the header order"
    second = "Focus on the case aliases"
    tui.send(first)
    tui.wait_for("Messages to be submitted")
    focus_graph("End")
    back_to_chat()
    tui.wait_for("Next input · D10")
    tui.send(second)
    assert len(tui.requests) == 13
    tui.hold.set()
    reply(14, second, "D10")
    tui.wait_for("Working · D10")
    users = [
        item["content"][0]["text"]
        for item in tui.requests[-1]["input"]
        if item.get("role") == "user"
    ]
    assert users[-2:] == [first, second], users[-2:]
    tui.check_exit(inline="--no-alt-screen" in tui.opts)
    print("PASS  submitted steers, new preview, editable queue and decision origins")


if __name__ == "__main__":
    tui.run(steer)
