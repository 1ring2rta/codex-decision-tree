"""Open the inputs that changed before and after accepting a chart."""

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

    def refresh(data, node):
        assert [
            item["id"] for item in data["choices"] if item.get("refresh_first")
        ] == [node]
        assert handoff(plan)["refresh_first"] == [node]
        assert "refresh_first" not in str(handoff(plan, "--for", "D05"))

    def issue(node, filename):
        packet = tui.home / filename
        packet.write_text(json.dumps(handoff(thread.name + "/" + node, "--for", node)))
        return packet

    def accept(node, text):
        packet = issue(node, "metric.json")
        target = thread.name + "/" + node
        assert handoff(target, "--attach", packet, text=text)["status"] == "attached"

    def open_changes(receipt, *ids):
        assert receipt["status"] == "unavailable" and receipt["work"] == ["D05"]
        assert receipt["reason"] == "inputs_changed"
        assert receipt["preview_at"] == thread.name + "/" + "+".join(ids)
        assert all(
            value not in str(receipt)
            for value in (METRIC, POLICY, RULE, "Target", "Private", "D06")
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
    handoff(plan, "--attach", original, text="Private chart at 90%")
    accept("D03", "Target 94%")
    # Ordinary work should identify the cause before anyone returns the packet.
    data = context(turn("Where did the target change?", *WORK))
    assert data["result_changes"] == [dict(id="D05", by=["D03"])]
    refresh(data, "D05")
    assert data["agent_results"][0]["text"] == "Target 94%"
    assert "Private chart" not in str(data) and saved(thread) == [5, 6]
    score = handoff(plan, "--check", original, status=1)
    assert score["changes"][0] == dict(field="agent_results", owners=["D03"])
    assert score["changes"][-1]["owners"] == ["D03", "D04", "D05"]
    first = handoff(plan, "--recheck", original, status=1)
    assert first["preview_at"] == score["preview_at"]
    assert first["changes"] == [
        dict(field="agent_results", owners=["D03"]),
        dict(field="path_versions", owners=["D03", "D04"]),
    ]
    current = issue("D05", "updated.json")
    handoff(plan, "--attach", current, text="Private chart at 94%")
    turn(RULE, *WORK)
    constraints = handoff(plan, "--check", current, status=1)
    changes = {row["field"]: row for row in constraints["changes"]}
    assert changes["user_intent"]["owners"] == ["D02", "D04"]
    assert changes["agent_results"]["unavailable"] == ["D02"]
    second = handoff(plan, "--recheck", current, "--withdraw-changed", status=1)
    assert second["preview_at"] == constraints["preview_at"]
    assert "D05" not in str(second["changes"])
    assert handoff(plan, "--recheck", original, status=1) == dict(
        status="unavailable", work=["D05"], reason="different_assignment"
    )
    data = context(turn("Check the chart before inspecting its inputs.", *WORK))
    assert data["result_changes"] == [
        dict(id="D05", by=["D04", "D02"]),
        dict(id="D02", by=["D02"]),
    ]
    chart = next(row for row in data["choices"] if row["id"] == "D05")
    refresh(data, "D02")
    assert chart["result_status"] == "inputs_changed" and "Private chart" not in str(
        data
    )
    assert handoff(plan, "--for", "D06") == audit
    handoff(plan, "--attach", current, text="Late chart", status=2)
    compact()

    open_changes(first, "D03")
    # Inspecting another receipt leaves the original work in place.
    open_changes(second, "D02", "D04")
    data = context(turn("Inspect both rounding rules.", "D02", "D04"))
    assert data["result_changes"] == [dict(id="D02", by=["D02"])]
    refresh(data, "D02")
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

    # Recalculate D02 from the chart plan without changing work or
    # exposing the other endpoint. A direct --for remains out of scope.
    handoff(plan, "--for", "D02", status=2)
    args = (plan, "--refresh", "D02")
    packet = handoff(*args)
    assert packet["work"] == ["D02"] and "refresh_first" not in str(packet)
    assert {row["id"] for row in packet["choices"]} == {"D01", "D02"}
    mean = tui.home / "refresh-mean.json"
    mean.write_text(json.dumps(packet))
    assert handoff(*args, "--check", mean)["status"] == "current"
    handoff(plan, "--attach", mean, text="Wrong scope", status=2)
    update = handoff(*args, "--attach", mean, text="Updated mean 93.79%")
    assert update["status"] == "attached" and update["work"] == ["D02"]
    assert handoff(*args, "--check", mean, status=1)["status"] == "unavailable"
    assert handoff(*args, "--recheck", mean, status=1)["reason"] == "no_selected_files"
    handoff(*args, "--attach", mean, text="Late mean", status=2)
    assert saved(thread) == [2, 4]
    print(
        "Refreshed D02 via the D05 + D06 plan. The selected work stayed at D02 + D04."
    )
    assert handoff(plan)["refresh_first"] == ["D05"]
    fresh = issue("D05", "fresh.json")
    assert (
        handoff(plan, "--attach", fresh, text="Chart updated")["status"] == "attached"
    )
    late = handoff(plan, "--recheck", current, "--withdraw-changed", status=1)
    assert late == dict(status="changed", work=["D05"], reason="different_assignment")
    assert handoff(plan, "--recheck", fresh, status=1)["reason"] == "no_selected_files"
    assert "refresh_first" not in handoff(plan)
    print(
        "Rechecked two accepted charts. Neither stale receipt could affect the replacement."
    )
    assert handoff(plan, "--for", "D06") == audit
    assert saved(thread) == [2, 4]
    tui.send("/decisions off")
    wait_for_stock(thread)
    handoff(plan, "--check", fresh, status=2)
    handoff(plan, "--recheck", current, status=2)
    count = len(tui.requests)
    tui.send("Continue in ordinary chat.")
    tui.wait_for(f"Local response {count + 1}")
    assert not mentions_graph(tui.requests[-1]["tools"])
    tui.check_exit()
    print("PASS  chart deferred until the mean returned, two previews and stock CLI")


if __name__ == "__main__":
    writes = {
        **WRITES,
        RULE: dict(decisions=[], intents=[dict(quote=RULE, nodes=[2, 4])]),
    }
    with patch.object(tui, "Provider", IntentProvider), patch.dict(RECORDS, writes):
        tui.run(run)
