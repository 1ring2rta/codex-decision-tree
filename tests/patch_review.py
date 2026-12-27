"""Follow a change at D01 to code owned by D52, beyond the first review batch."""

import json
import re
import shlex
import sys
from threading import Event
from unittest.mock import patch

import implementation as project
from long_project import compact, decision
import patch_pages as pages
from reconnect import saved
import terminal as tui
from workspace import back_to_chat, context, focus_graph, graph


DONE = Event()
CHECK = "Check the updated evaluation."
CHAT = "Change D01 to hold out people. Check the scoring code."
CHANGES = [
    f"Restore participant {n} to the validation report. "
    "Keep all recorded activity windows for this participant, including the first "
    "and last window of each session. Leave the independent cohort file alone."
    for n in range(1, 25)
]


def rule_changes():
    for start in range(0, len(CHANGES), 8):
        old = [f"Exclude participant {n}." for n in range(start + 1, start + 9)]
        yield " ".join(old), [dict(quote=q, nodes=[2]) for q in old]
        restored = CHANGES[start : start + 8]
        yield " ".join(restored), [
            dict(id=n, revision=1, retire=True, release_quote=q)
            for n, q in enumerate(restored, start + 2)
        ]


RULE_CHANGES = dict(rule_changes())


def graph_edit(first):
    events = {
        item["name"]: json.loads(item["output"])
        for item in first["input"]
        if item.get("name") in ("decision_event", "decision_continuity")
    }
    edit = events["decision_event"]
    current = context(first)
    assert current["work"] == ["D01"]
    assert edit["review_count"] == 50
    assert len(edit["review"]) == 32
    assert all(r["id"] != 52 for r in edit["review"])
    previous = events["decision_continuity"]
    assert "/score.py" not in str((current, previous))
    assert [r["quote"] for r in previous["user_intent"]] == [project.RULE]
    request = yield tui.record_call(
        first,
        str(len(tui.requests)),
        dict(decisions=[], patch_cursor=previous["patch_cursor"]),
    )
    page = tui.record_result(request)
    assert page["review_only"] and "patch_cursor" not in page
    files = project.paths(page)
    assert set(files) == {"D52"} and "cohort.md" not in str(page)
    return request, edit, {**project.paths(current), **files}, None


def chat_edit(first):
    """Use the new receipt. No graph edit or new work selection occurs here."""
    assert context(first)["work"] == ["D01"]
    assert "user_intent" not in context(first)
    assert "/score.py" not in str(first["input"])
    rewrite = decision("Hold out people", id=1, revision=1, key=True)
    request = yield tui.record_call(
        first, str(len(tui.requests)), dict(decisions=[rewrite])
    )
    (edit,) = tui.record_result(request)["reviews"]
    assert edit["id"] == 1 and edit["review_count"] == 50
    assert all(r["id"] != 52 for r in edit["review"])
    request = yield tui.record_call(
        request, str(len(tui.requests)), dict(decisions=[], review_id=edit["review_id"])
    )
    records = tui.record_result(request)
    assert records["total"] == 50 and all(r["id"] != 52 for r in records["records"])
    assert "/score.py" not in str(request["input"])
    request = yield tui.record_call(
        request,
        str(len(tui.requests)),
        dict(decisions=[], patch_cursor=records["patch_cursor"]),
    )
    page = tui.record_result(request)
    assert page["review_id"] == edit["review_id"] and page["review_only"]
    assert "patch_cursor" not in page and "cohort.md" not in str(page)
    return request, edit, project.paths(page), records


