"""Change one half of a join after continuing on the other half in a real CLI."""

import json
from unittest.mock import patch

import terminal as tui
from harness import IntentProvider, RECORDS, turn, messages
from long_project import compact, decision
from workspace import graph, context, focus_graph, back_to_chat
from reconnect import saved
from stock_handoff import check_stock_turn, BEFORE

SEED = "Plan the benchmark."
RULE = "Keep the trial counts in the report."
INDEP = "Describe the report layout."
PAIR = "Describe how the two decisions work together."
FOLLOW = "Explain the row labels."
ASK = "How should I interpret one row?"
CHANGE = "Replace the validation split."
REPORT = "Show the current reporting instructions."
SPLIT = "Keep all sessions from each participant in the same fold."
SCRIPT = {
    SEED: dict(
        decisions=[
            decision("Write one row per fold."),
            decision("Hold out one recording at a time."),
        ]
    ),
    RULE: dict(decisions=[], intents=[dict(quote=RULE, nodes=[1])]),
    CHANGE: dict(decisions=[dict(decision(SPLIT), id=2, revision=1)]),
}
LABELS = {
    INDEP: "Independent layout uses two columns.",
    PAIR: "Each row summarizes one held-out recording.",
    FOLLOW: "Row names identify the recording.",
    "Ask D01\n" + ASK: "Each label belongs to one recording.",
}


class Provider(IntentProvider):
    def answer(self, request, number):
        prompt = messages(request, "user")[-1]
        return "Local response " + number + " " + LABELS.get(prompt, "Done.")


def choose(node):
    focus_graph(command="/decision " + node)
    back_to_chat()


def checks(request):
    packet = context(request)
    assert [a["id"] for a in packet["choices"]] == ["D01"]
    assert packet["user_intent"][0]["quote"] == RULE
    assert SPLIT not in str(packet)
    return packet


def run():
    tui.start()
    tui.send("/decisions on")
    graph()
    turn(SEED)
    tui.wait_for("Working · D01 + D02")
    (thread,) = (tui.home / "decisions").iterdir()
    compact()
    choose("D01")
    turn(RULE, "D01")
    checks(turn(INDEP, "D01"))
    choose("D01+D02")
    turn(PAIR, "D01", "D02")
    choose("D01")
    check = turn(FOLLOW, "D01")
    checks(check)
    assert LABELS[PAIR] in str(messages(check, "assistant"))
    focus_graph(command="/decision D01")
    tui.choose("More actions", "Ask once")
    tui.wait_for("Ask · D01")
    index = len(tui.requests)
    tui.send(ASK)
    tui.wait_for("Local response " + str(index + 1))
    tui.wait_for("/decision Graph")
    one = tui.requests[index]
    assert messages(one, "user")[-1] == "Ask D01\n" + ASK
    assert LABELS[PAIR] in str(messages(one, "assistant"))
    assert LABELS[FOLLOW] in str(messages(one, "assistant"))
    checks(one)
    assert saved(thread) == [1]
    choose("D02")
    turn(CHANGE, "D02")
    choose("D01")
    post = turn(REPORT, "D01")
    checks(post)
    before = messages(post, "assistant")
    assert LABELS[INDEP] in str(before)
    if not tui.portable:
        assert LABELS[PAIR] not in str(before)
        assert LABELS[FOLLOW] not in str(before)
        assert all(
            text in messages(post, "user") for text in (RULE, PAIR, FOLLOW, CHANGE)
        )
    compact()
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")
    tui.start("resume", thread.name)
    graph()
    tui.wait_for("Working · D01")
    focus_graph(command="/decision C01")
    if not tui.portable:
        tui.key("Enter")
        tui.wait_for("Outdated · D02 context changed")
        tui.wait_for(ASK)
        assert LABELS["Ask D01\n" + ASK] not in tui.screen()
        tui.key("Escape")
        tui.choose("Explore project", "View details")
        tui.wait_for("Earlier answer")
        tui.wait_for(LABELS["Ask D01\n" + ASK])
        tui.key("Escape")
    back_to_chat()
    last = turn(BEFORE, "C01")
    view = checks(last)
    (mat,) = view["material"]
    assert mat["question"] == ASK
    assert saved(thread) == [-1]
    # The portable adapter sees delivered selections, but has no list of
    # prior assistant messages retained by the host.
    if not tui.portable:
        assert mat["reply_status"] == "outdated" and "reply" not in mat
        body = json.dumps(last["input"])
        assert body.count(LABELS[INDEP]) == 1
        assert all(label not in body for key, label in LABELS.items() if key != INDEP)
    else:
        assert "prior_replies" not in view
    history = {item["id"]: item for item in last["input"] if item.get("id")}
    tui.send("/decisions off")
    check_stock_turn(thread, history, "Continue with the stock CLI.")
    print("PASS  observed joined reply, compaction, resume and stock")


if __name__ == "__main__":
    with patch.object(tui, "Provider", Provider), patch.dict(
        RECORDS, SCRIPT, clear=True
    ):
        tui.run(run)
