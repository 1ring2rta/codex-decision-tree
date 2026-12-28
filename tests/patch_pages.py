"""Open the correct working file after compaction and resume, with no path in chat."""

import json
import re
import shlex
import sys
from threading import Event
from unittest.mock import patch
from uuid import uuid4

import implementation as project
from long_project import compact, decision
from reconnect import saved
import terminal as tui
from workspace import back_to_chat, click, context, focus_graph, graph


CHECK = "Check the validation settings."
EXTRA = "Add the per-fold summaries."
SUMMARIES = 24
DONE = Event()


def chain():
    parent = 1
    for batch in range(4):
        entries = []
        for n in range(5 + batch * 12, 17 + batch * 12):
            entries.append(
                decision(
                    f"Record validation check #{n}. Use separate folds for different "
                    "participants. Keep the exact fold assignments for all seven partitions "
                    "and list every missing label before computing the pooled result. "
                    "Include all sensor windows.",
                    parent,
                )
            )
            parent = n
        yield f"Add validation checks for batch {batch + 1}.", dict(decisions=entries)


STAGES = dict(chain())


def read(first, stale):
    """Use only information delivered to the provider to discover the path."""
    data = context(first)
    assert "settings.py" not in json.dumps(first["input"])
    assert data["patch_cursor"] != stale
    assert ("decision_cursor" not in data) == files_only
    assert data["work"] == (["D01"] if files_only else ["D52"])
    rejected = yield tui.record_call(
        first, str(len(tui.requests)), dict(decisions=[], patch_cursor=stale)
    )
    assert "patch_cursor" in tui.record_result(rejected)["error"]
    query = dict(cursor=data["patch_cursor"], match_path="settings.py")
    current = yield tui.record_call(
        rejected, str(len(tui.requests)), dict(decisions=[], patch_cursor=query)
    )
    match = tui.record_result(current)
    assert match["patch_group_total"] == 1
    assert "patch_cursor" not in match
    (hit,) = match["past_patches"]
    assert hit["nodes"] == ["D01"] and hit["path"].endswith("/settings.py")
    field = "patch_cursor" if files_only else "decision_cursor"
    locations = list(data.get("past_patches", ()))
    if files_only:
        folds = {row["path"] for row in locations}
        token = dict(cursor=data[field], match_path="/fold_")
        for _ in range(4):
            current = yield tui.record_call(
                current, str(len(tui.requests)), dict(decisions=[], patch_cursor=token)
            )
            batch = tui.record_result(current)
            assert batch["patch_group_total"] == SUMMARIES - len(locations)
            for row in batch["past_patches"]:
                assert row["nodes"] == ["D01"] and "/fold_" in row["path"]
                assert row["path"] not in folds
                folds.add(row["path"])
            if not (token := batch.get(field)):
                break
        assert not token and len(folds) == SUMMARIES
    choices = {r["id"] for r in data["choices"] if "decision" in r}
    visited = set()
    while token := data.get(field):
        assert token not in visited and len(visited) < 10
        visited.add(token)
        current = yield tui.record_call(
            current, str(len(tui.requests)), dict(decisions=[], **{field: token})
        )
        data = tui.record_result(current)
        assert "error" not in data, data
        assert "cohort.md" not in str(data)
        page = {row["id"] for row in data.get("choices", ())}
        assert page.isdisjoint(choices)
        choices.update(page)
        if "D01" in page:
            assert project.paths(data)["D01"].endswith("/settings.py")
        locations.extend(data.get("past_patches", ()))
    assert len(visited) >= 2
    expected = {"D01"} if files_only else {"D01", *(f"D{n:02}" for n in range(5, 53))}
    assert choices == expected
    assert all(row["nodes"] == ["D01"] for row in locations)
    paths = {row["path"] for row in locations}
    assert len(paths) == len(locations) == (SUMMARIES + 1 if files_only else 1)
    (settings,) = [p for p in paths if p.endswith("/settings.py")]
    if files_only:
        assert folds == paths - {settings}
    assert settings == hit["path"]
    assert re.fullmatch(r"case_[a-f0-9]{8}/settings[.]py", settings)
    request = yield project.tool(
        current, "exec_command", shlex.join(["cat", "--", settings])
    )
    assert project.BEFORE in project.output(request)
    assert stamp in project.output(request)
    assert stamp not in json.dumps(first["input"])
    print(
        f"Choices {len(choices)}, locations {len(paths)}, {field} pages {len(visited)}. "
        "Verified the current settings on disk.",
        flush=True,
    )
    DONE.set()


