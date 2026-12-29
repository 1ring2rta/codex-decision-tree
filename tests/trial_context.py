"""Check a combined trial and its review in requests from the real CLI."""

import json
import sys
from unittest.mock import patch

import terminal as tui
from harness import IntentProvider, RECORDS, turn
from workspace import context, focus_graph, graph
from long_project import decision
from alternatives import Board, Composer, commit, git, save


SEED = "Set up separate chart, feature, scoring and table decisions."
GLOBAL = "Keep all chart titles in English."
HIDDEN = "Evaluate the participant groups separately."
LATER = "Compute the score by session."
UPDATE = "Pool the participant groups."
CHANGE = UPDATE + " Drop the scoring requirement."
PRIVATE = "Use a temporary palette only for this trial."
WORK = ["D01", "C01", "C02", "C03"]
RECORD = {
    SEED: dict(
        decisions=[
            decision("Use a line chart"),
            decision("Use an independent feature report"),
            decision("Choose the F1 metric"),
            decision("Use a table summary"),
        ]
    ),
    GLOBAL: dict(decisions=[], intents=[dict(quote=GLOBAL, project=True)]),
    HIDDEN: dict(decisions=[], intents=[dict(quote=HIDDEN, nodes=[3])]),
    LATER: dict(decisions=[], intents=[dict(quote=LATER, nodes=[4])]),
    CHANGE: dict(
        decisions=[],
        intents=[
            dict(id=2, revision=1, quote=UPDATE, nodes=[3]),
            dict(
                id=3,
                revision=1,
                retire=True,
                release_quote="Drop the scoring requirement.",
            ),
        ],
    ),
    PRIVATE: dict(decisions=[], intents=[dict(quote=PRIVATE, nodes=[1])]),
}


def stop():
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")


def ask(other, question, *keys):
    # Each discussion belongs to D02 and uses a different unselected input.
    focus_graph(*keys)
    tui.wait_for(f"┏◇ {other}")
    tui.choose("More actions", "Select to combine")
    # After the first question, D02 and D03 share a column above D01.
    if other == "D03":
        tui.key("Home", "Down")
    else:
        tui.key("Home", "Up", "Up", "Up")
    tui.wait_for("┏◇ D02")
    tui.choose("More actions", "Ask once")
    tui.wait_for(f"Ask · D02 + {other}")
    reply = f"Local response {len(tui.requests)+1}"
    tui.send(question)
    tui.wait_for(reply)
    tui.wait_for("/decision Graph")
    return reply


def prepare(board):
    c = Composer(board)
    c.parts.refresh()
    first, second = c.parts.items
    note = c.parts.add(2, board.rows[2], "Use equal widths.")
    trial = save(
        board, board.rows[1], "Use a scatter plot.", [first, second, note], c.parts
    )
    c.use([3])
    return trial


def check(request, answers, *, review=False, resumed=False, rewound=False):
    data = context(request)
    assert data["work"] == WORK, data
    assert {c["id"] for c in data["choices"]} == {"D01", "D02"}, data
    assert {x["quote"] for x in data["user_intent"]} == (
        {GLOBAL, PRIVATE} if resumed else {GLOBAL}
    ), data
    first, second, note = data["material"]
    assert first["question"] == "Which comparison?"
    assert second["question"] == "How do we label it?"
    assert note["note"] == "Use equal widths."
    payload = json.dumps(request["input"])
    # The extra answer sources only determine validity. They never bring
    # their private requirements or withdrawals into the selected work.
    assert "released_intent" not in data, data
    if review:
        assert PRIVATE not in payload
        stale = (first,) if rewound else (first, second)
        if not rewound:
            if not tui.portable:
                assert all(text not in payload for text in answers)
        elif tui.portable:
            assert second["reply"] == answers[1]
        else:
            # A native request can refer to an answer already in the
            # retained transcript. Count the actual body in the full input.
            assert second.get("reply_turn") or second.get("reply") == answers[1]
            assert payload.count(answers[1]) == 1 and answers[0] not in payload
    else:
        assert all(q not in payload for q in (HIDDEN, LATER, UPDATE))
        stale = (second,)
        assert first["reply"] == answers[0]
    for card in stale:
        assert card["reply_status"] == "outdated", data
        assert "reply" not in card and "reply_turn" not in card, data


