"""Check a returned result at the provider boundary of a running Codex session."""

import json
import os
import subprocess
import sys
from unittest.mock import patch

import terminal as tui
from harness import IntentProvider, SEED, CSV_PROMPT, messages, turn
from stock_handoff import wait_for_stock, mentions_graph
from workspace import back_to_chat, context, focus_graph, graph


def assignment(thread, node, *args, text=None, success=True):
    return handoff(
        thread.name + "/" + node, *args, text=text, status=0 if success else 2
    )


def handoff(target, *args, text=None, status=0):
    count = len(tui.requests)
    result = subprocess.run(
        [
            tui.binary.with_name("codex-decision-tree"),
            "--handoff",
            target,
            *args,
        ],
        env=dict(os.environ, CODEX_HOME=str(tui.home)),
        cwd=tui.repo,
        input=text,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert len(tui.requests) == count
    assert result.returncode == status, result.stderr
    if status == 2:
        assert not result.stdout
        return
    return json.loads(result.stdout)


def run():
    tui.start()
    tui.send("/decisions on")
    graph()
    turn(SEED)
    tui.wait_for("Working · D06 + D07")
    (thread,) = (tui.home / "decisions").iterdir()
    sent = tui.home / "assignment.json"

    def local(*args, **kwargs):
        return assignment(thread, "D01", *args, **kwargs)

    def accept(text):
        sent.write_text(json.dumps(local("--for", "D01")))
        assert local("--attach", sent, text=text)["status"] == "attached"

    def tags():
        focus_graph("Home")
        tui.wait_for("┏◇ D01")
        tui.choose("Explore project", "Next key decision")
        tui.wait_for("┏★ D03")
        back_to_chat()

    def probe(prompt, expected):
        request = turn(prompt, "D03")
        packet = context(request)
        assert [r["text"] for r in packet["agent_results"]] == [expected], packet
        assert packet["agent_results"][0]["node"] == "D01"
        assert "user_intent" not in packet
        assert all(expected not in str(c) for c in packet["choices"])
        return request

    tags()
    first = turn("Inspect the original export.", "D03")
    assert "agent_results" not in context(first)
    old = f"Local response {len(tui.requests)}"
    summary = "The export has 23 distinct tags."
    accept(summary)
    tui.wait_for("Working · D03")
    after = probe("Check the returned count.", summary)
    assert (old in messages(after, "assistant")) == tui.portable
    old = f"Local response {len(tui.requests)}"
    revised = "The export has 17 distinct tags under normalization."
    accept(revised)
    local("--attach", sent, text="An older worker.", success=False)
    after = probe("Use the normalized count.", revised)
    assert (old in messages(after, "assistant")) == tui.portable
    assert summary not in str(context(after))
    focus_graph("End")
    tui.wait_for("┏◇ D07")
    back_to_chat()
    unrelated = turn("Inspect the schema.", "D07")
    assert "agent_results" not in context(unrelated)
    tags()
    probe("Return to tags.", revised)
    tui.send("/compact")
    tui.wait_for("Context compacted", 20)
    probe("Read the current count.", revised)
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")
    tui.start("resume", thread.name)
    tui.wait_for("Working · D03")
    probe("Resume with the same inputs.", revised)
    focus_graph("Home")
    tui.wait_for("┏◇ D01")
    back_to_chat()
    turn(CSV_PROMPT, "D01")
    tags()
    updated = context(turn("Check the new rule.", "D03"))
    assert "agent_results" not in updated and updated["user_intent"]
    sent.write_text(json.dumps(local("--for", "D01")))
    tui.send("/decisions off")
    wait_for_stock(thread)
    local("--attach", sent, text="Do not reopen", success=False)
    count = len(tui.requests)
    tui.send("Keep working in stock Codex.")
    tui.wait_for(f"Local response {count + 1}")
    assert not mentions_graph(tui.requests[-1]["tools"])
    tui.check_exit()
    print("PASS  checked results, replacement, branch, compact, resume, scope and off")


if __name__ == "__main__":
    if "--compose" not in sys.argv:
        raise SystemExit(
            "Usage: python3 tests/return_result.py bin/codex --compose [--portable]"
        )
    with patch.object(tui, "Provider", IntentProvider):
        tui.run(run)
