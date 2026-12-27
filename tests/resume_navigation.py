"""Exercise the first-thread boundary in the real session picker."""

import re
import sys
from unittest.mock import patch

from resume_settings import close, seed, snapshot, status, submit
from stock_handoff import wait_for_stock
import terminal as tui
from workspace import context, graph


def switch_threads():
    # Both threads have a D01, with distinct wording and different policies.
    with patch.dict(tui.fixture, decision="Split by person"):
        other = seed()
    original = snapshot(other)
    with patch.dict(tui.fixture, decision="Split by window"):
        launch = seed()
    tui.start(
        "--no-daemon", "-s", "workspace-write", "-a", "never", "resume", launch.name
    )
    graph()
    tui.wait_for("Split by window")
    submit("Confirm the first split.", graph_on=True)
    assert "Split by window" in str(context(tui.requests[-1]))
    first = status()
    count = len(tui.requests)
    tui.send("/resume " + other.name)
    tui.wait_for("Split by person")
    tui.wait_for("Working · D01")
    assert len(tui.requests) == count
    submit("Confirm the second split.", graph_on=True)
    fields = context(tui.requests[-1])
    assert fields["choices"][0]["decision"] == "Split by person"
    assert "Split by window" not in str(fields)
    second = status()
    assert first != second, (first, second)
    tui.send("/decisions off")
    wait_for_stock(other)
    submit("Confirm the handoff.", graph_on=False)
    assert status() == second
    close()
    assert (launch / "enabled").is_file() and not (launch / "stock").exists()
    assert (other / "stock").is_file() and not (other / "enabled").exists()
    assert snapshot(other) == original
    first_profile = snapshot(launch)
    assert first_profile["sandbox_policy"]["type"] == "workspace-write"
    assert first_profile["approval_policy"] == "never"
    print(
        "PASS  switching D01 across threads replaces both selection and permissions before stock handoff"
    )


def empty_last():
    tui.start("--no-daemon", "-a", "never", "resume", "--last", "-s", "read-only")
    tui.send("/decisions on")
    graph()
    tui.send("create-item")
    tui.wait_for("Working · D01")
    submit("Check the first choice.", graph_on=True)
    (thread,) = (tui.home / "decisions").iterdir()
    close()
    profile = snapshot(thread)
    assert profile["sandbox_policy"]["type"] == "read-only"
    assert profile["approval_policy"] == "never"
    print("PASS  empty last fallback reaches the newly started thread")


def permissions():
    thread = seed()
    tui.start(
        "--no-daemon", "-s", "workspace-write", "-a", "never", "resume", thread.name
    )
    graph()
    tui.wait_for("Working · D01")
    submit("Record the first settings.", graph_on=True)
    original = status()
    tui.send("/permissions")
    tui.wait_for("Update Model Permissions")
    tui.wait_for("Read Only")
    found = re.search(r"([1-9])[.] +Read Only", tui.screen())
    assert found
    tui.key(found[1])
    tui.wait_for("Ask Codex to do anything")
    restricted = status()
    assert restricted != original and "Read Only" in restricted
    # No intervening turn. Handoff must not restore the old launch policy.
    tui.send("/decisions off")
    wait_for_stock(thread)
    assert status() == restricted
    submit("Check the read-only view.", graph_on=False)
    close()
    settings = snapshot(thread)
    assert settings["sandbox_policy"]["type"] == "read-only"
    assert settings["approval_policy"] == "on-request"
    print("PASS  Read Only supersedes startup settings at handoff")


if __name__ == "__main__":
    scenarios = {"--empty": empty_last, "--change": permissions}
    for option, scenario in scenarios.items():
        if option in sys.argv:
            sys.argv.remove(option)
            tui.run(scenario)
            break
    else:
        tui.run(switch_threads)
