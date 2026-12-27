"""Resume a pending correction and a partly available review across two checkouts."""

import json
import sqlite3
from unittest.mock import patch

import terminal as tui
from harness import IntentProvider, RECORDS, turn
from long_project import compact, decision
from reconnect import REVIEW, saved
from return_result import assignment
from review_path import event_for
from stock_handoff import mentions_graph, wait_for_stock
from workspace import back_to_chat, context, focus_graph, graph


SEED = "Check participant accuracy."
BUILD = "Prepare a chart and the release notes."
SCORE = "Participant accuracy is 93.79%."
CAPTION = "Put the 93.79% estimate in the caption."
LAYOUT = "Use one column throughout."
READ = "Check which edits I can finish here."
CHART = "Keep the scale on the left."
FIGURES = range(6, 20)
EDIT = "Edit D05\n" + LAYOUT
WRITES = {
    SEED: dict(decisions=[decision("Weight all participants equally")]),
    BUILD: dict(
        decisions=[
            decision("Start the axis at 90%", 1, uses_results=[1]),
            decision("Put the estimate in the legend", 2, key=True),
            decision("Omit the footnote", 3),
            decision("Use a two-column layout", key=True),
            decision(CHART, 5, 2),
            *(decision(f"Repeat the scale on figure {n}", n - 1) for n in FIGURES[1:]),
            decision("Write the release notes in Markdown", 5),
        ]
    ),
    READ: dict(decisions=[]),
    "Edit D03\n" + CAPTION: dict(decisions=[]),
    EDIT: dict(
        decisions=[
            dict(id=5, revision=2, decision=LAYOUT),
            dict(id=20, revision=2, review="keep"),
        ]
    ),
    "Review D03\n"
    + REVIEW: dict(
        decisions=[
            dict(id=3, revision=2, decision=CAPTION),
            dict(id=4, revision=2, review="keep"),
        ]
    ),
    "Review D05\n"
    + REVIEW: dict(decisions=[dict(id=n, revision=2, review="keep") for n in FIGURES]),
}


class Provider(IntentProvider):
    def arguments(self, request):
        last = request["input"][-1]
        if last.get("role") == "user" and last["content"][0]["text"] == EDIT:
            return dict(decisions=[], review_id=event_for(request)["review_id"])
        if last.get("type") in ("function_call_output", "custom_tool_call_output"):
            if "unavailable_example" in tui.record_result(request):
                return WRITES[EDIT]
        return super().arguments(request)


def read(thread):
    with sqlite3.connect(thread / "board.sqlite3") as db:
        return {
            n: json.loads(row)
            for n, row in db.execute("SELECT id,payload FROM events ORDER BY seq")
        }


def select(n):
    focus_graph("Home")
    for card in (3, 5):
        tui.choose("Explore project", "Next key decision")
        tui.wait_for(f"┏★ D{card:02}")
        if card == n:
            return


def edit(n, text, count):
    select(n)
    tui.choose("Edit decision")
    tui.wait_for(f"> D{n:02}")
    tui.send(text)
    tui.wait_for(f"Downstream review · {count}")
    if n == 5:
        tui.wait_for("D06 and 13 more")
        tui.wait_for("Write the release notes in Markdown")
    start = len(tui.requests)
    tui.key("Enter")
    tui.wait_for(f"Local response {start + (3 if n == 5 else 2)}", 15)
    assert "error" not in tui.record_result(), tui.record_result()
    return tui.requests[start]


def review(n):
    select(n)
    tui.choose("Review changes")
    tui.wait_for("Continue review")
    start = len(tui.requests)
    tui.key("Enter")
    tui.wait_for(f"Local response {start + 2}", 15)
    assert "error" not in tui.record_result(), tui.record_result()
    return event_for(tui.requests[start])


