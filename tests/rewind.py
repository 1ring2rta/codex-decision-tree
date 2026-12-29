"""Edit an earlier Codex prompt, then check the next request after compaction."""

import json
from unittest.mock import patch

import terminal as tui
from harness import IntentProvider, RECORDS, messages, turn
from long_project import compact
from workspace import back_to_chat, context, focus_graph, graph


KEEP = "Keep exports uncompressed."
OLD = "Archive the draft."
RULE = "Always zip the archived exports."
EXTRA = "Name the archive by month."
ASK = "Should the archive use a date prefix?"
REPLACEMENT = "Archive the approved release."
RULES = {
    KEEP: dict(decisions=[tui.fixture], intents=[dict(quote=KEEP, project=True)]),
    RULE
    + " "
    + EXTRA: dict(
        decisions=[],
        intents=[
            dict(id=1, revision=1, quote=RULE, project=True),
            dict(quote=EXTRA, nodes=[1]),
        ],
    ),
}


RESTORED = [dict(id="I01", revision=3, quote=KEEP, project=True)]


def seed():
    tui.start()
    tui.send("/decisions on")
    graph()
    turn(KEEP)
    tui.wait_for("Working · D01")
    turn("Check the export.", "D01")
    kept = f"Local response {len(tui.requests)}"
    turn(OLD, "D01")
    removed = f"Local response {len(tui.requests)}"
    turn(RULE + " " + EXTRA, "D01")
    focus_graph()
    tui.choose("More actions", "Ask once")
    tui.wait_for("Ask · D01")
    answer = f"Local response {len(tui.requests)+1}"
    tui.send(ASK)
    tui.wait_for(answer)
    tui.wait_for("Working · D01")
    active = context(tui.requests[-1])["user_intent"]
    assert {item["quote"] for item in active} == {RULE, EXTRA}
    return kept, removed, answer


def edit_previous():
    # The two Esc presses belong to the native transcript browser.
    tui.wait_for("Ask Codex to do anything")
    tui.key("Escape")
    tui.key("Escape")
    tui.wait_for("Browsing transcript")
    tui.key("Left", "Left", "Enter")
    tui.wait_for("Conversation reverted to this point", 20)
    tui.wait_for("› " + OLD)
    tui.key("End", "C-u")
    tui.wait_for("Ask Codex to do anything")


def check_request(request, kept, removed, answer):
    assert OLD not in messages(request, "user")
    assert kept in messages(request, "assistant")
    assert context(request)["user_intent"] == RESTORED
    for text in (RULE, EXTRA, ASK, removed, answer):
        assert text not in json.dumps(request["input"]), text


def check_after_restart(kept, removed, answer, resume_with=None):
    compact()
    (thread,) = (tui.home / "decisions").iterdir()
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")
    if resume_with:
        tui.switch_installation(resume_with)
    tui.start("resume", thread.name)
    graph()
    tui.wait_for("Working · D01")
    request = turn("Check the retained archive.", "D01")
    packet = context(request)
    assert packet["user_intent"] == RESTORED
    if not tui.portable:
        assert kept in str(packet["prior_replies"])
    for text in (OLD, RULE, EXTRA, ASK, removed, answer):
        assert text not in str(packet), text
    focus_graph("Down")
    tui.key("Enter")
    display = tui.wait_for("Reverted", also=(ASK, "Esc Map"))
    assert answer not in display.split("Esc Map")[0]
    tui.key("Escape")
    tui.wait_for("Esc Chat")
    tui.choose("Explore project", "View details")
    tui.wait_for("Earlier answer", also=(answer, "Esc Back"))
    tui.key("Escape")
    tui.wait_for("Esc Chat")
    back_to_chat()
    tui.wait_for("Next input · C01")
    material = context(turn("Check this discussion.", "C01"))["material"]
    assert material[0]["reply_status"] == "reverted", material
    assert ASK not in str(material) and answer not in str(material)
    tui.check_exit()


def rewind(resume_with):
    replies = seed()
    edit_previous()
    check_request(turn(REPLACEMENT, "D01"), *replies)
    check_after_restart(*replies, resume_with=resume_with)
    print("PASS  rewind, edit, compact, resume, retained and withdrawn evidence")


if __name__ == "__main__":
    resume_with = tui.resume_executable()
    with patch.object(tui, "Provider", IntentProvider), patch.dict(RECORDS, RULES):
        tui.run(lambda: rewind(resume_with))
