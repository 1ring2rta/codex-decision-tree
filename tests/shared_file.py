"""Steer between two independent settings in one file, then revisit the first."""

from contextlib import closing
import json
import sqlite3
import sys
from unittest.mock import patch

import implementation as project
import terminal as tui
from workspace import back_to_chat, context, focus_graph

COHORT = "Add the number of training participants to the same settings file."
COUNT = "PARTICIPANTS = 21\n"


class Provider(project.Provider):
    def reply(self, request):
        if tui.active(request):
            item = request["input"][-1]
            text = item["content"][0]["text"] if item.get("role") == "user" else None
            if text == COHORT:
                tui.requests.append(request)
                assert context(request)["work"] == ["D03"]
                return project.tool(
                    request,
                    "apply_patch",
                    f"*** Begin Patch\n*** Update File: {self.folder}/settings.py\n"
                    f'@@\n LABEL = "Accuracy"\n+{COUNT}*** End Patch\n',
                )
            if text == project.BUILD and context(request)["work"] == ["D01"]:
                self.server.steer = self.steer
            elif getattr(self.server, "steer", False):
                # Hold the response following the first tool result. The real
                # TUI can now steer before the first turn finishes.
                self.server.steer = False
                tui.waiting.set()
                assert tui.hold.wait(20)
        return super().reply(request)


def build(settings, steer):
    project.select("D01")
    if steer:
        tui.send(project.BUILD)
        assert tui.waiting.wait(12)
        assert settings.read_text() == project.FILES["D01"][1]
        focus_graph("End", "Left", "Down")
        tui.wait_for("┏◇ D03")
        back_to_chat()
        tui.wait_for("Next input · D03")
        tui.send(COHORT)
        tui.wait_for("Messages to be submitted")
        tui.hold.set()
        tui.wait_for("Local response 6", 18)
    else:
        project.send(project.BUILD, 2)
        project.select("D03")
        project.send(COHORT, 2)
    tui.wait_for("Working · D03")
    assert settings.read_text() == project.FILES["D01"][1] + COUNT


def check_sources(thread, name, steer):
    # The final message can appear before turn/completed commits the paths.
    # Check the durable rows after the restart, before changing the split.
    with closing(sqlite3.connect(thread / "board.sqlite3")) as db:
        rows = db.execute(
            "SELECT turn,nodes,fresh FROM patch_paths WHERE path=? ORDER BY seq",
            (name,),
        ).fetchall()
    assert len({row[0] for row in rows}) == (1 if steer else 2), rows
    assert [(json.loads(r[1]), r[2]) for r in rows] == [
        (["D01"], 1),
        (["D03"], 0),
    ], rows


def inspect(card):
    project.select(card)
    data = context(project.send(f"Check the implementation of {card}."))
    assert data["work"] == [card]
    return data


def run(resume_with, steer):
    Provider.steer = steer
    directory = project.start_project()
    (thread,) = (tui.home / "decisions").iterdir()
    settings = directory / "settings.py"
    name = str(settings.relative_to(tui.repo))
    build(settings, steer)
    project.select("D02")
    project.send(project.BUILD, 2)
    assert project.score(directory) == "Accuracy 7240/7352"
    project.select("D04")
    project.restart(thread, resume_with)
    check_sources(thread, name, steer)
    # A later user change to a third setting must survive the D01 edit.
    settings.write_text(project.BEFORE + "\n" + project.OWNER + "\n" + COUNT)
    both = inspect("D04")
    paths = both["past_patches"]
    assert len(paths) == 2
    (ref,) = [r for r in paths if r["path"] == name]
    assert sorted([ref["nodes"], *ref["also_patched_by"]]) == [["D01"], ["D03"]]
    independent = dict(path=name, nodes=["D03"])
    assert inspect("D03")["past_patches"] == [independent]
    project.select("D04")
    edit = context(project.edit_split())
    assert edit["past_patches"] == [dict(path=name, nodes=["D01"])]
    assert "D03" not in [row["id"] for row in edit["choices"]]
    assert settings.read_text() == project.AFTER + "\n" + project.OWNER + "\n" + COUNT
    assert project.score(directory) == "Human review 6900/7352"
    tui.key("Escape")
    tui.wait_for("Working · D04")
    project.restart(thread)
    cohort = inspect("D03")
    assert cohort["past_patches"] == [independent]
    assert "user_intent" not in cohort
    assert list((tui.home / "decisions").iterdir()) == [thread]
    tui.check_exit(inline="--no-alt-screen" in tui.opts)
    print(
        "PASS  shared file,",
        "one steered turn" if steer else "two turns",
        "and two restarts. D01 changed the split, D03 and the external label survived.",
    )


if __name__ == "__main__":
    version = tui.resume_executable()
    steer = "--separate" not in sys.argv
    if not steer:
        sys.argv.remove("--separate")
    with patch.object(tui, "Provider", Provider), patch.dict(
        project.PLAN["decisions"][2], decision="Include the participant count"
    ):
        tui.run(lambda: run(version, steer), patches=True)
