"""Open a working file on the first request after compaction and resume."""

import re
import shlex
from unittest.mock import patch
from uuid import uuid4

import implementation as project
from long_project import compact, decision
import terminal as tui
from workspace import context, graph


RULE = "Keep incomplete folds in the report."
BUILD = "Implement the final report."
CHECK = "Read the latest validation report."
REPORT = f"run_{uuid4().hex[:8]}/report.py"
ENDS = (4, 16, 28, 40, 52)


def checks():
    # Leave enough space for the working file only if the lookup is redundant.
    for end in ENDS:
        prompt = f"Prepare validation through step {end}."
        entries = []
        for n in range(max(1, end - 11), end + 1):
            text = (
                f"Record validation check #{n}. Keep source order stable. "
                "Use separate folds for different participants, preserving all "
                "missing labels and the same split for each evaluation. "
                "Keep all timestamps on sensor windows."
            )
            entries.append(decision(text, n - 1) if n > 1 else decision(text, key=True))
        batch = dict(decisions=entries)
        if end == 4:
            prompt += " " + RULE
            batch["intents"] = [dict(quote=RULE, project=True)]
        yield prompt, batch


STEPS = dict(checks())


class Provider(project.Provider):
    def reply(self, request):
        last = request["input"][-1]
        if (
            not tui.active(request)
            or not request.get("tools")
            or last.get("role") != "user"
        ):
            return super().reply(request)
        text = last["content"][0]["text"]
        if text in STEPS:
            tui.requests.append(request)
            return tui.record_call(request, str(len(tui.requests)), STEPS[text])
        if text == BUILD:
            tui.requests.append(request)
            return project.tool(
                request, "apply_patch", project.write_file(REPORT, "# Report")
            )
        if text == CHECK:
            tui.requests.append(request)
            data = context(request)
            assert data["work"] == ["D52"] and "patch_cursor" not in data
            assert [q["quote"] for q in data["user_intent"]] == [RULE]
            assert {"D01", "D52"} <= {
                c["id"] for c in data["choices"] if "decision" in c
            }
            (hint,) = data["past_patches"]
            path = hint["path"]
            assert hint["nodes"] == ["D52"]
            assert re.fullmatch(r"run_[0-9a-f]{8}/report[.]py", path)
            return project.tool(
                request, "exec_command", shlex.join(["cat", "--", path])
            )
        return super().reply(request)


def run():
    tui.start()
    tui.send("/decisions on")
    graph()
    for prompt, end in zip(STEPS, ENDS, strict=True):
        project.send(prompt, 2)
        assert "error" not in tui.record_result()
        tui.wait_for(f"Working · D{end:02}")
    project.send(BUILD, 2)
    (thread,) = (tui.home / "decisions").iterdir()
    compact()
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")
    target = tui.repo / REPORT
    assert target.read_text() == "# Report\n"
    stamp = uuid4().hex
    target.write_text(f"# Report\n# {stamp}\n")
    tui.start("resume", thread.name)
    tui.wait_for("Working · D52")
    first = project.send(CHECK, 2)
    assert stamp not in str(first["input"])
    assert stamp in project.output(tui.requests[-1])
    tui.check_exit()
    print("PASS  read the current D52 report without a file lookup after resume")


if __name__ == "__main__":
    with patch.object(tui, "Provider", Provider):
        tui.run(run, patches=True)
