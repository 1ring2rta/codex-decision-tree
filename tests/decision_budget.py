"""Read one long dependency path from real Codex requests, across a resume."""

import json
from threading import Event
from unittest.mock import patch

import terminal as tui
from harness import IntentProvider, RECORDS, turn
from long_project import compact, decision
from workspace import back_to_chat, context, focus_graph, graph, reply


CHECK = "Check all validation choices."
RESTORED = "Check the restored branch."
STALE = "Check the first training decision."
COUNT = 144


def policy(n):
    title = ("Training" if n % 2 else "Validation") + f" policy {n}"
    text = title + (
        ". Group the sessions by participant before assigning folds. Keep every "
        "record from a participant in one fold. Export the participant counts, "
        "the seed and the fold manifest alongside each validation result."
    )
    return decision(
        text,
        *([n - 2] if n > 2 else []),
        title=title,
        links=[1] if n == COUNT else [],
    )


RESPONSES = {
    f"Prepare the next set of evaluation policies {i//12}.": dict(
        decisions=[policy(n) for n in range(i + 1, i + 13)]
    )
    for i in range(0, COUNT, 12)
}


class PathProvider(IntentProvider):
    pages = []
    done = Event()
    reading = False

    def arguments(self, request):
        last = request["input"][-1]
        if last.get("role") == "user" and last["content"][0]["text"] == CHECK:
            data = context(request)
            PathProvider.reading = True
        elif self.reading and "output" in last:
            data = tui.record_result(request)
            self.pages.append(data)
        else:
            return super().arguments(request)
        if "decision_cursor" in data and len(self.pages) < 12:
            return dict(decisions=[], decision_cursor=data["decision_cursor"])
        PathProvider.reading = False
        self.done.set()


def reject(prompt, work, cursor):
    RECORDS[prompt] = dict(decisions=[], decision_cursor=cursor)
    index = len(tui.requests)
    tui.send(prompt)
    reply(index + 2, prompt, work, tool=True)
    assert "decision_cursor" in tui.record_result()["error"]
    return context(tui.requests[index])


def decision_budget():
    tui.start()
    tui.send("/decisions on")
    graph()
    for prompt in RESPONSES:
        turn(prompt)
    tui.wait_for(f"Working · D{COUNT-1} + D{COUNT}")
    focus_graph("End")
    back_to_chat()
    tip = f"D{COUNT}"
    before = context(turn("Prepare the validation report.", tip))
    assert "decision_cursor" in before
    assert before["decision_cursor"] not in tui.screen()
    compact()
    (thread,) = (tui.home / "decisions").iterdir()
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")
    tui.start("resume", thread.name)
    tui.wait_for(f"Working · {tip}")
    restored = reject(RESTORED, tip, before["decision_cursor"])
    assert restored["decision_cursor"] != before["decision_cursor"]

    index = len(tui.requests)
    tui.send(CHECK)
    assert PathProvider.done.wait(20), "The provider did not finish paging"
    pages = PathProvider.pages
    tui.wait_for(f"Local response {index + len(pages) + 1}")
    packet = context(tui.requests[index])
    assert packet["choices"] == before["choices"] == restored["choices"]
    shown = {
        row["id"]: row["decision"] for row in packet["choices"] if "decision" in row
    }
    expected = {f"D{n:02}": policy(n)["decision"] for n in range(2, COUNT + 1, 2)}
    missing = [node for node in expected if node not in shown]
    assert missing and len(pages) >= 2
    assert 0 < packet["omitted_count"] < len(missing)
    fetched = []
    for i, page in enumerate(pages):
        assert "error" not in page, page
        assert page["decision_total"] == len(missing)
        assert 1 <= len(page["choices"]) <= 12
        assert ("decision_cursor" in page) == (i < len(pages) - 1)
        assert len(json.dumps(page, ensure_ascii=False).encode()) <= 8192
        for item in page["choices"]:
            node = item["id"]
            n = int(node[1:])
            assert item.get("depends_on", []) == ([f"D{n-2:02}"] if n > 2 else [])
            assert item["decision"] == expected[node]
            fetched.append(node)
    assert fetched == missing, (fetched, missing)
    assert all(expected[n] == text for n, text in shown.items())
    focus_graph("Home")
    back_to_chat()
    training = reject(STALE, "D01", packet["decision_cursor"])
    assert "decision_cursor" not in training
    tui.check_exit()
    print(
        f"PASS  {len(shown)} decisions in context, {len(missing)} recovered in {len(pages)} pages after compaction and resume, no unrelated records"
    )


if __name__ == "__main__":
    with patch.object(tui, "Provider", PathProvider), patch.dict(RECORDS, RESPONSES):
        tui.run(decision_budget)
