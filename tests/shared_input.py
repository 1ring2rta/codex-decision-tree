"""Recover one input and two programs after compaction. Recheck both on disk."""

import json
import shlex
import subprocess
import sys
from unittest.mock import patch

import implementation as project
import terminal as tui
from focused_review import keep
from long_project import decision
from reconnect import saved
from review_path import event_for
from workspace import context, focus_graph


PLAN = dict(
    decisions=[
        decision("Split by window", key=True),
        decision("Pool validation accuracy", 1),
        decision("Count people in multiple folds", 1),
        decision("Export a copy of the scores", 1),
    ],
    intents=[dict(quote=project.RULE, nodes=[2, 3])],
)
OVERLAP = """import csv
from settings import SPLIT

folds = {}
with open("predictions.csv") as stream:
    for row in csv.DictReader(stream):
        folds.setdefault(row["participant"], set()).add(row[SPLIT + "_fold"])
print(f"{sum(len(ids) > 1 for ids in folds.values())}/{len(folds)}")
"""
FILES = {
    **project.FILES,
    "D03": ("overlap.py", OVERLAP),
    "D04": ("export.md", "Scores from the last run.\n"),
}


def repair(first):
    event = event_for(first)
    assert event["review_targets"] == [2, 3] and event["outside_count"] == 1
    current = context(first)
    assert current["work"] == ["D02", "D03", "D01"]
    continuity = next(
        json.loads(item["output"])
        for item in reversed(first["input"])
        if item.get("name") == "decision_continuity"
    )
    assert continuity["user_intent"][0]["quote"] == project.RULE
    assert "export.md" not in str((event, current, continuity))
    paths = project.paths(current) | project.paths(continuity)
    assert paths == {
        card: project.Provider.folder + "/" + name
        for card, (name, _) in FILES.items()
        if card != "D04"
    }, paths
    source, score, overlap = (paths[n] for n in ("D01", "D02", "D03"))
    read = yield project.tool(
        first, "exec_command", shlex.join(["cat", "--", source, score, overlap])
    )
    text = project.output(read)
    assert project.OWNER in text and project.BEFORE in text
    assert "_prediction" in text and "_fold" in text
    edit = f"*** Begin Patch\n*** Update File: {source}\n@@\n-{project.BEFORE}\n+{project.AFTER}\n*** End Patch\n"
    changed = yield project.tool(read, "apply_patch", edit)
    command = " && ".join(shlex.join(["python3", "-B", p]) for p in (score, overlap))
    checked = yield project.tool(changed, "exec_command", command)
    assert "Human review 6900/7352\n0/21" in project.output(checked)
    updates = [
        dict(id=1, revision=event["revision"], decision="Hold out people"),
        *keep(2, 3),
    ]
    answer = yield tui.record_call(
        checked, str(len(tui.requests)), dict(decisions=updates)
    )
    assert [r["id"] for r in tui.record_result(answer)["saved"]] == [1, 2, 3]


def results(directory):
    overlap = subprocess.check_output(
        [sys.executable, "-B", directory / "overlap.py"], cwd=tui.repo, text=True
    ).strip()
    return project.score(directory), overlap


def run():
    directory = project.start_project(work="D02 + D03 + D04")
    for card, (name, contents) in FILES.items():
        focus_graph(command="/decision " + card)
        tui.choose("Work from here")
        tui.wait_for("Working · " + card)
        project.send(project.BUILD, 2)
        assert (directory / name).read_text() == contents
    assert results(directory) == ("Accuracy 7240/7352", "21/21")
    (thread,) = (tui.home / "decisions").iterdir()
    project.restart(thread)
    settings = directory / "settings.py"
    settings.write_text(project.BEFORE + "\n" + project.OWNER + "\n")
    (directory / "export.md").write_text("A draft edited outside the session.\n")
    unchanged = [
        (p, p.read_bytes(), p.stat().st_mtime_ns)
        for p in directory.iterdir()
        if p != settings
    ]
    focus_graph(command="/decision D02+D03")
    tui.choose("Edit a shared input", "D01")
    start = len(tui.requests)
    tui.send(project.EDIT)
    tui.wait_for("2 to review · 1 left for later")
    tui.key("Enter")
    tui.wait_for(f"Local response {start+5}", 24)
    assert settings.read_text() == project.AFTER + "\n" + project.OWNER + "\n"
    assert results(directory) == ("Human review 6900/7352", "0/21")
    assert all(
        p.read_bytes() == data and p.stat().st_mtime_ns == stamp
        for p, data, stamp in unchanged
    )
    tui.wait_for("Working · D04")
    project.restart(thread)
    assert saved(thread) == [4]
    later = context(project.send("What is left to export?"))
    assert later["choices"][0]["review_from"] == "D01"
    assert "overlap.py" not in str(later) and "score.py" not in str(later)
    for card in ("D02", "D03"):
        focus_graph(command="/decision " + card)
        tui.choose("Work from here")
        tui.wait_for("Working · " + card)
        selected = context(project.send(project.CHECK))
        assert set(project.paths(selected)) == {"D01", card}
        assert selected["choices"][0].get("status") != "needs_review"
        assert "Hold out people" in str(selected)
    tui.check_exit()
    print("PASS  one edit, two programs, local changes preserved, export still pending")


if __name__ == "__main__":
    with (
        patch.object(tui, "Provider", project.Provider),
        patch.dict(project.PLAN, PLAN),
        patch.dict(project.FILES, FILES),
        patch.object(project, "repair", repair),
    ):
        tui.run(run, patches=True)
