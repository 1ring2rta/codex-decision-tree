"""One hop around a card. Moving here never edits the project or its selection."""

from canvas import (
    GOLD,
    PEACH,
    PURPLE,
    SELECTED,
    SKY,
    TEAL,
    TEXT,
    Canvas,
    excerpt,
    preview,
)
from components import label, plain
from keys import DOWN, END, HOME, LEFT, LIST, PGDN, PGUP, RIGHT, UP
from panel import BOLD, RESET, RULE, fit, pair


def connections(view, related):
    """Keep causal links, origins and references distinct, including reverse links."""
    graph, items, n = view.graph, view.parts.items, view.node
    left, right = [], []

    def group(side, name, color, cards):
        if cards:
            side.append((name, color, cards))

    def visible(numbers):
        return tuple(
            dict.fromkeys(
                p
                for p in numbers
                if p != n
                and (p > 0 or p in items)
                and view.parts.root(p) in graph.position
            )
        )

    # The graph already indexes the live, distinct decision IDs. Keep the
    # lists in place even when there are thousands of downstream cards.
    children = graph.children.get(n, ())
    origins, derived = graph.lineage(n)
    if n > 0:
        group(left, "Inputs", TEAL, graph.parents[n])
        group(right, "Downstream", PEACH, children)
        group(left, "Derived from", SKY, visible(origins))
    else:
        item = items[n]
        group(left, "Attached to", TEAL, visible([item["parent"], *item["also"]]))
    group(right, "Derived", SKY, derived)
    group(right, "Related", PURPLE, [p for p in related if graph.reference_only(n, p)])
    if items:
        group(right, "Attached", GOLD, visible(attachments(view)))
    return left, right


def attachments(view):
    """Use the map's routes unless the board changed or a scan is shorter."""
    canvas, node, items = view.canvas, view.node, view.parts.items
    if canvas.token == canvas.layout_key(view):
        layout = canvas.layout
        routes = layout.routes.get(node, ())
        if len(routes) < len(items):
            edges = (layout.edges[i] for i in routes)
            # Shared links follow primary ones in the layout. Restore insertion
            # order by material ID (C01 = -1, C02 = -2, ...).
            return sorted(
                (b for a, b, kind in edges if a == node and kind == "component"),
                reverse=True,
            )
    return (
        n for n, item in items.items() if item["parent"] == node or node in item["also"]
    )


def caption(view, node):
    if node > 0 and node not in view.panel.held:
        if title := view.board.rows[node]["value"].get("title"):
            return title
    return Canvas.body(view, node)


def line(style, text, width):
    return style + fit(text, width) + RESET


