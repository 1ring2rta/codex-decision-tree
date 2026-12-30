"""Cell-based project canvas with stable dependency columns."""

from collections import defaultdict
from bisect import bisect_left
from dataclasses import dataclass
from functools import cached_property
from itertools import islice

from components import label
from context_selector import dependency_order
from panel import BOLD, DIM, RESET, REVIEW, cell_width, fit, names, prose

TEAL = "\033[38;5;80m"
CURSOR = "\033[1;48;5;80;38;5;16m"
GOLD = "\033[1;38;5;222m"
PURPLE = "\033[38;5;147m"
TEXT = "\033[38;5;252m"
BG = "\033[48;5;235m"
SELECTED = BG + "\033[1;38;5;159m"
SKY = "\033[38;5;111m"
PEACH = "\033[38;5;215m"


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
    if cell_width(last) >= cols:
        last = fit(last, cols - 1).rstrip().rstrip("…")
    return [*lines[: limit - 1], last + "…"]


def card_lines(
    node,
    symbol,
    status,
    caption,
    text,
    cols,
    height,
    wrapped,
    impact,
    parents=(),
    origins=(),
):
    """Keep the generated source legend separate from arbitrary card text."""
    name = f"{symbol} {label(node)}"
    if height < 3 or cols < 12:
        if height == 1 or cols < 3:
            head = fit(name + " " + (caption or text), cols)
            return (head, head), (), ""
        head = fit(name, cols - 2) + (status or " ")
        return (" " + head, "▸" + head), (fit(caption or text, cols),), ""

    prefix = fit(name, cols - 5).rstrip()
    tail = f" {status} " if status else " "
    caption_width = cell_width(caption)
    room = cols - len(prefix) - 2 - len(tail)
    if room < caption_width <= cols - 4 and len(wrapped) < height - 2:
        wrapped = [caption, *wrapped]
        caption = ""
    head = prefix + " " + fit(caption, room) + tail
    lines = []
    rows = excerpt(wrapped, cols - 4, height - 2)
    spare = min(2, height - 2 - len(rows))
    if spare and impact:
        rows = rows + excerpt(impact, cols - 4, spare)
    for i in range(height - 2):
        value = rows[i] if i < len(rows) else ""
        lines.append("\033[90m│ " + RESET + fit(value, cols - 4) + "  ")
    # Explicit source IDs also work when a prerequisite is off screen.
    legend = ""
    sources = parents or origins
    if sources and cols >= 16:
        source = "From" if parents else "Derived from" if cols >= 22 else "Via"
        text = source + " " + names(sources, cols - len(source) - 7)
        if len(text) <= cols - 6:
            legend = text
    lines.append(DIM + "╰ " + legend.ljust(cols - 2))
    return ("╭" + head, "┏" + head), lines, legend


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
                if graph.reference_only(n, p):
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
        for index, (a, b, _) in enumerate(self.edges):
            self.routes[a].append(index)
            self.routes[b].append(index)

    @cached_property
    def spans(self):
        """Only the pixel renderer needs to route edges past off-screen nodes."""
        spans = []
        for index, (a, b, _) in enumerate(self.edges):
            (i, j), (k, l) = self.pos[a], self.pos[b]
            # A long or diagonal route can cross a window that contains
            # neither endpoint. Ordinary linear steps need no extra index.
            if j != l or abs(i - k) > 1:
                spans.append((index, min(i, k), max(i, k), min(j, l), max(j, l)))
        return spans

    @cached_property
    def folded_routes(self):
        """Omit redundant long strokes from a crowded pixel background only."""
        # Two overlapping routes per gap still leave room for a highlighted path.
        load = sum(
            end - start
            for i, start, end, _, _ in self.spans
            if end - start > 1 and self.edges[i][2] != "reference"
        )
        if load <= 2 * (self.width - 1) * max(1, self.height - 1):
            return frozenset()

        # Follow strictly forward edges. Cycles and same-column notes keep
        # their original strokes and cannot justify removing each other.
        outgoing = defaultdict(list)
        targets = {}
        for i, (a, b, kind) in enumerate(self.edges):
            x = self.pos[b][0]
            if x > self.pos[a][0] and kind != "reference":
                outgoing[a].append((x, i, b, kind))
                if x > self.pos[a][0] + 1:
                    targets[b] = None
        order = sorted(self.nodes, key=self.pos.get, reverse=True)
        for edges in outgoing.values():
            edges.sort()
        folded = set()
        # Limit temporary reachability masks on very large histories.
        remaining = iter(targets)
        while bits := {n: 1 << i for i, n in enumerate(islice(remaining, 1024))}:
            reach = {}
            for a in order:
                paths = deps = 0
                # Nearer destinations can supply a route to more distant ones.
                for x, i, b, kind in outgoing.get(a, ()):
                    via = deps if kind == "dependency" else paths
                    if x > self.pos[a][0] + 1 and via & bits.get(b, 0):
                        folded.add(i)
                    forward, causal = reach[b]
                    paths |= forward
                    if kind == "dependency":
                        deps |= causal
                bit = bits.get(a, 0)
                reach[a] = paths | bit, deps | bit
        return frozenset(folded)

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

    def nearby(self, axis, line, at):
        """Return the candidates on either side of a gap in a sorted line."""
        points = self.lines[axis].get(line, ())
        i = bisect_left(points, (at,))
        return points[max(0, i - 1) : i + 1]

    def nearest(self, column, y):
        return min(self.nearby(1, column, y), key=lambda p: abs(p[0] - y))[1]

    def connect(self, a, b, kind):
        self.edges.append((a, b, kind))

    def move(self, n, axis, sign):
        coords = self.pos[n]
        x, y = coords[axis], coords[1 - axis]
        limit = self.height if axis else self.width
        if not 0 <= x + sign < limit:
            return n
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
        # A more distant line cannot improve a closer match, even with
        # zero lateral distance. Include ties so the lower ID still wins.
        best = (float("inf"), n)
        for line in range(x + sign, limit if sign > 0 else -1, sign):
            delta = abs(line - x)
            if delta > best[0]:
                break
            for side, other in self.nearby(1 - axis, line, y):
                best = min(best, (delta + 2 * abs(side - y), other))
        return best[1]


