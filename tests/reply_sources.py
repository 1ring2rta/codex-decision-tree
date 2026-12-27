"""Swap two scores without changing the chat. Identify the winner from the request."""

import json
import sys
from unittest.mock import patch

import terminal as tui
from harness import IntentProvider, RECORDS, messages, turn
from long_project import compact, decision
from workspace import context, focus_graph, graph


SEED = "Prepare a comparison of two classifiers."
CHECK = "Report the validation score."
QUESTION = "Which classifier won?"
SCORES = ("Macro F1 is 0.83.", "Macro F1 is 0.74.")
SCRIPT = {
    SEED: dict(
        decisions=[
            decision("Evaluate logistic regression"),
            decision("Evaluate a boosted tree"),
            decision("Compare macro F1", 1, 2),
        ]
    )
}


class Provider(IntentProvider):
    def answer(self, request, number):
        text = super().answer(request, number)
        last = request["input"][-1]
        if last.get("role") == "user" and last["content"][0]["text"] == CHECK:
            return text + " · " + SCORES[int(number) - 3]
        return text


def scores(pairs):
    """Read only the provider input. No graph files or test-side routing state."""
    result = {}
    for nodes, text in pairs:
        for score in SCORES:
            if text.endswith(score):
                assert nodes and len(nodes) == 1 and score not in result
                result[score] = nodes[0]
    return result


def run(order, resume_with, diversion):
    inline = "--no-alt-screen" in tui.opts
    tui.start()
    tui.send("/decisions on")
    graph()
    turn(SEED)
    (thread,) = (tui.home / "decisions").iterdir()
    tui.wait_for("Working · D03 + D04" if diversion else "Working · D03")
    for node in order:
        focus_graph("Home", *(["Down"] if node == "D02" else []))
        tui.wait_for("┏◇ " + node)
        tui.choose("Work from here")
        tui.wait_for("Working · " + node)
        turn(CHECK, node)
    if diversion:
        # The two measured answers must still be identifiable when the
        # last 32 replies all came from another path.
        focus_graph("End")
        tui.choose("Work from here")
        tui.wait_for("Working · D04")
        for i in range(34):
            turn(f"Check unrelated plot {i}.", "D04")
        focus_graph("Home", "Right")
        tui.wait_for("┏◇ D03")
    else:
        focus_graph("End")
    tui.choose("Work from here")
    tui.wait_for("Working · D03")
    first = turn(QUESTION, "D03")
    data = context(first)
    assert "prior_replies" not in data
    expected = dict(zip(SCORES, order))
    answers = messages(first, "assistant")
    assert all(answers[i + 1].endswith(score) for i, score in enumerate(SCORES))
    if tui.portable:
        assert "recent_assistant_nodes" not in data
        assert len(answers) == (37 if diversion else 3)
    else:
        labels = data["recent_assistant_nodes"]
        assert len(answers) == 3
        assert scores(zip(labels, answers[-len(labels) :], strict=True)) == expected
        if diversion:
            # The setup also belonged to the unselected D04. It stays
            # visible without claiming the other three as its full scope.
            assert labels == [[node] for node in order]
        else:
            assert len(labels) == 3 and set(labels[0]) == {"D01", "D02", "D03"}
        assert messages(first, "user").count(CHECK) == 2
    compact()
    tui.check_exit(inline=inline)
    tui.tmux("kill-session", "-t", "test")
    if resume_with:
        tui.switch_installation(resume_with)
    tui.start("resume", thread.name)
    graph()
    tui.wait_for("Working · D03")
    last = turn(QUESTION, "D03")
    data = context(last)
    assert "recent_assistant_nodes" not in data, data
    if tui.portable:
        assert "prior_replies" not in data
    else:
        replies = data["prior_replies"]
        assert all(set(r) == {"turn", "nodes", "text"} for r in replies)
        assert len({r["turn"] for r in replies}) == len(replies) == 3
        assert scores((r["nodes"], r["text"]) for r in replies) == expected, replies
        body = json.dumps(last["input"])
        assert all(body.count(score) == 1 for score in SCORES)
    tui.check_exit(inline=inline)
    print("PASS  score comparison, identical prompts, compact, resume", order)


if __name__ == "__main__":
    reverse = "--reverse" in sys.argv
    if reverse:
        sys.argv.remove("--reverse")
    diversion = "--diversion" in sys.argv
    if diversion:
        sys.argv.remove("--diversion")
        SCRIPT[SEED]["decisions"].append(decision("Set chart colors"))
    order = ("D02", "D01") if reverse else ("D01", "D02")
    resume_with = tui.resume_executable()
    with patch.object(tui, "Provider", Provider), patch.dict(RECORDS, SCRIPT):
        tui.run(lambda: run(order, resume_with, diversion))
