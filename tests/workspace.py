"""Exercise the default graph workspace against the real CLI and a loopback provider."""

import json
import sqlite3

import terminal as tui
from terminal import key, requests, screen, send, type_text, wait_for


def graph():
    wait_for("Project graph")
    # The legacy sidebar advertises "Project graph" in its footer too.
    assert screen().splitlines()[0].lstrip().startswith("Project graph")


def focus_graph(*keys, command="/decision"):
    count = len(requests)
    send(command)
    wait_for("Esc Chat")
    graph()
    assert not tui.cursor()[2] and "Ask Codex to do anything" in screen()
    assert len(requests) == count
    if keys:
        key(*keys)


def back_to_chat():
    key("Escape")
    wait_for("/decision Graph")
    graph()
    assert tui.cursor()[2]


def click(text, offset=0):
    wait_for(text)
    y, x = next(
        (y, line.index(text) + 1 + offset)
        for y, line in enumerate(screen().splitlines(), 1)
        if text in line
    )
    type_text(f"\033[<0;{x};{y}M\033[<0;{x};{y}m")


def context(req):
    # The portable adapter sends untrusted additionalContext. The native
    # composer projects the same choices afresh on every model request.
    packets = [
        item["output"]
        for item in req["input"]
        if item.get("name") == "decision_context"
    ]
    if packets:
        return json.loads(packets[-1])
    assert not tui.portable, "Expected portable decision_context"
    return tui.projection(req)


def reply(number, text, *work, tool=False, after=()):
    wait_for(f"Local response {number}")
    graph()
    assert len(requests) == number
    req = requests[-2 if tool else -1]
    last = req["input"][-1]
    assert tui.active(req)
    assert last["role"] == "user" and last["content"][0]["text"] == text, last
    if work:
        packet = context(req)
        assert packet["work"] == list(work), packet
        if after:
            assert tool
            updated = (
                tui.record_result()["decision_context"]
                if tui.portable
                else tui.projection(requests[-1])
            )
            assert updated["work"] == list(after), updated
        elif tool:
            assert context(requests[-1])["work"] == list(work)
        return [row["id"] for row in packet["choices"]]


def native_prompts():
    count = len(requests)
    send("/model")
    wait_for("Select Model and Effort")
    key("Escape")
    graph()
    send("/plan")
    wait_for("Plan mode")
    assert len(requests) == count
    # Deliver a question while a full-screen graph control owns the keys.
    # The native prompt needs both the display and the arrows until answered.
    tui.waiting.clear()
    tui.hold.clear()
    prompt = "wait-for-steer workspace-question"
    send(prompt)
    assert tui.waiting.wait(5)
    focus_graph()
    key("Enter")
    wait_for("Work from here")
    tui.hold.set()
    wait_for("Which export format should we preview?")
    wait_for("2. JSON")
    key("Down", "Enter")
    wait_for("Work from here")
    key("Escape")
    back_to_chat()
    reply(count + 2, prompt, "D11", tool=True)
    result = json.loads(requests[-1]["input"][-1]["output"])
    assert result["answers"]["format"]["answers"] == ["JSON"]


def chat_history(inline):
    """Read the actual native conversation above the prompt without selecting a card."""
    count = len(requests)
    if inline:
        key("C-t")
        wait_for("pgup/pgdn to page")
        key("PageUp", "Home")
        wait_for("› create-item")
        key("End", "C-t")
    else:
        for leave in ("Enter", "Escape"):
            key("PageUp")
            wait_for("Back to bottom")
            assert "› continue-manifest" not in screen()
            key(leave)
            wait_for("› continue-manifest")
            assert "Back to bottom" not in screen()
            graph()
        key("PageUp")
        wait_for("Back to bottom")
        key("PageDown", "PageDown", "PageDown")
        assert "Back to bottom" not in screen()
    wait_for("› Ask Codex to do anything")
    graph()
    assert "Working · D11" in screen() and count == len(requests)
    focus_graph("Home", "Down")
    back_to_chat()
    wait_for("Next input · ")
    assert "Working · D11" in screen() and count == len(requests)
    focus_graph("End")
    wait_for("┏◇ D11")
    back_to_chat()