class Neighborhood:
    """Two lists flanking the native numbered actions. Keep the full canvas intact."""

    def __init__(self, view):
        self.version = view.panel.graph_seq
        self.node = view.node
        self.related = view.graph.related(view.node) if view.node > 0 else ()
        left, right = connections(view, self.related)
        self.lanes = {-1: left, 1: right}
        self.count = {
            side: sum(len(ids) for _, _, ids in groups)
            for side, groups in self.lanes.items()
        }
        self.index = {-1: 0, 1: 0}
        self.side = 0
        self.page = 1
        self.hover = None
        self.hits = {}

    def __bool__(self):
        return any(self.count.values())

    def entry(self, side, index):
        for name, color, ids in self.lanes[side]:
            if index < len(ids):
                return name, color, ids[index]
            index -= len(ids)

    @property
    def current(self):
        if self.side:
            return self.entry(self.side, self.index[self.side])

    def move(self, key):
        """A second outward arrow reaches the next kind of connection."""
        key = LIST.get(key, key)
        self.hover = None
        if key in (LEFT, RIGHT):
            side = -1 if key == LEFT else 1
            if self.side == -side:
                self.side = 0
            elif not self.count[side]:
                return True
            elif self.side != side:
                self.side = side
            else:
                name = self.current[0]
                start = 0
                for title, _, cards in self.lanes[side]:
                    start += len(cards)
                    if title == name:
                        self.index[side] = start % self.count[side]
                        break
            return True
        if not self.side:
            return False
        i, count = self.index[self.side], self.count[self.side]
        moves = {
            UP: (i - 1) % count,
            DOWN: (i + 1) % count,
            HOME: 0,
            END: count - 1,
            PGUP: max(0, i - self.page),
            PGDN: min(count - 1, i + self.page),
        }
        if key in moves:
            self.index[self.side] = moves[key]
            return True
        # A number always belongs to the center picker.
        if len(key) == 1 and key in "123456789":
            self.side = 0
        return False

    def hit(self, x, y):
        for start, end, entry in self.hits.get(y, ()):
            if start <= x < end:
                return entry

    def column(self, view, side, height, cols, x, y):
        size = self.count[side]
        if not size:
            return [" " * cols] * height
        active = self.hover or self.current
        at = self.index[side]
        # Reserve one target per kind so a long branch cannot bury Related.
        groups = self.lanes[side]
        headings = height >= 2 * len(groups)
        if not headings:
            groups = [(None, None, range(size))]
        spaced = height >= 2 * size + len(groups)
        out = []
        offset = 0
        for i, (name, color, cards) in enumerate(groups):
            free = height - len(out) - 2 * (len(groups) - i - 1) - int(headings)
            count = min(len(cards), free)
            index = at - offset if offset <= at < offset + len(cards) else 0
            first = offset + max(0, min(index - count // 2, len(cards) - count))
            if headings:
                pos = f"{index+1}/{len(cards)}" if count < len(cards) else ""
                out.append(line(color + BOLD, pair("  " + name, pos, cols), cols))
            for j in range(first, first + count):
                entry = self.entry(side, j)
                n = entry[2]
                lit = entry == active
                self.hits.setdefault(y + len(out), []).append((x, x + cols, entry))
                prefix = "› " if lit else "  "
                suffix = " ★" if n in view.graph.keys else ""
                title = " ".join(plain(caption(view, n)).split())
                text = prefix + label(n) + suffix + "  " + title
                out.append(line(SELECTED if lit else TEXT, text, cols))
                if spaced:
                    out.append(" " * cols)
            offset += len(cards)
        return out + [" " * cols] * (height - len(out))

    def render(self, view, menu, height, cols, work):
        self.hits.clear()
        active = self.hover or self.current
        self.page = max(1, height - 6)
        head = []
        # Reserve the same space during hover. Never move a click target
        # under the pointer as a longer preview replaces a shorter one.
        if height >= 5:
            name, color, n = active or ("Connections", TEAL, view.node)
            # The menu explains where a held card can be edited. A neighbor
            # preview uses the same redacted body as the main graph.
            body = Canvas.body(view, n) if active else menu.text
            title = f"  {name}   " if cols >= 36 else " "
            if active or height < 7:
                title += f"{label(n)}   "
            if cols - len(work) - len(title) < 12:
                work = ""
            if work:
                work = "  " + work
            width = max(0, cols - len(work) - len(title))
            limit = 2 if height >= 16 else 1
            rows = (
                excerpt(preview(plain(body), width, limit), width, limit)
                if width
                else []
            )
            head = [
                color
                + BOLD
                + title[:cols]
                + RESET
                + TEXT
                + fit(rows[0] if rows else "", width)
                + RESET
                + TEAL
                + work
                + RESET
            ]
            if limit == 2:
                head.append(
                    line(
                        TEXT, " " * len(title) + rows[1] if len(rows) > 1 else "", cols
                    )
                )
            # At 80 × 24 the ninth action can take the divider's row.
            if height >= 8 and height - len(head) > len(menu.picker.rows) + 1:
                head.append(line(RULE, "─" * cols, cols))
        top = len(head)
        room = height - top
        if cols < 66 or room < 4:
            if self.side:
                return head + self.column(view, self.side, room, cols, 0, top)
            # Keep the action names legible even in a narrow editor split.
            strips = []
            if room >= 5:
                groups = sum(map(len, self.lanes.values()))
                limit = groups if groups + len(menu.picker.rows) < room else 1
                for side, arrow in ((-1, "←"), (1, "→")):
                    for name, color, cards in self.lanes[side][:limit]:
                        n = cards[0]
                        text = f" {arrow} {name}   {label(n)}   {caption(view,n)}"
                        self.hits.setdefault(top + len(strips), []).append(
                            (0, cols, (name, color, n))
                        )
                        strips.append(
                            line(color, " ".join(plain(text).splitlines()), cols)
                        )
            return (
                head
                + strips
                + menu.render(room - len(strips), cols, y=top + len(strips))
            )
        width = min(67, cols - 34, max(37, (cols * 2) // 5))
        gap = 3
        space = cols - width - 2 * gap
        left = space // 2
        # Lend the empty side to short labels. Keep the actions centered
        # once both columns have room for a full title.
        if not self.count[-1]:
            left = min(left, max(0, space - 42))
        elif not self.count[1]:
            left = max(left, min(space, 42))
        right = space - left
        a = self.column(view, -1, room, left, 0, top)
        b = menu.render(room, width, focused=not self.side, x=left + gap, y=top)
        c = self.column(view, 1, room, right, cols - right, top)

        def divider(side):
            return RULE + " │ " + RESET if self.count[side] else "   "

        first, second = divider(-1), divider(1)
        return head + [
            lft + first + mid + second + rgt for lft, mid, rgt in zip(a, b, c)
        ]
