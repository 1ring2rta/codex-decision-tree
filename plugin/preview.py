"""Read-only graph preview of the existing request planner."""

from collections import OrderedDict
from dataclasses import dataclass
import sqlite3

from canvas import PURPLE, SKY, TEAL, TEXT
from components import label
from compose import History, PORTABLE_WINDOW
from panel import BOLD, DIM, RESET, REVIEW, RULE, fit, pair


def names(nodes, width, separator=" "):
    """Show complete IDs and the number of hidden IDs."""
    result = ""
    for i, n in enumerate(nodes):
        candidate = (result + separator if result else "") + label(n)
        left = len(nodes) - i - 1
        if len(candidate) + (len(f" +{left}") if left else 0) > width:
            return (result + f" +{left+1}").strip()
        result = candidate
    return result


@dataclass(frozen=True)
class Summary:
    items: list
    notices: list
    total: int
    omit: int
    recall: int
    order: tuple
    review: tuple
    details: tuple
    missing: int


class ContextPreview:
    def __init__(self):
        self.key = None
        self.history_key = None
        self.cache = OrderedDict()

    def update(self, view):
        ui = view.panel
        composer = ui.composer
        self.nodes = tuple(dict.fromkeys((view.node, *view.picks)))
        self.native = ui.bridge.native
        work = composer.valid(composer.work)
        self.active = self.nodes == work
        self.epoch = composer.last_epoch if self.native else None
        window = composer.last_window if self.native else PORTABLE_WINDOW
        # A turn may complete or compact while this map stays open. Only those
        # events invalidate the reply index. Arrow navigation never reads disk.
        history_key = (composer, self.native, self.epoch, composer.history_version)
        if history_key != self.history_key:
            self.history_error = False
            self.history = History((), {})
            if self.native:
                try:
                    self.history = composer.history(self.epoch)
                except (sqlite3.Error, OSError, ValueError, TypeError):
                    self.history_error = True
            self.history_key = history_key
        key = (history_key, window, view.seen, view.parts.version, composer.turn, work)
        if key != self.key:
            self.key = key
            self.cache.clear()
            self.baseline = ()
            if work:
                selection, context, _ = composer.context(work, window)
                self.baseline = selection.order[: len(context["choices"])]
        if self.nodes not in self.cache:
            self.cache[self.nodes] = self.summarize(view, window)
            if len(self.cache) > 32:
                self.cache.popitem(last=False)
        self.cache.move_to_end(self.nodes)
        self.summary = self.cache[self.nodes]

    def difference(self, width):
        if not self.baseline or self.active:
            return ""
        new, old = set(self.summary.order), set(self.baseline)
        added = [n for n in self.summary.order if n not in old]
        removed = [n for n in self.baseline if n not in new]
        room = (width - 7) // 2 if added and removed else width - 3
        return "   ".join(
            sign + " " + names(nodes, room)
            for sign, nodes in (("+", added), ("−", removed))
            if nodes
        )

    def summarize(self, view, window):
        composer = view.panel.composer
        plan = composer.plan(
            self.nodes, window, self.history, parts=view.parts, current=composer.turn
        )
        data = plan.context
        roots = {view.parts.root(n) for n in self.nodes}
        entries, review, details = [], [], []
        for n, item in zip(plan.selection.order, data["choices"]):
            status = item.get("status")
            value = view.board.rows[n]["value"]
            if status == "needs_review":
                review.append(n)
                text, shade = "Review · ID only", REVIEW
            elif status == "read_details":
                details.append(n)
                text, shade = "ID only · budget", DIM
            else:
                text = value.get("title") or value["decision"]
                shade = TEAL if n in roots else TEXT
            entries.append(
                (shade, ("● " if n in roots else "↳ ") + label(n) + "  " + text)
            )
        notices = []
        if skipped := data.get("omitted_count"):
            notices.append(f"{skipped} over budget")
        branches = data.get("branches", {})
        if branches:
            notices.append("Notes / replies  " + " ".join(branches))
        if data.get("branches_truncated"):
            notices.append("Material over budget")
        return Summary(
            entries,
            notices,
            plan.indexed,
            len(plan.selection.omit),
            len(plan.recalled),
            plan.selection.order[: len(entries)],
            tuple(review),
            tuple(details),
            data.get("omitted_count", 0),
        )

    def history_line(self):
        if not self.native:
            return "Chat only · Full history"
        if self.history_error:
            return "History unavailable"
        if not self.summary.total:
            return "No indexed replies"
        text = f"{self.summary.total-self.summary.omit} keep   {self.summary.omit} omit"
        if self.epoch is not None:
            text += f"   {self.summary.recall} recall"
        return text.replace("   ", " ") if len(text) > 34 else text

    def relations(self, view, width):
        graph, n = view.graph, view.number
        parents = graph.parents[n]
        children = graph.children.get(n, ())
        refs = list(dict.fromkeys(graph.references[n] + graph.backlinks.get(n, [])))
        if parents:
            yield TEAL, "Depends on", names(parents, width - 12)
        if children:
            yield TEAL, "Feeds", names(children, width - 8)
        origins = graph.origins.get(view.node, ())
        derived = graph.derived.get(view.node, ())
        if origins:
            yield SKY, "Derived from", names(origins, width - 14)
        if derived:
            yield SKY, "Led to", names(derived, width - 8)
        if n in graph.standalone and not derived:
            yield DIM, "Standalone decision", ""
        lineage = set(origins).union(derived)
        refs = [p for p in refs if p not in lineage]
        if refs:
            yield PURPLE, "Related", names(refs, width - 10)

    def render(self, view, height, width):
        self.update(view)
        out = []

        def line(style, text, right=""):
            out.append(style + fit(pair(text, right, width), width) + RESET)

        line(TEAL + BOLD, "Context", "Working" if self.active else "Preview")
        line(TEXT, names(self.nodes, width, " + "))
        line(SKY, self.difference(width))
        for style, text, right in self.relations(view, width):
            line(style, text, right)
        line(RULE, "─" * width)
        count = len(self.summary.items)
        total = count + self.summary.missing
        caption = f"{count} of {total}" if self.summary.missing else f"{count}"
        line(
            BOLD, "Main input", caption + (" decision" if total == 1 else " decisions")
        )
        history_height = 5 if self.native and self.summary.total and height >= 17 else 2
        notice_count = min(
            len(self.summary.notices), max(0, height - len(out) - history_height - 2)
        )
        room = max(1, height - len(out) - history_height - notice_count)
        show = room if len(self.summary.items) <= room else max(1, room - 1)
        for style, text in self.summary.items[:show]:
            line(style, text)
        if len(self.summary.items) > show and room > 1:
            line(DIM, f"  +{len(self.summary.items)-show} more")
        for msg in self.summary.notices[:notice_count]:
            line(REVIEW if "budget" in msg else SKY, msg)
        for _ in range(height - len(out) - history_height):
            line("", "")
        line(RULE, "─" * width)
        if history_height == 5:
            line(BOLD, "Indexed replies", f"{self.summary.total} · estimate")
            keep = round(
                width * (self.summary.total - self.summary.omit) / self.summary.total
            )
            out.append(TEAL + "━" * keep + DIM + "┄" * (width - keep) + RESET)
        estimate = (
            "Est. " if self.native and self.summary.total and history_height < 5 else ""
        )
        line(TEAL if self.native else DIM, estimate + self.history_line())
        if history_height == 5:
            line(DIM, "User input and tools stay")
        return out[:height]

    def compact(self, view, width, room):
        self.update(view)
        n, graph = view.number, view.graph
        before = names(graph.parents[n], max(4, width // 4))
        after = names(graph.children.get(n, ()), max(4, width // 4))
        route = " → ".join(part for part in (before, label(n), after) if part)
        if sources := graph.origins.get(view.node):
            route += " · Derived from " + names(sources, max(4, width // 6))
        if derived := graph.derived.get(view.node):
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
                        ("Replies ≈ " if self.native and self.summary.total else "")
                        + self.history_line()
                        + "  ",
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
            extra = " · ".join(warnings + self.summary.notices)
            if extra:
                lines.append((REVIEW, "  " + extra))
        return lines