def edit_key(thread):
    # Only the D03 subtree needs review. Later work on D08–D11 remains
    # relevant to the repair, without becoming part of the review itself.
    focus_graph()
    tui.choose("Explore project", "Next key decision")
    wait_for("┏★ D03")
    tui.choose("Accept locally")
    tui.choose("Edit decision")
    wait_for("> D03 Lowercase tags")
    send("Preserve tag case")
    wait_for("Downstream review · 3")
    assert len(requests) == 12
    key("Enter")
    assert tui.review_ready.wait(5)
    graph()
    wait_for("Working · D11")
    items = requests[-1]["input"]
    extra = {
        item["name"]: json.loads(item["output"])
        for item in items
        if item.get("name") in ("decision_continuity", "decision_event")
    }
    assert {r["id"] for r in extra["decision_event"]["review"]} == {4, 5, 6}
    live = extra["decision_continuity"]["live_context"]
    assert any(
        r["id"] == 11 and r["decision"] == "Ship a single manifest" for r in live
    )
    tui.review_hold.set()
    reply(14, "Edit D03\nPreserve tag case", tool=True)
    wait_for("Working · D11")
    with sqlite3.connect(thread / "board.sqlite3") as db:
        rows = {
            n: json.loads(payload)
            for n, payload in db.execute("SELECT id,payload FROM events ORDER BY seq")
        }
        assert json.loads(db.execute("SELECT nodes FROM working").fetchone()[0]) == [11]
    assert rows[3]["value"]["decision"] == "Preserve tag case"
    assert rows[5]["retired"] and rows[6]["value"]["decision"] == "Index exact tags"
    assert not any(r.get("needs_review") for r in rows.values())
    assert all(rows[n]["revision"] == 1 for n in range(7, 12))
    send("continue-manifest")
    assert reply(15, "continue-manifest", "D11") == ["D11", "D09", "D10", "D08"]


