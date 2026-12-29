"""Decision-scoped trial picker, workspace handoff and merge preview."""

import asyncio
import os
from pathlib import Path
import subprocess

from bridge import ERRORS
from components import plain
from graph import label, tag
from impact import Page, Impact
from keys import Picker, ESC, ENTER
from panel import ACCENT, ACTIVE, BOLD, DIM, REVIEW, fit
from trials import alternatives, Merge, repository
from wording import EditSource


def cards(nodes):
    return " + ".join(map(label, nodes))


class Menu(Page):
    def content(self, ui):
        for active, prefix, (_, text) in self.picker.visible(len(self.picker.rows)):
            yield ACTIVE if active else "", fit(prefix + text, self.cols).rstrip()
        yield DIM, "─" * self.cols
        yield from self.details(ui)

    def key(self, ui, key):
        choice = self.picker.choose(key)
        if choice == ESC:
            ui.dialog = self.back
        elif choice:
            self.act(ui, choice[0])

    def footer(self, ui, cols):
        return "↑↓ Choose   Enter select   Esc back"


class Alternatives(Menu):
    def __init__(self, ui, row, selected=None):
        super().__init__(f"{tag(row['id'])}   Explore alternatives")
        self.row = row
        self.back = None
        ui.project.refresh_alternatives()
        trials = alternatives(ui.board, row["id"])
        items = [(None, "New alternative")]
        for index, trial in enumerate(trials):
            data = trial.data
            state = "archived" if data.get("archived") else data["state"]
            if (
                state not in ("archived", "merged")
                and data["revision"] != row["revision"]
            ):
                state = "earlier revision"
            edge = "└─" if index == len(trials) - 1 else "├─"
            items.append((trial, f"{edge} {trial.name}  {state}  ·  {data['text']}"))
        self.picker = Picker(items)
        if selected:
            self.picker.index = next(
                (i for i, (t, _) in enumerate(items) if t and t.number == selected), 0
            )

    def details(self, ui):
        yield DIM, "Current"
        yield BOLD, self.row["value"]["decision"]
        trial = self.picker.rows[self.picker.index][0]
        if trial:
            yield ACCENT, f"{trial.name}   {cards(trial.data['nodes'])}"
            yield "", trial.data["text"]
        else:
            yield ACCENT, "Start from   " + cards(
                dict.fromkeys([self.row["id"], *ui.project.picks])
            )
            yield DIM, "Use Select to combine on other cards before saving. No session starts until you open a trial."

    def act(self, ui, trial):
        if trial:
            ui.dialog = TrialMenu(self, trial)
        else:
            ui.begin(self.row, "Trial")
            ui.dialog = None


class TrialMenu(Menu):
    def __init__(self, back, trial):
        super().__init__(f"{tag(trial.root)}   /   {trial.name}")
        self.trial, self.back = trial, back
        data = trial.data
        options = []
        if data.get("archived"):
            options.append(("restore", "Restore alternative"))
        else:
            if data["state"] != "merged":
                options.append(
                    ("launch", "Resume trial" if data["thread"] else "Open trial")
                )
                options.append(("use", "Use decision only"))
                if data["thread"]:
                    options.append(("merge", "Preview merge"))
            options.append(("archive", "Archive alternative"))
        self.picker = Picker(options)

    def details(self, ui):
        trial = self.trial
        yield ACCENT, cards(trial.data["nodes"])
        yield BOLD, trial.data["text"]
        yield DIM, dict(
            launch="Separate Codex session. Keep the original chat and files in place.",
            use="Review this proposal with Main. No trial files will be copied.",
            merge="Commit your trial changes and exit its session first. Both checkouts must be clean.",
            archive="Hide this route from active work. The worktree and history stay available.",
            restore="Make this route available again.",
        )[self.picker.rows[self.picker.index][0]]
        if "base" in trial.data:
            yield DIM, "Base " + trial.data["base"][:12] + "   " + trial.data["repo"]
            yield DIM, "Worktree   " + str(trial.tree)

    def act(self, ui, choice):
        t = self.trial
        if choice == "use":
            ui.board.refresh()
            row = ui.board.check(t.root, t.data["revision"])
            ui.dialog = Impact(
                ui,
                ui.board.impact(row),
                t.data["text"],
                back=self,
                origin=EditSource("saved_trial"),
            )
        elif choice == "launch":
            ui.dialog = Launch(self)
        elif choice == "merge":
            background(ui, self, lambda: Merge(t), lambda plan: MergePage(self, plan))
        elif choice in ("archive", "restore"):
            t.archive(restore=choice == "restore")
            ui.dialog = Alternatives(ui, self.back.row, t.number)


