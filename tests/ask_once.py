"""Read a card after compaction. Try to change it during a real Ask once turn."""

import json
from unittest.mock import patch

import terminal as tui
from harness import IntentProvider, RECORDS, messages, turn
from long_project import compact, decision
from reconnect import saved
from stock_handoff import BEFORE, check_stock_turn
from workspace import back_to_chat, context, focus_graph, graph


SEED = "Set up evaluation and a separate deployment plan."
ASK = "Why use a fixed threshold here?"
CHOICE = "Classify scores of at least 0.7 as positive."
REASON = "The support team can review fifty cases per day."
IMPACT = "Borderline cases stay in the manual queue."
OTHER = "Deployment is managed by the operations team."
CHANGE = "Update the rationale using the new capacity."
NEW = "Two reviewers can now check a hundred cases per day."
UPDATE = dict(id=2, revision=1, decision=CHOICE, reason=NEW, impact=IMPACT)
EXAMPLE = {
    SEED: dict(
        decisions=[
            decision("Use the validation fold for calibration."),
            dict(decision=CHOICE, reason=REASON, impact=IMPACT, depends_on=[1]),
            dict(decision("Deploy on weekdays."), reason=OTHER),
        ]
    ),
    CHANGE: dict(decisions=[UPDATE]),
}


class Provider(IntentProvider):
    steps = []

    def arguments(self, request):
        if self.steps:
            return self.steps.pop(0)
        return super().arguments(request)


def run():
    tui.start()
    tui.send("/decisions on")
    graph()
    turn(SEED)
    tui.wait_for("Working · D02 + D03")
    (thread,) = (tui.home / "decisions").iterdir()
    compact()
    focus_graph(command="/decision D02")
    tui.key("Enter")
    tui.wait_for(REASON)
    tui.wait_for(IMPACT)
    tui.key("Escape")
    tui.choose("More actions", "Ask once")
    tui.wait_for("Ask · D02")
    start = len(tui.requests)
    Provider.steps[:] = [
        dict(decisions=[], after_id=0),
        dict(decisions=[UPDATE]),
        dict(decisions=[decision("Train another classifier.")]),
    ]
    end = start + len(Provider.steps) + 1
    tui.send(ASK)
    answer = f"Local response {end}"
    tui.wait_for(answer, 25)
    tui.wait_for("/decision Graph")
    assert not Provider.steps and len(tui.requests) == end
    request = tui.requests[start]
    assert messages(request, "user")[-1] == "Ask D02\n" + ASK
    packet = context(request)
    assert packet["work"] == ["D02"]
    target, parent = packet["choices"]
    assert target["decision"] == CHOICE and target["revision"] == 1
    assert target["codex_explanation"] == dict(reason=REASON, impact=IMPACT)
    assert parent["id"] == "D01" and "codex_explanation" not in parent
    assert OTHER not in json.dumps(packet)
    read, edit, add = map(tui.record_result, tui.requests[start + 1 : end])
    assert read == dict(
        total=1,
        records=[
            dict(
                id=2,
                revision=1,
                decision=CHOICE,
                codex_explanation=target["codex_explanation"],
            )
        ],
    )
    assert all("read-only" in result["error"] for result in (edit, add))
    assert saved(thread) == [2, 3]

    focus_graph(command="/decision C01")
    back_to_chat()
    reply = turn("Check that explanation.", "C01")
    assert answer in json.dumps(reply["input"])
    assert "codex_explanation" not in json.dumps(context(reply))
    turn(CHANGE, "C01")
    compact()
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")
    tui.start("resume", thread.name)
    tui.wait_for("Working · C01")
    current = turn(BEFORE, "C01")
    material = context(current)["material"]
    assert material[0]["question"] == ASK
    assert material[0]["reply_status"] == "outdated"
    assert "reply" not in material[0] and "reply_turn" not in material[0]
    assert context(current)["choices"][0]["revision"] == 2
    assert answer not in json.dumps(context(current))
    focus_graph(command="/decision C01")
    tui.key("Enter")
    tui.wait_for("Outdated · D02 context changed")
    tui.wait_for(ASK)
    tui.key("Escape")
    tui.choose("Ask again")
    page = tui.wait_for("Changed   D02", also=("From      D02", "Esc Cancel"))
    assert "Also use" not in page.split("Esc Cancel")[0]
    start = len(tui.requests)
    Provider.steps[:] = [
        dict(decisions=[], after_id=0),
        dict(decisions=[dict(id=2, revision=2, key=True)]),
    ]
    end = start + len(Provider.steps) + 1
    tui.key("Enter")
    tui.wait_for(f"Local response {end}", 25)
    tui.wait_for("/decision Graph")
    assert not Provider.steps and len(tui.requests) == end
    retry = tui.requests[start]
    assert messages(retry, "user")[-1] == "Ask D02\n" + ASK
    selection = context(retry)
    assert selection["work"] == ["D02"] and "material" not in selection
    assert selection["choices"][0]["codex_explanation"]["reason"] == NEW
    assert OTHER not in str(selection)
    read, edit = map(tui.record_result, tui.requests[start + 1 : end])
    assert read["total"] == 1 and read["records"][0]["id"] == 2
    assert "read-only" in edit["error"] and saved(thread) == [-1]
    history = {
        item["id"]: item
        for req in tui.requests
        for item in req["input"]
        if item.get("id")
    }
    tui.send("/decisions off")
    check_stock_turn(thread, history, "Continue with the stock CLI.")
    print(
        "PASS  Ask once, scoped rationale, refused writes, changed evidence and stock"
    )


if __name__ == "__main__":
    with (
        patch.object(tui, "Provider", Provider),
        patch.dict(RECORDS, EXAMPLE, clear=True),
    ):
        tui.run(run)
