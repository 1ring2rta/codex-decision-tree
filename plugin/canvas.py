"""Cell-based project canvas with stable dependency columns."""

from collections import defaultdict
from bisect import bisect_left
from dataclasses import dataclass
from itertools import islice

from components import label
from panel import ACCENT, BOLD, DIM, RESET, REVIEW, fit, prose, width

TEAL = "\033[38;5;80m"
GOLD = "\033[1;38;5;222m"
PURPLE = "\033[38;5;147m"
TEXT = "\033[38;5;252m"
BG = "\033[48;5;235m"
SELECTED = BG + "\033[1;38;5;159m"
FAINT = "\033[38;5;239m"
SKY = "\033[38;5;111m"
PEACH = "\033[38;5;215m"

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
        self.routes = defaultdict(list)
        self.spans = []
        tracks = defaultdict(dict)
        self.lanes = {}
        for index, (a, b, kind) in enumerate(self.edges):
            self.routes[a].append(index)
            self.routes[b].append(index)
            (i, j), (k, l) = self.pos[a], self.pos[b]
            # A long or diagonal route can cross a window that contains
            # neither endpoint. Ordinary linear steps need no extra index.
            if j != l or abs(i - k) > 1:
                self.spans.append((index, min(i, k), max(i, k), min(j, l), max(j, l)))
            # A route keeps its lane as other endpoints enter or leave the viewport.
            if abs(i - k) == 1:
                lane = tracks[min(i, k)]
                self.lanes[index] = lane.setdefault(
                    (a if i < k else b, kind), len(lane)
                )

    def visible_routes(self, cards, viewport, margin=0):
        left, top, cols, rows = viewport
        routes = {i for n in cards for i in self.routes[n]}
        if cols < self.width or rows < self.height:
            for index, x0, x1, y0, y1 in self.spans:
                if x0 >= left + cols or x1 < left:
                    continue
                # Shortcuts can turn into a free row outside the endpoints.
                pad = margin if x1 - x0 > 1 else 0
                if y0 - pad < top + rows and y1 + pad >= top:
                    routes.add(index)
        return sorted(routes)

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
        if axis == 0:
            # Prefer an adjacent input or result to a shortcut or a parallel branch.
            direct = []
            for index in self.routes[n]:
                a, b, kind = self.edges[index]
                if kind not in ("dependency", "origin"):
                    continue
                other = b if sign > 0 else a
                col, row = self.pos[other]
                if col == x + sign:
                    direct.append((abs(row - y), kind != "dependency", other))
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
        # The shape of a crossing belongs to the map. Focus only changes ink.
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
            if (x, y) not in self.marks or tone in (3, 7):
                self.marks[x, y] = arrow

    def render(self):
        shades = [FAINT, PURPLE, SKY, DIM, PURPLE, SKY, SKY, ACCENT, TEAL, PEACH]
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


def route_tone(kind, highlight):
    if kind == "origin":
        return 6 if highlight else 1
    if kind == "reference":
        return 4 if highlight else 1
    if kind == "component":
        return 5 if highlight else 2
    return 7 if highlight else 3


# A Braille cell gives connecting lines a 2 by 4 grid. Nodes themselves
# always own a whole terminal cell and have an unambiguous mouse target.
DOTS = ((1, 2, 4, 64), (8, 16, 32, 128))