class Launch(Page):
    def __init__(self, back):
        self.back = back
        self.trial = back.trial
        super().__init__(self.trial.name + "   Independent workspace")
        self.tmux = bool(os.environ.get("TMUX"))

    def content(self, ui):
        t = self.trial
        yield BOLD, t.data["text"]
        yield DIM, "Selected cards   " + cards(t.data["nodes"])
        if "base" in t.data:
            yield "", "Resume in " + str(t.tree)
        else:
            yield "", "Start from committed HEAD in a detached Git worktree. Uncommitted edits, chat history and goals stay here."
        if not (t.data.get("thread") or t.data.get("draft")):
            yield DIM, "The trial inherits current project constraints and those on the selected paths. Later edits stay in each checkout."
        yield DIM, "Use the normal Codex prompt there. Commit changes you want to merge, then exit the trial."
        yield ACCENT, "Run from the target Git repository with the same CODEX_HOME"
        yield BOLD, "codex-decision-tree --trial " + t.token
        if self.tmux:
            yield DIM, "New window   " + str(ui.bridge.cwd)

    def footer(self, ui, cols):
        return "Enter open in tmux   Esc back" if self.tmux else "↑↓ Scroll   Esc back"

    def key(self, ui, key):
        if key in (ESC, "\x03"):
            ui.dialog = self.back
        elif key == ENTER and self.tmux:
            t = self.trial
            if not t.data.get("base"):
                try:
                    repository(ui.bridge.cwd)
                except ValueError:
                    raise ValueError(
                        "Run the displayed command from a Git checkout."
                    ) from None
            binary = Path(__file__).resolve().parents[1] / "bin" / "codex-decision-tree"
            env = [f"CODEX_HOME={t.home}"]
            if os.environ.get("CODEX_DECISIONS_CLI"):
                env.append("CODEX_DECISIONS_CLI=" + os.environ["CODEX_DECISIONS_CLI"])
            result = subprocess.run(
                [
                    "tmux",
                    "new-window",
                    "-n",
                    t.name,
                    "-c",
                    str(ui.bridge.cwd),
                    "env",
                    *env,
                    str(binary),
                    "--trial",
                    t.token,
                ],
                capture_output=True,
            )
            if result.returncode:
                raise ValueError("Could not open tmux. Use the launch command.")
            ui.dialog = None
            ui.message = "Opened " + t.name
        else:
            self.move(key)


def background(ui, page, work, done):
    """Keep the PTY responsive while Git reads or stages a trial."""
    busy = Page("Checking trial")
    board = ui.board
    busy.content = lambda ui: [(DIM, "Checking files and decisions…")]
    busy.footer = lambda ui, cols: "Please wait"
    busy.key = lambda ui, key: None
    ui.dialog = busy

    async def run():
        try:
            result = await asyncio.to_thread(work)
            if ui.board is board and ui.dialog is busy:
                ui.dialog = done(result)
        except ERRORS as exc:
            if ui.board is board and ui.dialog is busy:
                ui.dialog = page
                ui.message = str(exc)
        finally:
            ui.repaint()

    busy.task = asyncio.create_task(run())


class MergePage(Page):
    def __init__(self, back, plan):
        super().__init__(plan.trial.name + "   Merge into original checkout")
        self.back, self.plan = back, plan

    def content(self, ui):
        p = self.plan
        yield BOLD, str(p.repo)
        yield DIM, f"Trial {p.base[:12]} → {p.tip[:12]}   ·   Original {p.original[:12]}"
        yield ACCENT, "Review from   " + cards(p.trial.data["nodes"])
        if p.outdated:
            extra = len(p.outdated) - 8
            more = f"  (+{extra} more)" if extra > 0 else ""
            yield REVIEW, "Outdated replies   " + cards(p.outdated[:8]) + more
        if p.inherited or any(p.constraints):
            yield ACCENT, "User constraints"
            yield DIM, "The original project's constraints apply. Trial edits stay in the trial."
            for side, number, change, item in p.constraint_changes():
                title = f"{side} · I{number:02} · {change}"
                if item:
                    scope = "Project" if item.get("project") else cards(item["nodes"])
                    yield REVIEW, f"{title} · {scope}"
                    for line in plain(item["quote"]).splitlines():
                        yield "", line
                else:
                    yield DIM, title
        yield ACCENT, "Stage files" if p.patch else "No file changes"
        for line in p.stat.splitlines():
            yield "", line
        yield ACCENT, "Decisions"
        for n, r in p.updates.items():
            old = p.board.rows.get(n)
            action = (
                "retire"
                if r.get("retired")
                else (
                    "add"
                    if not old
                    else "review" if old["value"] == r["value"] else "replace"
                )
            )
            yield BOLD, f"{tag(n)}   {action}"
            if action == "replace":
                yield DIM, old["value"]["decision"]
            yield "", r["value"]["decision"]
        yield REVIEW, "Stage in the original checkout and ask Main to review. No automatic commit or worktree removal."

    def footer(self, ui, cols):
        return "Enter merge & review   Esc back   ↑↓ Scroll"

    def key(self, ui, key):
        if key in (ESC, "\x03"):
            ui.dialog = self.back
        elif key == ENTER:
            ui.bridge.ready()
            if ui.bridge.turn:
                raise ValueError("Wait until Main is idle to merge.")
            background(ui, self, self.plan.apply, lambda _: self.finish(ui))
        else:
            self.move(key)

    def finish(self, ui):
        ui.board.refresh()
        ui.project.refresh_alternatives()
        n = self.plan.trial.root
        page = Impact(ui, ui.board.review_before(n))
        try:
            ui.bridge.review(n, page.pending(ui))
            if ui.workspace:
                ui.project.resume_work()
            ui.message = "Merged · Review sent"
        except ERRORS:
            ui.message = "Merged · Continue review when Main is available"
        return page
