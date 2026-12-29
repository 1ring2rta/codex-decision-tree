"""Read-only graph preview of the existing request planner."""

from collections import OrderedDict
from dataclasses import dataclass
from itertools import islice
from math import ceil
import sqlite3
import weakref

from canvas import GOLD, PEACH, PURPLE, SKY, TEAL, TEXT, Scrollbar, excerpt, preview
from components import label, plain
from compose import History, PORTABLE_WINDOW
from context_pages import inline_nodes
from context_selector import dependency_order
from panel import (
    ACCENT,
    BOLD,
    DIM,
    RESET,
    REVIEW,
    RULE,
    ChoiceLine,
    cell_width,
    fit,
    names,
    pair,
    prose,
    wording_note,
)

BRIEF_CHOICES = 6
FILES_AVAILABLE = "Files on request"


def empty_rows(view, width):
    """Keep the composer in view until there are cards to show."""
    board = view.board
    title = "No active decisions"
    if board.read_only:
        hint = board.read_only
    elif board.can_undo_clear:
        hint = "Restore with /decisions undo"
    elif board.organize and view.panel.bridge.has_history:
        hint = "Send a message to check for earlier choices."
    else:
        return [title]
    row = title + "   ·   " + hint
    if cell_width(row) <= width - 4:
        return [row]
    return [title, *prose(hint, width - 4)][:5]


def joined_names(nodes, width):
    """Drop spaces before dropping any selected ID."""
    if len(nodes) * 6 - 3 <= width:
        full = " + ".join(map(label, nodes))
        if len(full) <= width:
            return full
    return names(nodes, width, "+")


def column_pair(left, right, boundary, split):
    """Let the PTY repaint columns independently without slicing ANSI text."""
    left += RULE + "  │  " + RESET
    return (left, boundary, right) if split else left + right


def path_change(previous, order):
    """Compare complete paths once. Keep only the labels needed for display."""
    if not previous:
        return "", ""
    added = [n for n in order if n not in previous]
    lost = len(previous) + len(added) - len(order)
    counts = ((len(added), "+", "added"), (lost, "−", "removed"))
    short = " ".join(f"{sign}{n}" for n, sign, _ in counts if n)
    if len(added) + lost > BRIEF_CHOICES:
        return " · ".join(f"{n} {kind}" for n, _, kind in counts if n), short
    labels = []
    if added:
        labels.append("+ " + " ".join(map(label, added)))
    if lost:
        current = set(order)
        labels.append("− " + " ".join(label(n) for n in previous if n not in current))
    return "   ".join(labels), short


def patch_notice(paths):
    """Show only sources actually included in this selection."""
    more = f"  +{len(paths)-1}" if len(paths) > 1 else ""
    for ref in paths:
        if groups := ref.get("also_patched_by"):
            sources = names([ref["nodes"], *groups], 17, " · ", format_id="+".join)
            filename = plain(ref["path"].rsplit("/", 1)[-1])
            return f"Shared  {sources}  {filename}{more}"
    return "Patched  " + plain(paths[0]["path"]) + more


@dataclass(frozen=True, slots=True)
class RuleLine:
    ref: str
    scope: str
    quote: str
    other: int

    @classmethod
    def projected(cls, row, field):
        scope = "All" if row.get("project") else "+".join(row["nodes"])
        quote = plain(row.get(field, ""), keep_tabs=True).expandtabs(4)
        return cls(row["id"], scope, quote, row.get("other_node_count", 0))

    def details(self, style, title):
        scope = "Project" if self.scope == "All" else self.scope
        if self.other:
            scope += f" · {self.other} elsewhere"
        yield style, f"{title}  {self.ref} · {scope}"
        if self.quote:
            for line in self.quote.splitlines():
                yield TEXT, line
        else:
            yield DIM, "No wording in this request"


@dataclass(frozen=True)
class Summary:
    items: list
    highlights: list
    notices: list
    rules: tuple
    omitted_rules: int
    withdrawals: tuple
    detail_notices: list
    total: int
    omit: int
    recall: int
    recall_sources: tuple
    order: tuple
    change: tuple
    review: dict
    details: tuple
    missing: int
    sent: int

    @property
    def count(self):
        total = len(self.items) + self.missing
        shown = f"{self.sent} of {total}" if self.sent < total else str(total)
        return shown + (" decision" if total == 1 else " decisions")

    def rule_line(self, width):
        """Keep each rule and its targets together on a short line."""
        title = "Rules"
        if self.omitted_rules:
            count = len(self.rules)
            title += f" {count}/{count+self.omitted_rules}"
        if not self.rules:
            return title
        prefix = title + "  "
        labels = names(
            self.rules,
            width - len(prefix),
            "  ",
            format_id=lambda item: f"{item.ref}→{item.scope}",
        )
        if labels.startswith("+"):
            return title if self.omitted_rules else f"Rules {len(self.rules)}"
        return prefix + labels

    def notice_line(self, warnings, width, separator, *, shown=""):
        parts = list(warnings)
        if self.rules or self.omitted_rules:
            room = width - sum(len(line) + len(separator) for line in parts)
            rules = self.rule_line(room)
            if len(rules) <= room:
                parts.append(rules)
        # A clipped second notice often leaves only the start of a filename.
        # The inspector has room for the full text.
        text = separator.join(parts)
        for notice in self.notices:
            if notice == shown:
                continue
            if text and cell_width(text + separator + notice) > width:
                break
            text = text + separator + notice if text else notice
        return text


