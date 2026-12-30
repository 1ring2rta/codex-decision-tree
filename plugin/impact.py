"""Read-only impact previews and resumable review receipts."""

from functools import lru_cache
from itertools import islice

from graph import Graph, LiveParents, tag
from components import label, plain
from context_pages import RECORD_LIMIT, revision
from keys import ENTER, ESC, scroll
from panel import (
    ACCENT,
    BOLD,
    DIM,
    RESET,
    REVIEW,
    RULE,
    ChoiceLine,
    ChoiceList,
    fit,
    pair,
    prose,
    wording_note,
)
from wording import EditSource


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
        # Reuse unchanged rows while scrolling. No text outlives this dialog.
        self.fit = lru_cache(maxsize=96)(fit)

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

    def render(self, ui, height, width, *, erase=False):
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
            style + self.fit(pad + text, width, pad=not erase) + RESET
            for style, text in lines[-height:]
        ]


class ReaskPage(Page):
    """Confirm a one-shot scope without changing the stored working selection."""

    allow_split = True

    def __init__(self, store, plan):
        super().__init__("Ask again   " + label(plan.node))
        self.layout_width = None
        self.store = store
        self.plan = plan
        self.changed = "Changed   " + " + ".join(map(label, plan.changed))
        rows = store.board.selection_rows
        self.choices = [(label(n), reference_text(rows.get(n))) for n in plan.changed]

    def content(self, ui):
        plan = self.plan
        yield ACCENT, "From      " + " + ".join(map(label, plan.original))
        if plan.extra:
            yield ACCENT, "Also use  " + " + ".join(map(label, plan.extra))
        yield REVIEW, self.changed
        yield "", ""
        yield BOLD, plan.text
        for name, choice in self.choices:
            yield DIM, f"{name}   {choice}"
        yield "", ""
        yield DIM, f"Update {label(plan.node)} only. Earlier answers stay in View details."

    def body(self, ui, cols):
        # Both the fit check and the visible page use the same frozen inputs.
        if self.layout_width != cols:
            self.rows = [
                (style, line)
                for style, text in self.content(ui)
                for line in (prose(text, cols) if text else ("",))
            ]
            self.compact = [row for row in self.rows if row[1]]
            self.layout_width = cols
        return self.compact if len(self.rows) > self.page else self.rows

    def footer(self, ui, cols):
        return "Enter Ask   Esc Cancel"

    def key(self, ui, key):
        if key in (ESC, "\x03"):
            ui.dialog = None
        elif key == ENTER:
            ui.last_node = ui.bridge.reask(self.store, self.plan)
            ui.dialog = None
            ui.message = "Sent to Main"
            if ui.workspace:
                ui.project.resume_work()
        else:
            self.move(key)


class ReviewPage(Page):
    """Retain one layout for scrolling. Confirmation checks live inputs."""

    layout = None
    cursor = None

    def body(self, ui, cols):
        key = cols, self.page, revision(ui.board)
        if key != self.layout:
            selected = self.listing.anchors.get(self.cursor) if self.layout else None
            self.scope = ""
            self.listing = ChoiceList(
                self.content(ui), cols, self.page, min(4, self.page // 5)
            )
            self.layout = key
            self.cursor = self.listing.locate(selected) if selected else None
        return self.listing.rows

    def viewport(self, rows):
        if not self.listing.tray:
            return super().viewport(rows)
        self.page, self.limit = self.listing.page, self.listing.limit
        if self.cursor is None:
            self.cursor = min(next(iter(self.listing.anchors)), self.page - 1)
        visible = self.listing.visible(self.cursor)
        self.top = self.listing.top
        return visible

    def move(self, key):
        if self.cursor is None:
            return super().move(key)
        target = scroll(key, self.cursor, self.page)
        if target is None:
            return False
        self.cursor = min(target, len(self.listing.rows) - 1)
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
        self,
        ui,
        before,
        proposed=None,
        *,
        back=None,
        candidate=None,
        path=None,
        shortcut=None,
        origin=EditSource(),
    ):
        self.before, self.proposed = before, proposed
        self.origin = origin
        self.path = path
        self.shortcut = shortcut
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
        self.pending_version = None
        if path:
            self.outside = self.excluded = ()
            return
        if getattr(ui, "graph_seq", None) and ui.graph_seq[0] == ui.board.seq:
            self.graph = ui.graph
        else:
            self.graph = Graph(ui.board.rows, reviews=ui.board.reviews)
        scope = {row["id"] for row in before}
        self.excluded = [n for n in self.graph.affected(self.number) if n not in scope]
        scope.update(self.excluded)
        self.outside = [n for n in self.graph.timeline if n not in scope]

    def pending(self, ui):
        version = revision(ui.board)
        if self.pending_version != version:
            self.unresolved = self.find_pending(ui)
            self.pending_version = version
        return self.unresolved

    def find_pending(self, ui):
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
        if self.path:
            by_id = {r["id"]: r for r in affected}
            affected = [by_id[n] for n in self.path.nodes if n in by_id]
        elif preview:
            affected, elsewhere = ui.board.reviews.partition(self.number, affected)
        count = len(affected)
        dense = count > 4 and (preview or self.path is not None)
        compact = dense and self.page >= 14 and self.cols >= 48
        inline = compact or (self.path and not preview)
        if self.path:
            path = self.path
            if path.also:
                yield DIM, "Selected   " + " + ".join(map(tag, path.targets))
            summary = f"{len(path.nodes)} to review"
            if path.outside:
                summary += f" · {path.outside} left for later"
            if not self.pin(summary):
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
        else:
            previous = self.before[0]
            note = wording_note(previous)
            title = "Previous · " + note if note else "Previous"
            if inline:
                yield DIM, title + "   " + previous["value"]["decision"]
            else:
                yield DIM, title
                yield "", previous["value"]["decision"]
        title = "Proposed" if preview else "Current"
        if not preview and top.get("correction"):
            title += " · awaiting Main"
        elif not preview and self.number in ui.board.reviews.at_source:
            title += " · pending"
        elif not preview and (note := wording_note(top)):
            title += " · " + note
        text = self.proposed if preview else top["value"]["decision"]
        if inline:
            yield BOLD, title + "   " + text
        else:
            yield ACCENT, title
            yield BOLD, text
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
        others = self.outside
        yield "", ""
        if not self.path:
            summary = f"Downstream review · {count}"
            if dense and others:
                summary += f"    Outside this review · {len(others)}"
            if not (dense and self.pin(summary)):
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
                    if self.number in row["value"].get("depends_on", ())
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
            if note := wording_note(row):
                suffix += " · " + note
                heading += " · " + note
            if compact:
                title = row["value"].get("title") or text
                yield "", ChoiceLine(tag(n), title, text, status + suffix)
            elif self.path and status == "pending" and not via and not note:
                yield REVIEW, f"{tag(n)}   {text}"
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
            if self.shortcut:
                self.shortcut.refresh(ui.project)
            elif self.proposed is not None and ui.edit_input:
                ui.edit_input.refresh(ui.project)
            elif self.path and self.path.also:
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
            ui.send_edit(self.before, self.proposed, self.origin, path=self.path)
        else:
            self.move(key)
