"""Cell-based project canvas with cursor-relative dependency columns."""

from collections import defaultdict
from bisect import bisect_left
from copy import copy
from dataclasses import dataclass
from itertools import islice

from components import label
from panel import ACCENT, DIM, RESET, REVIEW, fit, prose, width

TEAL = "\033[38;5;80m"
GOLD = "\033[1;38;5;222m"
PURPLE = "\033[38;5;147m"
TEXT = "\033[38;5;252m"
BG = "\033[48;5;235m"
SELECTED = BG + "\033[1;38;5;159m"
FAINT = "\033[38;5;239m"
SKY = "\033[38;5;111m"

# N E S W bit masks. Crossing reference strokes never create new model edges.
STROKE = " │─╰││╭├─╯─┴╮┤┬┼"
HEAVY = " ┃━┗┃┃┏┣━┛━┻┓┫┳╋"


@dataclass(frozen=True)
class Scrollbar:
    """Terminal coordinates of the track and its proportional thumb."""

    row: int
    width: int
    shown: int
    total: int

    @property
    def limit(self):
        return self.total - self.shown

    @property
    def travel(self):
        return self.width - max(2, self.width * self.shown // self.total)

    def start(self, offset):
        if offset <= 0 or offset >= self.limit:
            return 0 if offset <= 0 else self.travel
        return min(self.travel - 1, max(1, round(offset * self.travel / self.limit)))

    def offset(self, x):
        return round(max(0, min(x, self.travel)) * self.limit / self.travel)

    def render(self, offset, width):
        left = self.start(offset)
        thumb = self.width - self.travel
        return (
            DIM
            + "─" * left
            + TEAL
            + "━" * thumb
            + DIM
            + "─" * (width - left - thumb)
            + RESET
        )


def preview(text, cols, limit=5):
    """Wrap a small excerpt in terminal cells. Mark even a word-boundary cut."""
    # Bound work on long replies. Preserve the original for the full reader.
    sample = text[: (limit + 1) * cols]
    lines = list(islice(prose(" ".join(sample.split()), cols), limit + 1))
    if len(sample) < len(text) and len(lines) <= limit:
        lines.append("…")
    return lines


def excerpt(lines, cols, limit):
    if len(lines) <= limit:
        return lines
    last = lines[limit - 1]
    if sum(map(width, last)) >= cols:
        last = fit(last, cols - 1).rstrip().rstrip("…")
    return [*lines[: limit - 1], last + "…"]


def card_lines(
    node,
    symbol,
    status,
    caption,
    text,
    shade,
    active,
    full,
    cols,
    height,
    ref,
    wrapped,
    impact,
    parents=(),
    origins=(),
):
    """Always show the choice. Only the border and highlight follow focus."""
    ink = ACCENT if active else shade
    body = SELECTED if active else TEXT
    name = f"{symbol} {label(node)}"
    if height < 3 or cols < 12:
        if height == 1 or cols < 2:
            return [body + fit(name + " " + (caption or text), cols)]
        return [
            ink + fit(("▸" if active else " ") + name, cols - 1) + status,
            body + fit(caption or text, cols),
        ]

    corner, wall, bar, end = ("┏", "┃", "━", "┓") if active else ("╭", "│", "─", "╮")
    prefix = (corner if full else "╷") + name
    if ref and cols - len(prefix) >= 6 + sum(map(width, caption)):
        prefix += " ↗"
    prefix = fit(prefix, cols - 4).rstrip()
    room = cols - len(prefix) - 4
    # A title which misses the top border can use a spare line inside the card.
    if room < sum(map(width, caption)) <= cols - 4 and len(wrapped) < height - 2:
        wrapped = [caption, *wrapped]
        caption = ""
    head = fit(caption, room).rstrip() if caption and room >= 3 else ""
    spare = room - sum(map(width, head))
    if spare and head:
        head += " "
        spare -= 1
    top = (
        prefix
        + " "
        + head
        + (bar if full else " ") * spare
        + " "
        + status
        + (end if full else " ")
    )
    lines = [ink + top]
    body_lines = excerpt(wrapped, cols - 4, height - 2)
    spare = min(2, height - 2 - len(body_lines))
    consequences = excerpt(impact, cols - 4, spare) if spare else []
    for i in range(height - 2):
        line_style = body
        content = ""
        if i < len(body_lines):
            content = body_lines[i]
        elif i - len(body_lines) < len(consequences):
            content = consequences[i - len(body_lines)]
            line_style = TEAL if active else DIM
        lines.append(
            ink
            + wall
            + RESET
            + line_style
            + " "
            + fit(content, cols - 4)
            + " "
            + RESET
            + ink
            + (wall if full else " ")
        )
    # Explicit source IDs also work when a prerequisite is off screen.
    legend = ""
    sources = parents or origins
    if sources and cols >= 16:
        text = "From" if parents else "Derived from" if cols >= 22 else "Via"
        for i, parent in enumerate(sources):
            remainder = len(sources) - i - 1
            candidate = text + " " + label(parent)
            if len(candidate) + (len(f" +{remainder}") if remainder else 0) > cols - 6:
                text += f" +{remainder + 1}"
                break
            text = candidate
        if len(text) <= cols - 6:
            legend = bar + " " + text + " "
    bottom = (
        ("┗" if active else "╰")
        + legend
        + bar * (cols - 2 - len(legend))
        + ("┛" if active else "╯")
    )
    lines.append(ink + (bottom if full else "╵" + " " * (cols - 1)))
    return lines


class Layout:
    def __init__(self, graph, items):
        self.nodes = list(graph.timeline)
        self.edges = []
        for n in graph.timeline:
            for parent in graph.parents[n]:
                self.connect(parent, n, "dependency")
            for p in graph.origins[n]:
                if p not in graph.parents[n]:
                    self.connect(p, n, "origin")
            for p in graph.references[n]:
                if p not in graph.origins[n] and n not in graph.origins[p]:
                    self.connect(n, p, "reference")
        for n, item in items.items():
            if item["root"] in graph.position:
                self.nodes.append(n)
                self.connect(item["parent"], n, "component")
        for n, item in items.items():
            if item["root"] in graph.position:
                for source in item["also"]:
                    if source in graph.position or (
                        source in items and items[source]["root"] in graph.position
                    ):
                        self.connect(source, n, "component")
        self.sources = {a for a, b, kind in self.edges}
        # Browsing links have no effect on layout or downstream review.
        parents = defaultdict(list)
        outgoing = defaultdict(list)
        for a, b, kind in self.edges:
            if kind != "reference":
                outgoing[a].append(b)
                parents[b].append(a)

        # Notes and replies stay at their owner's depth. Only decisions
        # advance a path, including work derived from a note or reply.
        roots = sorted(self.nodes, key=lambda n: n not in graph.keys)
        rank = graph.columns.copy()
        layers = defaultdict(list)
        for n in roots:
            if n < 0:
                rank[n] = rank[items[n]["root"]]
            layers[rank[n]].append(n)

        # Keep disconnected branches together across columns. A browsing link
        # must not place an unrelated node between two ends of a dependency.
        cluster = {}
        for start in roots:
            if start in cluster or not (outgoing[start] or parents[start]):
                continue
            group = len(cluster)
            pending = [start]
            while pending:
                n = pending.pop()
                if n not in cluster:
                    cluster[n] = group
                    pending.extend(parents[n])
                    pending.extend(outgoing[n])

        # Short barycentric sweeps reduce crossings around forks and joins.
        index = {n: y for layer in layers.values() for y, n in enumerate(layer)}
        for forward in (True, False, True):
            for x in sorted(layers, reverse=not forward):

                def score(n):
                    friends = [
                        index[p]
                        for p in (parents[n] if forward else outgoing[n])
                        if (rank[p] < x if forward else rank[p] > x)
                    ]
                    return cluster.get(n, len(roots)), (
                        sum(friends) / len(friends) if friends else index[n]
                    )

                layers[x].sort(key=score)
                index.update((n, y) for y, n in enumerate(layers[x]))
        # Give each connected branch a contiguous horizontal band. Center
        # each layer in its own branch, then use the gaps for loose cards.
        bands = defaultdict(lambda: defaultdict(list))
        for x, layer in layers.items():
            for n in layer:
                if n in cluster:
                    bands[cluster[n]][x].append(n)
        self.pos = {}
        offset = 0
        for group in sorted(bands):
            band = bands[group]
            height = max(map(len, band.values()))
            for x, nodes in band.items():
                first = offset + (height - len(nodes)) // 2
                for i, n in enumerate(nodes):
                    self.pos[n] = x, first + i
            offset += height
        occupied = set(self.pos.values())
        for x, layer in layers.items():
            y = 0
            for n in layer:
                if n not in cluster:
                    while (x, y) in occupied:
                        y += 1
                    self.pos[n] = x, y
                    y += 1
        self.index_positions()
        # Focusing a shortcut can split one layer across several columns,
        # or pull a distant join into the same column as a nearer child.
        # Keep the original vertical order available on every projection.
        self.base_pos = self.pos
        self.base_columns = self.lines[1]
        self.routes = defaultdict(list)
        for index, (source, target, _) in enumerate(self.edges):
            self.routes[source].append(index)
            self.routes[target].append(index)

    def focused(self, graph, items, anchor):
        if anchor is None:
            return self
        rank = graph.columns_from(anchor)
        if rank == graph.columns:
            return self
        # Project from the same row order on every move. Re-sorting by the
        # new edges can swap two cards repeatedly as the cursor moves up.
        layout = copy(self)
        layout.pos = {}
        row = 0
        for y in range(self.height):
            next_row = {}
            for _, n in self.lines[0][y]:
                x = rank[n if n > 0 else items[n]["root"]]
                j = next_row.get(x, row)
                layout.pos[n] = x, j
                next_row[x] = j + 1
            row = max(next_row.values(), default=row)
        layout.index_positions()
        return layout

    def index_positions(self):
        self.height = max((y + 1 for x, y in self.pos.values()), default=0)
        self.width = max((x + 1 for x, y in self.pos.values()), default=0)
        self.lines = [defaultdict(list), defaultdict(list)]
        for n, (x, y) in self.pos.items():
            self.lines[0][y].append((x, n))
            self.lines[1][x].append((y, n))
        for lines in self.lines:
            for line in lines.values():
                line.sort()

    def visible(self, columns, y, h):
        """Seek directly into the displayed columns even on very long paths."""
        for i in columns:
            column = self.lines[1][i]
            first = bisect_left(column, (y,))
            for j, node in column[first : first + h]:
                if j >= y + h:
                    break
                yield node

    def nearest(self, column, y):
        line = self.lines[1][column]
        i = bisect_left(line, (y,))
        return min(line[max(0, i - 1) : i + 1], key=lambda p: abs(p[0] - y))[1]

    def connect(self, a, b, kind):
        self.edges.append((a, b, kind))

    def move(self, n, axis, sign):
        coords = self.pos[n]
        x, y = coords[axis], coords[1 - axis]
        column, row = self.base_pos[n]
        if axis == 1 and self.pos is not self.base_pos:
            peers = self.base_columns[column]
            i = bisect_left(peers, (row, n)) + sign
            if 0 <= i < len(peers):
                return peers[i][1]
        elif axis == 0:
            # Follow a real adjacent path before unrelated cards in this row.
            # Prefer a single layer over a shortcut. Each layer then has a
            # way into the next one and back, even after the map reflows.
            direct = []
            for index in self.routes[n]:
                a, b, kind = self.edges[index]
                if kind not in ("dependency", "origin"):
                    continue
                other = b if sign > 0 else a
                col, row = self.pos[other]
                if col == x + sign:
                    skip = self.base_pos[other][0] != column + sign
                    direct.append((skip, abs(row - y), kind != "dependency", other))
            if direct:
                return min(direct)[-1]
        # Prefer the actual next card in the same row or column. At a gap,
        # choose the closest card in the requested half plane.
        aligned = self.lines[axis][y]

        i = bisect_left(aligned, (x, n)) + sign
        if 0 <= i < len(aligned):
            return aligned[i][1]
        best = (float("inf"), n)
        for other, p in self.pos.items():
            delta = (p[axis] - x) * sign
            if delta > 0:
                best = min(best, (delta + 2 * abs(p[1 - axis] - y), other))
        return best[1]


class Paper:
    """Clip routes before rasterizing, then paint the cards over the strokes."""

    def __init__(self, cols, rows):
        self.cols, self.rows = cols, rows
        self.strokes = {}
        self.marks = {}
        self.cards = defaultdict(list)

    def stroke(self, x, y, mask, priority):
        old, tone = self.strokes.get((x, y), (0, 0))
        # An unrelated crossing cannot turn a highlighted edge into a fork.
        if priority >= 6 or tone >= 6:
            if priority < tone:
                return
            if priority > tone:
                old = 0
                self.marks.pop((x, y), None)
        self.strokes[x, y] = old | mask, max(priority, tone)

    def path(self, points, tone, arrow):
        x, y = points[0]
        for a, b in points[1:]:
            if x == a and 0 <= x < self.cols:
                low, high = sorted((y, b))
                for j in range(max(0, low), min(self.rows, high + 1)):
                    self.stroke(
                        x,
                        j,
                        (
                            5
                            if low == high and len(points) == 2
                            else (1 if j > low else 0) | (4 if j < high else 0)
                        ),
                        tone,
                    )
            elif y == b and 0 <= y < self.rows:
                low, high = sorted((x, a))
                for i in range(max(0, low), min(self.cols, high + 1)):
                    self.stroke(
                        i, y, (8 if i > low else 0) | (2 if i < high else 0), tone
                    )
            x, y = a, b
        if arrow and 0 <= x < self.cols and 0 <= y < self.rows:
            if tone >= self.strokes.get((x, y), (0, 0))[1]:
                self.marks[x, y] = arrow

    def render(self):
        shades = [FAINT, PURPLE, SKY, DIM, PURPLE, SKY, SKY, ACCENT]
        for y in range(self.rows):
            line = []
            ink = None
            x = 0
            for a, w, s in sorted(self.cards[y]) + [(self.cols, 0, "")]:
                while x < a:
                    mask, tone = self.strokes.get((x, y), (0, 0))
                    char = (HEAVY if tone == 7 else STROKE)[mask]
                    if tone in (1, 4, 6):
                        if tone == 6:
                            char = (
                                "╌"
                                if mask in (2, 8, 10)
                                else "╎" if mask in (1, 4, 5) else char
                            )
                        else:
                            char = (
                                "┄"
                                if mask in (2, 8, 10)
                                else "┊" if mask in (1, 4, 5) else char
                            )
                    char = self.marks.get((x, y), char)
                    if char != " " and ink != tone:
                        line.append(RESET + shades[tone])
                        ink = tone
                    line.append(char)
                    x += 1
                if s:
                    line.extend((RESET, s, RESET))
                    ink = None
                    x += w
            yield "".join(line) + RESET


class Canvas:
    def __init__(self):
        self.token = None
        self.origin = (0, 0)
        self.compact = False
        self.measure_key = None
        self.manual_scroll = False
        self.viewport = None

    @staticmethod
    def layout_key(view):
        return view.seen, view.parts.version, view.graph.anchors.get(view.number)

    @staticmethod
    def body(view, node):
        if node < 0:
            item = view.parts.items[node]
            return item["answer"] or item["text"]
        return view.panel.card_text(node)

    def measure(self, view, viewport, h, card, limit=5):
        """Share spare height among the longest rows, never just the active card."""
        _, oy, _, rows = viewport
        minimum = min((h + 1) // rows - 1, 2 if self.compact else 4)
        heights = dict.fromkeys(range(oy, oy + rows), minimum)
        desired = heights.copy()
        self.cards = {}
        consequences = heights.copy()
        for node in self.layout.visible(self.column_ids, oy, rows):
            i, j = self.layout.pos[node]
            text = self.body(view, node)
            lines = [] if self.compact else preview(text, max(2, card - 4), limit)
            extra = 0
            if node > 0 and lines and node not in view.panel.held:
                title = view.board.rows[node]["value"].get("title", "")
                extra = int(
                    card - len(label(node)) - 7 < sum(map(width, title)) <= card - 4
                )
            impact = []
            if (
                lines
                and node in view.graph.keys
                and node not in view.panel.held
                and len(lines) < limit
            ):
                effect = view.board.rows[node]["value"].get("impact")
                if effect:
                    impact = preview("Impact  " + effect, max(2, card - 4), 2)
            self.cards[node] = i, j, text, lines, impact
            if lines:
                desired[j] = max(desired[j], 2 + min(limit, len(lines) + extra))
                consequences[j] = max(
                    consequences[j], 2 + min(limit, len(lines) + min(2, len(impact)))
                )
        # An unselected route needs both endpoints on screen. Only the
        # selected card can also show partial routes beyond the viewport.
        self.routes = sorted({i for n in self.cards for i in self.layout.routes[n]})
        remaining = h - sum(heights.values()) - rows + 1
        # Spend spare lines on consequences only after the choices themselves fit.
        for targets in (desired, consequences):
            for size in range(minimum + 1, limit + 3):
                for j in heights:
                    if remaining > 0 and heights[j] < size <= targets[j]:
                        heights[j] += 1
                        remaining -= 1
        gap = min(3, 1 + remaining // (rows - 1)) if rows > 1 else 1
        y = (h - sum(heights.values()) - gap * (rows - 1)) // 2
        self.bands = {}
        for j, height in heights.items():
            self.bands[j] = (y, y + height // 2, y + height)
            y += height + gap

    def prepare(self, view, w, *, workspace=False):
        # Keep several branches side by side, spending spare room on the
        # choice itself. All cards share a footprint, independent of focus.
        gap = 5 if self.compact else 6
        minimum = 16 if self.compact else 23 if w < 93 else 27
        if workspace and not self.compact:
            # Give each choice about 30 cells of prose. Keep two endpoints
            # together on narrower terminals where a single hop still fits.
            minimum = 29 if w >= 64 else 24
        columns = max(1, (w + gap) // (minimum + gap))
        token = self.layout_key(view)
        if token != self.token:
            old = self.layout if self.token and self.token[:2] == token[:2] else None
            if old is None:
                self.base = Layout(view.graph, view.parts.items)
            self.layout = self.base.focused(view.graph, view.parts.items, token[2])
            if old and old is not self.layout and view.node in old.pos:
                # Keep the chosen card in the same screen slot across reflow.
                x, y = old.pos[view.node]
                i, j = self.layout.pos[view.node]
                self.origin = self.origin[0] + i - x, self.origin[1] + j - y
            self.token = token
        layout = self.layout
        columns = min(columns, layout.width)
        # Spend some of the gap on showing the complete path.
        if not self.compact and layout.width == columns + 1:
            if (w + 4) // layout.width - 4 >= (28 if workspace else 21):
                gap = 4
                columns = layout.width
        return columns, gap

    def slide(self, view, offset, columns, *, opening=False):
        layout = self.layout
        offset = max(0, min(offset, layout.width - columns))
        x, y = layout.pos[view.node]
        last = offset + columns - 1
        if not offset <= x <= last:
            target = layout.nearest(last if opening or x > last else offset, y)
            # A note shares its owner's column. Open on the decision itself.
            view.select(view.parts.root(target) if opening else target)
        self.origin = offset, self.origin[1]
        self.manual_scroll = True

    def move(self, view, axis, sign):
        target = self.layout.move(view.node, axis, sign)
        if target == view.node:
            return
        view.select(target)
        # With space for both sides, show the new card's direct neighbors.
        # In two columns retain the previous step for orientation.
        self.manual_scroll = self.viewport is not None and self.viewport[2] < 3

    def arrange(self, view, h, w, *, workspace=False):
        columns, gap = self.prepare(view, w, workspace=workspace)
        layout = self.layout
        maximum = 22 if self.compact else 76 if workspace else 48
        card = min(maximum, (w + gap) // columns - gap)
        if columns > 1:
            gap = max(gap, min(12, (w - columns * card) // (columns - 1)))
        pitch = card + gap
        rows = min(layout.height, max(1, (h + 1) // (3 if self.compact else 5)))
        n = view.node

        # Keep the direct neighborhood in view when it fits. Only move the
        # camera as far as necessary. Unrelated references never pull focus.
        neighbors = [layout.pos[n]]
        neighbors.extend(layout.pos[p] for p in view.graph.parents.get(n, ()))
        neighbors.extend(layout.pos[p] for p in view.graph.children.get(n, ()))
        neighbors.extend(layout.pos[p] for p in view.graph.origins.get(n, ()))
        neighbors.extend(layout.pos[p] for p in view.graph.derived.get(n, ()))

        def pan(axis, count, total, *, center=False):
            low = high = layout.pos[n][axis]
            origin = self.origin[axis]
            if center:
                # Show nearby branches on both sides of the opening card.
                origin = low - (count - 1) // 2
            for p in neighbors[1:]:
                if max(high, p[axis]) - min(low, p[axis]) < count:
                    low, high = min(low, p[axis]), max(high, p[axis])
            return max(0, min(max(origin, high - count + 1), low, total - count))

        x = layout.pos[n][0]
        if self.manual_scroll:
            ox = max(
                0, min(max(self.origin[0], x - columns + 1), x, layout.width - columns)
            )
        else:
            ox = pan(0, columns, layout.width)
        oy = pan(1, rows, layout.height, center=self.viewport is None)
        # Keep a stable camera even if the next pass can fit an extra row.
        # Sizing against the previous frame's trimmed rows can cause jitter.
        self.origin = ox, oy
        self.column_ids = tuple(range(ox, ox + columns))
        if workspace and not self.compact:
            # A short fork can fit above a prompt in a 24-row terminal.
            # Only use one-line bodies when every visible choice fits.
            extra = min(layout.height, (h + 1) // 4)
            if extra > rows:
                first = pan(1, extra, layout.height)
                for node in layout.visible(self.column_ids, first, extra):
                    text = self.body(view, node)
                    if len(text) > card - 4 or sum(map(width, text)) > card - 4:
                        break
                else:
                    oy, rows = first, extra
        if workspace and rows > 1:
            # Rows occupied only by off-screen branches leave little room
            # for the visible choices. Trim the ends without moving any node.
            occupied = [
                layout.pos[node][1]
                for node in layout.visible(self.column_ids, oy, rows)
            ]
            oy = min(occupied)
            rows = max(occupied) - oy + 1
        x0 = (w - columns * pitch + gap) // 2
        if layout.width == 1:
            # Keep a lone card near the title. Allow a gutter for cycle edges.
            x0 = min(3, x0) if workspace else 0
        self.viewport = (ox, oy, columns, rows)
        limit = 8 if workspace else 5
        measure_key = self.token, self.viewport, h, card, self.compact, limit
        if self.measure_key != measure_key:
            self.measure(view, self.viewport, h, card, limit)
            self.measure_key = measure_key
        grid = Paper(w, h)

        def left(i):
            return (i - ox) * pitch + x0

        def band(j):
            if j < oy:
                return -4, -3, -2
            if j >= oy + rows:
                return h + 1, h + 2, h + 3
            return self.bands[j]

        lanes = {}
        preview = set()
        if view.panel.editing and view.panel.action == "Edit":
            view.panel.affected(view.number)
            preview = view.panel.preview_set
        for index in self.routes:
            a, b, kind = layout.edges[index]
            i, j = layout.pos[a]
            k, l = layout.pos[b]
            if (
                max(i, k) < ox
                or min(i, k) >= ox + columns
                or max(j, l) < oy
                or min(j, l) >= oy + rows
            ):
                continue
            highlight = n in (a, b)
            if kind == "origin":
                tone = 6 if highlight else 1
            elif highlight:
                tone = {"reference": 4, "component": 5, "dependency": 7}[kind]
            elif kind == "reference":
                continue
            else:
                tone = 3 if kind == "dependency" else 2
            if not highlight and not (
                ox <= i < ox + columns
                and ox <= k < ox + columns
                and oy <= j < oy + rows
                and oy <= l < oy + rows
            ):
                # Partial background arrows can imply a false connection.
                continue
            xa, xb = left(i), left(k)
            top, ya, bottom = band(j)
            dest_top, yb, dest_bottom = band(l)
            arrow = kind in ("origin", "dependency")
            right, back, up, down = "▷◁△▽" if kind == "origin" else "▶◀▲▼"
            if i == k and abs(j - l) == 1:
                d = 1 if j < l else -1
                port = xa + card // 2
                grid.path(
                    [
                        (port, bottom if d > 0 else top - 1),
                        (port, dest_top - 1 if d > 0 else dest_bottom),
                    ],
                    tone,
                    (down if d > 0 else up) if arrow else None,
                )
                continue
            if abs(i - k) == 1:
                d = 1 if i < k else -1
                start = xa + card if d > 0 else xa - 1
                end = xb - 1 if d > 0 else xb + card
                # Keep vertical runs from different sources in separate lanes.
                track = lanes.setdefault(min(i, k), {})
                trunk = (a if i < k else b, kind)
                if trunk not in track:
                    track[trunk] = len(track)
                via = min(xa, xb) + card + 1 + (track[trunk] + 1) % (gap - 2)
                if not self.compact:
                    shift = {
                        "reference": -1,
                        "dependency": 0,
                        "origin": -1,
                        "component": 1,
                    }[kind]
                    ya += shift
                    yb += min(shift, 0)
                    if arrow and j != l and not highlight:
                        offset = 1 if j < l else -1
                        ya = max(top + 1, min(bottom - 2, ya + offset))
                        yb = max(dest_top + 1, min(dest_bottom - 2, yb - offset))
                grid.path(
                    [(start, ya), (via, ya), (via, yb), (end, yb)],
                    tone,
                    (right if d > 0 else back) if arrow else None,
                )
            elif i == k:
                side = 1 if i - ox < columns - 1 else -1
                edge = xa + card if side > 0 else xa - 1
                via = edge + side * 2
                if kind == "reference" and not self.compact:
                    ya -= 1
                    yb -= 1
                grid.path(
                    [(edge, ya), (via, ya), (via, yb), (edge, yb)],
                    tone,
                    (back if side > 0 else right) if arrow else None,
                )
            else:
                d = 1 if i < k else -1
                start = xa + card if d > 0 else xa - 1
                end = xb - 1 if d > 0 else xb + card
                via = bottom if ya <= yb else top - 1
                if via >= h and top > 0:
                    via = top - 1
                elif via < 0 and bottom < h:
                    via = bottom
                grid.path(
                    [
                        (start, ya),
                        (start + d, ya),
                        (start + d, via),
                        (end - d, via),
                        (end - d, yb),
                        (end, yb),
                    ],
                    tone,
                    (right if d > 0 else back) if arrow else None,
                )

        for node, (i, j, text, wrapped, impact) in self.cards.items():
            top, _, bottom = self.bands[j]
            active = n == node
            key = node in view.graph.keys
            if node < 0:
                item = view.parts.items[node]
                caption = item["text"] if item["answer"] else ""
                symbol = "+" if item["state"] == "local" else "↳"
                status = {
                    "failed": "!",
                    "done": "✓",
                    "sent": "…",
                    "interrupted": "!",
                    "reverted": "↶",
                }.get(item["state"], "")
                shade = SKY
            else:
                row = view.board.rows[node]
                value = row["value"]
                caption = value.get("title", "")
                if not caption or caption == text:
                    caption = (
                        value["group"][-1]
                        if value["group"] and not self.compact
                        else ""
                    )
                symbol = "★" if key else "◇"
                status = view.panel.card_status(node)
                if node in view.panel.held:
                    caption = ""
                if node in view.graph.parents.get(n, ()):
                    shade = TEAL
                elif node in view.graph.children.get(n, ()):
                    shade = SKY
                else:
                    shade = GOLD if key else DIM
            if node in preview or (node > 0 and row.get("needs_review")):
                shade = REVIEW
            if node in view.picks:
                shade = PURPLE
                symbol = "◆"
            ref = node > 0 and (
                view.graph.references[node] or view.graph.backlinks.get(node)
            )
            content = card_lines(
                node,
                symbol,
                status or " ",
                caption,
                text,
                shade,
                active,
                key
                or active
                or node in layout.sources
                or (node > 0 and node not in view.graph.standalone),
                card,
                bottom - top,
                ref,
                wrapped,
                impact,
                view.graph.parents.get(node, ()),
                view.graph.origins.get(node, ()),
            )
            for offset, line in enumerate(content):
                y = top + offset
                if 0 <= y < h:
                    grid.cards[y].append((left(i), card, line))
        return list(grid.render())
