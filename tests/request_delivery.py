"""A missing model request must not reuse another request's graph inputs."""

from contextlib import closing
import json
import sqlite3
from unittest.mock import patch

import terminal as tui
from ask_once import EXAMPLE, SEED
from harness import IntentProvider, RECORDS, messages, turn
from long_project import compact, decision
from question_delivery import connection
from reconnect import saved
from stock_handoff import BEFORE, check_stock_turn
from workspace import back_to_chat, context, focus_graph, graph


READ = dict(decisions=[], after_id=0)


def choose(card):
    focus_graph(command="/decision " + card)
    back_to_chat()


class Provider(IntentProvider):
    steps = []

    def arguments(self, request):
        if not self.steps:
            return super().arguments(request)
        prompt, switch, status, args = self.steps.pop(0)
        assert messages(request, "user")[-1] == prompt
        switch(status)
        return args

    def answer(self, request, number):
        return f"Local response {number} for this review."


def scenario(thread, prompt, statuses, *calls):
    choose("D02")
    index = len(tui.requests)
    answer = f"Local response {index + len(statuses)} for this review."
    with connection() as online:
        online(statuses[0])
        Provider.steps[:] = [
            (prompt, online, status, args)
            for status, args in zip(statuses[1:], calls, strict=True)
        ]
        tui.send(prompt)
        tui.wait_for(answer, 25)
        tui.wait_for("/decision Graph" if all(statuses) else "Reply kept in chat")
    batch = tui.requests[index:]
    assert not Provider.steps
    assert ["<external_decision_context>" in str(r["input"]) for r in batch] == statuses
    with closing(sqlite3.connect(thread / "board.sqlite3")) as db:
        row = db.execute(
            "SELECT owners FROM turn_sources WHERE excerpt=?", (answer,)
        ).fetchone()
    if all(statuses):
        assert row and list(json.loads(row[0])) == ["2"]
    else:
        assert row is None, row
    return answer, [tui.record_result(r) for r in batch[1:]]


def write(text):
    return dict(decisions=[dict(decision(text), depends_on=[2])])


def run(resume_with=None):
    tui.start()
    tui.send("/decisions on")
    graph()
    turn(SEED)
    tui.wait_for("Working · D02 + D03")
    (thread,) = (tui.home / "decisions").iterdir()
    compact()
    choose("D03")
    turn("Who deploys the model?", "D03")
    other = f"Local response {len(tui.requests)} for this review."
    missing, (read,) = scenario(thread, "Check the evaluation.", [True, False], READ)
    assert read["total"] == 3
    assert other not in messages(tui.requests[-2], "assistant")
    assert other in messages(tui.requests[-1], "assistant")
    choose("D03")
    visible = turn("Check deployment again.", "D03")
    assert missing in messages(visible, "assistant")

    rule = "Keep the original score."
    first, (denied,) = scenario(
        thread,
        rule,
        [False, True],
        dict(write("Drop the raw score."), intents=[dict(quote=rule, nodes=[2])]),
    )
    assert "Nothing was saved" in denied["error"]
    assert saved(thread) == [2]
    assert rule not in str(context(tui.requests[-1]))

    choice = write("Include the calibrated score.")
    middle, (_, denied, accepted) = scenario(
        thread,
        "Choose a score format.",
        [True, False, True, True],
        READ,
        choice,
        choice,
    )
    assert "Nothing was saved" in denied["error"]
    assert accepted["saved"] == [dict(id=4, revision=1)]
    assert saved(thread) == [4]
    last, (accepted,) = scenario(
        thread,
        "Choose a file name.",
        [True, False],
        write("Name the file scores.tsv."),
    )
    assert accepted["saved"] == [dict(id=5, revision=1)]
    assert saved(thread) == [5]
    clean, (read,) = scenario(thread, "Check the current score.", [True, True], READ)
    assert read["total"] == 5 and saved(thread) == [2]
    assert "Reply kept in chat" not in tui.screen()
    compact()
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")
    if resume_with:
        tui.switch_installation(resume_with)
    tui.start("resume", thread.name)
    tui.wait_for("Working · D02")
    after = turn(BEFORE, "D02")
    body = str(after["input"])
    assert clean in body
    assert all(text not in body for text in [other, missing, first, middle, last])
    history = {i["id"]: i for i in after["input"] if i.get("id")}
    tui.send("/decisions off")
    check_stock_turn(thread, history, "Continue in the same conversation.")
    print("PASS  Ordinary requests, partial delivery, recovery, resume and stock")


if __name__ == "__main__":
    resume_with = tui.resume_executable()
    with patch.object(tui, "Provider", Provider), patch.dict(
        RECORDS, EXAMPLE, clear=True
    ):
        tui.run(lambda: run(resume_with))