def rewind_rule_and_release(board):
    # Go back past both the new rule and its withdrawal. Keep the change
    # to the other branch, using the restored rule's new write revision.
    tui.wait_for("Ask Codex to do anything")
    tui.key("Escape")
    tui.key("Escape")
    tui.wait_for("Browsing transcript")
    tui.key("Left", "Enter")
    tui.wait_for("Conversation reverted to this point", 20)
    tui.wait_for("› " + LATER)
    tui.key("End", "C-u")
    tui.wait_for("Ask Codex to do anything")
    board.refresh()
    assert not board.intent_releases and 3 not in board.intents
    rule = board.intents[2]
    assert rule["quote"] == HIDDEN and rule["revision"] > 2
    change = dict(id=2, revision=rule["revision"], quote=UPDATE, nodes=[3])
    with patch.dict(RECORDS, {UPDATE: dict(decisions=[], intents=[change])}):
        turn(UPDATE, "D03")


def test(rewind):
    git(tui.repo, "init", "-q")
    (tui.repo / "keep").write_text("base\n")
    commit(tui.repo)
    tui.start()
    tui.send("/decisions on")
    graph()
    for prompt in (SEED, GLOBAL, HIDDEN):
        turn(prompt)
    answers = (
        ask("D03", "Which comparison?", "Home", "Down", "Down"),
        ask("D04", "How do we label it?", "End"),
    )
    stop()
    (folder,) = (tui.home / "decisions").iterdir()
    board = Board(tui.home, folder.name)
    trial = prepare(board)
    tui.start("resume", board.thread)
    turn(LATER, "D03")
    stop()
    with (tui.home / "config.toml").open("a") as config:
        config.write(f'\n[projects."{trial.tree}"]\ntrust_level = "trusted"\n')
    tui.start("--trial", trial.token, reopen=True)
    check(turn(PRIVATE), answers)
    stop()

    # The original changes independently while the trial is closed.
    tui.start("resume", board.thread)
    turn(CHANGE, "D03")
    if rewind:
        rewind_rule_and_release(board)
    stop()
    tui.start("--trial", trial.token, reopen=True)
    check(turn("Check the selected input."), answers, resumed=True)
    stop()
    (trial.tree / "score.md").write_text("Chart\n")
    commit(trial.tree)

    tui.start("resume", board.thread)
    tui.wait_for("Working · D03")
    focus_graph("Home")
    tui.choose("More actions", "Explore alternatives")
    tui.wait_for("New alternative")
    tui.key("Down", "Enter")
    tui.wait_for("Preview merge")
    tui.key("Down", "Down", "Enter")
    tui.wait_for("D01 + C01 + C02 + C03")
    tui.wait_for("Outdated replies   C01")
    assert ("Outdated replies   C01 + C02" in tui.screen()) == (not rewind)
    tui.wait_for("Stage files")
    tui.wait_for(PRIVATE)
    start = len(tui.requests)
    tui.key("Enter")
    tui.wait_for("Decision review complete")
    # The graph updates at tool commit, before the next model request can
    # arrive. Anchor both checks to this merge and wait for its final reply.
    tui.key("Escape")
    tui.wait_for(f"Local response {start + 2}")
    assert len(tui.requests) == start + 2
    assert tui.record_result()["saved"] == [dict(id=1, revision=3)]
    for request in tui.requests[start:]:
        check(request, answers, review=True, rewound=rewind)
    tui.wait_for("Working · D03")
    request = turn("Continue my original work.", "D03")
    data = context(request)
    assert not data.get("material")
    assert {x["quote"] for x in data["user_intent"]} == {GLOBAL, UPDATE}, data
    assert PRIVATE not in json.dumps(request["input"])
    tui.check_exit()
    action = "rewind" if rewind else "withdrawal"
    print(f"PASS  trial isolation, original answers after {action}, return to work")


if __name__ == "__main__":
    rewind = "--rewind" in sys.argv
    if rewind:
        sys.argv.remove("--rewind")
    with patch.object(tui, "Provider", IntentProvider), patch.dict(RECORDS, RECORD):
        tui.run(lambda: test(rewind))