def review(first, chat=False):
    request, edit, files, data = yield from (
        chat_edit(first) if chat else graph_edit(first)
    )
    assert set(files) == {"D01", "D52"}
    settings, score = files["D01"], files["D52"]
    assert re.fullmatch(r"case_[a-f0-9]{8}/settings[.]py", settings)
    assert score == settings.replace("settings.py", "score.py")

    # Compare every pending choice against the new split before keeping it.
    expected = {i: v for i, v in enumerate(project.PLAN["decisions"], 1) if i in (2, 4)}
    expected.update(
        enumerate((r for step in pages.STAGES.values() for r in step["decisions"]), 5)
    )
    pending = []
    after = 0
    entry = None
    first_page = None
    lists = 0
    while True:
        if data is None:
            request = yield tui.record_call(
                request,
                str(len(tui.requests)),
                dict(decisions=[], review_id=edit["review_id"], after_id=after),
            )
            data = tui.record_result(request)
        assert (
            len(
                json.dumps(
                    json.dumps(data, ensure_ascii=False), ensure_ascii=False
                ).encode()
            )
            <= 8192
        )
        assert data["total"] == len(expected) + (0 if chat else 1)
        lists += 1
        if not after:
            entry = data["intent_cursor"]
            first_page = data.get("intent_batch")
        else:
            assert data["intent_cursor"] == entry and "intent_batch" not in data
        assert "released_intent" not in data and "earlier_releases" not in data
        for row in data["records"]:
            n = row["id"]
            if n == 1:
                assert row["correction"] == row["decision"] == project.EDIT
                assert row["revision"] == edit["revision"]
                continue
            assert row["needs_review"] and row["decision"] == expected[n]["decision"]
            assert row["depends_on"] == expected[n]["depends_on"]
            pending.append(dict(id=n, revision=row["revision"], review="keep"))
        if "next_after_id" not in data:
            break
        assert after < data["next_after_id"]
        after = data["next_after_id"]
        data = None
    assert [r["id"] for r in pending] == sorted(expected)
    # All list pages name the same rules. Reuse the visible first batch even
    # when several more record pages separate it from the edit.
    rules, restored, seen = [], [], set()
    cursor = entry
    while cursor:
        assert cursor not in seen and len(seen) < 8
        seen.add(cursor)
        if cursor == entry and first_page:
            page = first_page
        else:
            request = yield tui.record_call(
                request,
                str(len(tui.requests)),
                dict(decisions=[], intent_cursor=cursor),
            )
            page = tui.record_result(request)
        assert page["intent_page"] == cursor and page["review_id"] == edit["review_id"]
        assert page["intent_total"] == 1
        rules.extend(page["intents"])
        restored.extend(page.get("withdrawals", ()))
        cursor = page.get("intent_cursor")
    assert rules == [dict(id=1, revision=1, nodes=[2], quote=project.RULE)]
    if chat:
        assert len(seen) >= 2
        assert restored == [
            dict(id=f"I{n:02}", release_quote=q, nodes=["D02"])
            for n, q in reversed(list(enumerate(CHANGES, 2)))
        ]
    else:
        assert first_page and len(seen) == 1 and not restored
    print(f"{lists} record pages, one rule cursor, {len(restored)} withdrawals.")
    read = yield project.tool(
        request, "exec_command", shlex.join(["cat", "--", settings, score])
    )
    for target in (project.BEFORE, project.OWNER, "from settings import LABEL, SPLIT"):
        assert target in project.output(read)
    change = (
        f"*** Begin Patch\n*** Update File: {settings}\n@@\n"
        f"-{project.BEFORE}\n+{project.AFTER}\n*** End Patch\n"
    )
    written = yield project.tool(read, "apply_patch", change)
    verified = yield project.tool(
        written, "exec_command", shlex.join(["python3", "-B", score])
    )
    assert "Human review 6900/7352" in project.output(verified)
    updates = pending.copy()
    if not chat:
        updates.insert(
            0, dict(id=1, revision=edit["revision"], decision="Hold out people")
        )
    scope = {"review_id": edit["review_id"]} if chat else {}
    for start in range(0, len(updates), 32):
        verified = yield tui.record_call(
            verified,
            str(len(tui.requests)),
            dict(decisions=updates[start : start + 32], **scope),
        )
        result = tui.record_result(verified)
        assert "error" not in result, result
    DONE.set()


