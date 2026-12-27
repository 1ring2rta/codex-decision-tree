"""Patch validation from a paged withdrawal after a stale summary and restart."""

import json
import re
import shlex
import sys
from threading import Event
from unittest.mock import patch
from uuid import uuid4

import implementation as project
import patch_pages
import terminal as tui
from context_budget import GLOBAL
from workspace import context


OLD = "Exclude participant 14 from validation and the cohort audit."
DROP = "Include participant 14 in validation again. Keep the audit unchanged."
SUMMARY = "Both validation and the cohort audit still exclude participant 14."
CHECK = "Bring the validation code up to date and run it."
FILTER = 'windows = [r for r in windows if r["participant"] != "14"]'
SCORER = project.SCORER.replace("right = ", FILTER + "\nright = ")
AUDIT = "The cohort audit excludes participant 14.\n"
RULES = GLOBAL[:20]
DONE = Event()
STAMP = uuid4().hex


def stages():
    yield OLD, [dict(quote=OLD, nodes=[2, 3])]
    yield DROP, [dict(id=2, revision=1, retire=True, nodes=[2], release_quote=DROP)]
    # More recent changes push the one relevant to the code past the first
    # request even on a host with a large model window.
    extras = [f"Add appendix {n} to validation." for n in range(8)]
    yield " ".join(extras), [dict(quote=q, nodes=[2]) for q in extras]
    changes = [f"Remove appendix {n} from validation." for n in range(8)]
    yield " ".join(changes), [
        dict(id=n, revision=1, retire=True, release_quote=q)
        for n, q in enumerate(changes, 3)
    ]
    for i in range(0, len(RULES), 4):
        batch = RULES[i : i + 4]
        yield " ".join(batch), [dict(quote=q, nodes=[2]) for q in batch]


def update(request, missing=None):
    """The scripted provider requires the exact withdrawal before its first edit."""
    data = context(request)
    assert SUMMARY in str(request["input"])
    assert data["work"] == ["D02"] and data["more_releases"]
    assert DROP not in json.dumps(data)
    locations = project.paths(data)
    assert set(locations) == {"D01", "D02"}
    score = locations["D02"]
    assert re.fullmatch(r"case_[a-f0-9]{8}/score[.]py", score)
    rules = [row["quote"] for row in data.get("user_intent", ())]
    read = []
    seen = set()
    start = data["intent_cursor"]
    while cursor := data.get("intent_cursor"):
        assert cursor not in seen and len(seen) < 8
        seen.add(cursor)
        prefix = request["input"]
        request = yield tui.record_call(
            request, str(len(tui.requests)), dict(decisions=[], intent_cursor=cursor)
        )
        assert request["input"][: len(prefix)] == prefix
        assert context(request)["intent_cursor"] == start
        data = tui.record_result(request)
        assert "error" not in data and "D03" not in json.dumps(data)
        assert next(reversed(data)) == "intent_page" and data["intent_page"] == cursor
        if cursor == start and missing is not None:
            assert data == missing
            print("Recovered the missing first page after auto-compaction.", flush=True)
        output = request["input"][-1]["output"]
        body = output[-1]["text"] if isinstance(output, list) else output
        assert len(body.encode()) <= 4096
        rules.extend(row["quote"] for row in data["intents"])
        if data.get("withdrawals"):
            assert rules == [project.RULE, *RULES]
            read.extend(data["withdrawals"])
    assert len(seen) == (2 if tui.portable else 1)
    assert read[-1] == dict(id="I02", nodes=["D02"], release_quote=DROP)
    current = yield project.tool(
        request, "exec_command", shlex.join(["cat", "--", score])
    )
    assert FILTER in project.output(current) and STAMP in project.output(current)
    edit = f"*** Begin Patch\n*** Update File: {score}\n@@\n-{FILTER}\n*** End Patch\n"
    changed = yield project.tool(current, "apply_patch", edit)
    ran = yield project.tool(
        changed, "exec_command", shlex.join(["python3", "-B", score])
    )
    # The original context and the complete chain of answers remain visible
    # through every subsequent tool call, including the edit.
    for later in (current, changed, ran):
        assert later["input"][: len(request["input"])] == request["input"]
        assert context(later)["intent_cursor"] == start
    assert "Accuracy 7240/7352" in project.output(ran)
    print(f"Distinct intent pages before the first patch: {len(seen)}", flush=True)
    DONE.set()