def render_rows(cards, width, height):
    """Paint only visible nodes. The terminal never has to approximate curves."""
    for y in range(height):
        line = []
        x = 0
        for start, size, text in sorted(cards[y]):
            line.extend((" " * (start - x), text, RESET))
            x = start + size
        line.append(" " * (width - x))
        yield "".join(line)


class Canvas:
    def __init__(self):
        self.token = None
        self.origin = (0, 0)
        self.overview = False
        self.pixels = False
        self.display = "No inline image support detected."
        self.protocol = None
        self.can_passthrough = False
        self.tmux_images = False
        self.retry_images = False
        self.geometry = None
        self.review_key = self.review = None
        self.review_nodes = self.review_trace = frozenset()
        self.points = {}
        self.hover = None
        self.offset = 0
        self.measure_key = None
        self.viewport = None
        self.other_view = None

    @property
    def map_mode(self):
        return "Pixel map" if self.pixels else "Nodes only"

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
            if view.answer_notice(node):
                return item["text"]
            return item["answer"] or item["text"]
        return view.panel.card_text(node)

    def measure(self, view, viewport, h, card, limit=5):
        """Share spare height among the longest rows, never just the active card."""
        _, oy, columns, rows = viewport
        shape = self.token, h, card, limit, columns, rows, view.board.input_version
        key = shape, viewport
        if key == self.measure_key:
            return
        # Reuse only the overlap of two equal-sized views on the same graph.
        # Dropping a card also drops its wrapping and highlight variants.
        previous = (
            self.cards if self.measure_key and self.measure_key[0] == shape else {}
        )
        # On a scrolling surface the height of a row cannot depend on
        # which prose happens to be visible at the moment.
        scrolling = columns < self.layout.width or rows < self.layout.height
        preferred = limit + 2 if scrolling else 4
        minimum = min((h + 1) // rows - 1, preferred)
        heights = dict.fromkeys(range(oy, oy + rows), minimum)
        desired = heights.copy()
        self.cards = {}
        consequences = heights.copy()
        for node in self.layout.visible(self.column_ids, oy, rows):
            if node in previous:
                self.cards[node] = previous[node]
                continue
            i, j = self.layout.pos[node]
            text = self.body(view, node)
            lines = preview(text, max(2, card - 4), limit)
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
            self.cards[node] = i, j, text, lines, impact, {}
            if lines and not scrolling:
                title = (
                    view.board.rows[node]["value"].get("title", "")
                    if node > 0 and node not in view.panel.held
                    else ""
                )
                extra = card - len(label(node)) - 7 < cell_width(title) <= card - 4
                desired[j] = max(desired[j], 2 + min(limit, len(lines) + extra))
                consequences[j] = max(
                    consequences[j], 2 + min(limit, len(lines) + min(2, len(impact)))
                )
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
        self.measure_key = key

    def card_bounds(self, i, j, height, target):
        """Extend edge cards into empty space without moving another card."""
        top, _, bottom = self.bands[j]
        extra = target - (bottom - top)
        if extra <= 0:
            return top, bottom
        column = self.layout.lines[1][i]
        above = top if column[0][0] == j else 0
        below = height - bottom if column[-1][0] == j else 0
        extra = min(extra, above + below)
        up = min(above, max(extra - below, extra // 2))
        return top - up, bottom + extra - up

    def prepare(self, view, w, *, workspace=False):
        token = self.layout_key(view)
        if token != self.token:
            self.layout = Layout(view.graph, view.parts.items)
            self.token = token
            self.hover = None
            self.short_width = None
        if self.overview:
            # Probing, displaying and leaving a pixel map share mouse targets.
            span = max(0, w - 3)
            count = self.layout.width
            if count > 1 and span >= (count - 1) * 1.65:
                return count, min(10, span / (count - 1))
            return min(count, 1 + span // 2), 2
        # Keep several branches side by side, spending spare room on the
        # choice itself. Column widths stay independent of focus.
        gap = 6
        minimum = 23 if w < 93 else 27
        if workspace:
            # Give each choice about 30 cells of prose. Keep two endpoints
            # together on narrower terminals where a single hop still fits.
            minimum = 29 if w >= 64 else 24
        columns = max(1, (w + gap) // (minimum + gap))
        layout = self.layout
        columns = min(columns, layout.width)
        # Spend some of the gap on showing the complete path.
        if layout.width == columns + 1:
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

    def review_scope(self, view):
        """Preview only the unambiguous action offered for this selection."""
        action = view.selected_review if self.hover in (None, view.node) else None
        key = view.graph, action
        if key == self.review_key:
            return
        self.review_key = key
        self.review = action.path if action else None
        self.review_nodes = self.review_trace = frozenset()
        if path := self.review:
            # A confirmed edit can anchor the visible path without
            # increasing the action's pending count.
            self.review_nodes = frozenset((*path.nodes, path.source))
            # Draw through settled intermediate choices without marking
            # them for review. A transferred review may have no edge back
            # to the original edit. Never invent that connection.
            selected = set(dependency_order(view.graph.parents, path.targets))
            trace = selected.intersection(self.review_nodes)
            queue = list(trace)
            while queue:
                for child in view.graph.children.get(queue.pop(), ()):
                    if child in selected and child not in trace:
                        trace.add(child)
                        queue.append(child)
            self.review_trace = frozenset(trace)

    def symbols(self, view, h, w, columns, dx):
        layout = self.layout
        rows = min(h, layout.height)
        ox, oy = self.origin = self.pan(view.node, columns, rows)
        dy = max(1, min(5, (h - 1) / max(1, rows - 1)))
        x0 = (w - 1 - (columns - 1) * dx) / 2
        y0 = (h - 1 - (rows - 1) * dy) / 2
        if self.pixels:
            self.geometry = w, h, x0, y0, dx, dy
        viewport = (ox, oy, columns, rows)
        key = self.token, viewport, h, w
        if self.measure_key != key:
            self.hover = None
            self.viewport = viewport
            self.column_ids = tuple(range(ox, ox + columns))

            def point(node):
                x, y = layout.pos[node]
                return int(x0 + 0.5 + (x - ox) * dx), int(y0 + 0.5 + (y - oy) * dy)

            self.cards = {
                n: point(n) for n in layout.visible(self.column_ids, oy, rows)
            }
            self.points = {p: n for n, p in self.cards.items()}
            self.measure_key = key
        self.review_scope(view)
        if self.pixels:
            return [" " * w] * h
        focus = self.hover or view.node
        grid = defaultdict(list)
        peers = {}
        for index in layout.routes[focus]:
            a, b, kind = layout.edges[index]
            other = b if focus == a else a
            if kind == "dependency":
                peers[other] = TEAL if focus == b else PEACH
            else:
                peers.setdefault(other, PURPLE if kind == "reference" else SKY)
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
                ink, dot = CURSOR, "◉"
            elif node == focus:
                ink, dot = TEAL + BOLD, "◎"
            elif node in self.review_nodes:
                ink = TEAL + BOLD
            elif node in peers:
                ink = BOLD + peers[node]
            grid[y].append((x, 1, ink + dot))
        return list(render_rows(grid, w, h))

    def arrange(self, view, h, w, *, workspace=False):
        columns, gap = self.prepare(view, w, workspace=workspace)
        if self.overview:
            return self.symbols(view, h, w, columns, gap)
        layout = self.layout
        maximum = 76 if workspace else 48
        card = min(maximum, (w + gap) // columns - gap)
        if columns > 1:
            gap = max(gap, min(12, (w - columns * card) // (columns - 1)))
        pitch = card + gap
        rows = min(layout.height, max(1, (h + 1) // 5))
        n = view.node

        ox, oy = self.pan(n, columns, rows)
        self.column_ids = tuple(range(ox, ox + columns))
        # A short fork can fit even in a 24-row terminal.
        # Only use one-line bodies when the whole graph fits that width.
        extra = min(layout.height, (h + 1) // 4)
        if extra > rows:
            key = card, view.board.input_version
            if self.short_width != key:
                self.short_width = key
                self.short = all(
                    len(text := self.body(view, node)) <= card - 4
                    and cell_width(text) <= card - 4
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
            # Keep a lone card near the title.
            x0 = min(3, x0) if workspace else 0
        self.viewport = (ox, oy, columns, rows)
        self.measure(view, self.viewport, h, card, 8 if workspace else 5)
        grid = defaultdict(list)

        def left(i):
            return (i - ox) * pitch + x0

        preview = set()
        if view.panel.editing and view.panel.action == "Edit":
            view.panel.affected(view.number)
            preview = view.panel.preview_set
        for node, (i, j, text, wrapped, impact, painted) in self.cards.items():
            if workspace:
                target = 2 + min(8, len(wrapped) + min(2, len(impact)))
                top, bottom = self.card_bounds(i, j, h, target)
            else:
                top, _, bottom = self.bands[j]
            active = n == node
            key = node in view.graph.keys
            if node < 0:
                item = view.parts.items[node]
                notice = view.answer_notice(node)
                caption = notice or (item["text"] if item["answer"] else "")
                symbol = "+" if item["state"] == "local" else "↳"
                status = {
                    "failed": "!",
                    "done": "✓",
                    "sent": "…",
                    "interrupted": "!",
                    "unverified": "!",
                    "reverted": "↶",
                }.get(item["state"], "")
                if notice and item["state"] == "done":
                    status = "!"
                shade = REVIEW if notice else SKY
            else:
                row = view.board.rows[node]
                value = row["value"]
                caption = value.get("title", "")
                if not caption or caption == text:
                    caption = value["group"][-1] if value["group"] else ""
                symbol = "★" if key else "◇"
                status = view.panel.card_status(node, pending="")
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
            style = symbol, status, bottom - top
            if style not in painted:
                painted[style] = card_lines(
                    node,
                    symbol,
                    status,
                    caption,
                    text,
                    card,
                    bottom - top,
                    wrapped,
                    impact,
                    view.graph.parents.get(node, ()),
                    view.graph.origins.get(node, ()),
                )
            heads, body, legend = painted[style]
            x = left(i)
            grid[top].append((x, card, (CURSOR if active else shade) + heads[active]))
            if workspace and view.panel.focus:
                y = top + self.offset
                if legend:
                    view.addresses(x + 2, y + len(body), legend)
                view.hits.append((x, x + card, y, y + 1 + len(body), node))
            for y, line in enumerate(body, top + 1):
                grid[y].append((x, card, line))
        return list(render_rows(grid, w, h))
