"""Interrupt a recorded fork, resume the thread and choose one saved branch."""

from io import BytesIO
import json
from unittest.mock import patch

import terminal as tui
from harness import IntentProvider, RECORDS, turn
from long_project import compact, decision
from reconnect import saved
from stock_handoff import mentions_graph, wait_for_stock
from workspace import back_to_chat, context, focus_graph, graph


RULE = "Give each participant the same weight."
SEED = "Set up the evaluation. " + RULE
FORK = "Decide how to present the scores."
LOOK = "Which branches start here?"
CHART = "Plot one point per participant"
TABLE = "Publish a table of held-out scores"
WRITES = {
    SEED: dict(
        decisions=[
            decision("Split by participant"),
            decision("Measure participant accuracy"),
            decision("Keep predictions for audit", 1, links=[2]),
        ],
        intents=[dict(quote=RULE, nodes=[2])],
    ),
    FORK: dict(
        decisions=[
            decision(TABLE, 1),
            decision(CHART, 2, key=True),
            decision("Round values in the table to two decimals", 4),
        ]
    ),
    LOOK: dict(decisions=[], branch_cursor="current"),
}


class Provider(IntentProvider):
    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        request = json.loads(raw)
        if (
            request.get("tools")
            and not tui.waiting.is_set()
            and len(tui.requests) == 3
            and request["input"][-1].get("type")
            in ("function_call_output", "custom_tool_call_output")
        ):
            # Hold the model request immediately after the fork commits.
            Provider.pending = request
            tui.waiting.set()
            tui.hold.wait(20)
            return
        with patch.object(self, "rfile", BytesIO(raw)):
            return super().do_POST()


def run():
    tui.start()
    tui.send("/decisions on")
    graph()
    turn(SEED)
    (thread,) = (tui.home / "decisions").iterdir()
    tui.wait_for("Working · D02 + D03")
    focus_graph("Home")
    tui.choose("Work from here")
    tui.wait_for("Working · D01")
    tui.send(FORK)
    try:
        assert tui.waiting.wait(12), "Missing fork"
        result = tui.record_result(Provider.pending)
        assert [row["id"] for row in result["saved"]] == [4, 5, 6], result
        updated = (
            result["decision_context"]
            if tui.portable
            else tui.projection(Provider.pending)
        )
        assert updated["work"] == ["D05", "D06"], updated
        tui.wait_for("esc to interrupt")
        tui.key("Escape")
        tui.wait_for("interrupted")
    finally:
        tui.hold.set()
    assert saved(thread) == [1]
    compact()
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")
    tui.start("resume", thread.name)
    graph()
    tui.wait_for("Working · D01")
    first = context(turn(LOOK, "D01"))
    assert [r["id"] for r in first["choices"]] == ["D01"]
    page = tui.record_result()
    assert page["navigation_only"] and page["from_work"] == ["D01"], page
    assert page["branch_count"] == 3
    assert [r["id"] for r in page["branches"]] == ["D06", "D05", "D04"]
    assert page["branches"][1] == dict(id="D05", revision=1, key=True, decision=CHART)
    assert "decision_context" not in page and RULE not in str(page)
    assert saved(thread) == [1]
    focus_graph("Home")
    tui.choose("Branches from here", "D05")
    tui.wait_for("┏★ D05")
    back_to_chat()
    tui.wait_for("Next input · D05")
    assert saved(thread) == [1]
    packet = context(turn("Use the chart for the report.", "D05"))
    assert [r["id"] for r in packet["choices"]] == ["D05", "D02"], packet
    assert packet["user_intent"] == [
        dict(id="I01", revision=1, quote=RULE, nodes=["D02"])
    ]
    tui.wait_for("Working · D05")
    assert saved(thread) == [5]
    tui.send("/decisions off")
    wait_for_stock(thread)
    count = len(tui.requests)
    tui.send("Continue in chat.")
    tui.wait_for(f"Local response {count + 1}")
    assert not mentions_graph(tui.requests[-1]["tools"])
    tui.check_exit()
    print(
        "PASS  interrupted fork, compact, resume, browse, preview, select one branch and off"
    )


if __name__ == "__main__":
    with patch.object(tui, "Provider", Provider), patch.dict(RECORDS, WRITES):
        tui.run(run)