def workspace():
    inline = "--no-alt-screen" in tui.opts
    tui.start()
    send("/decisions on")
    graph()
    wait_for("No active decisions")
    assert not requests
    key("Up")
    tui.type_text("/dec")
    wait_for("focus graph · Enter")
    key("C-u")
    send("create-item")
    reply(2, "create-item", tool=True)
    first = requests[0]["input"]
    assert "<external_decision_context>" not in json.dumps(first)
    assert not any(item.get("name") == "decision_context" for item in first)
    wait_for("Use CSV only")
    wait_for("Working · D01")
    focus_graph()
    click("Enter Actions")
    details = tuple(tui.fixture[k] for k in ("decision", "reason", "impact"))
    wait_for("D01   Actions", also=("Why", "Impact", *details))
    click("View details")
    wait_for("Esc Back")
    click("Esc Back")
    click("Context")
    wait_for("Main input")
    wait_for("Esc Back")
    key("Escape")
    wait_for("Enter Actions")
    back_to_chat()
    assert len(requests) == 2

    send("graph-fixture")
    assert reply(4, "graph-fixture", "D01", tool=True, after=("D06", "D07")) == ["D01"]
    wait_for("Working · D06 + D07")
    # The native prompt can recall both messages and return to empty.
    # This must leave both working branches and the cursor alone.
    key("Up")
    wait_for("› graph-fixture")
    key("Up")
    wait_for("› create-item")
    key("Down", "Down")
    wait_for("› Ask Codex to do anything")
    assert "Working · D06 + D07" in screen() and len(requests) == 4
    key("Home", "Right", "End")
    if not inline:
        key("Left")
        wait_for("Command Center")
        key("Escape")
        wait_for("› Ask Codex to do anything")
        key("Right")
    wait_for("┏◇ D06")
    assert "Next input" not in screen()
    focus_graph("Home")
    wait_for("┏◇ D01")
    key("Right")
    wait_for("┏◇ D02")
    key("Down")
    wait_for("┏◇ D07")
    key("Up")
    wait_for("┏◇ D02")
    key("Up")
    wait_for("┏★ D03")
    key("End")
    wait_for("┏◇ D07")
    back_to_chat()
    wait_for("Next input · D07")
    assert "Working · D06 + D07" in screen() and len(requests) == 4

    # The first letter is also a list shortcut. With a draft, Home and
    # arrows belong to the native editor, not the map above it.
    type_text("join-pathx")
    wait_for("› join-pathx")
    key("Home", "Right", "End", "BSpace")
    wait_for("› join-path")
    x, y, visible = tui.cursor()
    assert visible and "join-path" in screen().splitlines()[y][:x]
    assert "┏◇ D07" in screen()
    key("Enter")
    assert reply(5, "join-path", "D07") == ["D07"]

    focus_graph("Home")
    back_to_chat()
    key("Up")
    wait_for("› join-path")
    key("Home", "Right", "End")
    assert "┏◇ D01" in screen() and "Working · D07" in screen()
    key("C-u")
    wait_for("› Ask Codex to do anything")
    focus_graph()
    click("Preview")
    wait_for("● D01")
    wait_for("Esc Back")
    click("Esc Back")
    wait_for("┏◇ D01")
    assert "Working · D07" in screen() and len(requests) == 5
    click("Enter Connections")
    wait_for("Downstream", also=("D01   Actions", "Why", "Impact", *details))
    click("Explore project")
    click("‹ Explore project")
    scope = "Chat only" if tui.portable else "Working"
    assert f"{scope} · D07" in screen() and len(requests) == 5
    click("Work from here")
    wait_for("/decision Graph")
    assert tui.cursor()[2] and len(requests) == 5
    graph()
    wait_for("Working · D01")
    send("wait-for-steer")
    assert tui.waiting.wait(5)
    wait_for("esc to interrupt")
    graph()
    if not inline:
        key("PageUp")
        wait_for("Back to bottom")
        key("Escape")
        assert "Back to bottom" not in screen()
        assert "esc to interrupt" in screen()
        graph()
    tui.hold.set()
    reply(6, "wait-for-steer", "D01")

    # Let the next two turns advance the selection without reopening the
    # graph. A fork must keep both tips when typing directly into the join.
    send("derived-fixture")
    reply(8, "derived-fixture", "D01", tool=True, after=("D08",))
    wait_for("Working · D08")
    wait_for("Publish the tag map")
    send("fork-work-fixture")
    reply(10, "fork-work-fixture", "D08", tool=True, after=("D09", "D10"))
    wait_for("Working · D09 + D10")
    # A click is a preview. Return to the whole fork before sending the join.
    focus_graph("Home")
    wait_for("┏◇ D01")
    click("Bundle files")
    wait_for("┏◇ D02")
    click("D10")
    wait_for("┏◇ D10")
    click("From D08", len("From "))
    wait_for("┏◇ D08")
    click("‹ Back")
    wait_for("┏◇ D10")
    click("Working · D09 + D10")
    wait_for("/decision Graph")
    wait_for("┏◇ D09")
    assert "Next input" not in screen() and tui.cursor()[2]
    assert len(requests) == 10
    send("join-work-fixture")
    reply(12, "join-work-fixture", "D09", "D10", tool=True, after=("D11",))
    wait_for("Working · D11")
    wait_for("Ship a single manifest")
    (thread,) = (tui.home / "decisions").iterdir()
    edit_key(thread)
    tui.check_exit(inline=inline)
    tui.tmux("kill-session", "-t", "test")

    tui.start("resume", thread.name)
    graph()
    wait_for("Working · D11")
    # The first arrow after a restart still belongs to the native history.
    key("Up")
    wait_for("› continue-manifest")
    key("Down")
    wait_for("› Ask Codex to do anything")
    assert "Working · D11" in screen()
    assert len(requests) == 15
    chat_history(inline)
    tui.tmux("resize-window", "-t", "test", "-x", "82", "-y", "25")
    type_text("\033[200~keep 中文\033[201~")
    wait_for("› keep 中文")
    graph()
    key("Enter")
    assert reply(16, "keep 中文", "D11") == ["D11", "D09", "D10", "D08"]
    # Send immediately after resize. A partially drawn frame can briefly
    # hide the native cursor without opening a picker.
    tui.tmux("resize-window", "-t", "test", "-x", "148", "-y", "38")
    focus_graph()
    back_to_chat()
    tui.tmux("resize-window", "-t", "test", "-x", "112", "-y", "32")
    focus_graph(command="/decisions")
    back_to_chat()
    tui.tmux("resize-window", "-t", "test", "-x", "148", "-y", "38")
    native_prompts()

    send("/decisions off")
    tui.wait_for_stock(thread)
    assert (thread / "stock").is_file() and not (thread / "enabled").exists()
    type_text("/")
    wait_for("› /model")
    assert "/decisions" not in screen() and "Project graph" not in screen()
    key("C-u")
    send("stock-after-workspace")
    wait_for("Local response 19")
    assert "mcp__codex_decisions" not in json.dumps(requests[-1]["tools"])
    assert "stock-after-workspace" == requests[-1]["input"][-1]["content"][0]["text"]
    tui.check_exit(inline=inline)
    assert f"codex resume {thread.name}" in screen()
    print(
        "PASS  graph workspace, native editing and prompts, work context, live turns, follow, resize, resume and stock handoff"
    )


if __name__ == "__main__":
    tui.run(workspace)
