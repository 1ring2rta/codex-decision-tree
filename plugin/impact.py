"""Read-only impact previews and resumable review receipts."""

from graph import Graph, tag
from keys import ENTER, ESC, scroll
from panel import ACCENT, BOLD, DIM, RESET, REVIEW, RULE, fit, prose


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


class Page:
    """Scrollable detail with an always-visible action and error line."""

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

    def render(self, ui, height, width):
        pad = "  " if width >= 52 else ""
        cols = max(1, width - 2 * len(pad))
        self.cols = cols
        rows = []
        for style, text in self.content(ui):
            rows.extend((style, s) for s in prose(text, cols))
        head = [(ACCENT + BOLD, self.title)]
        tail = [(ACCENT, self.footer(ui, cols))]
        if height >= 9:
            head.append((RULE, "─" * cols))
            tail.insert(0, (RULE, "─" * cols))
        if ui.message:
            tail[:0] = [(REVIEW, s) for s in list(prose(ui.message, cols))[:3]]
        self.page = max(1, height - len(head) - len(tail))
        if hasattr(self, "picker"):
            self.top = max(0, self.picker.index - self.page // 2)
        self.limit = max(0, len(rows) - self.page)
        self.top = min(self.top, self.limit)
        if self.limit:
            head[0] = (
                ACCENT + BOLD,
                self.title + f"   {self.top+1}–{self.top+self.page}/{len(rows)}",
            )
        visible = rows[self.top : self.top + self.page]
        lines = head + visible + [("", "")] * (self.page - len(visible)) + tail
        return [
            style + fit(pad + text, width) + RESET for style, text in lines[-height:]
        ]


class Impact(Page):
    def __init__(self, ui, before, proposed=None, *, back=None):
        self.before, self.proposed = before, proposed
        self.number = before[0]["id"]
        self.back = back
        super().__init__(
            f"{tag(self.number)}   "
            + ("Review changes" if proposed is None else "Review impact")
        )
        self.graph = Graph(ui.board.rows)
        scope = {row["id"] for row in before}
        self.outside = [n for n in self.graph.timeline if n not in scope]
        self.excluded = [n for n in self.graph.affected(self.number) if n not in scope]

    def pending(self, ui):
        return [
            ui.board.rows[r["id"]]
            for r in self.before
            if r["id"] in ui.board.rows
            and outcome(r, ui.board.rows[r["id"]]) == "pending"
        ]

    def content(self, ui):
        rows = ui.board.rows
        top = rows.get(self.number)
        if not top:
            yield REVIEW, "This decision is no longer available."
            return
        preview = self.proposed is not None
        yield DIM, "Previous"
        yield "", self.before[0]["value"]["decision"]
        yield ACCENT, (
            "Proposed"
            if preview
            else "Current" + (" · awaiting Main" if top.get("correction") else "")
        )
        yield BOLD, self.proposed if preview else top["value"]["decision"]
        count = len(self.before) - 1
        yield "", ""
        yield REVIEW if count else DIM, f"Downstream review · {count}"
        for old in self.before[1:]:
            n = old["id"]
            row = rows.get(n) or old
            status = (
                outcome(old, row)
                if not preview
                else (
                    "direct"
                    if self.number in self.graph.parents.get(n, ())
                    else "indirect"
                )
            )
            yield REVIEW if status == "pending" else BOLD, f"{tag(n)}   {status}"
            yield "", row["value"]["decision"]
        if self.excluded and preview:
            yield DIM, "Already being edited · " + " ".join(map(tag, self.excluded))
        others = [n for n in self.outside if n not in self.excluded]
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
                    value = rows[n]["value"]
                    yield DIM, f"{tag(n)}   " + (
                        value.get("title") or value["decision"]
                    )
        if preview:
            yield DIM, "Main will check the implementation and review only dependent choices."
        elif not self.pending(ui):
            if any(outcome(r, rows.get(r["id"])) == "superseded" for r in self.before):
                yield DIM, "Superseded choices belong to a later review."
            else:
                yield ACCENT, "Decision review complete. See chat for implementation results."

    def footer(self, ui, cols):
        if self.proposed is None:
            if not self.pending(ui):
                return "↑↓ Scroll   Esc back"
            action = "Continue review"
        else:
            action = "Apply & continue" if cols >= 35 else "Apply"
        return f"Enter {action}   Esc back" + ("    ↑↓ Scroll" if cols >= 46 else "")

    def key(self, ui, key):
        if key in (ESC, "\x03"):
            ui.dialog = self.back
        elif key == ENTER:
            if self.proposed is None:
                pending = self.pending(ui)
                if pending:
                    ui.bridge.review(self.number, pending)
                    ui.message = "Review sent"
                ui.dialog = None
                return
            ui.send_edit(self.before, self.proposed)
        else:
            self.move(key)
