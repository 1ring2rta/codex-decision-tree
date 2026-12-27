"""Read the exact remainder of one request in a real Codex session."""

import json
from threading import Event
from unittest.mock import patch

import terminal as tui
from harness import IntentProvider, RECORDS, turn
from long_project import compact, decision
from workspace import back_to_chat, context, focus_graph, graph, reply


SEED = "Prepare two training reports and an independent deployment note."
GLOBAL = [
    f"Collection {i:02}. Retain the train and test counts for each participant. "
    "Every exported table must cite its source, record the sampling rate, and "
    "include the identity of the fold in the first column. Keep the original label order."
    for i in range(1, 29)
]
LOCAL = [
    "Validation only: macro F1 by subject.",
    "Test only: accuracy by window.",
    "Compare both metrics without averaging them.",
    "Deployment: require a single executable.",
]
CHECK = "Check the combined report."
RESTORED = "Check the saved scope after resume."
STALE = "Verify the deployment note."
RESPONSES = {
    SEED: dict(
        decisions=[
            decision("Build validation table"),
            decision("Build test table"),
            decision("Evaluate both", 1, 2),
            decision("Build deployment note"),
        ]
    ),
}
for i in range(0, len(GLOBAL), 4):
    batch = GLOBAL[i : i + 4]
    RESPONSES[" ".join(batch)] = dict(
        decisions=[], intents=[dict(quote=quote, project=True) for quote in batch]
    )
RESPONSES[" ".join(LOCAL)] = dict(
    decisions=[],
    intents=[dict(quote=quote, nodes=[n]) for n, quote in enumerate(LOCAL, 1)],
)


class BudgetProvider(IntentProvider):
    pages = []
    done = Event()
    reading = False

    def arguments(self, request):
        last = request["input"][-1]
        if last.get("role") == "user" and last["content"][0]["text"] == CHECK:
            data = context(request)
            BudgetProvider.reading = True
        elif self.reading and "output" in last:
            data = tui.record_result(request)
            self.pages.append(data)
        else:
            return super().arguments(request)
        if "intent_cursor" in data and len(self.pages) < 8:
            return dict(decisions=[], intent_cursor=data["intent_cursor"])
        BudgetProvider.reading = False
        self.done.set()


def verify(packet):
    assert packet["work"] == ["D03"]
    loaded = packet["user_intent"]
    assert packet["omitted_intent_count"] == len(GLOBAL) + 3 - len(loaded)
    assert {r["quote"]: r["nodes"] for r in loaded if "nodes" in r} == {
        q: [f"D{n:02}"] for n, q in enumerate(LOCAL[:3], 1)
    }, loaded
    assert any(r.get("project") for r in loaded)
    assert LOCAL[3] not in json.dumps(packet)
    assert "intent_cursor" in packet


def context_budget():
    tui.start()
    tui.send("/decisions on")
    graph()
    turn(SEED)
    tui.wait_for("Working · D03 + D04")
    for message in list(RESPONSES)[1:]:
        index = len(tui.requests)
        tui.send("\033[200~" + message + "\033[201~")
        reply(index + 2, message, tool=True)
        assert "saved_intents" in tui.record_result()
    focus_graph("Home", "Right")
    back_to_chat()
    before = context(turn("Prepare a comparison.", "D03"))
    verify(before)
    tui.wait_for("D01  Validation only")
    tui.wait_for("D02  Test only")
    tui.wait_for(f"{len(before['user_intent'])}/{len(GLOBAL)+3} in context")
    tui.wait_for(f"shown · {before['omitted_intent_count']} more on request")
    assert before["intent_cursor"] not in tui.screen()
    compact()
    (thread,) = (tui.home / "decisions").iterdir()
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")
    tui.start("resume", thread.name)
    tui.wait_for("Working · D03")
    RECORDS[RESTORED] = dict(decisions=[], intent_cursor=before["intent_cursor"])
    index = len(tui.requests)
    tui.send(RESTORED)
    reply(index + 2, RESTORED, "D03", tool=True)
    restored = context(tui.requests[index])
    verify(restored)
    assert restored["intent_cursor"] != before["intent_cursor"]
    assert "intent_cursor" in tui.record_result()["error"]
    index = len(tui.requests)
    tui.send(CHECK)
    assert BudgetProvider.done.wait(15), "The provider did not finish paging"
    pages = BudgetProvider.pages
    tui.wait_for(f"Local response {index + len(pages) + 1}")
    packet = context(tui.requests[index])
    verify(packet)
    assert packet["user_intent"] == before["user_intent"]
    assert len(pages) >= 2, [list(page) for page in pages]
    omitted = packet["omitted_intent_count"]
    loaded = {int(r["id"][1:]): r["quote"] for r in packet["user_intent"]}
    for n, page in enumerate(pages):
        assert "error" not in page, page
        assert page["intent_total"] == omitted and page["intents"]
        previous = pages[n - 1] if n else packet
        assert page["intent_page"] == previous["intent_cursor"]
        assert ("intent_cursor" in page) == (n < len(pages) - 1)
        assert len(json.dumps(page, ensure_ascii=False).encode()) <= 4096
        for row in page["intents"]:
            assert row["id"] not in loaded
            loaded[row["id"]] = row["quote"]
    assert loaded == dict(enumerate(GLOBAL + LOCAL[:3], 1))

    # A cursor embedded in native history cannot redirect a later request.
    focus_graph("End")
    back_to_chat()
    RECORDS[STALE] = dict(decisions=[], intent_cursor=packet["intent_cursor"])
    index = len(tui.requests)
    tui.send(STALE)
    reply(index + 2, STALE, "D04", tool=True)
    assert "intent_cursor" in tui.record_result()["error"]
    deployment = context(tui.requests[index])
    assert [r["quote"] for r in deployment["user_intent"] if "nodes" in r] == [LOCAL[3]]
    tui.check_exit()
    print(
        f"PASS  {len(loaded)} rules after compaction and resume, {omitted} in {len(pages)} additional pages, expired cursors rejected"
    )


if __name__ == "__main__":
    with patch.object(tui, "Provider", BudgetProvider), patch.dict(RECORDS, RESPONSES):
        tui.run(context_budget)