def run():
    tui.start()
    tui.send("/decisions on")
    graph()
    turn(SEED)
    (thread,) = (tui.home / "decisions").iterdir()
    sent = tui.home / "score.json"
    sent.write_text(json.dumps(assignment(thread, "D01", "--for", "D01")))
    assert (
        assignment(thread, "D01", "--attach", sent, text=SCORE)["status"] == "attached"
    )
    # The first request uses the score at D01. After the write, native
    # composition follows the new tips on the very next model request.
    # Portable mode reports that selection inside the tool result.
    build = turn(BUILD, "D01", after=("D04", "D19", "D20"))
    assert context(build)["agent_results"][0]["text"] == SCORE
    assert (
        any(r.get("name") == "decision_context" for r in build["input"]) == tui.portable
    )
    print("Verified", "portable" if tui.portable else "native", "selection and follow.")
    select(3)
    tui.choose("Work from here")
    tui.wait_for("Working · D03")
    # The first reply leaves the user edit and its child unresolved.
    edit(3, CAPTION, 1)
    assert tui.record_result()["records"][2]["correction"] == CAPTION
    before = read(thread)
    assert before[3]["correction"] == CAPTION and before[4]["needs_review"]
    other = tui.root / "second checkout"
    other.mkdir()
    (other / ".git").mkdir()
    with (tui.home / "config.toml").open("a") as config:
        config.write(f'\n[projects."{other}"]\ntrust_level = "trusted"\n')

    def resume(path):
        tui.check_exit()
        tui.tmux("kill-session", "-t", "test")
        tui.start("--cd", str(path), "resume", thread.name)
        graph()
        tui.wait_for("Working · D03")
        assert saved(thread) == [3]

    resume(other)
    request = turn(READ, "D03")
    # Protect the original transcript while omitting the extra copy from
    # the graph and every tool record in the second working directory.
    assert any(
        entry.get("role") == "user"
        and "Edit D03\n" + CAPTION in str(part.get("text", ""))
        for entry in request["input"]
        for part in entry.get("content", [])
    )
    held = dict(revision=2, status="unavailable", reason="other_workspace")
    packet = context(request)
    assert packet["choices"][0] == dict(id="D03", **held)
    assert "review_cursor" not in packet and CAPTION not in str(packet)
    records = tui.record_result()["records"]
    assert records[2] == dict(id=3, **held) and CAPTION not in str(records)
    assert read(thread) == before
    select(3)
    tui.wait_for("17 unavailable")
    assert "93.79%" not in tui.screen().split("Esc Chat")[0]
    tui.key("Enter")
    tui.wait_for("original working directory")
    assert "Edit decision" not in tui.screen() and "Accept locally" not in tui.screen()
    tui.key("Escape")
    back_to_chat()

    request = edit(5, LAYOUT, 15)
    event = event_for(request)
    assert event["review_count"] == 15 and event["unavailable_count"] == 14
    assert event["review"] == [dict(id=20, revision=2)], event
    assert CHART not in str(event)
    page = tui.record_result(tui.requests[-2])
    assert page["total"] == 16 and page["unavailable_count"] == 14
    assert page["unavailable_example"] == dict(id=6, **held)
    assert [r["id"] for r in page["records"]] == [5, 20]
    assert "next_after_id" not in page and CHART not in str(page)
    after = read(thread)
    assert after[3] == before[3] and after[4] == before[4]
    assert all(after[n]["needs_review"] for n in FIGURES)
    assert not after[20]["needs_review"]
    assert saved(thread) == [3]
    print("D03 held. D05 and D20 resolved here. D06–D19 need the original score.")
    compact()
    resume(other)
    select(5)
    tui.choose("Review changes")
    tui.wait_for("Continue the review in the original working directory.")
    assert "Enter Continue review" not in tui.screen()
    start = len(tui.requests)
    tui.key("Enter")
    assert "original working directory" in tui.screen() and len(tui.requests) == start
    tui.key("Escape")
    back_to_chat()
    assert read(thread) == after
    resume(tui.repo)
    selected = context(turn("Resume the caption.", "D03"))
    assert selected["choices"][0]["decision"] == CAPTION
    assert selected["choices"][0]["status"] == "user_edit"
    assert selected["agent_results"][0]["text"] == SCORE
    assert review(3)["correction"]
    assert review(5)["review"] == [dict(id=n, revision=2) for n in FIGURES]
    done = read(thread)
    assert done[3]["value"]["decision"] == CAPTION
    assert done[20] == after[20] and done[2] == before[2]
    for n in range(3, 21):
        assert done[n]["revision"] == 3 and not done[n].get("needs_review")
        assert not done[n]["correction"]
    resume(other)
    select(5)
    tui.choose("Review changes")
    tui.wait_for("Decision review complete.")
    assert (
        "D06   kept and 13 more" in tui.screen() and "D06   pending" not in tui.screen()
    )
    assert tui.screen().count("Open in the original working directory") == 1
    tui.key("Escape")
    back_to_chat()
    assert read(thread) == done
    tui.send("/decisions off")
    wait_for_stock(thread)
    count = len(tui.requests)
    tui.send("Continue without the map.")
    tui.wait_for(f"Local response {count + 1}")
    assert not mentions_graph(tui.requests[-1]["tools"])
    tui.check_exit()
    print("PASS  original edit, partial review, compaction, four resumes and stock CLI")


if __name__ == "__main__":
    with patch.object(tui, "Provider", Provider), patch.dict(RECORDS, WRITES):
        tui.run(run)
