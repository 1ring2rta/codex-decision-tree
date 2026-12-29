"""Read-only impact previews and resumable review receipts."""

from itertools import islice
from typing import NamedTuple

from graph import Graph, LiveParents, tag
from components import plain
from context_pages import RECORD_LIMIT, revision
from keys import ENTER, ESC, scroll
from panel import ACCENT, BOLD, DIM, RESET, REVIEW, RULE, fit, pair, prose, wrap


def outcome(old, row):
    if not row or row.get("retired"):
        return "retired"
    if row.get("needs_review") or row.get("correction"):
        return (
            "pending"
            if old.get("review_owner") == row.get("review_owner")
            else "superseded"
        )
    if not old["value"]:
        return "added"
    return "changed" if row["value"] != old["value"] else "kept"


def reference_text(row, *, short=False):
    """Describe a card outside this review without borrowing pending text."""
    if not row or row.get("retired") or row.get("result_hold"):
        return "unavailable"
    if row.get("needs_review") or row.get("correction"):
        return "pending"
    value = row["value"]
    return (short and value.get("title")) or value["decision"]


class Page:
    """Scrollable detail with an always-visible action and error line."""

    scope = ""

    def __init__(self, title):
        self.title = title
        self.top = self.limit = 0
        self.page = 1

    def move(self, key):
        target = scroll(key, self.top, self.page)
        if target is None:
            return False
        self.top = min(target, self.limit)
        return True

    def body(self, ui, cols):
        rows = []
        for style, text in self.content(ui):
            rows.extend((style, s) for s in prose(text, cols))
        return rows

    def viewport(self, rows):
        if hasattr(self, "picker"):
            self.top = max(0, self.picker.index - self.page // 2)
        self.limit = max(0, len(rows) - self.page)
        self.top = min(self.top, self.limit)
        return rows[self.top : self.top + self.page]

    def render(self, ui, height, width):
        pad = "  " if width >= 52 else ""
        cols = max(1, width - 2 * len(pad))
        self.cols = cols
        head = []
        tail = [(ACCENT, self.footer(ui, cols))]
        if height >= 9:
            head.append((RULE, "─" * cols))
            tail.insert(0, (RULE, "─" * cols))
        if ui.message:
            tail[:0] = [(REVIEW, s) for s in list(prose(ui.message, cols))[:3]]
        self.page = room = max(1, height - 1 - len(head) - len(tail))
        rows = self.body(ui, cols)
        visible = self.viewport(rows)
        heading = self.title
        if self.limit:
            position = f"   {self.top + 1}–{self.top + self.page}/{len(rows)}"
            if not self.scope or len(heading + position + self.scope) < cols:
                heading += position
        head.insert(0, (ACCENT + BOLD, pair(heading, self.scope, cols)))
        lines = head + visible + [("", "")] * (room - len(visible)) + tail
        return [
            style + fit(pad + text, width) + RESET for style, text in lines[-height:]
        ]


class ChoiceLine(NamedTuple):
    number: str
    relation: str
    title: str
    decision: str

    def lines(self, cols, room):
        # Bound the reader height without wrapping off-screen cards. Allow
        # for one spare cell at each wrap before a wide character.
        bound = len(self.decision) * (1 if self.decision.isascii() else 2)
        height = 1 + (bound - 1) // (cols - 1)
        if height <= room:
            return height
        return sum(1 for _ in islice(wrap(self.decision, cols), room + 1))


class ReviewPage(Page):
    """Retain one layout for scrolling. Confirmation checks live inputs."""

    layout = None
    cursor = None

    def body(self, ui, cols):
        key = cols, self.page, revision(ui.board)
        if key == self.layout:
            return self.wrapped
        self.scope = ""
        rows, details = [], {}
        selected = self.details.get(self.cursor) if self.cursor is not None else None
        cursor = None
        self.tray = 0
        room = min(4, self.page // 5)
        for style, text in self.content(ui):
            if isinstance(text, ChoiceLine):
                height = text.lines(cols, room)
                if height <= room:
                    self.tray = max(self.tray, height)
                    if selected and selected.number == text.number:
                        cursor = len(rows)
                    details[len(rows)] = text
                    rows.append((style, "  " + text.number.ljust(5) + " " + text.title))
                    continue
                # Keep unusually long text in the main scrollback.
                rows.append((BOLD, f"{text.number}   {text.relation}"))
                text = text.decision
            rows.extend((style, s) for s in prose(text, cols))
        self.layout, self.wrapped, self.details = key, rows, details
        self.cursor = cursor
        return rows

    def viewport(self, rows):
        if not self.details:
            return super().viewport(rows)
        # Keep the full choice in a fixed area below the list. A longer
        # choice must not shift the other targets as the cursor moves.
        self.page -= self.tray + 1
        if self.cursor is None:
            self.cursor = min(next(iter(self.details)), self.page - 1)
            self.top = 0
        # Keep unchanged rows in place over a slow PTY. Recenter only on
        # crossing an edge so the next few moves only redraw the selection.
        if not self.top <= self.cursor < self.top + self.page:
            self.top = max(0, self.cursor - self.page // 2)
        visible = super().viewport(rows)
        visible.extend([("", "")] * (self.page - len(visible)))
        i = self.cursor - self.top
        if choice := self.details.get(self.cursor):
            visible[i] = (ACCENT + BOLD, "› " + visible[i][1][2:])
            visible.append((DIM, f"── {choice.number} · {choice.relation}"))
            body = list(prose(choice.decision, self.cols))
            if len(body) > self.tray:
                body = wrap(choice.decision, self.cols)
            visible.extend(("", s) for s in body)
        else:
            visible[i] = (BOLD + ACCENT, visible[i][1])
        return visible

    def move(self, key):
        if self.cursor is None:
            return super().move(key)
        target = scroll(key, self.cursor, self.page)
        if target is None:
            return False
        self.cursor = min(target, len(self.wrapped) - 1)
        return True


class RepairPreview(ReviewPage):
    """Review a directory-specific proposal without changing the working cards."""

    def __init__(self, ui, number):
        super().__init__(f"{tag(number)}   Repair dependencies")
        self.board = board = ui.board
        self.plan = board.workspace_repair(number, board.rows[number]["revision"])
        self.version = self.basis(ui)
        self.inputs = self.describe()

    def basis(self, ui):
        if ui.composer:
            return ui.composer.decision_index().path_versions.get(self.plan.id)
        return self.board.seq, self.board.input_version

    def describe(self):
        rows = self.board.selection_rows
        return {
            n: reference_text(rows.get(n), short=True)
            for n in (*self.plan.keep, *self.plan.connect)
        }

    def content(self, ui):
        yield DIM, "Reports from different directories meet here."
        for action, ids in (
            ("Keep", self.plan.keep),
            ("Connect directly", self.plan.connect),
            ("Disconnect", self.plan.disconnect),
        ):
            if ids:
                yield "", ""
                yield (
                    ACCENT if action != "Disconnect" else REVIEW
                ), f"{action} · {len(ids)}"
                for n in ids:
                    yield "", f"{tag(n)}   {self.inputs.get(n, 'Other working directory')}"
        yield "", ""
        yield DIM, "This changes the shared map. Dependent decisions may need review."
        yield DIM, "Wording and files stay unchanged."

    def footer(self, ui, cols):
        return (
            "Enter Apply repair   Esc Cancel" if cols >= 31 else "Enter Apply  Esc Back"
        )

    def key(self, ui, key):
        if key in (ESC, "\x03"):
            ui.dialog = None
        elif key == ENTER:

            def check():
                # Board.record has reloaded under BEGIN IMMEDIATE. The join
                # can keep its revision when a prerequisite changes elsewhere.
                if (
                    ui.board is not self.board
                    or self.plan != self.board.workspace_paths.plan(self.plan.id)
                    or self.version != self.basis(ui)
                    or self.inputs != self.describe()
                ):
                    raise ValueError("Inputs changed. Open the repair again.")

            self.board.record(dict(decisions=[self.plan.edit()]), check_inputs=check)
            ui.dialog = None
            ui.message = f"{tag(self.plan.id)} dependencies repaired"
        else:
            self.move(key)


class Impact(ReviewPage):
    def pin(self, summary):
        if len(self.title + summary) + 2 > getattr(self, "cols", 0):
            return False
        self.scope = summary
        return True

    def __init__(
        self, ui, before, proposed=None, *, back=None, candidate=None, path=None
    ):
        self.before, self.proposed = before, proposed
        self.path = path
        self.number = before[0]["id"]
        self.opened_from = (
            (candidate, ui.board.rows[candidate]["revision"])
            if candidate is not None
            else None
        )
        self.back = back
        title = "Review changes" if proposed is None else "Review impact"
        if path:
            title = (
                f"Review {len(path.targets)} paths"
                if path.also
                else f"Review path to {tag(path.tip)}"
            )
        super().__init__(f"{tag(self.number)}   {title}")
        if getattr(ui, "graph_seq", None) and ui.graph_seq[0] == ui.board.seq:
            self.graph = ui.graph
        else:
            self.graph = Graph(ui.board.rows, reviews=ui.board.reviews)
        scope = {row["id"] for row in before}
        self.outside = [n for n in self.graph.timeline if n not in scope]
        self.excluded = [n for n in self.graph.affected(self.number) if n not in scope]

    def pending(self, ui):
        if self.path:
            pending = self.path.pending(ui.board, LiveParents(ui.board.rows))
            return [ui.board.rows[n] for n in pending]
        owner = self.before[0].get("review_owner")
        for_review = []
        for old in self.before:
            row = ui.board.rows.get(old["id"])
            if row and (
                outcome(old, row) == "pending"
                or (row["id"] == self.number and ui.board.reviews.includes(row, owner))
            ):
                for_review.append(row)
        return for_review

    def other_workspace(self, ui):
        row = ui.board.selection_rows.get(self.number, {})
        return row.get("result_hold") == "other_workspace"

    def held_only(self, ui, pending):
        return (
            bool(pending)
            and all(row["id"] in ui.board.workspace_paths.held for row in pending)
            and not self.constraints(ui)
        )

    def constraints(self, ui):
        if self.proposed is not None or self.path:
            return {}
        # A stale open dialog cannot inherit the next edit's quotations.
        row = ui.board.rows.get(self.number, {})
        span = row.get("review_span")
        if not span or span[0] != self.before[0].get("review_owner"):
            return {}
        return ui.board.pending_intents(self.number)

    def neighbors(self, nodes):
        """Keep the card that opened the review visible on a wide branch."""
        if not nodes:
            return "No eligible card yet"
        first = self.opened_from[0] if self.opened_from else None
        shown = list(islice(nodes, 4))
        if first in nodes:
            shown = [first, *(n for n in shown if n != first)][:4]
        extra = len(nodes) - len(shown)
        return "  ".join(map(tag, shown)) + (f"  +{extra}" if extra else "")

    def paths(self, recovery, paths):
        """Pair each old choice with its own candidates in the full review."""
        lines = []
        for old, choices in paths.items():
            origin = recovery.former.get(old)
            if origin is None:
                lines.append(("Review unavailable", tag(old)))
            else:
                lines.append(
                    (origin.decision, f"{tag(old)}  →  {self.neighbors(choices)}")
                )
        space = getattr(self, "cols", 80) - max(len(ids) for _, ids in lines) - 3
        for title, ids in lines:
            if space >= 16:
                yield DIM, f"{fit(title, min(space, 48))}   {ids}"
            else:
                yield DIM, title
                yield DIM, ids

    def content(self, ui):
        rows = ui.board.selection_rows
        top = rows.get(self.number)
        if not top:
            yield REVIEW, "This decision is no longer available."
            return
        if self.other_workspace(ui):
            yield REVIEW, "Open this review in the original working directory."
            return
        preview = self.proposed is not None
        affected, elsewhere = self.before[1:], []
        if preview:
            own, elsewhere = ui.board.reviews.partition(self.number, affected)
            if not self.path:
                affected = own
        if self.path:
            by_id = {r["id"]: r for r in affected}
            affected = [by_id[n] for n in self.path.nodes if n in by_id]
        count = len(affected)
        dense = preview and count > 4
        compact = dense and self.page >= 14 and self.cols >= 48
        if self.path:
            path = self.path
            if path.also:
                yield DIM, "Selected   " + " + ".join(map(tag, path.targets))
            summary = f"{len(path.nodes)} to review"
            if path.outside:
                summary += f" · {path.outside} left for later"
            if not (dense and self.pin(summary)):
                yield REVIEW, summary
            for target in path.references:
                yield BOLD, f"{tag(target)}   Read-only"
                if owner := ui.board.reviews.sources.get(target):
                    yield REVIEW, f"Pending under {tag(owner)}"
                else:
                    yield DIM, reference_text(rows.get(target), short=True)
            yield "", ""
        change = top.get("review_input_change") if not preview else None
        if not preview and (lost := ui.board.review_losses.get(self.number)):
            names = "  ".join(map(tag, lost))
            yield DIM, "The cited result changed or is no longer available"
            yield REVIEW, names
        elif change and not change.get("changed_results"):
            yield DIM, "Inputs changed · current choices"
            for field, title in (
                ("replaced_results", "Replaced report"),
                ("removed_results", "Dropped report"),
                ("added_results", "Cited report"),
            ):
                if ids := change.get(field):
                    yield "", title + ("s" if len(ids) > 1 else "") + "   " + "  ".join(
                        map(tag, ids)
                    )
            for field, title in (("removed", "Removed"), ("added", "Added")):
                if ids := change.get(field):
                    names = "  ".join(map(tag, ids))
                    if more := change.get("more_" + field):
                        names += f"  +{more}"
                    line = f"{title}   {names}"
                    # Show both sides of a swap without opening either
                    # card. Another review's wording may still be pending.
                    space = getattr(self, "cols", 80) - len(line) - 3
                    if len(ids) == 1 and space >= 16:
                        text = reference_text(rows.get(ids[0]))
                        line += "   " + fit(text, space).rstrip()
                    yield "", line
        elif compact:
            yield DIM, "Previous   " + self.before[0]["value"]["decision"]
            yield BOLD, "Proposed   " + self.proposed
        else:
            yield DIM, "Previous"
            yield "", self.before[0]["value"]["decision"]
        if not compact:
            title = "Proposed" if preview else "Current"
            if not preview and top.get("correction"):
                title += " · awaiting Main"
            elif not preview and self.number in ui.board.reviews.at_source:
                title += " · pending"
            yield ACCENT, title
            yield BOLD, self.proposed if preview else top["value"]["decision"]
        if pending := self.constraints(ui):
            yield "", ""
            yield REVIEW, f"User constraints to review · {len(pending)}"
            recovery = ui.board.recovery
            for ref, item in pending.items():
                paths = recovery.paths.get(ref)
                scope = (
                    f"{len(paths)} paths" if paths else f"from {tag(item['nodes'][0])}"
                )
                yield DIM, f"I{ref:02}   {scope}"
                for line in plain(item["quote"]).splitlines():
                    yield "", line
                if paths:
                    yield from self.paths(recovery, paths)
                else:
                    choices = recovery.relations[ref]
                    yield DIM, ("Eligible   " if choices else "") + self.neighbors(
                        choices
                    )
        excluded = set(self.excluded)
        others = [] if self.path else [n for n in self.outside if n not in excluded]
        yield "", ""
        summary = f"Downstream review · {count}"
        # Keep both counts above the fold when the list spans many screens.
        if dense and others:
            summary += f"    Outside this review · {len(others)}"
        if dense and not self.path:
            self.pin(summary)
        if not self.scope:
            yield REVIEW if count else DIM, summary
        held = ui.board.workspace_paths.held
        if count > RECORD_LIMIT and held:
            # Keep completed outcomes visible even when their inputs have
            # since become unavailable in this working directory.
            groups = {}
            for old in affected:
                n = old["id"]
                if n in held:
                    status = "" if preview else outcome(old, ui.board.rows.get(n))
                    groups.setdefault(status, []).append(n)
            for status, ids in groups.items():
                label = tag(ids[0]) + (f"   {status}" if status else "")
                if len(ids) > 1:
                    label += f" and {len(ids) - 1} more"
                yield REVIEW if status == "pending" else DIM, label
            if groups:
                yield DIM, "Open in the original working directory"
                affected = [old for old in affected if old["id"] not in held]
        for old in affected:
            n = old["id"]
            # Use the persisted outcome even in a directory that cannot
            # show this choice. A temporary hold never reopens a review.
            row = ui.board.rows.get(n) or old
            status = (
                outcome(old, row)
                if not preview
                else (
                    "direct"
                    if self.number in self.graph.parents.get(n, ())
                    else "indirect"
                )
            )
            via = old.get("review_via")
            suffix = f" · via {tag(via)}" if via else ""
            heading = f"{tag(n)}   {status}{suffix}"
            style = REVIEW if status == "pending" else BOLD
            if n in held or status == "superseded":
                yield style, heading
                if n in held:
                    yield DIM, "Open in the original working directory"
                continue
            text = row["value"]["decision"]
            if compact:
                title = row["value"].get("title") or text
                yield "", ChoiceLine(tag(n), status + suffix, title, text)
            else:
                yield style, heading
                yield "", text
            if status == "pending" and (lost := ui.board.review_losses.get(n)):
                title = "Lost citation" if len(lost) == 1 else "Lost citations"
                yield REVIEW, title + "   " + "  ".join(map(tag, lost))
        if self.excluded and preview:
            yield DIM, "Already being edited · " + " ".join(map(tag, self.excluded))
        if elsewhere:
            yield DIM, f"Other open reviews · {len(elsewhere)}"
            for row, owner in elsewhere:
                yield DIM, f"{tag(row['id'])}   Review from {tag(owner)}"
        if others:
            yield DIM, f"Outside this review · {len(others)}"
            # Put nearby choices first. Unrelated projects need no long listing.
            nearby = (
                set(self.graph.links(self.number))
                if self.number in self.graph.parents
                else set()
            )
            ids = sorted(others, key=lambda n: n not in nearby)
            yield DIM, "  ".join(map(tag, ids[:12])) + (
                f"  +{len(ids)-12}" if len(ids) > 12 else ""
            )
            for n in ids[:4]:
                if n in rows and (n in nearby or len(ids) <= 4):
                    yield DIM, f"{tag(n)}   " + reference_text(rows[n], short=True)
        if self.scope:
            return
        if preview and self.path:
            scope = "the selected paths" if self.path.also else "this path"
            yield DIM, f"Main will check {scope}. Other affected branches stay pending."
        elif preview:
            yield DIM, "Main will check the implementation and review only dependent choices."
        elif self.held_only(ui, pending := self.pending(ui)):
            yield REVIEW, "Continue the review in the original working directory."
        elif not pending and not self.constraints(ui):
            if any(
                outcome(r, ui.board.rows.get(r["id"])) == "superseded"
                for r in self.before
            ):
                yield DIM, "Superseded choices belong to a later review."
            else:
                yield ACCENT, "Decision review complete. See chat for implementation results."

    def footer(self, ui, cols):
        if self.other_workspace(ui):
            return "Esc back"
        if self.proposed is None:
            pending = self.pending(ui)
            if self.held_only(ui, pending) or (
                not pending and not self.constraints(ui)
            ):
                return "↑↓ Scroll   Esc back"
            action = "Review this path" if self.path else "Continue review"
            if self.path and self.path.also:
                action = "Review selected paths"
        else:
            action = "Apply & continue" if cols >= 35 else "Apply"
        return f"Enter {action}   Esc back" + ("    ↑↓ Scroll" if cols >= 46 else "")

    def key(self, ui, key):
        if key in (ESC, "\x03"):
            ui.dialog = self.back
        elif key == ENTER:
            if self.path and self.path.also:
                ui.project.refresh_targets(self.path.tip, self.path.also)
            if self.other_workspace(ui):
                return
            if self.proposed is None:
                pending = self.pending(ui)
                if self.held_only(ui, pending):
                    return
                if pending or self.constraints(ui):
                    ui.bridge.review(
                        self.number,
                        pending,
                        expected=self.before,
                        opened_from=self.opened_from,
                        **({"path": self.path} if self.path else {}),
                    )
                    if ui.workspace:
                        ui.project.resume_work()
                    ui.message = "Review sent"
                ui.dialog = None
                return
            ui.send_edit(self.before, self.proposed, path=self.path)
        else:
            self.move(key)