class Provider(project.Provider):
    def reader(self, text, request):
        if text == CHECK:
            return read(request, self.stale)

    def reply(self, request):
        if not tui.active(request) or not request.get("tools"):
            return super().reply(request)
        item = request["input"][-1]
        text = item["content"][0]["text"] if item.get("role") == "user" else None
        if text in STAGES:
            tui.requests.append(request)
            return tui.record_call(request, str(len(tui.requests)), STAGES[text])
        if text == EXTRA:
            tui.requests.append(request)
            files = "".join(
                f"*** Add File: {self.folder}/fold_{n}.txt\n+Fold {n}\n"
                for n in range(SUMMARIES)
            )
            return project.tool(
                request, "apply_patch", f"*** Begin Patch\n{files}*** End Patch\n"
            )
        if first := self.reader(text, request):
            self.server.reader = first
        if reader := getattr(self.server, "reader", None):
            tui.requests.append(request)
            try:
                # Both file hints may already be present on the first request.
                return reader.send(None if first else request)
            except StopIteration:
                self.server.reader = None
                return "Local response " + str(len(tui.requests))
        return super().reply(request)


def prepare(*, summaries=False):
    folder = project.start_project()
    for card in ("D03", "D01"):
        project.select(card)
        project.send(project.BUILD, 2)
    direct = context(project.send("Check the split."))
    assert project.paths(direct) == {"D01": folder.name + "/settings.py"}
    if summaries:
        project.send(EXTRA, 2)
        tip = 1
    else:
        for prompt, tip in zip(STAGES, (16, 28, 40, 52), strict=True):
            project.send(prompt, 2)
            assert "error" not in tui.record_result()
            tui.wait_for(f"Working · D{tip:02}")
    return folder, tip


def run():
    folder, tip = prepare(summaries=files_only)
    if not files_only:
        starred = context(project.send("Check the original split."))
        assert starred["work"] == ["D52"]
        assert any(
            row["id"] == "D01" and row.get("decision") == "Split by window"
            for row in starred["choices"]
        )
        focus_graph("Home")
        tui.choose("More actions", "Remove key mark")
        tui.wait_for("┏◇ D01")
        tui.key("End")
        tui.wait_for("┏◇ D52")
        back_to_chat()
    before = context(project.send("Prepare the fold report."))
    if not files_only:
        assert before["work"] == ["D52"]
        assert not any(
            row["id"] == "D01" and "decision" in row for row in before["choices"]
        )
    Provider.stale = before["patch_cursor"]
    assert "/settings.py" not in json.dumps(before)
    compact()
    (thread,) = (tui.home / "decisions").iterdir()
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")
    # A local change made while Codex is closed cannot come from the old transcript.
    with (folder / "settings.py").open("a") as stream:
        stream.write(f"# {stamp}\n")
    tui.start("resume", thread.name)
    graph()
    tui.wait_for(f"Working · D{tip:02}")
    if not files_only:
        # Going back one decision promotes an older choice onto the first
        # page. Its membership in the selected path has not changed.
        sent = len(tui.requests)
        tui.tmux("resize-window", "-t", "test", "-x", "80", "-y", "24")
        focus_graph("End", "Left")
        frame = tui.wait_for("Preview   D51", also=("of 48 decisions", "− D52"))
        assert "+ D" not in next(
            line for line in frame.splitlines() if "Preview" in line
        )
        click("Preview")
        tui.wait_for("Preview   − D52", also=("● D51", "↳ D50"))
        tui.key("Escape")
        tui.wait_for("Preview   D51", also=("− D52",))
        tui.key("End")
        tui.wait_for("Context   D52", also=("of 49 decisions",))
        back_to_chat()
        assert len(tui.requests) == sent and saved(thread) == [tip]
        tui.tmux("resize-window", "-t", "test", "-x", "148", "-y", "38")
    tui.send(CHECK)
    assert DONE.wait(25), "The provider did not verify the current file"
    tui.wait_for("Local response " + str(len(tui.requests)))
    assert saved(thread) == [tip]
    assert Provider.stale not in tui.screen()
    tui.check_exit()
    print(
        "PASS  retrieved the split implementation without changing the working position"
    )


if __name__ == "__main__":
    stamp = uuid4().hex
    files_only = "--files-only" in sys.argv
    if files_only:
        sys.argv.remove("--files-only")
    with patch.object(tui, "Provider", Provider):
        tui.run(run, patches=True)
