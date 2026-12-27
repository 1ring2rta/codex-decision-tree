"""A real file operation verifies the server's permissions and the graph's index."""

from unittest.mock import patch
from uuid import uuid4

import implementation as project
from resume_settings import close, snapshot, status
import terminal as tui
from workspace import context, graph


class Provider(project.Provider):
    def reply(self, request):
        item = request["input"][-1]
        if item.get("role") == "user" and tui.active(request):
            text = item["content"][0]["text"]
            if text == "Try the selected split.":
                tui.requests.append(request)
                return project.tool(
                    request,
                    "apply_patch",
                    project.write_file(
                        self.folder + "/" + self.name, project.FILES["D01"][1]
                    ),
                )
        return super().reply(request)


def run():
    Provider.folder = "case_" + uuid4().hex[:8]
    permitted = tui.repo / Provider.folder / "settings.py"
    denied = permitted.with_name("unapproved.py")
    tui.start()
    tui.send("/decisions on")
    graph()
    project.send(project.SEED, 2)
    tui.wait_for("Working · D04")
    project.select("D01")
    (thread,) = (tui.home / "decisions").iterdir()
    close()
    for name, mode in ((denied.name, "read-only"), (permitted.name, "workspace-write")):
        Provider.name = name
        tui.start("--no-daemon", "-a", "never", "resume", thread.name, "-s", mode)
        graph()
        tui.wait_for("Working · D01")
        label = status()
        assert ("Read Only" in label) == (mode == "read-only"), label
        first = project.send("Try the selected split.", 2)
        assert not project.paths(context(first))
        if mode == "read-only":
            receipt = str(tui.requests[-1]["input"][-1]["output"])
            assert "read-only" in receipt, receipt
        assert not denied.exists()
        assert permitted.exists() == (mode == "workspace-write")
        current = project.paths(context(project.send("Check the selected files.")))
        assert current == (
            {"D01": Provider.folder + "/settings.py"} if permitted.exists() else {}
        )
        close()
        saved = snapshot(thread)
        assert (
            saved["sandbox_policy"]["type"] == mode
            and saved["approval_policy"] == "never"
        )
    assert permitted.read_text() == project.FILES["D01"][1]
    print(
        "PASS  read-only denied a patch and kept the file index empty, workspace-write saved a single verified path"
    )


if __name__ == "__main__":
    with patch.object(tui, "Provider", Provider):
        tui.run(run, patches=True)
