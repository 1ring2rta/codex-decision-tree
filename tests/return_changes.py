"""Open the exact inputs that changed while two workers were running."""

import json
from unittest.mock import patch

import terminal as tui
from harness import IntentProvider, RECORDS, turn
from long_project import compact
from reconnect import saved
from return_order import METRIC, POLICY, SETUP, WORK, WRITES
from return_result import handoff
from stock_handoff import mentions_graph, wait_for_stock
from workspace import context, graph

RULE = "Round the participant mean and the comparison to two decimal places."


def run():
    # --at is a standalone command. Keep the test catalog in the private home.
    config = tui.home / "config.toml"
    catalog = tui.home / "models.json"
    features = "features.code_mode_only=true\n" if "code_mode_only" in tui.opts else ""
    config.write_text(
        f'model_catalog_json="{catalog}"\nfeatures.goals=true\n'
        + features
        + config.read_text()
    )
    tui.opts.clear()
    tui.start(reopen=True)
    graph()
    turn(SETUP)
    tui.wait_for("Working · D05 + D06")
    (thread,) = (tui.home / "decisions").iterdir()
    plan = thread.name + "/D05+D06"
    audit = handoff(plan, "--for", "D06")

    def issue(node, filename):
        packet = tui.home / filename
        packet.write_text(json.dumps(handoff(thread.name + "/" + node, "--for", node)))
        return packet

    def accept(node, text):
        packet = issue(node, "metric.json")
        target = thread.name + "/" + node
        assert handoff(target, "--attach", packet, text=text)["status"] == "attached"

    def open_changes(receipt, *ids):
        assert receipt["status"] == "changed" and receipt["work"] == ["D05"]
        assert receipt["preview_at"] == thread.name + "/" + "+".join(ids)
        assert all(
            value not in str(receipt)
            for value in (METRIC, POLICY, RULE, "Target", "D06")
        )
        count = len(tui.requests)
        tui.check_exit()
        tui.tmux("kill-session", "-t", "test")
        tui.start("--at", receipt["preview_at"], reopen=True)
        graph()
        tui.wait_for("Next input · " + " + ".join(ids))
        assert saved(thread) == [5, 6] and len(tui.requests) == count

    accept("D02", "Participant mean 93.79%")
    accept("D03", "Target 90%")
    original = issue("D05", "original.json")
    accept("D03", "Target 94%")
    score = handoff(plan, "--check", original, status=1)
    assert score["changes"][0] == dict(field="agent_results", owners=["D03"])
    assert score["changes"][-1]["owners"] == ["D03", "D04", "D05"]
    current = issue("D05", "updated.json")
    turn(RULE, *WORK)
    constraints = handoff(plan, "--check", current, status=1)
    changes = {row["field"]: row for row in constraints["changes"]}
    assert changes["user_intent"]["owners"] == ["D02", "D04"]
    assert changes["agent_results"]["unavailable"] == ["D02"]
    assert handoff(plan, "--for", "D06") == audit
    handoff(plan, "--attach", current, text="Late chart", status=2)
    compact()

    open_changes(score, "D03")
    # Inspecting another receipt leaves the original work in place.
    open_changes(constraints, "D02", "D04")
    data = context(turn("Inspect both rounding rules.", "D02", "D04"))
    assert {item["id"] for item in data["choices"]} == {"D01", "D02", "D03", "D04"}
    assert [item["text"] for item in data["agent_results"]] == ["Target 94%"]
    scoped = next(item for item in data["user_intent"] if item["quote"] == RULE)
    assert set(scoped["nodes"]) == {"D02", "D04"}
    tui.wait_for("Working · D02 + D04")
    assert "Next input" not in tui.screen() and saved(thread) == [2, 4]
    assert handoff(plan, "--for", "D06") == audit
    print(
        "Two previews left D05 + D06 working. Main received D02 + D04 on the next input."
    )

    accept("D02", "Updated mean 93.79%")
    fresh = issue("D05", "fresh.json")
    assert (
        handoff(plan, "--attach", fresh, text="Chart updated")["status"] == "attached"
    )
    assert handoff(plan, "--for", "D06") == audit
    assert saved(thread) == [2, 4]
    tui.send("/decisions off")
    wait_for_stock(thread)
    handoff(plan, "--check", fresh, status=2)
    count = len(tui.requests)
    tui.send("Continue in ordinary chat.")
    tui.wait_for(f"Local response {count + 1}")
    assert not mentions_graph(tui.requests[-1]["tools"])
    tui.check_exit()
    print(
        "PASS  changed report, scoped rule, two addresses, fresh result and stock CLI"
    )


if __name__ == "__main__":
    writes = {
        **WRITES,
        RULE: dict(decisions=[], intents=[dict(quote=RULE, nodes=[2, 4])]),
    }
    with patch.object(tui, "Provider", IntentProvider), patch.dict(RECORDS, writes):
        tui.run(run)
