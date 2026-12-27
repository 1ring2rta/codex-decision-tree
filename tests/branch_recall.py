"""Check the actual request when a quiet validation path joins a busy metric."""

import json
from unittest.mock import patch

import terminal as tui
from harness import IntentProvider, RECORDS, turn
from long_project import compact, decision
from workspace import context, focus_graph, graph


RULE = "Keep every participant inside a single fold."
SEED = "Plan the validation run. " + RULE
CHECK = "Check training and validation for overlap."
AUDIT = "The participant sets are disjoint."
METRIC = "Check the per-person denominator for fold "
JOIN = "Bring both checks into the evaluation report."
CHANGE = "Switch from grouping by participant to grouping by household."
SCRIPT = {
    SEED: dict(
        decisions=[
            decision("Split by participant"),
            decision("Compute per-person accuracy"),
        ],
        intents=[dict(quote=RULE, nodes=[1])],
    ),
    JOIN: dict(decisions=[decision("Report held-out accuracy", 1, 2)]),
    CHANGE: dict(decisions=[decision("Split by household", id=1, revision=1)]),
}


class Provider(IntentProvider):
    def answer(self, request, number):
        text = super().answer(request, number)
        last = request["input"][-1]
        if last.get("role") == "user":
            prompt = last["content"][0]["text"]
            if prompt == CHECK:
                return f"{text} · {AUDIT}"
            if prompt.startswith(METRIC):
                return f"{text} · Fold {prompt[len(METRIC):]} uses all participants."
        return text


def run(resume_with):
    inline = "--no-alt-screen" in tui.opts
    tui.start()
    tui.send("/decisions on")
    graph()
    turn(SEED)
    (thread,) = (tui.home / "decisions").iterdir()
    tui.wait_for("Working · D01 + D02")
    focus_graph("Home")
    tui.choose("Work from here")
    turn(CHECK, "D01")
    focus_graph("End")
    tui.choose("Work from here")
    for i in range(1, 6):
        turn(METRIC + str(i), "D02")
    turn(JOIN)
    tui.wait_for("Working · D03")
    before = turn("Verify the joint report.", "D03")
    assert json.dumps(before["input"]).count(AUDIT) == 1
    assert "prior_replies" not in context(before)
    if not tui.portable:
        sources = context(before)["recent_assistant_nodes"]
        assert sources[-7:-1] == [["D01"]] + [["D02"]] * 5, sources
        assert set(sources[-1]) == {"D02", "D03"}, sources
    compact()
    tui.check_exit(inline=inline)
    tui.tmux("kill-session", "-t", "test")
    if resume_with:
        tui.switch_installation(resume_with)
    tui.start("resume", thread.name)
    graph()
    tui.wait_for("Working · D03")
    request = turn("Reopen the evaluation.", "D03")
    data = context(request)
    assert [r["id"] for r in data["choices"]] == ["D03", "D01", "D02"]
    assert data["user_intent"][0]["quote"] == RULE
    if tui.portable:
        assert "prior_replies" not in data
    else:
        replies = data["prior_replies"]
        assert len(replies) == len({reply["turn"] for reply in replies}) == 3, replies
        assert json.dumps(request["input"]).count(AUDIT) == 1, replies
        assert [r["nodes"] for r in replies] == [["D03"], ["D02"], ["D01"]], replies
        assert replies[1]["text"].endswith("Fold 5 uses all participants."), replies
        assert replies[2]["text"].endswith(AUDIT)
        assert all("Fold 4" not in r["text"] for r in replies)
    turn(CHANGE)
    follow_up = turn("Which metric checks still apply?", "D03")
    changed = context(follow_up)
    assert changed["choices"][0]["status"] == "needs_review"
    assert AUDIT not in str(changed)
    if not tui.portable:
        assert AUDIT not in json.dumps(follow_up["input"])
        assert "Fold 5 uses all participants." in str(changed["prior_replies"])
        assert all(r["nodes"] == ["D02"] for r in changed["prior_replies"])
    tui.check_exit(inline=inline)
    print("PASS  compact, resume, joint report and removal of the old split audit")


if __name__ == "__main__":
    resume_with = tui.resume_executable()
    with patch.object(tui, "Provider", Provider), patch.dict(RECORDS, SCRIPT):
        tui.run(lambda: run(resume_with))
