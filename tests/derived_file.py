"""A newly followed decision can find its code without its starting card."""

from contextlib import closing
import json
import sqlite3
from unittest.mock import patch

import implementation as project
from long_project import compact, decision
import terminal as tui
from workspace import back_to_chat, click, context, focus_graph, graph

CHECK = "Check for participant overlap."
PROGRAM = "def valid(train, test):\n    return train.isdisjoint(test)\n"


class Provider(project.Provider):
    def reply(self, request):
        if tui.active(request):
            item = request["input"][-1]
            if item.get("role") == "user" and item["content"][0]["text"] == CHECK:
                tui.requests.append(request)
                assert context(request)["work"] == ["D03"]
                self.server.implement = True
                return tui.record_call(
                    request,
                    str(len(tui.requests)),
                    dict(decisions=[decision("Reject overlap between folds", 1)]),
                )
            if getattr(self.server, "implement", False):
                self.server.implement = False
                tui.requests.append(request)
                result = tui.record_result(request)
                assert result["saved"] == [dict(id=5, revision=1)], result
                return project.tool(
                    request,
                    "apply_patch",
                    project.write_file(self.folder + "/overlap.py", PROGRAM),
                )
        return super().reply(request)


def run():
    folder = project.start_project()
    project.select("D03")
    project.send(project.BUILD, 2)
    project.send(CHECK, 3)
    tui.wait_for("Working · D05")
    assert (folder / "overlap.py").read_text() == PROGRAM
    (thread,) = (tui.home / "decisions").iterdir()
    with closing(sqlite3.connect(thread / "board.sqlite3")) as db:
        (raw,) = db.execute(
            "SELECT payload FROM events WHERE id=5 ORDER BY seq DESC LIMIT 1"
        ).fetchone()
    row = json.loads(raw)
    assert row["derived_from"] == [3] and row["value"]["depends_on"] == [1]

    compact()
    tui.check_exit(inline="--no-alt-screen" in tui.opts)
    tui.tmux("kill-session", "-t", "test")
    tui.start("resume", thread.name)
    graph()
    tui.wait_for("Working · D05")
    current = context(project.send("Check the implementation."))
    assert current["work"] == ["D05"]
    assert [r["id"] for r in current["choices"]] == ["D05", "D01"]
    assert current["past_patches"] == [
        dict(path=folder.name + "/overlap.py", nodes=["D05"])
    ]
    count = len(tui.requests)
    focus_graph()
    tui.key("Enter")
    click("More actions")
    tui.wait_for("Preview with D03")
    tui.key("End")
    tui.wait_for("+1 decision · +1 file hint · cohort.md")
    click("Preview with D03")
    tui.wait_for("D05 + D03")
    click("Working · D05")
    tui.wait_for("/decision Graph")
    assert len(tui.requests) == count
    assert context(project.send("Check the implementation again."))["work"] == ["D05"]
    focus_graph("Left")
    tui.wait_for("┏◇ D03")
    tui.wait_for("Patched  " + folder.name + "/cohort.md")
    back_to_chat()
    origin = context(project.send("Check the starting point."))
    assert origin["work"] == ["D03"]
    assert origin["past_patches"] == [
        dict(path=folder.name + "/cohort.md", nodes=["D03"])
    ]
    tui.check_exit(inline="--no-alt-screen" in tui.opts)
    print("PASS  D05 finds its code after compact and resume without inheriting D03")


if __name__ == "__main__":
    with patch.object(tui, "Provider", Provider):
        tui.run(run, patches=True)
