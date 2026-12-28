"""Verify selected notes and answer freshness in real Codex requests."""

from collections import Counter
import json
from threading import Event
import sys
from unittest.mock import patch

import terminal as tui
from harness import IntentProvider, RECORDS, messages, turn
from long_project import compact, decision
from workspace import back_to_chat, context, focus_graph, graph, reply


SEED = "Set the participant split and scoring policies."
QUESTION = "Which records should be excluded?"
CHECK = "Check all the supporting notes."
CHANGE = "Use a different train and validation split."
STALE = "Check the answer with the new split."
KEEP = "Keep subject-level scores with the new split."
RESPONSES = {
    SEED: dict(
        decisions=[
            decision("Split by session"),
            decision("Keep subject-level scores", 1),
        ]
    ),
    CHANGE: dict(decisions=[decision("Split by participant", id=1, revision=1)]),
    KEEP: dict(decisions=[dict(id=2, revision=2, review="keep")]),
}
NOTES = {
    f"C{i:02}": f"Exclude record {i:02}. "
    + "Keep the fold assignment and participant ID together. " * 17
    + f"End of policy {i:02}."
    for i in range(2, 26)
}
PRIVATE = "Unselected analysis for a different run."


class MaterialProvider(IntentProvider):
    pages = []
    done = Event()
    reading = False

    def arguments(self, request):
        last = request["input"][-1]
        if last.get("role") == "user" and last["content"][0]["text"] in (
            CHECK,
            "Ask C25\n" + QUESTION,
        ):
            data = context(request)
            MaterialProvider.reading = True
        elif self.reading and "output" in last:
            data = tui.record_result(request)
            self.pages.append(data)
        else:
            return super().arguments(request)
        if "material_cursor" in data and len(self.pages) < 12:
            return dict(decisions=[], material_cursor=data["material_cursor"])
        MaterialProvider.reading = False
        self.done.set()


def resume(thread):
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")
    tui.start("resume", thread.name)
    graph()


def check_pages(prompt, work):
    MaterialProvider.pages.clear()
    MaterialProvider.done.clear()
    index = len(tui.requests)
    tui.send(prompt)
    assert MaterialProvider.done.wait(25), "The model did not receive the selected path"
    pages = MaterialProvider.pages
    answer = f"Local response {index+len(pages)+1}"
    tui.wait_for(answer)
    request = tui.requests[index]
    packet = context(request)
    assert packet["work"] == [work]
    assert "material_cursor" in packet and pages
    cards = list(packet["material"])
    assert cards[0]["id"] == work
    assert PRIVATE not in json.dumps(packet)
    for i, page in enumerate(pages):
        assert "error" not in page, page
        assert page["material_total"] == packet["omitted_material_count"]
        assert ("material_cursor" in page) == (i < len(pages) - 1)
        assert 1 <= len(page["material"]) <= 12
        assert len(json.dumps(page, ensure_ascii=False).encode()) <= 8192
        cards.extend(page["material"])
    notes = [r for r in cards if "note" in r]
    assert Counter(r["id"] for r in notes) == Counter(NOTES.keys())
    assert {r["id"]: r["note"] for r in notes} == NOTES
    for row in notes:
        i = int(row["id"][1:])
        assert row["root"] == "D02"
        assert row["parent"] == (f"C{i-1:02}" if i > 2 else "D02")
    print(
        f"{work} · {len(packet['material'])} attached, {packet['omitted_material_count']} in {len(pages)} pages",
        flush=True,
    )
    return request, packet, cards, answer


def check_siblings(thread):
    tui.start("resume", thread.name)
    tui.wait_for("Working · C01")
    turn("Check the alternative first.", "C01")
    answer = f"Local response {len(tui.requests)}"
    focus_graph("Down")
    back_to_chat()
    other = turn("Check the second analysis.", "C02")
    assert PRIVATE not in json.dumps(context(other))
    if not tui.portable:
        assert answer not in messages(other, "assistant")
    compact()
    other = turn("Continue the second analysis.", "C02")
    assert answer not in json.dumps(context(other))
    focus_graph("Up")
    back_to_chat()
    first = turn("Continue the first analysis.", "C01")
    if not tui.portable:
        assert answer in json.dumps(context(first).get("prior_replies", []))
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")


