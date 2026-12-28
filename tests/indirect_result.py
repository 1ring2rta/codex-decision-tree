"""Keep a cited interpretation and its source in reach across a wide join."""

from hashlib import sha256
import json
from unittest.mock import patch

import terminal as tui
from cited_result import FORMAT, start_report
from harness import IntentProvider, RECORDS, turn
from input_change import RULE, SCORE, SCRIPT
from long_project import compact, decision
from reconnect import saved
from return_result import handoff
from stock_handoff import mentions_graph, wait_for_stock
from workspace import back_to_chat, context, focus_graph, graph


ASK = "Mark the comparison against the target on the figure. " + RULE
INTERPRETATION = "Mean participant accuracy falls short of the 94% target."
MARKER = "Put the primary estimate below the target line"
BASELINES = range(5, 25)
WORK = ("D25", "D26")
WRITES = {
    **SCRIPT,
    ASK: dict(
        decisions=[
            *(
                decision(f"Compare baseline {n - 4} on the same folds", 1)
                for n in BASELINES
            ),
            decision(MARKER, *BASELINES, 3, uses_results=[3]),
            decision(FORMAT, 3),
        ],
        intents=[dict(quote=RULE, nodes=[25, 26])],
    ),
}


def accept(thread, node, text, source=None, *, refresh_from=None):
    plan = tui.home / f"{node}-plan.json"
    data = dict(thread=thread.name, work=[refresh_from or node])
    options = []
    if source:
        read = dict(path=source.name, sha256=sha256(source.read_bytes()).hexdigest())
        data["access"] = {node: dict(allowed_read=[read])}
        options.append("--verify-inputs")
    plan.write_text(json.dumps(data))
    packet = tui.home / f"{node}-sent.json"
    if refresh_from:
        summary = handoff(plan)
        assert summary["handoff"] is None
        assert summary["blocked"][0]["id"] == refresh_from
        assert summary["refresh_first"] == [node]
        handoff(plan, "--for", node, status=2)
    target = (plan, "--refresh", node) if refresh_from else (plan,)
    packet.write_text(
        json.dumps(handoff(*target) if refresh_from else handoff(plan, "--for", node))
    )
    assert (
        handoff(*target, "--attach", packet, *options, text=text)["status"]
        == "attached"
    )
    return *target, "--recheck", packet


def inspect(prompt):
    packet = context(turn(prompt, *WORK))
    axis, style = packet["choices"][:2]
    assert axis["uses_results"] == ["D03"] and axis["decision"] == MARKER
    assert style["decision"] == FORMAT and style["revision"] == 1
    assert [(r["id"], r["decision"]) for r in packet["choices"][2:5]] == [
        ("D03", "Interpret the score"),
        ("D02", "Weight all participants equally"),
        ("D01", "Split by participant"),
    ]
    assert packet["user_intent"][0]["quote"] == RULE
    visible = packet.get("agent_results", [])
    assert [(r["node"], r["text"]) for r in visible[:2]] == [
        ("D03", INTERPRETATION),
        ("D02", SCORE),
    ], [r["node"] for r in visible]
    assert len(visible) + packet["omitted_result_count"] == len(BASELINES) + 2
    assert "decision_cursor" in packet
    assert all(s not in str(packet) for s in ("D04", "metric.csv", "target.txt"))
    return visible[:2]


def run():
    thread = start_report()
    metric = tui.repo / "metric.csv"
    metric.write_text("mean\n93.79\n")
    score = accept(thread, "D02", SCORE, metric)
    target = tui.repo / "target.txt"
    target.write_text("94%")
    report = accept(thread, "D03", INTERPRETATION, target)
    assert "metric.csv" not in report[-1].read_text()
    focus_graph("Home")
    tui.wait_for("┏◇ D01")
    tui.choose("Explore project", "Next key decision")
    tui.wait_for("┏★ D03")
    back_to_chat()
    turn(ASK, "D03", after=WORK)
    tui.wait_for("Working · D25 + D26")
    for n in BASELINES:
        accept(thread, f"D{n:02}", f"Control {n - 4}. " + "Fold checked. " * 40)
    before = inspect("Check the marker on the chart.")
    compact()
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")
    tui.start("resume", thread.name)
    graph()
    assert inspect("Check the evidence after resume.") == before

    metric.write_text("mean\n95.00\n")
    receipt = handoff(*report, "--withdraw-changed")
    assert receipt["status"] == "current"
    assert [item["path"] for item in receipt["inputs"]] == ["target.txt"]
    assert receipt["supplied_results"] == [
        dict(node="D02", packet_sha256=sha256(score[-1].read_bytes()).hexdigest())
    ]
    assert "metric.csv" not in str(receipt) and SCORE not in str(receipt)
    assert handoff(*score, status=1)["status"] == "mismatch"
    change = handoff(*score, "--withdraw-changed")
    assert change["status"] == "withdrawn" and change["opened_reviews"] == ["D25"]
    assert handoff(*report, status=1)["status"] == "unavailable"
    packet = context(turn("Inspect the updated report.", *WORK))
    axis, style = packet["choices"][:2]
    assert axis["review_reason"] == "result_changed" and axis["revision"] == 2
    assert style["decision"] == FORMAT and style["revision"] == 1
    assert [(r["id"], r["result_status"]) for r in packet["choices"][2:4]] == [
        ("D03", "inputs_changed"),
        ("D02", "withdrawn"),
    ]
    assert packet["user_intent"][0]["quote"] == RULE
    assert all(s not in str(packet) for s in (INTERPRETATION, SCORE, MARKER))
    assert saved(thread) == [25, 26]
    tui.send("/decisions off")
    wait_for_stock(thread)
    count = len(tui.requests)
    tui.send("Continue in chat.")
    tui.wait_for(f"Local response {count + 1}")
    assert not mentions_graph(tui.requests[-1]["tools"])
    tui.check_exit()
    print(
        "PASS  cited report and source across a wide join, restart, separate checks and off"
    )


if __name__ == "__main__":
    with patch.object(tui, "Provider", IntentProvider), patch.dict(RECORDS, WRITES):
        tui.run(run)
