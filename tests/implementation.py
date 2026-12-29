"""Change real code after compaction. Use only paths recovered from the graph."""

import json
import re
import shlex
import shutil
import subprocess
import sys
from unittest.mock import patch
from uuid import uuid4

import terminal as tui
from long_project import compact, decision
from validation_report import DATA, RULE
from workspace import context, focus_graph, graph


SEED = "Implement an activity classifier report. " + RULE
PLAN = dict(
    decisions=[
        decision("Split by window", key=True),
        decision("Pool validation accuracy", 1),
        decision("Keep the cohort description separate"),
        decision("Publish the score with its cohort", 2, 3),
    ],
    intents=[dict(quote=RULE, nodes=[2])],
)
BUILD = "Implement the selected choice."
EDIT = "Hold out people instead."
CHECK = "Check the scoring code again."
OTHER = "Reopen the cohort description."
BEFORE = 'SPLIT = "window"'
AFTER = 'SPLIT = "person"'
OWNER = 'LABEL = "Human review"'
SCORER = """import csv
from settings import LABEL, SPLIT

with open("predictions.csv") as stream:
    windows = list(csv.DictReader(stream))
right = sum(r[SPLIT + "_prediction"] == r["actual"] for r in windows)
print(f"{LABEL} {right}/{len(windows)}")
"""
FILES = {
    "D01": ("settings.py", BEFORE + '\nLABEL = "Accuracy"\n'),
    "D02": ("score.py", SCORER),
    "D03": ("cohort.md", "21 participants from the training partition.\n"),
}


def write_file(path, text):
    rows = "\n".join("+" + line for line in text.splitlines())
    return f"*** Begin Patch\n*** Add File: {path}\n{rows}\n*** End Patch\n"


def paths(packet):
    return {
        nodes[0]: ref["path"]
        for ref in packet.get("past_patches", ())
        if len(nodes := ref["nodes"]) == 1
    }


def tool(request, name, value):
    """The isolated local provider asks the real CLI to run the file tools."""
    call_id = f"test_{len(tui.requests)}"
    if name == "exec_command":
        value = dict(cmd=value, login=False)
    if any(t.get("name") == "exec" for t in request["tools"]):
        return dict(
            type="custom_tool_call",
            name="exec",
            call_id=call_id,
            input=f"text(await tools.{name}({json.dumps(value)}))",
        )
    if name == "apply_patch":
        return dict(type="custom_tool_call", name=name, call_id=call_id, input=value)
    return dict(
        type="function_call", name=name, call_id=call_id, arguments=json.dumps(value)
    )


def output(request):
    result = request["input"][-1]["output"]
    if isinstance(result, str):
        assert "exited with code 0" in result
        return result
    command = json.loads(result[-1]["text"])
    assert command["exit_code"] == 0
    return command["output"]


