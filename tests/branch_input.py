"""Use a new prerequisite before the first patch, with the same prompt in both runs."""

import json
import re
import shlex
import sys
from unittest.mock import patch

import implementation as project
from long_project import compact, decision
from reconnect import saved
import terminal as tui
from workspace import context, graph


RULE = "Count each participant once, regardless of the number of folds."
CHECK = "Check for participant overlap."
SPLITS = {"Split by window": "window", "Hold out people": "person"}
PROGRAM = """import csv
from collections import defaultdict
from settings import SPLIT

folds = defaultdict(set)
with open("predictions.csv") as stream:
    for row in csv.DictReader(stream):
        folds[row["participant"]].add(row[SPLIT + "_fold"])
print(f"{sum(len(group) > 1 for group in folds.values())}/{len(folds)}")
"""


def audit(first):
    (thread,) = (tui.home / "decisions").iterdir()
    start = context(first)
    assert start["work"] == ["D03"]
    assert set(project.paths(start)) == {"D03"}
    assert "user_intent" not in start
    assert "/settings.py" not in json.dumps(first["input"])
    ready = yield tui.record_call(
        first,
        str(len(tui.requests)),
        dict(decisions=[decision("Check for overlap across validation folds", 1)]),
    )
    receipt = tui.record_result(ready)
    assert receipt["saved"] == [dict(id=5, revision=1)]
    if tui.portable:
        packet = receipt["decision_context"]
        assert "work_cursor" not in receipt
    else:
        packet = tui.projection(ready)
        assert "decision_context" not in receipt
    assert packet["work"] == ["D05"]
    assert [row["id"] for row in packet["choices"]] == ["D05", "D01"]
    assert [q["quote"] for q in packet["user_intent"]] == [RULE]
    assert saved(thread) == [3]
    tui.waiting.set()
    assert tui.hold.wait(15)

    # Obtain the file name and split from the actual provider request.
    # Reading the file verifies the decision against the current checkout.
    split = SPLITS[packet["choices"][1]["decision"]]
    locations = project.paths(packet)
    assert set(locations) == {"D01"}
    settings = locations["D01"]
    assert re.fullmatch(r"case_[a-f0-9]{8}/settings[.]py", settings)
    read = yield project.tool(
        ready, "exec_command", shlex.join(["cat", "--", settings])
    )
    assert f'SPLIT = "{split}"' in project.output(read)
    path = settings.replace("settings.py", "overlap.py")
    built = yield project.tool(read, "apply_patch", project.write_file(path, PROGRAM))
    assert saved(thread) == [3]
    if not tui.portable:
        assert project.paths(tui.projection(built)) == locations
    ran = yield project.tool(built, "exec_command", shlex.join(["python3", "-B", path]))
    expected = {"window": "21/21", "person": "0/21"}[split]
    assert expected in project.output(ran).splitlines()
    print(f"Overlap with {split} folds: {expected} participants", flush=True)


class Provider(project.Provider):
    def reply(self, request):
        if tui.active(request):
            item = request["input"][-1]
            if item.get("role") == "user" and item["content"][0]["text"] == CHECK:
                tui.requests.append(request)
                self.server.audit = audit(request)
                return next(self.server.audit)
            if getattr(self.server, "audit", None):
                tui.requests.append(request)
                try:
                    return self.server.audit.send(request)
                except StopIteration:
                    self.server.audit = None
                    return "Local response " + str(len(tui.requests))
        return super().reply(request)


def run():
    folder = project.start_project()
    project.select("D01")
    project.send(project.BUILD, 2)
    project.select("D03")
    project.send(project.BUILD, 2)
    compact()
    start = len(tui.requests)
    tui.waiting.clear()
    tui.hold.clear()
    tui.send(CHECK)
    try:
        assert tui.waiting.wait(15), "Provider did not receive the new branch"
        tui.wait_for("● D05  Check for overlap")
        assert "↳ D01  " in tui.screen()
        assert "Patched  " + folder.name + "/settings.py" in tui.screen()
        tui.tmux("resize-window", "-t", "test", "-x", "82", "-y", "25")
        tui.wait_for("Context   D05 D01")
        assert "Working · D03" in tui.screen()
        tui.tmux("resize-window", "-t", "test", "-x", "148", "-y", "38")
    finally:
        tui.hold.set()
    tui.wait_for(f"Local response {start + 5}", 18)
    tui.wait_for("Working · D05")
    assert (folder / "overlap.py").read_text() == PROGRAM
    (thread,) = (tui.home / "decisions").iterdir()
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")
    tui.start("resume", thread.name)
    graph()
    tui.wait_for("Working · D05")
    compact()
    reopened = context(project.send("Check the implementation."))
    assert reopened["work"] == ["D05"]
    assert project.paths(reopened) == {
        "D05": folder.name + "/overlap.py",
        "D01": folder.name + "/settings.py",
    }
    if not tui.portable:
        restored = {
            reply["text"]: reply["nodes"] for reply in reopened["prior_replies"]
        }
        assert restored[f"Local response {start + 5}"] == ["D05"]
    tui.check_exit()
    print(
        "PASS  used the split before implementation, saved the branch only on success"
    )


if __name__ == "__main__":
    by_person = "--by-person" in sys.argv
    if by_person:
        sys.argv.remove("--by-person")
    choice = "Hold out people" if by_person else "Split by window"
    with (
        patch.object(tui, "Provider", Provider),
        patch.object(project, "SEED", "Test validation folds. " + RULE),
        patch.dict(project.PLAN["decisions"][0], decision=choice),
        patch.dict(project.PLAN, intents=[dict(quote=RULE, nodes=[1])]),
        patch.dict(project.FILES, D01=("settings.py", f'SPLIT = "{SPLITS[choice]}"\n')),
    ):
        tui.run(run, patches=True)