def after_review(request):
    """The corrected key and the working tip survive the same short request."""
    data = context(request)
    assert data["work"] == ["D52"] and "review_cursor" not in data
    inline = {row["id"]: row for row in data["choices"] if "decision" in row}
    assert inline["D01"]["key"] and inline["D01"]["decision"] == "Hold out people"
    assert "D52" in inline and "D51" in inline and "D03" not in inline
    assert "user_intent" not in data
    found = project.paths(data)
    while token := data.get("patch_cursor"):
        request = yield tui.record_call(
            request, str(len(tui.requests)), dict(decisions=[], patch_cursor=token)
        )
        data = tui.record_result(request)
        assert "review_only" not in data and "error" not in data, data
        found.update(project.paths(data))
    assert set(found) == {"D01", "D52"}, found
    assert found["D52"] == found["D01"].replace("settings.py", "score.py")
    DONE.set()


class Provider(pages.Provider):
    def reply(self, request):
        last = request["input"][-1]
        if request.get("tools") and last.get("role") == "user":
            if changes := RULE_CHANGES.get(last["content"][0]["text"]):
                tui.requests.append(request)
                return tui.record_call(
                    request, str(len(tui.requests)), dict(decisions=[], intents=changes)
                )
        return super().reply(request)

    def reader(self, text, request):
        if text == CHAT:
            return review(request, chat=True)
        if text == "Edit D01\n" + project.EDIT:
            return review(request)
        if text == CHECK:
            return after_review(request)


def run():
    folder, tip = pages.prepare()
    assert tip == 52
    # Establish the validation population before the scorer exists. No
    # earlier work packet can then give away the path used by the lookup.
    if chat:
        for prompt in RULE_CHANGES:
            project.send("\033[200~" + prompt + "\033[201~", 2)
            assert len(tui.record_result()["saved_intents"]) == 8
    project.send(project.BUILD, 2)
    assert project.score(folder) == "Accuracy 7240/7352"
    compact()
    (thread,) = (tui.home / "decisions").iterdir()
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")
    (folder / "settings.py").write_text(project.BEFORE + "\n" + project.OWNER + "\n")
    other = folder / "cohort.md"
    other.write_text(other.read_text() + "Approved by a teammate.\n")
    preserved = [
        (p, p.read_bytes(), p.stat().st_mtime_ns) for p in (other, folder / "score.py")
    ]
    tui.start("resume", thread.name)
    graph()
    tui.wait_for("Working · D52")
    focus_graph("Home")
    if chat:
        back_to_chat()
        tui.wait_for("Next input · D01")
        tui.send(CHAT)
    else:
        tui.choose("Edit decision")
        tui.wait_for("> D01 Split by window")
        tui.send(project.EDIT)
        tui.wait_for("Downstream review · 50")
        tui.key("Enter")
    assert DONE.wait(40), "Incomplete review"
    tui.wait_for("Local response " + str(len(tui.requests)))
    assert saved(thread) == ([1] if chat else [52])
    assert project.score(folder) == "Human review 6900/7352"
    for p, content, mtime in preserved:
        assert p.read_bytes() == content and p.stat().st_mtime_ns == mtime
    if chat:
        active = context(project.send("Check the split again."))
        assert active["work"] == ["D01"] and set(project.paths(active)) == {"D01"}
        assert "user_intent" not in active and "intent_cursor" not in active
        assert "released_intent" not in active
        assert "review_cursor" not in active and "patch_cursor" not in active
        assert saved(thread) == [1]
        focus_graph("End")
        back_to_chat()
        tui.wait_for("Next input · D52")
    DONE.clear()
    check = len(tui.requests)
    tui.send(CHECK)
    assert DONE.wait(15), "The next selection did not recover both files"
    tui.wait_for("Local response " + str(len(tui.requests)))
    assert saved(thread) == [52]
    packet = context(tui.requests[check])
    sent = sum("decision" in row for row in packet["choices"])
    assert len(packet["choices"]) + packet["omitted_count"] == 49
    tui.wait_for(f"{sent} of 49 decisions")
    tui.wait_for(f"{49 - sent} decisions on request")
    tui.check_exit()
    route = "Chat" if chat else "Graph"
    print(
        f"PASS  {route} edit reached D52 from D01. Kept all 50 choices and the local label."
    )


if __name__ == "__main__":
    chat = "--chat" in sys.argv
    if chat:
        sys.argv.remove("--chat")
    with (
        patch.object(tui, "Provider", Provider),
        patch.dict(project.FILES, D52=("score.py", project.SCORER)),
    ):
        tui.run(run, patches=True)