def repair(first):
    """Recover both names from this request before checking the current contents."""
    selected = paths(context(first))
    events = {
        item["name"]: json.loads(item["output"])
        for item in first["input"]
        if item.get("name") in ("decision_event", "decision_continuity")
    }
    data = events["decision_continuity"]
    affected = paths(data)
    assert set(selected) == {"D01"} and set(affected) == {"D02"}, (selected, affected)
    assert [q["quote"] for q in data["user_intent"]] == [RULE]
    source, score = selected["D01"], affected["D02"]
    if not re.fullmatch(r"case_[a-f0-9]{8}/settings[.]py", source) or (
        score != source.replace("settings.py", "score.py")
    ):
        raise ValueError("Unexpected example paths")
    read = yield tool(first, "exec_command", shlex.join(["cat", "--", source, score]))
    assert (
        OWNER in output(read)
        and BEFORE in output(read)
        and "from settings import" in output(read)
    )
    edit = f"*** Begin Patch\n*** Update File: {source}\n@@\n-{BEFORE}\n+{AFTER}\n*** End Patch\n"
    changed = yield tool(read, "apply_patch", edit)
    # Code Mode's apply_patch returns an empty object on success. Verify
    # the edit by executing the file, then check the on-disk bytes below.
    assert changed["input"][-1]["type"] == "custom_tool_call_output"
    verified = yield tool(changed, "exec_command", shlex.join(["python3", "-B", score]))
    assert "Human review 6900/7352" in output(verified)
    event = events["decision_event"]
    assert {row["id"] for row in event["review"]} == {2, 4}
    assert event["previous"] == "Split by window"
    # The previous wording is still visible in the tool history. Copying
    # it back must leave both downstream revisions available for the retry.
    source = dict(id=1, revision=event["revision"])
    keep = [dict(**row, review="keep") for row in event["review"]]
    stale = [*keep, dict(**source, decision=event["previous"])]
    retry = yield tui.record_call(
        verified, str(len(tui.requests)), dict(decisions=stale)
    )
    failed = tui.record_result(retry)
    assert "D01 repeats the choice" in failed["error"] and "saved" not in failed
    updates = [dict(**source, decision="Hold out people"), *keep]
    answer = yield tui.record_call(
        retry, str(len(tui.requests)), dict(decisions=updates)
    )
    assert "error" not in tui.record_result(answer)


class Provider(tui.Provider):
    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        answer = self.reply(request)
        uid = uuid4().hex
        if isinstance(answer, str):
            answer = dict(
                type="message",
                role="assistant",
                id="msg_" + uid,
                content=[dict(type="output_text", text=answer)],
            )
        self.respond(uid, answer)

    def reply(self, request):
        last = request["input"][-1]
        if not request.get("tools") or not tui.active(request):
            return "Local project"
        tui.requests.append(request)
        number = str(len(tui.requests))
        text = last["content"][0]["text"] if last.get("role") == "user" else None
        if text == SEED:
            return tui.record_call(request, number, PLAN)
        if text == BUILD:
            (node,) = context(request)["work"]
            name, content = FILES[node]
            return tool(
                request, "apply_patch", write_file(self.folder + "/" + name, content)
            )
        if text == "Edit D01\n" + EDIT:
            self.server.repair = repair(request)
            return next(self.server.repair)
        if getattr(self.server, "repair", None):
            try:
                return self.server.repair.send(request)
            except StopIteration:
                self.server.repair = None
        return "Local response " + number


def select(card):
    keys = {
        "D01": ("Home",),
        "D02": ("End", "Left"),
        "D03": ("End", "Left", "Down"),
        "D04": ("End",),
    }
    focus_graph(*keys[card])
    tui.wait_for(("┏★ " if card == "D01" else "┏◇ ") + card)
    tui.choose("Work from here")
    tui.wait_for("Working · " + card)


def send(prompt, count=1):
    start = len(tui.requests)
    tui.send(prompt)
    tui.wait_for(f"Local response {start+count}", 18)
    assert len(tui.requests) == start + count
    return tui.requests[start]


def restart(thread, version=None, *, work="D04"):
    compact()
    tui.check_exit(inline="--no-alt-screen" in tui.opts)
    tui.tmux("kill-session", "-t", "test")
    if version:
        tui.switch_installation(version, allow_portable=True)
    tui.start("resume", thread.name)
    graph()
    tui.wait_for("Working · " + work)


def edit_split():
    focus_graph("Home")
    tui.choose("Edit decision")
    tui.wait_for("> D01 Split by window")
    tui.send(EDIT)
    tui.wait_for("Downstream review · 2")
    start = len(tui.requests)
    tui.key("Enter")
    tui.wait_for(f"Local response {start + 6}", 24)
    assert len(tui.requests) == start + 6
    packet = tui.requests[start]
    assert "Human review" not in str(packet["input"])
    return packet


def score(directory):
    return subprocess.check_output(
        [sys.executable, "-B", directory / "score.py"], cwd=tui.repo, text=True
    ).strip()


