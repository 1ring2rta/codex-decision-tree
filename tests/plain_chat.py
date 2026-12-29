"""Compare ordinary chat requests. Use --round-trip to revisit both tasks."""

import json
import sys
from unittest.mock import patch

from harness import IntentProvider, RECORDS, messages
from long_project import decision
import terminal as tui
from workspace import context


RULE = "Preserve file order in the web export."
PROMPTS = (
    "Plan a file export for users of the web dashboard. " + RULE,
    "Explain how the web export handles empty rows.",
    "Add a web export preview.",
    "What will users see in that preview?",
    "Now design an independent command-line log viewer.",
    "Explain the log viewer defaults.",
)
WRITES = {
    PROMPTS[0]: dict(
        decisions=[decision("Download an archive from the web dashboard")],
        intents=[dict(quote=RULE, nodes=[1])],
    ),
    PROMPTS[2]: dict(
        decisions=[decision("Show the first five export rows in a preview", 1)]
    ),
    PROMPTS[4]: dict(
        decisions=[decision("Use a scrollable log viewer in the terminal")]
    ),
}
RETURN = (
    "Back to the dashboard. Add a way to dismiss the file export preview.",
    "What does dismissing the preview do?",
    "Make the log viewer searchable.",
    "Which shortcuts search the log viewer?",
)
RETURN_WRITES = {
    RETURN[0]: dict(
        decisions=[decision("Dismiss the web preview by clicking outside it", 2)]
    ),
    RETURN[2]: dict(
        decisions=[decision("Search the log viewer with a slash prompt", 3)]
    ),
}


def snapshot(request, turn, replies, *, after=False):
    # Retiring the first-map invitation must not append another copy of
    # the recording rules, even if Main never writes a decision.
    developer = messages(request, "developer")
    rules_text = [s for s in developer if "Decision tracking is ON" in s]
    assert len(rules_text) == int(tui.active(request))
    assert all("Organize it now" not in s for s in rules_text)
    assert sum("Organize it now" in s for s in developer) == len(rules_text)
    if after:
        receipt = tui.record_result(request)
        assert "saved" in receipt and "work_cursor" not in receipt
        packet = (
            receipt["decision_context"] if tui.portable else tui.projection(request)
        )
    elif RECORDS and turn > 1:
        packet = context(request)
    else:
        assert not any(
            item.get("name") == "decision_context" for item in request["input"]
        )
        assert not any(
            msg.startswith("<external_decision_context>")
            for msg in messages(request, "user")
        )
        packet = {}

    # At each write the second request should already use the selection
    # that the next ordinary turn will inherit.
    stage = turn + int(after)
    work = packet.get("work", [])
    choices = [d["id"] for d in packet.get("choices", [])]
    rules = [d["id"] for d in packet.get("user_intent", [])]
    if RECORDS and stage > 1:
        if stage < 4:
            expected = ["D01"]
        elif stage < 6:
            expected = ["D02", "D01"]
        elif stage < 8:
            expected = ["D03"]
        elif stage < 10:
            expected = ["D04", "D02", "D01"]
        else:
            expected = ["D05", "D03"]
        assert choices == expected and work == expected[:1]
        assert rules == (["I01"] if "D01" in expected else [])
    users = messages(request, "user")
    delivered = [i for i, text in enumerate(PROMPTS, 1) if text in users]
    assert delivered == list(range(1, turn + 1))
    previous = messages(request, "assistant")
    visible = [n for n, text in replies.items() if text in previous]
    expected_replies = list(replies)
    if RECORDS and not tui.portable:
        # Turns 5, 6, 9 and 10 concern only the log viewer. Check both
        # directions, including the request immediately after a write.
        viewer = "D03" in choices
        expected_replies = [n for n in replies if (n in (5, 6, 9, 10)) == viewer]
    assert visible == expected_replies, (turn, after, visible, expected_replies)
    return dict(
        work=work, decisions=choices, rules=rules, assistant=visible, user=delivered
    )


def replay(*, tracking):
    tui.start()
    replies = {}
    for turn, prompt in enumerate(PROMPTS, 1):
        first = len(tui.requests)
        write = prompt in RECORDS
        count = first + 1 + write
        tui.send(prompt)
        tui.wait_for(f"Local response {count}", timeout=16)
        assert len(tui.requests) == count
        request = tui.requests[first]
        assert tui.active(request) == tracking
        row = dict(
            turn=turn,
            prompt=prompt,
            **snapshot(request, turn, replies),
            model_requests=count - first,
            record_call=write,
        )
        if write:
            row["after_record"] = snapshot(tui.requests[-1], turn, replies, after=True)
        replies[turn] = f"Local response {count}"
        print(json.dumps(row))
    tui.check_exit()


if __name__ == "__main__":
    if "--round-trip" in sys.argv[2:]:
        sys.argv.remove("--round-trip")
        PROMPTS += RETURN
        WRITES.update(RETURN_WRITES)
    flags = {"--stock", "--quiet-map"}.intersection(sys.argv[2:])
    for flag in flags:
        sys.argv.remove(flag)
    sys.argv.append("--compose")
    with (
        patch.object(tui, "Provider", IntentProvider),
        patch.dict(RECORDS, {} if flags else WRITES, clear=True),
    ):
        tui.run(lambda: replay(tracking="--stock" not in flags))
