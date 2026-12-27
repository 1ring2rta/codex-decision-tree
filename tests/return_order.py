"""A worker returns after a join was reordered while the CLI was in use."""

from hashlib import sha256
import json
from unittest.mock import patch

import terminal as tui
from harness import IntentProvider, RECORDS, turn
from long_project import compact, decision
from reconnect import saved
from return_result import handoff
from stock_handoff import mentions_graph, wait_for_stock
from workspace import context, graph


METRIC = "Give each participant equal weight."
POLICY = "Compare against the published reference."
SETUP = f"Prepare a validation chart and audit the labels. {METRIC} {POLICY}"
MOVE = "List the reference before the metric. Keep both inputs."
DROP = "Remove the reference from the comparison."
SUMMARY = "The estimate falls below the reference."
WORK = ("D05", "D06")
WRITES = {
    SETUP: dict(
        decisions=[
            decision("Hold out participants"),
            decision("Average participant accuracy", 1),
            decision("Use the reference accuracy", 1),
            decision("Compare the two estimates", 2, 3),
            decision("Annotate the chart", 4),
            decision("Audit the labels", 1),
        ],
        intents=[dict(quote=METRIC, nodes=[2]), dict(quote=POLICY, nodes=[3])],
    ),
    MOVE: dict(decisions=[dict(id=4, revision=1, depends_on=[3, 2])]),
    DROP: dict(decisions=[dict(id=4, revision=2, depends_on=[2])]),
}


def run():
    tui.start()
    tui.send("/decisions on")
    graph()
    turn(SETUP)
    tui.wait_for("Working · D05 + D06")
    (thread,) = (tui.home / "decisions").iterdir()
    for node, text in (("D02", "Participant mean 93.79%"), ("D03", "Target 94%")):
        target = thread.name + "/" + node
        packet = tui.home / (node + ".json")
        packet.write_text(json.dumps(handoff(target, "--for", node)))
        assert handoff(target, "--attach", packet, text=text)["status"] == "attached"

    data = tui.repo / "chart.csv"
    data.write_text("series,accuracy\nprimary,93.79\n")
    read = dict(path=data.name, sha256=sha256(data.read_bytes()).hexdigest())
    plan = tui.home / "chart.json"
    plan.write_text(
        json.dumps(
            dict(
                thread=thread.name,
                work=WORK,
                access={"D05": dict(allowed_read=[read], write_under=["figures"])},
            )
        )
    )
    before = handoff(plan, "--for", "D05")
    audit = handoff(plan, "--for", "D06")
    assert not {"agent_results", "user_intent", "access"}.intersection(audit)
    assert [r["node"] for r in before["agent_results"]] == ["D02", "D03"]
    sent = tui.home / "issued.json"
    sent.write_bytes((json.dumps(before, indent=2) + "\r\n").encode())
    turn(MOVE, *WORK)
    assert "reviews" not in tui.record_result()
    compact()
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")
    tui.start("resume", thread.name)
    graph()
    new = handoff(plan, "--for", "D05")
    assert before["path_versions"] == new["path_versions"]
    assert [r["node"] for r in new["agent_results"]] == ["D03", "D02"]
    assert [r["quote"] for r in new["user_intent"]] == [POLICY, METRIC]
    assert handoff(plan, "--check", sent, "--verify-inputs")["status"] == "current"
    accepted = handoff(plan, "--attach", sent, "--verify-inputs", text=SUMMARY)
    assert accepted["status"] == "attached"
    receipt = handoff(plan, "--recheck", sent)
    assert receipt["status"] == "current"
    assert receipt["packet_sha256"] == sha256(sent.read_bytes()).hexdigest()
    assert {item["node"] for item in receipt["supplied_results"]} == {"D02", "D03"}
    handoff(plan, "--attach", sent, text="Late result", status=2)
    packet = context(turn("Inspect the annotation and its two inputs.", *WORK))
    join = next(item for item in packet["choices"] if item["id"] == "D04")
    assert join["depends_on"] == ["D03", "D02"]
    assert [item["quote"] for item in packet["user_intent"]] == [POLICY, METRIC]
    assert packet["agent_results"][0] == dict(
        node="D05", text=SUMMARY, packet_sha256=receipt["packet_sha256"]
    )
    assert data.name not in str(packet) and "access" not in packet
    print("Returned the chart using its original packet. Main kept the new order.")

    turn(DROP, *WORK)
    assert handoff(plan, "--recheck", sent, status=1)["status"] == "blocked"
    assert handoff(plan, "--for", "D06") == audit and saved(thread) == [5, 6]
    packet = context(turn("Inspect the chart without a reference.", *WORK))
    assert SUMMARY not in str(packet)
    assert packet["choices"][0]["status"] == "needs_review"
    assert [item["quote"] for item in packet["user_intent"]] == [METRIC]
    tui.send("/decisions off")
    wait_for_stock(thread)
    handoff(plan, "--check", sent, status=2)
    count = len(tui.requests)
    tui.send("Continue in ordinary chat.")
    tui.wait_for(f"Local response {count + 1}")
    assert not mentions_graph(tui.requests[-1]["tools"])
    tui.check_exit()
    print("PASS  reorder, compact, resume, checked return, removed input and stock CLI")


if __name__ == "__main__":
    with patch.object(tui, "Provider", IntentProvider), patch.dict(RECORDS, WRITES):
        tui.run(run)
