"""An old choice must not point at a replacement after a restart."""

from contextlib import closing
import sqlite3
from unittest.mock import patch

import implementation as project
from long_project import compact
import terminal as tui
from workspace import context, focus_graph, graph

REMOVE = "Remove the obsolete split configuration."
REUSE = "Put a publishing configuration at the previous name."
MOVE = "Archive the old scoring program."
RENAME = "Rename the cohort note."


class Provider(project.Provider):
    def reply(self, request):
        if tui.active(request):
            last = request["input"][-1]
            text = last["content"][0]["text"] if last.get("role") == "user" else None
            if text == RENAME:
                tui.requests.append(request)
                self.server.renaming = True
                return project.tool(
                    request,
                    "apply_patch",
                    f"*** Begin Patch\n*** Update File: {self.folder}/cohort.md\n"
                    f"*** Move to: {self.folder}/participants.md\n"
                    "@@\n-21 participants from the training partition.\n"
                    "+Training partition with 21 participants.\n*** End Patch\n",
                )
            if getattr(self.server, "renaming", False):
                self.server.renaming = False
                if tui.portable:
                    # The stock transcript cannot change after submission.
                    tui.requests.append(request)
                    return tui.record_call(
                        request,
                        str(len(tui.requests)),
                        dict(decisions=[], work_cursor="current"),
                    )
            if text in (REMOVE, REUSE, MOVE):
                tui.requests.append(request)
                path = self.folder + "/settings.py"
                if text == REMOVE:
                    changes = (
                        f"*** Begin Patch\n*** Delete File: {path}\n*** End Patch\n"
                    )
                elif text == REUSE:
                    changes = project.write_file(path, "PUBLISH = False\n")
                else:
                    assert context(request)["work"] == ["D03"]
                    changes = (
                        f"*** Begin Patch\n*** Update File: {self.folder}/score.py\n"
                        f"*** Move to: {self.folder}/retired.py\n"
                        "@@\n-import csv\n+# Archived\n+import csv\n*** End Patch\n"
                    )
                    self.server.moving = True
                return project.tool(request, "apply_patch", changes)
            if getattr(self.server, "moving", False):
                self.server.moving = False
                tui.waiting.set()
                tui.hold.wait(20)
                return None
        return super().reply(request)

    def respond(self, uid, item, **options):
        # The test interrupts the request after the tool returns.
        if item is not None:
            super().respond(uid, item, **options)


def run():
    folder = project.start_project()
    for card in ("D01", "D02", "D03"):
        project.select(card)
        project.send(project.BUILD, 2)
        name, contents = project.FILES[card]
        assert (folder / name).read_text() == contents

    focus_graph()
    tui.choose("More actions", "Use full conversation")
    tui.wait_for("Full conversation")
    project.send(REMOVE, 2)
    assert not (folder / "settings.py").exists()
    project.send(REUSE, 2)
    assert (folder / "settings.py").read_text() == "PUBLISH = False\n"

    compact()
    project.select("D03")
    tui.send(MOVE)
    try:
        assert tui.waiting.wait(15)
        assert not (folder / "score.py").exists()
        assert (folder / "retired.py").read_text().startswith("# Archived")
        tui.wait_for("esc to interrupt")
        tui.key("Escape")
        tui.wait_for("Conversation interrupted")
    finally:
        tui.hold.set()
    expected = [dict(path=folder.name + "/cohort.md", nodes=["D03"])]
    cohort = context(project.send("Check the files for the cohort."))
    assert cohort["work"] == ["D03"] and cohort["past_patches"] == expected
    tui.check_exit(inline="--no-alt-screen" in tui.opts)

    (thread,) = (tui.home / "decisions").iterdir()
    with closing(sqlite3.connect(thread / "board.sqlite3")) as db:
        rows = db.execute("SELECT path,nodes FROM patch_paths ORDER BY seq").fetchall()
        assert len(rows) == 5 and all("retired" not in path for path, _ in rows), rows
        assert rows[-2:] == [
            (folder.name + "/settings.py", "[]"),
            (folder.name + "/score.py", "[]"),
        ], rows

    tui.tmux("kill-session", "-t", "test")
    tui.start("resume", thread.name)
    graph()
    project.select("D04")
    packet = context(project.send("Find the files behind the report."))
    assert packet["work"] == ["D04"]
    assert packet["past_patches"] == expected, packet.get("past_patches")
    before = context(project.send(RENAME, 3 if tui.portable else 2))
    assert before["past_patches"] == expected
    during = (
        tui.record_result()["decision_context"]
        if tui.portable
        else tui.projection(tui.requests[-1])
    )
    assert during["work"] == ["D04"] and "past_patches" not in during
    assert not (folder / "cohort.md").exists() and (folder / "participants.md").exists()
    after = context(project.send("Where is the renamed note?"))
    assert project.paths(after) == {"D04": folder.name + "/participants.md"}
    tui.check_exit(inline="--no-alt-screen" in tui.opts)
    print("PASS  full chat replacement, interrupted rename and live path withdrawal")


if __name__ == "__main__":
    with patch.object(tui, "Provider", Provider):
        tui.run(run, patches=True)