def material_budget():
    tui.start()
    tui.send("/decisions on")
    graph()
    turn(SEED)
    tui.wait_for("Working · D02")
    (thread,) = (tui.home / "decisions").iterdir()
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")
    # Save a real local path without requiring hundreds of physical keystrokes.
    sys.path.insert(0, str(tui.binary.parent.parent / "plugin"))
    from board import Board
    from compose import Composer

    b = Board(tui.home, thread.name)
    c = Composer(b)
    alternative = c.parts.add(2, b.rows[2], PRIVATE)
    notes = iter(NOTES.values())
    n = c.parts.add(2, b.rows[2], next(notes))
    c.use([alternative])
    check_siblings(thread)
    for note in notes:
        n = c.parts.add(n, b.rows[2], note)
    c.use([n])
    tui.start("resume", thread.name)
    tui.wait_for("Working · C25")
    focus_graph()
    tui.choose("More actions", "Ask once")
    tui.wait_for("Ask · C25")
    request, first, cards, answer = check_pages(QUESTION, "C25")
    assert json.dumps(request["input"]).count(NOTES["C25"]) == 1
    assert len(cards) == len(NOTES)
    tui.wait_for("Working · C25")
    parent = turn("Check the previous note.", "C25")
    assert answer not in json.dumps(context(parent))
    if not tui.portable:
        assert answer not in messages(parent, "assistant")
    focus_graph("Down")
    back_to_chat()
    selected = turn("Consider the discussion.", "C26")
    if not tui.portable:
        copies = messages(selected, "assistant").count(answer)
        copies += json.dumps(context(selected)).count(answer)
        assert copies == 1
    focus_graph("Up")
    back_to_chat()
    turn("Return to the source note.", "C25")
    compact()
    resume(thread)
    tui.wait_for("Working · C25")
    parent = turn("Continue from the restored note.", "C25")
    assert answer not in json.dumps(context(parent))
    focus_graph("Down")
    back_to_chat()
    tui.wait_for("Next input · C26")
    _, restored, cards, _ = check_pages(CHECK, "C26")
    assert cards[0]["question"] == QUESTION and cards[0]["reply"] == answer
    assert "reply_status" not in cards[0]
    assert (
        "material_cursor" in restored
        and first["material_cursor"] != restored["material_cursor"]
    )
    assert answer not in json.dumps(restored.get("prior_replies", []))
    turn(CHANGE, "C26")
    RECORDS[STALE] = dict(decisions=[], material_cursor=restored["material_cursor"])
    index = len(tui.requests)
    tui.send(STALE)
    reply(index + 2, STALE, "C26", tool=True)
    packet = context(tui.requests[index])
    # The selected question belongs to a choice under review. Its material
    # is unavailable until Main confirms that choice still holds.
    assert next(r for r in packet["choices"] if r["id"] == "D02") == dict(
        id="D02", revision=2, status="needs_review", review_from="D01"
    )
    assert "material" not in packet and "material_cursor" not in packet
    assert answer not in json.dumps(packet)
    if not tui.portable:
        assert answer not in messages(tui.requests[index], "assistant")
    assert "material_cursor" in tui.record_result()["error"]
    turn(KEEP, "C26")
    after = turn("Which exclusions still apply?", "C26")
    packet = context(after)
    status = packet["material"][0]
    assert status["question"] == QUESTION
    assert status["reply_status"] == "outdated" and "reply" not in status
    assert answer not in json.dumps(packet)
    if not tui.portable:
        assert answer not in messages(after, "assistant")
    assert len(b.record(dict(decisions=[]))["records"]) == 2
    c.parts.refresh()
    assert c.parts.items[-26]["answer"] == answer
    tui.check_exit()
    print(
        "PASS  sibling notes, one-shot question, compaction, resume, upstream change and stale cursor"
    )


if __name__ == "__main__":
    with patch.object(tui, "Provider", MaterialProvider), patch.dict(
        RECORDS, RESPONSES
    ):
        tui.run(material_budget)