def strand(a, b, width, height, dashed):
    """Clip in dot coordinates, even for a link many screens long."""
    x, y = a
    dx, dy = b[0] - x, b[1] - y
    length = max(abs(dx), abs(dy), 1)
    if abs(dx) >= abs(dy):
        lo, hi = (-x, 2 * width - x) if dx >= 0 else (x - 2 * width + 1, x + 1)
    else:
        lo, hi = (-y, 4 * height - y) if dy > 0 else (y - 4 * height + 1, y + 1)
    for i in range(max(0, lo), min(length + 1, hi)):
        if dashed and i % 4 == 3:
            continue
        t = i / length
        if abs(dx) > abs(dy):
            t_y = t * t * (3 - 2 * t)
        else:
            t_y = t
        j, k = x + round(dx * t), y + round(dy * t_y)
        if 0 <= j < 2 * width and 0 <= k < 4 * height:
            yield (j // 2, k // 4), DOTS[j % 2][k % 4]


def bypass(layout, i, j, k, side):
    # Probe logical rows, never the visible subset. Panning must not send
    # a line through a different gap. Bound the search on very wide joins.
    for distance in range(1, 9):
        for step in (side * distance, -side * distance):
            line = layout.lines[0].get(j + step, ())
            pos = bisect_left(line, (i + 1,))
            if pos == len(line) or line[pos][0] >= k:
                return step
    return side


def overview_edge(layout, a, b, point, dy):
    """Route shortcuts through a free row. Wide fans share a vertical stem."""
    x, y = point(a)
    u, v = point(b)
    i, j = layout.pos[a]
    k, l = layout.pos[b]
    x, y, u, v = 2 * x + 1, 4 * y + 1, 2 * u, 4 * v + 1
    if i == k:
        lane = x + 2 if i < layout.width - 1 else u - 2
        return ((x, y), (lane, y), (lane, v), (u, v))
    if k == i + 1:
        if abs(y - v) <= max(5, u - x):
            return ((x, y), (u, v))
        lane = (x + u) // 2
        return ((x, y), (lane, y), (lane, v), (u, v))
    side = -1 if l < j or l == j == layout.height - 1 else 1
    via = y + 4 * (bypass(layout, i, j, k, side) if dy == 1 else side)
    return ((x, y), (x + 2, y), (x + 2, via), (u - 2, via), (u - 2, v), (u, v))


def symbol_paths(layout, cards, viewport, point, dy, w, h):
    """Rasterize once. Index the cells that change color for each endpoint."""
    dots, rows = defaultdict(int), defaultdict(int)
    routes = defaultdict(lambda: ({}, defaultdict(int)))
    dependencies = {}
    every_fourth = ((1 << (4 * ((w + 1) // 2))) - 1) // 15
    for index in layout.visible_routes(cards, viewport, margin=8):
        a, b, kind = layout.edges[index]
        if kind == "reference":
            continue
        dashed = kind != "dependency"
        path = overview_edge(layout, a, b, point, dy)
        cells = defaultdict(int) if a in cards or b in cards else None
        for start, end in zip(path, path[1:]):
            x, y = start
            u, v = end
            if y == v and x != u:
                lo, hi = max(0, min(x, u)), min(2 * w, max(x, u) + 1)
                if lo < hi and 0 <= y < h * 4:
                    bits = (1 << hi) - (1 << lo)
                    if dashed:
                        bits &= ~(every_fourth << ((x + (3 if u > x else -3)) % 4))
                    rows[y] |= bits
                    if cells is not None and bits:
                        # Even a dashed run touches every two-dot cell between
                        # its first and last lit dots. Keep whole runs compact.
                        left = ((bits & -bits).bit_length() - 1) // 2
                        right = (bits.bit_length() + 1) // 2
                        cells[y // 4] |= (1 << right) - (1 << left)
            else:
                for cell, bit in strand(start, end, w, h, dashed):
                    dots[cell] |= bit
                    if cells is not None:
                        cells[cell[1]] |= 1 << cell[0]
        if cells:
            if not dashed:
                dependencies[a, b] = dict(cells)
            for n, peer, tone in ((a, b, 9), (b, a, 8)):
                if n in cards:
                    peers, ink = routes[n]
                    shade = 6 if dashed else tone
                    peers[peer] = max(peers.get(peer, 0), shade)
                    for row, mask in cells.items():
                        ink[shade, row] |= mask
    for y, bits in rows.items():
        while bits:
            x = (bits & -bits).bit_length() - 1
            dots[x // 2, y // 4] |= DOTS[x % 2][y % 4]
            bits &= bits - 1
    return {p: chr(0x2800 + bits) for p, bits in dots.items()}, routes, dependencies


class Canvas:
    def __init__(self):
        self.token = None
        self.origin = (0, 0)
        self.compact = False
        self.overview = False
        self.pixels = False
        self.display = "No inline image support detected."
        self.protocol = None
        self.can_passthrough = False
        self.tmux_images = False
        self.retry_images = False
        self.geometry = None
        self.review_key = self.review = None
        self.review_nodes = frozenset()
        self.points = {}
        self.hover = None
        self.offset = 0
        self.measure_key = None
        self.viewport = None
        self.other_view = None

    @property
    def map_mode(self):
        return "Pixel map" if self.pixels else "Text map"

    def zoom(self):
        """Keep a separate scroll position for the map and the cards."""
        saved = self.origin, self.viewport
        self.origin, self.viewport = self.other_view or (self.origin, None)
        self.other_view = saved
        self.overview = not self.overview
        self.hover = self.measure_key = None
        self.points = {}

    @staticmethod
    def layout_key(view):
        return view.seen, view.parts.version

    @staticmethod
    def body(view, node):
        if node < 0:
            item = view.parts.items[node]
            return item["answer"] or item["text"]
        return view.panel.card_text(node)

    def measure(self, view, viewport, h, card, limit=5):
        """Share spare height among the longest rows, never just the active card."""
        _, oy, columns, rows = viewport
        # On a scrolling surface the height of a row cannot depend on
        # which prose happens to be visible at the moment.
        scrolling = columns < self.layout.width or rows < self.layout.height
        preferred = 2 if self.compact else limit + 2 if scrolling else 4
        minimum = min((h + 1) // rows - 1, preferred)
        heights = dict.fromkeys(range(oy, oy + rows), minimum)
        desired = heights.copy()
        self.cards = {}
        consequences = heights.copy()
        for node in self.layout.visible(self.column_ids, oy, rows):
            i, j = self.layout.pos[node]
            text = self.body(view, node)
            lines = [] if self.compact else preview(text, max(2, card - 4), limit)
            extra = 0
            if not scrolling and node > 0 and lines and node not in view.panel.held:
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
            if lines and not scrolling:
                desired[j] = max(desired[j], 2 + min(limit, len(lines) + extra))
                consequences[j] = max(
                    consequences[j], 2 + min(limit, len(lines) + min(2, len(impact)))
                )
        # Include the same visible edges and boundary stubs for every focus.
        self.routes = self.layout.visible_routes(self.cards, viewport, margin=1)
        remaining = h - sum(heights.values()) - rows + 1
        # Spend spare lines on consequences only after the choices themselves fit.
        for targets in (desired, consequences):
            for size in range(minimum + 1, limit + 3):
                for j in heights:
                    if remaining > 0 and heights[j] < size <= targets[j]:
                        heights[j] += 1
                        remaining -= 1
        gap = min(3, 1 + remaining // (rows - 1)) if rows > 1 else 1
        self.row_pitch = minimum + gap
        y = (h - sum(heights.values()) - gap * (rows - 1)) // 2
        self.bands = {}
        for j, height in heights.items():
            self.bands[j] = (y, y + height // 2, y + height)
            y += height + gap

    def prepare(self, view, w, *, workspace=False):
        token = self.layout_key(view)
        if token != self.token:
            self.layout = Layout(view.graph, view.parts.items)
            self.token = token
            self.hover = None
            self.short_width = None
        if self.overview:
            if self.pixels:
                # Pixel curves can fit closer together. Keep distinct mouse
                # targets and an integral step whenever the viewport pans.
                span = max(0, w - 3)
                count = self.layout.width
                if count > 1 and span >= (count - 1) * 1.65:
                    return count, min(10, span / (count - 1))
                return min(count, 1 + span // 2), 2
            # On a wide terminal, spend one cell on the node and one
            # on the link if that lets the whole graph fit without pans.
            # Scrolled maps retain the roomier, fixed three-cell stride.
            compact = w >= 90 and self.layout.width * 2 <= w
            return self.spacing(w, self.layout.width, 2 if compact else 3, 10)
        # Keep several branches side by side, spending spare room on the
        # choice itself. All cards share a footprint, independent of focus.
        gap = 5 if self.compact else 6
        minimum = 16 if self.compact else 23 if w < 93 else 27
        if workspace and not self.compact:
            # Give each choice about 30 cells of prose. Keep two endpoints
            # together on narrower terminals where a single hop still fits.
            minimum = 29 if w >= 64 else 24
        columns = max(1, (w + gap) // (minimum + gap))
        layout = self.layout
        columns = min(columns, layout.width)
        # Spend some of the gap on showing the complete path.
        if not self.compact and layout.width == columns + 1:
            if (w + 4) // layout.width - 4 >= (28 if workspace else 21):
                gap = 4
                columns = layout.width
        return columns, gap

    def slide(self, view, offset, columns, *, opening=False):
        self.hover = None
        layout = self.layout
        offset = max(0, min(offset, layout.width - columns))
        x, y = layout.pos[view.node]
        last = offset + columns - 1
        if not offset <= x <= last:
            target = layout.nearest(last if opening or x > last else offset, y)
            # A note shares its owner's column. Open on the decision itself.
            view.select(view.parts.root(target) if opening else target)
        self.origin = offset, self.origin[1]

    def move(self, view, axis, sign):
        target = self.layout.move(view.node, axis, sign)
        if target == view.node:
            return
        view.select(target)

    def pan(self, node, columns, rows):
        """Pan just far enough to make the requested point visible."""
        x, y = self.layout.pos[node]
        ox, oy = self.origin
        if self.viewport is None:
            oy = y - (rows - 1) // 2
        ox = max(0, min(max(ox, x - columns + 1), x, self.layout.width - columns))
        oy = max(0, min(max(oy, y - rows + 1), y, self.layout.height - rows))
        return ox, oy

    @staticmethod
    def spacing(cells, total, minimum, maximum):
        """Fit whole layers without ever combining two nodes in one cell."""
        span = max(0, cells - minimum)
        pitch = min(maximum, max(minimum, span // max(1, total - 1)))
        return min(total, 1 + span // pitch), pitch

    def review_scope(self, view):
        """Preview only the unambiguous action offered for this selection."""
        key = view.graph, view.node, self.hover
        if key == self.review_key:
            return
        self.review_key = key
        self.review = None
        self.review_nodes = frozenset()
        n = view.node
        if (
            n <= 0
            or self.hover not in (None, n)
            or not view.board.rows[n].get("needs_review")
        ):
            return
        paths = view.board.path_reviews(n)
        path = next(paths, None)
        if path and not path.read_only_tip and next(paths, None) is None:
            self.review = path
            # A confirmed edit can anchor the visible path without
            # increasing the action's pending count.
            self.review_nodes = frozenset((*path.nodes, path.source))

    def symbols(self, view, h, w, columns, dx):
        layout = self.layout
        rows, dy = self.spacing(h, layout.height, 1, 4)
        ox, oy = self.origin = self.pan(view.node, columns, rows)
        if 1 < columns == layout.width:
            dx = min(10, max(dx, (w - 3) / (columns - 1)))
        # Round the origin once. Rounding half cells after adding a pan
        # offset alternately compresses and stretches adjoining columns.
        x0 = round((w - 1 - (columns - 1) * dx) / 2)
        y0 = (h - 1 - (rows - 1) * dy) // 2
        if self.pixels:
            dy = max(1, min(5, (h - 1) / max(1, rows - 1)))
            x0 = (w - 1 - (columns - 1) * dx) / 2
            y0 = (h - 1 - (rows - 1) * dy) / 2
            self.geometry = w, h, x0, y0, dx, dy
        viewport = (ox, oy, columns, rows)
        key = self.token, viewport, h, w, self.pixels
        if self.measure_key != key:
            self.hover = None
            self.viewport = viewport
            self.column_ids = tuple(range(ox, ox + columns))

            def point(node):
                x, y = layout.pos[node]
                if self.pixels:
                    return int(x0 + 0.5 + (x - ox) * dx), int(y0 + 0.5 + (y - oy) * dy)
                return x0 + round((x - ox) * dx), y0 + (y - oy) * dy

            self.cards = {
                n: point(n) for n in layout.visible(self.column_ids, oy, rows)
            }
            self.points = {p: n for n, p in self.cards.items()}
            if not self.pixels:
                self.lines, self.routes, self.dependencies = symbol_paths(
                    layout, self.cards, viewport, point, dy, w, h
                )
            self.measure_key = key
        self.review_scope(view)
        if self.pixels:
            return [" " * w] * h
        focus = self.hover or view.node
        grid = Paper(w, h)
        grid.marks = self.lines
        peers, ink = self.routes.get(focus, ({}, {}))
        if self.review:
            ink = defaultdict(int, ink)
            for child in self.review_nodes:
                for parent in view.graph.parents.get(child, ()):
                    if parent in self.review_nodes:
                        path = self.dependencies.get((parent, child), {})
                        for y, bits in path.items():
                            ink[8, y] |= bits
        for (tone, row), bits in sorted(ink.items()):
            while bits:
                x = (bits & -bits).bit_length() - 1
                grid.strokes[x, row] = (0, tone)
                bits &= bits - 1
        for node, (x, y) in self.cards.items():
            if node in view.picks:
                ink, dot = PURPLE, "◇"
            elif node < 0:
                ink, dot = SKY, "○"
            elif node in view.panel.held:
                ink, dot = DIM, "◌"
            elif view.board.rows[node].get("needs_review"):
                ink, dot = REVIEW, "◆" if node in view.graph.keys else "●"
            elif node in view.graph.keys:
                ink, dot = GOLD, "◆"
            else:
                ink, dot = TEXT, "●"
            if node == view.node:
                ink, dot = BOLD + "\033[48;5;80;38;5;16m", "◉"
            elif node == focus:
                ink, dot = TEAL + BOLD, "◎"
            elif node in self.review_nodes:
                ink = TEAL + BOLD
            elif node in peers:
                ink = BOLD + {6: SKY, 8: TEAL, 9: PEACH}[peers[node]]
            grid.cards[y].append((x, 1, ink + dot))
        return list(grid.render())

    def arrange(self, view, h, w, *, workspace=False):
        columns, gap = self.prepare(view, w, workspace=workspace)
        if self.overview:
            return self.symbols(view, h, w, columns, gap)
        layout = self.layout
        maximum = 22 if self.compact else 76 if workspace else 48
        card = min(maximum, (w + gap) // columns - gap)
        if columns > 1:
            gap = max(gap, min(12, (w - columns * card) // (columns - 1)))
        pitch = card + gap
        rows = min(layout.height, max(1, (h + 1) // (3 if self.compact else 5)))
        n = view.node

        ox, oy = self.pan(n, columns, rows)
        self.column_ids = tuple(range(ox, ox + columns))
        if not self.compact:
            # A short fork can fit even in a 24-row terminal.
            # Only use one-line bodies when the whole graph fits that width.
            extra = min(layout.height, (h + 1) // 4)
            if extra > rows:
                if self.short_width != card:
                    self.short_width = card
                    self.short = all(
                        len(text := self.body(view, node)) <= card - 4
                        and sum(map(width, text)) <= card - 4
                        for node in layout.nodes
                    )
                if self.short:
                    _, oy = self.pan(n, columns, extra)
                    rows = extra
        self.origin = ox, oy
        if workspace and columns == 1 and len(layout.lines[1][ox]) == 1:
            # On a narrow split, give a column's only card all the space.
            oy, rows = layout.pos[n][1], 1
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
            if j in self.bands:
                return self.bands[j]
            # Continue the same row spacing outside the window. The rasterizer
            # clips the path after its bends and arrowheads have been placed.
            offset = (j - oy) * self.row_pitch
            return tuple(y + offset for y in self.bands[oy])

        preview = set()
        if view.panel.editing and view.panel.action == "Edit":
            view.panel.affected(view.number)
            preview = view.panel.preview_set
        for index in self.routes:
            a, b, kind = layout.edges[index]
            i, j = layout.pos[a]
            k, l = layout.pos[b]
            highlight = n in (a, b)
            tone = route_tone(kind, highlight)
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
                via = min(xa, xb) + card + 1 + (layout.lanes[index] + 1) % (gap - 2)
                if not self.compact:
                    shift = {
                        "reference": -1,
                        "dependency": 0,
                        "origin": -1,
                        "component": 1,
                    }[kind]
                    ya += shift
                    yb += min(shift, 0)
                    if arrow and j != l:
                        offset = 1 if j < l else -1
                        ya = max(top + 1, min(bottom - 2, ya + offset))
                        yb = max(dest_top + 1, min(dest_bottom - 2, yb - offset))
                grid.path(
                    [(start, ya), (via, ya), (via, yb), (end, yb)],
                    tone,
                    (right if d > 0 else back) if arrow else None,
                )
            elif i == k:
                side = 1 if i < layout.width - 1 or layout.width == 1 else -1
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
                via = top - 1 if j > l or j == l == layout.height - 1 else bottom
                if rows == layout.height:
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
