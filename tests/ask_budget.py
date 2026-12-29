"""Ask for a rationale on a full path after compacting and restarting the CLI."""

from unittest.mock import patch

import terminal as tui
from harness import IntentProvider, RECORDS, messages, turn
from long_project import compact, decision
from reconnect import saved
from workspace import context, focus_graph, graph

RULE = "Publish the fold counts for each hospital."
ASK = "Why are we calibrating the threshold on a separate fold?"
REASON = (
    "Holding the threshold fixed before measuring the final score prevents the "
    "held-out recordings from affecting the reported operating point."
)
IMPACT = (
    "Each cross-validation job must reserve a calibration fold. The final test "
    "patients are kept out of both fitting and calibration."
)
VALUE = "Calibrate the threshold on a separate fold."


def policy(n):
    if n == 60:
        return dict(decision=VALUE, reason=REASON, impact=IMPACT, depends_on=[59])
    item = decision(
        f"Validation protocol {n}. Group records by patient before allocating "
        "validation and test data. Save patient counts for each fold and publish "
        "the calibration protocol in the accompanying audit report."
    )
    if n > 1:
        item["depends_on"] = [n - 1]
    return item


SCRIPT = {
    f"Add validation checks {j+1} to {j+12}.": dict(
        decisions=[policy(n) for n in range(j + 1, j + 13)]
    )
    for j in range(0, 60, 12)
}
SCRIPT[RULE] = dict(decisions=[], intents=[dict(quote=RULE, nodes=[1])])


def run():
    tui.start()
    tui.send("/decisions on")
    graph()
    for prompt in SCRIPT:
        turn(prompt)
    tui.wait_for("Working · D60")
    (thread,) = (tui.home / "decisions").iterdir()
    compact()
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")
    tui.start("resume", thread.name)
    tui.wait_for("Working · D60")
    focus_graph(command="/decision D60")
    tui.choose("More actions", "Ask once")
    tui.wait_for("Ask · D60")
    first = len(tui.requests)
    tui.send(ASK)
    tui.wait_for(f"Local response {first+1}")
    tui.wait_for("/decision Graph")
    assert len(tui.requests) == first + 1 and saved(thread) == [60]
    request = tui.requests[first]
    assert messages(request, "user")[-1] == "Ask D60\n" + ASK
    packet = context(request)
    assert packet["work"] == ["D60"]
    assert packet["user_intent"][0]["quote"] == RULE
    assert packet["decision_cursor"]
    assert len(packet["choices"]) + packet["omitted_count"] == 60
    target, *others = packet["choices"]
    assert target["id"] == "D60" and target["decision"] == VALUE
    assert target["depends_on"] == ["D59"]
    assert target["codex_explanation"] == dict(reason=REASON, impact=IMPACT)
    assert all("codex_explanation" not in item for item in others)
    tui.check_exit()
    print("PASS  rationale and original rule on a long path after compact and resume")


if __name__ == "__main__":
    with patch.object(tui, "Provider", IntentProvider), patch.dict(
        RECORDS, SCRIPT, clear=True
    ):
        tui.run(run)
