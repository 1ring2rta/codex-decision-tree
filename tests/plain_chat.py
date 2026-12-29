"""Compare the first request of six chat turns without interacting with the graph."""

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
        if write:
            assert "saved" in tui.record_result()
        packet = context(request) if RECORDS and turn > 1 else {}
        work = packet.get("work", [])
        choices = [d["id"] for d in packet.get("choices", [])]
        rules = [d["id"] for d in packet.get("user_intent", [])]
        if RECORDS and turn > 1:
            if turn < 4:
                expected = ["D01"]
            elif turn < 6:
                expected = ["D02", "D01"]
            else:
                expected = ["D03"]
            assert choices == expected and work == expected[:1]
            assert rules == (["I01"] if turn < 6 else [])
        users = messages(request, "user")
        delivered = [i for i, text in enumerate(PROMPTS, 1) if text in users]
        assert delivered == list(range(1, turn + 1))
        previous = messages(request, "assistant")
        visible = [n for n, text in replies.items() if text in previous]
        # The topic change is recorded *after* the fifth prompt arrives.
        scoped = RECORDS and not tui.portable and turn == 6
        assert visible == ([5] if scoped else list(replies))
        replies[turn] = f"Local response {count}"
        print(
            json.dumps(
                dict(
                    turn=turn,
                    prompt=prompt,
                    work=work,
                    decisions=choices,
                    rules=rules,
                    assistant=visible,
                    user=delivered,
                    model_requests=count - first,
                    record_call=write,
                )
            )
        )
    tui.check_exit()


if __name__ == "__main__":
    flags = {"--stock", "--quiet-map"}.intersection(sys.argv[2:])
    for flag in flags:
        sys.argv.remove(flag)
    sys.argv.append("--compose")
    with (
        patch.object(tui, "Provider", IntentProvider),
        patch.dict(RECORDS, {} if flags else WRITES, clear=True),
    ):
        tui.run(lambda: replay(tracking="--stock" not in flags))