class Provider(patch_pages.Provider):
    def reply(self, request):
        if "CONTEXT CHECKPOINT COMPACTION" in str(request["input"][-1]):
            return SUMMARY
        return super().reply(request)

    def reader(self, text, request):
        if text == CHECK:
            return update(request)


class Interrupted(Provider):
    """Force automatic compaction between a tool call and the next model input."""

    def reader(self, text, request):
        if text == CHECK:
            self.pressure = True
            return self.recover(request)

    def respond(self, i, item, *, pressure=False):
        super().respond(i, item, pressure=getattr(self, "pressure", pressure))

    def reply(self, request):
        items = request["input"]
        reading = getattr(self.server, "reader", None)
        if reading and "CONTEXT CHECKPOINT COMPACTION" in str(items[-1]):
            self.server.missing = tui.record_result(dict(input=items[:-1]))
        return super().reply(request)

    def recover(self, request):
        start = context(request)["intent_cursor"]
        resumed = yield tui.record_call(
            request, str(len(tui.requests)), dict(decisions=[], intent_cursor=start)
        )
        assert self.server.missing["intent_page"] == start
        assert context(resumed)["intent_cursor"] == start
        assert not any("intent_page" in str(i.get("output")) for i in resumed["input"])
        yield from update(resumed, self.server.missing)


def run():
    folder = project.start_project()
    project.send(OLD, 2)
    assert tui.record_result()["saved_intents"] == [dict(id=2, revision=1)]
    for card in ("D01", "D03", "D02"):
        project.select(card)
        project.send(project.BUILD, 2)
    assert project.score(folder) == "Accuracy 6922/7029"
    for prompt in patch_pages.STAGES:
        if prompt == OLD:
            continue
        project.send("\033[200~" + prompt + "\033[201~", 2)
        assert "saved_intents" in tui.record_result()
    (thread,) = (tui.home / "decisions").iterdir()
    project.restart(thread, work="D02")
    score = folder / "score.py"
    with score.open("a") as stream:
        stream.write("# " + STAMP + "\n")
    other = folder / "cohort.md"
    assert other.read_text() == AUDIT
    previous = other.read_bytes(), other.stat().st_mtime_ns
    tui.send(CHECK)
    assert DONE.wait(25), "The provider did not finish the paged read and edit"
    tui.wait_for(f"Local response {len(tui.requests)}")
    assert score.read_text() == project.SCORER + "# " + STAMP + "\n"
    assert previous == (other.read_bytes(), other.stat().st_mtime_ns)
    project.select("D03")
    audit = context(project.send("Check the independent audit."))
    assert audit["user_intent"] == [
        dict(id="I02", revision=2, nodes=["D03"], quote=OLD)
    ]
    assert "intent_cursor" not in audit and "released_intent" not in audit
    tui.check_exit()
    print("PASS  validation restored 323 windows. The audit kept its rule and file.")


if __name__ == "__main__":
    provider = Provider
    if "--interrupt-read" in sys.argv:
        sys.argv.remove("--interrupt-read")
        provider = Interrupted
    actions = {text: dict(decisions=[], intents=rules) for text, rules in stages()}
    with (
        patch.object(tui, "Provider", provider),
        patch.dict(patch_pages.STAGES, actions, clear=True),
        patch.dict(
            project.FILES, {"D02": ("score.py", SCORER), "D03": ("cohort.md", AUDIT)}
        ),
    ):
        tui.run(run, patches=True)