class ContextPreview:
    def __init__(self):
        self.key = None
        self.cache = OrderedDict()

    def update(self, view, *, workspace=False):
        ui = view.panel
        composer = ui.composer
        self.native = ui.bridge.native
        work = composer.valid(composer.context_nodes if workspace else composer.work)
        # An untouched cursor marks the first tip of a saved fork, while the
        # next prompt still uses all tips. Browsing previews a new selection.
        if workspace:
            self.nodes = view.prompt_selection() or work or (view.node,)
        else:
            self.nodes = tuple(dict.fromkeys((view.node, *view.picks)))
        self.active = self.nodes == work
        self.epoch = composer.last_epoch if self.native else None
        self.complete = self.native and composer.complete_window
        window = composer.last_window if self.native else PORTABLE_WINDOW
        # Observe compaction and withdrawals from another client. Moving
        # the cursor on an unchanged board never reads the reply index again.
        live = composer.projected_work(work, view.parts) if self.native else None
        key = (
            composer,
            self.native,
            composer.request_state,
            composer.history_version,
            view.parts.version,
            work,
            # A newly delivered page can change the plan within a turn.
            # Keep only the summaries once the host releases the request.
            weakref.ref(live) if live else None,
        )
        if key != self.key:
            self.key = key
            self.cache.clear()
            self.baseline = {}
            self.history_error = False
            if work and not self.active:
                # A comparison needs the roots and edges, never another
                # budgeted packet, ranking pass or history read.
                order = (
                    live.selection.order
                    if live
                    else dependency_order(
                        composer.decision_index().parents, map(view.parts.root, work)
                    )
                )
                self.baseline = dict.fromkeys(order)
        if self.nodes not in self.cache:
            self.cache[self.nodes] = self.summarize(view, window, live)
            if len(self.cache) > 32:
                self.cache.popitem(last=False)
        self.cache.move_to_end(self.nodes)
        self.summary = self.cache[self.nodes]

    def difference(self, width):
        full, short = self.summary.change
        if len(full) <= width:
            return full
        return short if len(short) <= width else ""

    def summarize(self, view, window, live):
        if self.active and live:
            return self.describe(view, live)
        composer = view.panel.composer
        history = History((), {})
        if self.native and not self.history_error:
            try:
                history = composer.request_history(self.epoch)
            except (sqlite3.Error, OSError, ValueError, TypeError):
                self.history_error = True
        plan = composer.plan(
            self.nodes,
            window,
            history,
            parts=view.parts,
            current=composer.turn,
            assistant_turns=composer.last_assistant_turns if self.native else None,
            complete_window=self.complete,
        )
        return self.describe(view, plan)

    def describe(self, view, plan):
        data = plan.context
        roots = {view.parts.root(n) for n in self.nodes}
        entries, review, details, unavailable = [], {}, [], []
        visible = inline_nodes(data)
        if self.active:
            self.baseline = dict.fromkeys(plan.selection.order)
        previous = self.baseline if not self.active else ()
        selected, blocked, added, rest = [], [], [], []
        blockers = {
            view.parts.root(work): causes
            for work, causes in plan.selection.work_blockers.items()
        }
        for n, item in zip(visible, data["choices"]):
            status = item.get("status")
            body = ""
            if status == "unavailable":
                unavailable.append(item["id"])
                if "workspace_repair" in item:
                    text = "Repair dependencies"
                elif item.get("workspace_source"):
                    text = "Cites a report in another directory"
                elif n in blockers:
                    text = "Blocked by " + names(blockers[n], 20)
                elif item.get("reason") == "other_workspace":
                    cause = view.board.workspace_paths.nearest.get(n)
                    text = (
                        f"Blocked by {label(cause)}"
                        if cause
                        else "Result in original directory"
                    )
                else:
                    text = "Result changed"
                shade = REVIEW
            elif status == "needs_review":
                source = item.get("review_from")
                # An ID alone does not authorize a jump to a local review.
                review[n] = source
                text = f"Review from {source}" if source else "Review · ID only"
                if item.get("review_reason") == "result_changed":
                    text = "Review · result changed"
                shade = REVIEW
            elif status == "read_details" or "decision" not in item:
                details.append(n)
                text = "ID only · budget" if status == "read_details" else "ID only"
                shade = DIM
            else:
                body = item["decision"]
                text = view.board.rows[n]["value"].get("title") or body
                shade = TEAL if n in roots else TEXT
            marker = "● " if n in roots else "↳ "
            # Keep references to projected strings, never the packet, cursors
            # or the board's copy of a choice that did not fit this request.
            note = wording_note(item) if body else ""
            if note:
                # Titles are editable separately. Agreement covers the body.
                text = body
            entries.append(ChoiceLine(item["id"], text, body, note, marker, shade))
            if n in roots:
                selected.append(entries[-1])
            elif status in ("needs_review", "unavailable"):
                blocked.append(entries[-1])
            elif previous and n not in previous:
                added.append(entries[-1])
            else:
                rest.append(entries[-1])
        notices = []
        if unavailable:
            notices.append("Unavailable here  " + names(unavailable, 20, format_id=str))
        first = plan.selection.refresh_first
        if first and plan.selection.multiple_stale_results:
            notices.append("Refresh first  " + names(first, 20))
        explained = set()
        for n, causes in plan.selection.result_changes.items():
            if n not in visible:
                continue
            source = names(
                causes,
                18,
                format_id=lambda ref: "project" if ref is None else label(ref),
            )
            notices.append(f"Result {label(n)} · changed at {source}")
            explained.add(label(n))
            break
        for status, description in (
            ("withdrawn", "withdrawn"),
            ("inputs_changed", "inputs changed"),
        ):
            affected = [
                row["id"]
                for row in data["choices"]
                if row.get("result_status") == status and row["id"] not in explained
            ]
            if affected:
                owners = names(affected, 20, format_id=str)
                notices.append(f"Result {owners} · {description}")
        if results := data.get("agent_results"):
            if len(results) == 1:
                item = results[0]
                notices.append(f"Result {item['node']}  {plain(item['text'])}")
            else:
                owners = names([r["node"] for r in results], 20, format_id=str)
                notices.append(f"Agent results  {owners}")
        if count := data.get("omitted_result_count"):
            notices.append(f"Agent results  {count} on request")
        if count := data.get("recoverable_count"):
            noun = "rule" if count == 1 else "rules"
            notices.append(f"{count} {noun} to review")
        rule_position = len(notices)
        if count := data.get("omitted_reply_count"):
            noun = "reply" if count == 1 else "replies"
            notices.append(f"{count} more {noun} on request")
        rules = tuple(
            RuleLine.projected(row, "quote") for row in data.get("user_intent", ())
        )
        sent = sum(bool(item.decision) for item in entries)
        material = data.get("material", ())
        if missing := data.get("omitted_material_count"):
            notices.append(f"Material  {len(material)} in · {missing} on request")
        elif material:
            notices.append(
                "Notes / replies  "
                + names([r["id"] for r in material], 20, format_id=str)
            )
        if plan.selection.outdated:
            notices.append(
                "Outdated replies  " + names(sorted(plan.selection.outdated), 18)
            )
        more_files = view.board.files.has_active(
            plan.selection, view.panel.composer.patches.replaced, beyond=data
        )
        if paths := data.get("past_patches"):
            notices.append(
                patch_notice(paths) + (" · more on request" if more_files else "")
            )
        elif more_files:
            notices.append(FILES_AVAILABLE)
        # The map has room for one withdrawal notice. Keep the individual
        # scopes and only the wording that actually fit in this request.
        withdrawals = ()
        detail_notices = notices
        if first := data.get("released_intent"):
            withdrawals = tuple(
                RuleLine.projected(row, "release_quote")
                for row in (first, *data.get("earlier_releases", ()))
            )
            notices = notices.copy()
            latest = withdrawals[0]
            line = f"Withdrawn  {latest.ref} · {latest.scope}"
            if len(withdrawals) > 1:
                line += f" · {len(withdrawals) - 1} more"
            if data.get("more_releases"):
                line += " · details on request"
                detail_notices.insert(
                    rule_position, "More withdrawal details on request"
                )
            notices.insert(rule_position, line)
        elif data.get("more_releases"):
            notices.insert(rule_position, "Withdrawals on request")
        targets = plan.selection.recall_targets
        excerpts = [targets[turn] for turn, _ in plan.recalled if turn in targets]
        return Summary(
            entries,
            (selected + blocked + added + rest)[:BRIEF_CHOICES],
            notices,
            rules,
            data.get("omitted_intent_count", 0),
            withdrawals,
            detail_notices,
            (
                plan.indexed
                if plan.selection.window_count is None
                else plan.selection.window_count
            ),
            len(plan.selection.omit),
            len(excerpts),
            tuple(dict.fromkeys(n for cards in excerpts for n in cards)),
            visible,
            path_change(previous, plan.selection.order),
            review,
            tuple(details),
            data.get("omitted_count", 0),
            sent,
        )

    def reply_line(self):
        """Count attributed turns once. A recalled excerpt is a separate input."""
        if not self.native:
            return "Chat only · Full history"
        if self.history_error:
            return "History unavailable"
        s = self.summary
        # An indexed reply can also be a recalled excerpt. Only a complete
        # window can distinguish replies already in the input from excerpts.
        first = (s.total - s.omit, " in") if self.complete else (s.total, "")
        counts = (first, (s.omit, " out"), (s.recall, " recalled"))
        text = " · ".join(f"{n}{suffix}" for n, suffix in counts if n)
        prefix = "Replies  " if self.complete else "Index ≈ "
        return prefix + text if text else ""

    def details(self, view, width):
        """Use the projected text. A local title never fills a gap in the request."""
        s = self.summary
        title = "Main input" if self.active else "Preview"
        if delta := self.difference(width - len(title) - len(s.count) - 5):
            title += "   " + delta
        nodes = joined_names(self.nodes, width) if self.nodes != (view.node,) else ""
        if nodes and len(title + nodes + s.count) + 5 <= width:
            title += "   " + nodes
            nodes = ""
        yield TEAL, pair(title, s.count, width)
        if nodes:
            yield SKY, nodes
        for item in s.items:
            yield item.style, item
        if s.missing:
            yield DIM, f"{s.missing} more on request"
        for rule in s.rules:
            yield from rule.details(SKY, "User rule")
        if s.omitted_rules:
            noun = "rule" if s.omitted_rules == 1 else "rules"
            yield DIM, f"{s.omitted_rules} more user {noun} on request"
        for rule in s.withdrawals:
            yield from rule.details(REVIEW, "Withdrawn")
        for notice in s.detail_notices:
            yield SKY, notice
        if history := self.reply_line():
            yield TEAL, history

    def relations(self, view, width, node=None):
        node = node or view.node
        graph = view.graph
        if node < 0:
            item = view.parts.items[node]
            attached = [p for p in (item["parent"], *item["also"]) if view.available(p)]
            if attached:
                yield SKY, "Attached to", names(attached, width - 12)
        elif parents := graph.parents[node]:
            yield TEAL, "Depends on", names(parents, width - 12)
        if children := graph.children.get(node):
            downstream = PEACH if view.canvas.overview and not view.modal else TEAL
            yield downstream, "Feeds", names(children, width - 8)
        origins, derived = graph.lineage(node)
        if origins:
            yield SKY, "Derived from", names(origins, width - 14)
        if derived:
            yield SKY, "Led to", names(derived, width - 8)
        if node < 0:
            return
        if node in graph.standalone and not derived and len(graph.timeline) > 1:
            yield DIM, "Standalone decision", ""
        refs = [p for p in graph.related(node) if graph.reference_only(node, p)]
        if refs:
            yield PURPLE, "Related", names(refs, width - 10)

    def heading(self, view, width, x, y, *, active=None):
        if active is None:
            active = self.active
        title = "Context" if active else "Preview"
        if view.panel.focus and len(title) <= width:
            # The heading shares a line with the compact path.
            view.controls.insert(0, (y, x, x + len(title), "details"))
        return title

    def render(self, view, height, width, *, origin=None, shown_work=()):
        workspace = origin is not None
        self.update(view, workspace=workspace)
        out = []

        def line(style, text, right="", *, links=False):
            row = pair(text, right, width)
            if links and origin and len(out) < height and len(row) <= width:
                view.addresses(origin[0], origin[1] + len(out), row)
            out.append(style + fit(row, width) + RESET)

        counted = False
        if workspace:
            heading = self.heading(view, width, *origin)
            room = width - len(heading) - 2
            counted = (
                self.active
                and self.nodes == shown_work
                and len(self.summary.count) <= room
            )
            choices = self.summary.count if counted else joined_names(self.nodes, room)
            delta = self.difference(width)
            if delta and len(heading) + len(choices) + len(delta) + 5 <= width:
                line(TEAL + BOLD, heading + "   " + choices, delta, links=True)
            else:
                line(TEAL + BOLD, heading, choices, links=True)
                if delta:
                    line(SKY, delta, links=True)
        else:
            line(TEAL + BOLD, "Context", "Working" if self.active else "Preview")
            line(TEXT, names(self.nodes, width, " + "))
            line(SKY, self.difference(width))
        # A short inspector needs room for the actual input, especially
        # when several kinds of links compete with the decision texts.
        for style, text, right in self.relations(view, width):
            if workspace and len(out) >= height - 12:
                break
            line(style, text, right, links=True)
        line(RULE, "─" * width)
        if not counted:
            line(BOLD, "Main input", self.summary.count)
        history = self.reply_line()
        history_lines = history.rsplit(" · ", 1) if len(history) > width else [history]
        history_height = 1 + len(history_lines) if history else 0
        rules = self.summary.rules
        omitted = self.summary.omitted_rules
        show_rules = bool(rules or omitted)
        # The short footer already shows how much fits. Keep the separate
        # lookup count in the inspector, excluding unavailable results.
        notices = self.summary.notices
        pending = (
            self.summary.missing + len(self.summary.review) + len(self.summary.details)
        )
        if pending:
            noun = "decision" if pending == 1 else "decisions"
            notices = [*notices, f"{pending} {noun} on request"]
        notice_count = min(
            len(notices) + show_rules,
            max(0, height - len(out) - history_height - 2),
        )
        room = max(1, height - len(out) - history_height - notice_count)
        # Keep the full packet order in View details. A taller map should
        # reveal the applicable user wording before distant prerequisites.
        items = self.summary.items
        if len(items) > BRIEF_CHOICES and rules and notice_count and room > 3:
            room = max(3, room - 2 - bool(omitted))
        short = len(items) > min(room, BRIEF_CHOICES)
        rows = self.summary.highlights[: max(1, room - 1)] if short else items
        for choice in rows:
            if origin and view.panel.focus and len(out) < height:
                # Only the leading ID belongs to the graph. A title can
                # contain examples, filenames or arbitrary decision IDs.
                code = choice.number
                if len(code) + 2 < width:
                    view.addresses(origin[0] + 2, origin[1] + len(out), code)
            line(choice.style, choice.heading)
        if short and room > 1:
            hint = f"  +{len(items)-len(rows)} more · View details"
            if origin and view.panel.focus and len(hint) <= width:
                x, y = origin
                view.controls.append((y + len(out), x + 2, x + len(hint), "details"))
            line(DIM, hint)
        # Only spend otherwise blank rows. Keep card and history space stable.
        spare = max(0, height - len(out) - history_height - notice_count)
        if show_rules and notice_count:
            if rules and spare > bool(omitted):
                shown = min(spare - bool(omitted), len(rules))
                if omitted:
                    count = f"{len(rules)}/{len(rules)+omitted} in context"
                else:
                    count = (
                        str(shown)
                        if shown == len(rules)
                        else f"{shown} of {len(rules)}"
                    )
                line(SKY, "User rules", count)
                budget = spare - bool(omitted)
                for i, rule in enumerate(rules[:shown]):
                    scope = rule.scope
                    if len(scope) > width - 10:
                        scope = names(scope.split("+"), width - 10, "+", format_id=str)
                    text = f"{scope}  {' '.join(rule.quote.split())}"
                    limit = min(3, budget - (shown - i - 1))
                    lines = (
                        excerpt(
                            list(islice(prose(text, width), limit + 1)), width, limit
                        )
                        if limit > 1
                        else [text]
                    )
                    for row in lines:
                        line(TEXT, row)
                    budget -= len(lines)
                if omitted:
                    line(DIM, f"{shown} shown · {omitted} more on request")
            else:
                line(SKY, self.summary.rule_line(width))
            notice_count -= 1
        for msg in notices[:notice_count]:
            line(REVIEW if "budget" in msg else SKY, msg)
        if self.summary.recall_sources and len(out) < height - history_height:
            line(SKY, "Recall from", names(self.summary.recall_sources, width - 13))
        for _ in range(height - len(out) - history_height):
            line("", "")
        if history:
            line(RULE, "─" * width)
            for row in history_lines:
                line(TEAL if self.native else DIM, row)
        return out[:height]

    def compact(self, view, width, room):
        self.update(view)
        n, graph = view.number, view.graph
        before = names(graph.parents[n], max(4, width // 4))
        after = names(graph.children.get(n, ()), max(4, width // 4))
        route = " → ".join(part for part in (before, label(n), after) if part)
        sources, derived = graph.lineage(view.node)
        if sources:
            route += " · Derived from " + names(sources, max(4, width // 6))
        if derived:
            route += " · Led to " + names(derived, max(4, width // 6))
        if n in graph.standalone:
            route += " · Standalone"
        prefix = "  Context   "
        included = names(self.summary.order, width - len(prefix) - 12)
        delta = self.difference(width // 2 - 3) if width >= 60 else ""
        if delta and len(prefix + included + delta) + 15 <= width:
            included += "    " + delta
        lines = [(TEAL, pair(prefix + included, route + "  ", width))]
        if room >= 2:
            lines.append(
                (
                    DIM,
                    pair(
                        "  " + route,
                        self.reply_line() + "  ",
                        width,
                    ),
                )
            )
            lines[0] = (
                TEAL,
                pair(
                    prefix + included,
                    ("Working" if self.active else "Preview") + "  ",
                    width,
                ),
            )
        if room >= 3:
            warnings = []
            for title, nodes in (
                ("Review only", self.summary.review),
                ("ID only", self.summary.details),
            ):
                if nodes:
                    warnings.append(
                        title + "  " + names(nodes, max(5, width // 3 - len(title)))
                    )
            extra = self.summary.notice_line(warnings, width - 2, " · ")
            lines.append((REVIEW, "  " + (extra or "")))
        return lines

    @staticmethod
    def workspace_title(view, width, enabled, *, interactive):
        """Return the title and any saved group already shown in full."""
        ui = view.panel
        title = "  Project graph" if width >= 36 else "Project graph"
        if view.canvas.overview and view.graph.timeline:
            mode = view.canvas.map_mode
            title = title + "   " + mode if width >= 48 else mode
            if interactive and enabled and width >= len(title):
                view.controls.append((0, len(title) - len(mode), len(title), "pixels"))
        if width <= len(title):
            return ACCENT + fit(title, width) + RESET, ()
        size = len(view.graph.timeline)
        counts = []
        if size > 1:
            counts.append(f"{size} decisions")
        if ui.held:
            counts.append(f"{len(ui.held)} unavailable")
        if ui.review_count:
            # The scoped list also includes an edit that Main has yet to confirm.
            edits = sum(
                n not in ui.held and not ui.candidates.get(n)
                for n in view.board.reviews.corrections
            )
            total = f"{ui.review_count} to review"
            if edits:
                total += f" + {edits} edit" + ("s" if edits > 1 else "")
            counts.append(total)
        if pending := view.board.intent_reviews:
            counts.append("Review constraints · " + names(pending, 17))
        work = "Full conversation" if size else "Tracking on"
        saved = ()
        room = width - len(title) - 2
        if not enabled:
            work = "Read-only"
        elif ui.composer and (saved := ui.composer.valid(ui.composer.work)):
            work = "Working · " + joined_names(saved, room - 10)
        elif ui.composer and ui.composer.first_work():
            # The first path can reach Main before it becomes a resume target.
            work = "This turn"
            current = ui.composer.valid(ui.composer.context_nodes)
            if current and room >= 15:
                work += " · " + joined_names(current, room - 12)
        if len(work) > room:
            work = ""
        available = width - len(title) - len(work) - 2
        # Keep any review count visible before the total on narrow screens.
        while counts and len("   " + "  ·  ".join(counts)) > available:
            counts.pop(0)
        stats = "   " + "  ·  ".join(counts) if counts else ""
        if enabled and work and interactive:
            back = view.prompt_selection()
            if back and len(stats) + 2 <= available:
                work = "↩ " + work
            left = width - len(work) - 1
            if len(saved) > 1:
                ids = work.partition(" · ")[2]
                view.addresses(width - 1 - len(ids), 0, ids, work=saved)
            if back:
                target = work.partition(" · ")[0] if len(saved) > 1 else work
                view.hits.append((left, left + len(target), 0, 1, None))
        right = work.rjust(width - len(title) - len(stats) - 1)
        line = f"{ACCENT}{title}{RESET}{DIM}{stats}{RESET}{TEAL}{right} {RESET}"
        full = len(saved) > 1 and work.endswith(label(saved[-1]))
        return line, saved if full else ()

    def header(self, width, joined, brief, shown_work):
        """Keep the selection and input count together on narrow maps."""
        s = self.summary
        title = "Context" if self.active else "Preview"
        history = self.reply_line()
        room = width - len(title) - 3
        reserve = len(s.change[1]) + 3 if s.change[1] else 0
        ids = "" if brief or joined else " ".join(map(label, s.order))
        # A few long IDs can fill a row just as easily as a paged path.
        if (
            self.active
            and self.nodes == shown_work
            and (brief or self.nodes == s.order)
        ):
            title += "   " + s.count
            right = ""
            if history and len(title) + len(history) + 2 <= width:
                right, history = history, ""
        elif ids and len(ids) + reserve + (len(history) + 2 if history else 0) <= room:
            title += "   " + ids
            right, history = history, ""
        else:
            right = ""
            room -= 3
            total = len(s.items) + s.missing
            short = f"{s.sent}/{total}" if s.sent < total else str(total)
            minimum = len("+".join(map(label, self.nodes)))
            if room >= minimum + len(short) + reserve:
                room -= reserve
            spare = room - minimum - len(short) - 2
            if history and len(history) <= spare:
                right, history = history, ""
            elif FILES_AVAILABLE in s.notices and len(FILES_AVAILABLE) <= spare:
                right = FILES_AVAILABLE
            if right:
                room -= len(right) + 2
            count = s.count if len(s.count) <= room - minimum else short
            choices = joined_names(self.nodes, room - len(count))
            title += f"   {choices}   {count}"
        spare = width - len(title) - len(right) - (2 if right else 0)
        if delta := self.difference(spare - 3):
            title += "   " + delta
        elif right and right != FILES_AVAILABLE and s.recall_sources and spare >= 7:
            right += " · " + names(s.recall_sources, spare - 3)
        return pair(title, right, width), right, history

    def workspace_context(self, view, width, enabled, *, shown_work=()):
        """Keep the cursor's proposed context separate from the saved position."""
        if enabled:
            self.update(view, workspace=True)
            brief = self.summary.missing or len(self.summary.items) > BRIEF_CHOICES
            title, shown, history = self.header(width, view.picks, brief, shown_work)
            yield TEAL, title, True
            warnings = []
            if pending := self.summary.review:
                sources = tuple(dict.fromkeys(filter(None, pending.values())))
                title = "To review"
                if sources and pending.get(view.number) not in sources:
                    title = "Review from " + names(
                        sources, max(6, width // 5), format_id=str
                    )
                warnings.append(title + "  " + names(pending, max(6, width // 4)))
            if details := self.summary.details:
                warnings.append(
                    "Budget · ID only  " + names(details, max(6, width // 4))
                )
            ink = REVIEW if warnings else SKY
            if history:
                warnings.append(history)
            if extra := self.summary.notice_line(warnings, width, "   ", shown=shown):
                yield ink, extra, False
            if brief:
                # The card shows the nearest inputs. Enter exposes every
                # connection without filling the footer with repeated IDs.
                return
        relations = ""
        for _, name, ids in self.relations(view, max(20, width // 2)):
            entry = (name + " " + ids).rstrip()
            if relations and len(relations) + len(entry) + 3 > width:
                yield SKY, relations, True
                relations = ""
            relations = (relations + "   " + entry).lstrip()
        if relations:
            yield SKY, relations, True

    @staticmethod
    def workspace_height(view, height, width):
        """Keep the upper map within half the screen on tall terminals."""
        view.sync()
        available = max(1, height - max(10, height // 2))
        if not view.graph.timeline:
            return min(available, 2 + len(empty_rows(view, width)))
        if view.single_card:
            return min(available, 10)
        if available <= 13:
            return available
        view.canvas.prepare(view, width, workspace=True)
        layout = view.canvas.layout
        rows = layout.height
        if rows == 1:
            return 13
        # A single wide fork should not fill half the terminal on a long
        # path. Budget a pair of lanes per card in the average column.
        # Keep every overview row plus its header, track and controls.
        pairs = min((rows + 1) // 2, ceil(len(layout.nodes) / layout.width))
        pairs = max(pairs, ceil((rows - 2) / 12))
        return min(available, 6 + 12 * pairs)

    @staticmethod
    def map_width(width):
        """Reserve a right-hand inspector, even on a narrow split."""
        if width < 9:
            return width
        return width - min(42, max(26, width // 3), width // 2) - 3

    @staticmethod
    def review_count(view, target, width, origin):
        """Only the checks in this selection are actionable."""
        path = target.path
        count = f"{len(path.nodes)} to review"
        text = count + (f" · {path.outside} for later" if path.outside else "")
        if len(text) > width:
            count = f"{len(path.nodes)} now"
            text = count + (f" · {path.outside} later" if path.outside else "")
        if origin and view.panel.focus and view.tracking and len(count) <= width:
            x, y = origin
            if len(text) + 2 <= width:
                count, text = "› " + count, "› " + text
            view.controls.append((y, x, x + len(count), target))
        return text

    def inspect_node(self, view, height, width, *, origin=None):
        """Local hover must never select a prompt or ask the model for context."""
        canvas, ui = view.canvas, view.panel
        n = canvas.hover or view.node
        number = view.parts.root(n)
        row = view.board.rows[number]
        held = number in ui.held
        text = ui.card_text(number) if held else canvas.body(view, n)
        title, status, ink = "", "", TEAL
        hovering = canvas.hover and canvas.hover != view.node
        extra = ""
        if held:
            status = "Unavailable"
        elif n < 0:
            item = view.parts.items[n]
            room = width - len(label(n)) - 1 - (len("Hover · ") if hovering else 0)
            notice = view.answer_notice(n, width=room)
            status = notice or item["state"].capitalize() + " · " + label(
                item["parent"]
            )
            ink = REVIEW if notice else SKY
            # pair() drops the right field if it cannot fit. Preserve the
            # changed source even when a hover label takes the first line.
            if notice and len(notice) > room and height >= 3:
                extra, status = notice, ""
        else:
            title = row["value"].get("title", "")
            if row.get("needs_review"):
                source = view.graph.review_sources.get(n)
                status = "Review from " + label(source) if source else "To review"
                ink = REVIEW
            elif n in view.graph.keys:
                ink, status = GOLD, "Key decision"
        if hovering:
            status = "Hover · " + status if status else "Hover"
            if len(label(n)) + len(status) + 1 > width:
                status = "Hover"
        out = []

        def line(style, value, right=""):
            out.append(style + fit(pair(value, right, width), width) + RESET)

        if height <= 1:
            line(ink, label(n) + "  " + " ".join(text[:width].split()))
            return out[:height]
        line(ink + BOLD, label(n), status)
        if extra:
            line(ink, extra)
        if title and title != text and height >= 6:
            line(BOLD, title)
        budget = max(1, min(height - len(out), max(3, height // 2)))
        for s in excerpt(preview(text, width, budget), width, budget):
            line(TEXT, s)
        if held:
            line(REVIEW, ui.hold_hint(number))
        else:
            line(RULE, "─" * width)
            if canvas.overview and canvas.review and height > len(out):
                path = canvas.review
                if path.also and height > len(out) + 1:
                    line(TEAL, f"{len(path.targets)} results · {label(path.source)}")
                at = (origin[0], origin[1] + len(out)) if origin else None
                line(TEAL, self.review_count(view, view.selected_review, width, at))
            for style, name, ids in self.relations(view, width, n):
                if len(out) >= height:
                    break
                if origin and n == view.node and len(name) + len(ids) < width:
                    view.addresses(
                        origin[0] + width - len(ids), origin[1] + len(out), ids
                    )
                line(style, name, ids)
            if (
                height >= len(out) + 6
                and n > 0
                and (reason := row["value"].get("reason"))
            ):
                line(DIM, "Why")
                for s in excerpt(preview(reason, width, 2), width, 2):
                    line(TEXT, s)
            if (
                n > 0
                and (impact := row["value"].get("impact"))
                and height >= len(out) + 3
            ):
                line(DIM, "Impact")
                room = min(3, height - len(out))
                for s in excerpt(preview(impact, width, room), width, room):
                    line(TEXT, s)
        return (out + [" " * width] * height)[:height]

    def overview(self, view, height, width, offset):
        canvas = view.canvas
        left = self.map_width(width)
        shown, _ = canvas.prepare(view, left)
        if view.open_right:
            view.open_right = False
            canvas.slide(view, canvas.layout.width - shown, shown, opening=True)
        canvas.offset = offset
        drawing = canvas.arrange(view, height, left)
        view.visible_rows = canvas.viewport[3]
        if width == left:
            return drawing
        details = self.inspect_node(view, height, width - left - 3, origin=(left + 3, offset))
        _, first, _, count = canvas.viewport
        total = canvas.layout.height
        top = first * height // total
        end = max(top + 1, (first + count) * height // total)
        return [
            a
            + (TEAL + " ┃ " if count < total and top <= i < end else RULE + " │ ")
            + RESET
            + b
            for i, (a, b) in enumerate(zip(drawing, details))
        ]

    def workspace_notes(self, view, enabled, width, y):
        ui = view.panel
        target = view.selected_review if enabled and ui.focus else None
        source = target.source if target else view.graph.review_sources.get(view.number)
        if enabled and source:
            origin = view.board.rows[source]
            value = origin["value"]
            caption = value.get("title") or value["decision"]
            if source in ui.held:
                caption = "Original working directory"
            elif origin.get("needs_review"):
                caption = "Also awaiting review"
            title = f"Review from {label(source)}   "
            if target and width >= len(title) + 20:
                at = 2 + len(title), y
                summary = self.review_count(view, target, width - len(title), at)
                title += summary + "   "
            yield REVIEW, title + caption
        if view.node > 0 and (receipt := ui.review_status(view.node)):
            yield TEAL, "Review   " + receipt

    def workspace(self, view, height, width, *, split=False):
        """Render just the browsing surface, above the native composer."""
        ui, canvas = view.panel, view.canvas
        enabled = view.tracking
        view.bar = None
        if height <= 1 or width < 1:
            view.drag = None
            canvas.hover = canvas.measure_key = None
            canvas.points = {}
        if height < 1 or width < 1:
            return [""] * max(0, height)
        title, shown_work = self.workspace_title(
            view, width, enabled, interactive=height > 1 and ui.focus and ui.captured
        )
        if height == 1:
            return [title]

        def line(style, text):
            return style + fit("  " + text, width) + RESET

        if not view.graph.timeline:
            view.drag = None
            view.visible_rows = 1
            body = [line(DIM, s) for s in empty_rows(view, width)]
            return ([title] + body + [" " * width] * height)[:height]

        if canvas.overview:
            top = [title]
            if height >= 10:
                top.append(RULE + "─" * width + RESET)
            left = self.map_width(width)
            shown, _ = canvas.prepare(view, left)
            total = canvas.layout.width
            scroll = shown < total and 8 <= left < width and height >= 5
            room = height - len(top) - int(scroll)
            out = top + self.overview(view, room, width, len(top))
            if scroll:
                view.bar = Scrollbar(len(out), left, shown, total)
                start = canvas.origin[0]
                page = f" {start+1}–{start+shown} / {total}"
                out.append(
                    view.bar.render(start, left) + DIM + fit(page, width - left) + RESET
                )
            else:
                view.drag = None
            return out

        # A context column earns its space only when the map still has room
        # for several readable cards. Use the stable layout across cursor moves.
        columns, _ = canvas.prepare(view, width, workspace=True)
        right = min(42, max(34, width // 4))
        side = (
            enabled
            and ui.composer
            and height >= 17
            and (width - right - 5 >= min(100, 40 * canvas.layout.width))
        )
        map_width = width
        if side:
            map_width = width - right - 5
            columns, _ = canvas.prepare(view, map_width, workspace=True)
        # In full conversation mode an untouched cursor has no request to
        # project. Keep the geometry and show the card itself in that space.
        show_context = (
            enabled
            and ui.composer
            and (not ui.composer.full or view.prompt_selection())
        )
        if view.open_right:
            view.open_right = False
            last = canvas.layout.width - columns
            if last:
                canvas.slide(view, last, columns, opening=True)
                columns, _ = canvas.prepare(view, map_width, workspace=True)

        # Reserve one row of cards even when a resize leaves very little room.
        scroll = columns < canvas.layout.width and map_width >= 8 and height >= 5
        top = height >= 13
        # A long list of relations on one card must not resize every row.
        extras = (
            ui.review_count
            or view.has_reviews
            or view.routes_by_id
            or view.board.organize
        )
        # One summary and one line for rules, warnings or nearby links.
        # A completed review elsewhere needs at most one receipt row.
        slots = 2
        if height > 12 and extras:
            slots += 2 if ui.review_count else 1
        slots = max(0, min(height // 3, height - 6 - top, slots))
        if side:
            slots = min(slots, int(bool(extras)))
        # With a single free row, show the join without planning a request.
        hints = self.workspace_notes(view, enabled, map_width - 4, height - slots)
        notes = list(islice(hints, slots))
        if not side and show_context and view.picks and len(notes) + 1 == slots:
            nodes = view.prompt_selection()
            heading = self.heading(
                view, width - 4, 2, height - 1, active=nodes == ui.composer.context_nodes
            )
            notes.append((TEAL, heading + "   " + joined_names(nodes, width - 14)))
        summary_row = len(notes)
        if not side and summary_row < slots:
            rows = self.workspace_context(
                view, width - 4, show_context, shown_work=shown_work
            )
            for style, text, links in islice(rows, slots - summary_row):
                if links and not view.single_card and len(text) <= width - 4:
                    view.addresses(2, height - slots + len(notes), text)
                notes.append((style, text))
        if len(notes) < slots and (routes := view.routes_by_id.get(view.node)):
            titles = "   ".join(name for name, _ in routes[:2])
            if len(routes) > 2:
                titles += f"   +{len(routes)-2}"
            notes.append((SKY, "Alternatives   " + titles))
        if len(notes) < slots and view.board.organize:
            notes.append((DIM, "Main will organize existing choices on the next turn."))
        if view.single_card and not side:
            slots = min(slots, len(notes))
        bottom = bool(scroll or slots)
        room = height - 1 - top - bottom - slots
        canvas.offset = 1 + top
        drawing = canvas.arrange(view, room, map_width, workspace=True)
        start, _, shown, view.visible_rows = canvas.viewport
        out = [title]
        rule = RULE + "─" * width + RESET
        if top:
            out.append(rule)
        if scroll:
            total = canvas.layout.width
            stop = start + shown
            span = str(stop) if shown == 1 else f"{start+1}–{stop}"
            page = f"{span} / {total}"
            caption = "  " + page + "  " if not side and width - len(page) >= 12 else ""
            track = map_width - len(caption)
            view.bar = Scrollbar(len(out) + room, track, shown, total)
            drawing.append(view.bar.render(start, track) + DIM + caption + RESET)
        elif bottom:
            drawing.append(RULE + "─" * map_width + RESET)
        if not view.bar:
            view.drag = None
        if not side and show_context and summary_row < slots:
            self.heading(view, width - 4, 2, len(out) + len(drawing) + summary_row)
        drawing.extend(
            style + fit("  " + text, map_width) + RESET for style, text in notes
        )
        drawing.extend([" " * map_width] * (slots - len(notes)))
        if side:
            # A receipt or an empty slot under the map must not displace
            # user rules or file hints from the independent context column.
            rows = len(drawing) - int(scroll)
            info = (
                self.render(
                    view,
                    rows,
                    right,
                    origin=(width - right, len(out)),
                    shown_work=shown_work,
                )
                if show_context
                else self.inspect_node(
                    view, rows, right, origin=(width - right, len(out))
                )
            )
            if scroll:
                info.append(DIM + fit("Columns  " + page, right) + RESET)
            for strip, entry in zip(drawing, info):
                out.append(column_pair(strip, entry, width - right, split))
        else:
            out.extend(drawing)
        return out
