"""Compare actual turn settings with stock across graph resumes and handoff."""

import json
from unittest.mock import patch

import terminal as tui
from stock_handoff import mentions_graph, wait_for_stock
from workspace import back_to_chat, context, focus_graph, graph


def snapshot(thread):
    """Read only our own isolated thread, after Codex has flushed the turn."""
    (path,) = (tui.home / "sessions").rglob(f"*-{thread.name}.jsonl")
    turns = [
        event["payload"]
        for line in path.read_text().splitlines()
        if (event := json.loads(line))["type"] == "turn_context"
    ]
    assert turns
    return {
        key: turns[-1][key]
        for key in (
            "approval_policy",
            "approvals_reviewer",
            "permission_profile",
            "sandbox_policy",
        )
    }


def close():
    tui.check_exit(inline="--no-alt-screen" in tui.opts)
    tui.tmux("kill-session", "-t", "test")


def status():
    tui.send("/status")
    tui.wait_for("Session status")
    tui.key("Right")
    tui.wait_for("Permissions:")
    label = next(
        line.split("Permissions:", 1)[1].strip()
        for line in tui.screen().splitlines()
        if "Permissions:" in line
    )
    tui.key("Escape")
    tui.wait_for("Ask Codex to do anything")
    return label


def submit(text, *, graph_on, initial=False, count=None):
    if not initial:
        count = len(tui.requests)
        tui.send(text)
    tui.wait_for(f"Local response {count+1}")
    assert len(tui.requests) == count + 1
    request = tui.requests[-1]
    assert request["input"][-1]["content"][0]["text"] == text
    assert mentions_graph(request["tools"]) == graph_on
    if graph_on:
        assert context(request)["work"] == ["D01"]


def seed():
    existing = set((tui.home / "decisions").glob("*"))
    tui.start("--no-daemon", "-s", "read-only", "-a", "on-request")
    tui.send("/decisions on")
    graph()
    tui.send("create-item")
    tui.wait_for("Working · D01")
    tui.wait_for("Local response ")
    (thread,) = set((tui.home / "decisions").iterdir()) - existing
    close()
    first = snapshot(thread)
    assert first["approval_policy"] == "on-request"
    assert first["sandbox_policy"]["type"] == "read-only"
    return thread


def exercise(stock):
    thread = seed()
    baseline = tui.official_cli() if stock else tui.binary
    states = []
    with patch.object(tui, "binary", baseline):
        for i, (before, after, approval, policy) in enumerate(
            (
                (
                    ["-s", "workspace-write"],
                    ["-a", "never"],
                    "never",
                    "workspace-write",
                ),
                (
                    [],
                    ["--ask-for-approval=on-request"],
                    "on-request",
                    "workspace-write",
                ),
                (["--sandbox=read-only"], [], "on-request", "read-only"),
                (["-anever"], [], "never", "read-only"),
            )
        ):
            # A UUID, --last, picker and UUID. Include a real initial prompt.
            prompt = f"Inspect the current selection, step {i+1}."
            selector = ["--last"] if i == 1 else [] if i == 2 else [thread.name]
            count = len(tui.requests)
            tui.start(
                "--no-daemon",
                *before,
                "resume",
                *selector,
                *after,
                *([prompt] if i == 1 else []),
                pick="create-item" if i == 2 else None,
            )
            if not stock:
                graph()
                tui.wait_for("Working · D01")
            submit(prompt, graph_on=not stock, initial=i == 1, count=count)
            label = status()
            if not stock:
                focus_graph()
                back_to_chat()
            close()
            saved = snapshot(thread)
            assert saved["approval_policy"] == approval, saved
            assert saved["sandbox_policy"]["type"] == policy, saved
            states.append((label, saved))
    return thread, states


def run():
    _, expected = exercise(True)
    thread, actual = exercise(False)
    assert actual == expected, (actual, expected)
    original = (tui.home / "config.toml").read_bytes()
    # Send no turn between resume and off. The new launch settings must
    # reach stock even when there is no new turn_context on disk yet.
    tui.start(
        "--no-daemon",
        "resume",
        thread.name,
        "-s",
        "workspace-write",
        "-a",
        "on-request",
    )
    graph()
    tui.wait_for("Working · D01")
    tui.send("/decisions off")
    wait_for_stock(thread)
    submit("Check after handoff.", graph_on=False)
    assert status() == expected[1][0]
    close()
    assert snapshot(thread) == expected[1][1]
    assert (thread / "stock").is_file() and not (thread / "enabled").exists()
    # A stock-marked thread resolved by the picker redirects before any
    # graph restore. It must still receive the original command's flags.
    tui.start("--no-daemon", "resume", "--last", "-sread-only", "-a=never")
    wait_for_stock(thread)
    submit("Keep the original CLI.", graph_on=False)
    close()
    assert snapshot(thread) == expected[3][1]
    assert original == (tui.home / "config.toml").read_bytes()
    print(
        "PASS  matching stock turn profiles, status, UUID, latest, picker, initial prompt, direct handoff and stock redirect"
    )


if __name__ == "__main__":
    tui.run(run)