def start_project(*, work="D04"):
    folder = "case_" + uuid4().hex[:8]
    shutil.copyfile(DATA, tui.repo / "predictions.csv")
    Provider.folder = folder
    tui.start()
    tui.send("/decisions on")
    graph()
    send(SEED, 2)
    tui.wait_for("Working · " + work)
    return tui.repo / folder


def run(resume_with, *, long=False):
    directory = start_project()
    folder = directory.name
    for card, (name, content) in FILES.items():
        select(card)
        send(BUILD, 2)
        assert (directory / name).read_text() == content
    if long:
        # Spend another 32 turns on the independent branch before editing D01.
        for n in range(32):
            other = context(send(f"Check participant note {n + 1}."))
            assert paths(other) == {"D03": folder + "/cohort.md"}
            assert "user_intent" not in other
            if n == 15:
                compact()
    select("D04")
    initial = score(directory)
    assert initial == "Accuracy 7240/7352"
    (thread,) = (tui.home / "decisions").iterdir()
    restart(thread, resume_with)
    # Simulate the user editing the same file outside the agent. Neither this
    # text nor the fresh directory name occurs in any user prompt or reply.
    settings = directory / "settings.py"
    settings.write_text(BEFORE + "\n" + OWNER + "\n")
    other = directory / "cohort.md"
    other.write_text(other.read_text() + "Approved by the operator.\n")
    unchanged = [
        (p, p.read_bytes(), p.stat().st_mtime_ns)
        for p in (other, directory / "score.py")
    ]
    packet = edit_split()
    # Portable Codex can keep a historical additionalContext entry across
    # compaction. Only the newest selection and review belong to this edit.
    current = 0
    if tui.portable:
        current = max(
            i
            for i, item in enumerate(packet["input"])
            if item.get("name") == "decision_context"
        )
        assert json.loads(packet["input"][current]["output"])["work"] == ["D01"]
    else:
        assert tui.projection(packet)["work"] == ["D01"]
    assert "cohort.md" not in str(packet["input"][current:])
    for item in packet["input"][:current]:
        if "cohort.md" in str(item):
            assert item.get("name") == "decision_context"
            old = json.loads(item["output"])
            assert old["work"] == ["D03"]
            assert paths(old) == {"D03": folder + "/cohort.md"}
    for item in packet["input"]:
        if folder in str(item):
            assert item.get("name") in (
                "decision_context",
                "decision_continuity",
            ) or "<external_decision_context>" in str(item)
    assert settings.read_text() == AFTER + "\n" + OWNER + "\n"
    assert all(
        p.read_bytes() == data and p.stat().st_mtime_ns == stamp
        for p, data, stamp in unchanged
    )
    assert score(directory) == "Human review 6900/7352"
    tui.key("Escape")
    tui.wait_for("Working · D04")
    restart(thread)
    select("D02")
    report = context(send(CHECK))
    assert {k.split("/")[-1] for k in paths(report).values()} == {
        "settings.py",
        "score.py",
    }
    assert [q["quote"] for q in report["user_intent"]] == [RULE]
    assert (
        next(r for r in report["choices"] if r["id"] == "D01")["decision"]
        == "Hold out people"
    )
    select("D03")
    separate = context(send(OTHER))
    assert paths(separate) == {"D03": folder + "/cohort.md"}
    assert "user_intent" not in separate
    assert list((tui.home / "decisions").iterdir()) == [thread]
    tui.check_exit(inline="--no-alt-screen" in tui.opts)
    print(
        "PASS  7240 to 6900 of 7352, recovered paths, local edit and independent code preserved through two restarts"
    )


if __name__ == "__main__":
    resume = tui.resume_executable()
    long = "--long" in sys.argv
    if long:
        sys.argv.remove("--long")
    with patch.object(tui, "Provider", Provider):
        tui.run(lambda: run(resume, long=long), patches=True)
