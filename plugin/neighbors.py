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


def connections(view):
    """Keep causal links, origins and references distinct, including reverse links."""
    graph, items, n = view.graph, view.parts.items, view.node
    left, right = [], []

    def group(side, name, color, numbers):
        cards = tuple(
            dict.fromkeys(
                p
                for p in numbers
                if p != n
                and (p > 0 or p in items)
                and view.parts.root(p) in graph.position
            )
        )
        if cards:
            side.append((name, color, cards))

    if n > 0:
        group(left, "Inputs", TEAL, graph.parents[n])
        group(right, "Downstream", PEACH, graph.children.get(n, ()))
        group(
            left,
            "Derived from",
            SKY,
            (p for p in graph.origins[n] if p not in graph.parents[n]),
        )
    else:
        item = items[n]
        group(left, "Attached to", TEAL, [item["parent"], *item["also"]])
    children = set(graph.children.get(n, ()))
    group(
        right,
        "Derived",
        SKY,
        (p for p in graph.derived.get(n, ()) if p not in children),
    )
    if n > 0:
        group(right, "Related", PURPLE, graph.related(n))
    group(
        right,
        "Attached",
        GOLD,
        (p for p, item in items.items() if item["parent"] == n or n in item["also"]),
    )
    return left, right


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
        left, right = connections(view)
        self.lanes = {-1: left, 1: right}
        self.entries = {
            side: [(name, color, n) for name, color, ids in groups for n in ids]
            for side, groups in self.lanes.items()
        }
        self.index = {-1: 0, 1: 0}
        self.side = 0
        self.page = 1
        self.hover = None
        self.hits = {}

    def __bool__(self):
        return any(self.entries.values())

    @property
    def current(self):
        if self.side:
            return self.entries[self.side][self.index[self.side]]

    def move(self, key):
        """A second outward arrow reaches the next kind of connection."""
        key = LIST.get(key, key)
        self.hover = None
        if key in (LEFT, RIGHT):
            side = -1 if key == LEFT else 1
            if self.side == -side:
                self.side = 0
            elif not self.entries[side]:
                return True
            elif self.side != side:
                self.side = side
            else:
                name = self.current[0]
                start = 0
                for title, _, cards in self.lanes[side]:
                    start += len(cards)
                    if title == name:
                        self.index[side] = start % len(self.entries[side])
                        break
            return True
        if not self.side:
            return False
        i, count = self.index[self.side], len(self.entries[self.side])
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

    def hints(self, cols):
        if cols < 42:
            return " ←→ ↑↓ Enter  Esc"
        verb = "Open" if self.side else "Select"
        move = "←→ Connections   ↑↓ Choose" if cols >= 62 else "←→  ↑↓"
        return f"  {move}   Enter {verb}   Esc Map"

    def column(self, view, side, height, cols, x, y):
        entries = self.entries[side]
        if not entries:
            return [" " * cols] * height
        active = self.hover or self.current
        at = self.index[side]
        # Reserve one target per kind so a long branch cannot bury Related.
        groups = self.lanes[side]
        headings = height >= 2 * len(groups)
        if not headings:
            groups = [(None, None, entries)]
        spaced = height >= 2 * len(entries) + len(groups)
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
            for entry in entries[first : first + count]:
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

    def render(self, view, menu, height, cols, top):
        self.hits.clear()
        active = self.hover or self.current
        self.page = max(1, height - 6)
        head = []
        # Reserve the same space during hover. Never move a click target
        # under the pointer as a longer preview replaces a shorter one.
        if height >= 8:
            name, color, n = active or ("Current", TEAL, view.node)
            # The menu explains where a held card can be edited. A neighbor
            # preview uses the same redacted body as the main graph.
            body = Canvas.body(view, n) if active else menu.text
            text = label(n) + "  ·  " + name + "    " + plain(body)
            limit = 2 if height >= 17 else 1
            rows = excerpt(preview(text, cols - 4, limit), cols - 4, limit)
            head = [line(color, "  " + s, cols) for s in rows]
            head += [" " * cols] * (limit - len(rows))
            head.append(line(RULE, "─" * cols, cols))
        room = height - len(head)
        top += len(head)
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
            return head + strips + menu.render(room - len(strips), cols)
        width = min(67, cols - 34, max(37, (cols * 2) // 5))
        gap = 3
        left = (cols - width - 2 * gap) // 2
        right = cols - width - left - 2 * gap
        a = self.column(view, -1, room, left, 0, top)
        b = menu.render(room, width, focused=not self.side)
        c = self.column(view, 1, room, right, cols - right, top)

        def divider(side):
            return RULE + " │ " + RESET if self.entries[side] else "   "

        first, second = divider(-1), divider(1)
        return head + [
            lft + first + mid + second + rgt for lft, mid, rgt in zip(a, b, c)
        ]
