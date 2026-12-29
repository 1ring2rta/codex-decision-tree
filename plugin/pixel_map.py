"""Draw the existing dependency layout in pixels, with a movable highlight."""

from collections import defaultdict
from heapq import heappop, heappush
from math import ceil, floor

from raster import Surface, palette


def color(value):
    return tuple(c / 255 for c in bytes.fromhex(value))


PAPER = color("101317")
WIRE = color("556579")
SHORTCUT = color("39495b")
LINEAGE = color("354258")
TEXT = color("cbd6e3")
KEY = color("ffdb88")
REVIEW = color("f8bc60")
PICK = color("b8a3fa")
INCOMING = color("55dfce")
OUTGOING = color("ffa474")
ORIGIN = color("95b9fa")
SELECTED = color("f5fbff")


def map_palette():
    return palette(
        PAPER,
        (
            WIRE,
            SHORTCUT,
            LINEAGE,
            INCOMING,
            OUTGOING,
            ORIGIN,
            TEXT,
            SELECTED,
            REVIEW,
            KEY,
            PICK,
        ),
    )


def tracks(layout):
    """Reserve channels between rows for overlapping intervals, before clipping.

    Prefer a gap near the ends, spreading busy joins over nearby gaps. A
    channel becomes available when the previous route has passed its end.
    """
    spans = sorted(
        (x0, x1, lo, hi, index)
        for index, x0, x1, lo, hi in layout.spans
        if x1 - x0 > 1 and layout.edges[index][2] != "reference"
    )
    busy, free = defaultdict(list), defaultdict(list)
    levels, lanes = defaultdict(int), {}
    for x0, x1, lo, hi, index in spans:
        middle = (lo + hi - 1) / 2
        near = range(max(0, int(middle) - 6), min(layout.height - 1, int(middle) + 7))
        if layout.height == 1:
            near = (-1, 0)
        for row in near:
            while busy[row] and busy[row][0][0] < x0:
                heappush(free[row], heappop(busy[row])[1])
        row = min(near, key=lambda j: (abs(j - middle) + 0.7 * len(busy[j]), j))
        if free[row]:
            channel = heappop(free[row])
        else:
            channel = levels[row]
            levels[row] += 1
        heappush(busy[row], (x1, channel))
        lanes[index] = row, channel
    # Keep a clear strip on both sides of each row for nodes and focus rings.
    return {
        i: row + 0.5 + 0.48 * ((slot + 0.5) / levels[row] - 0.5)
        for i, (row, slot) in lanes.items()
    }


def curve(start, end, dx, lane):
    """Cubic shoulders leave nodes horizontally. Only shortcuts use a lane."""
    x, y = start
    u, v = end
    if x == u:
        bend = dx * (0.65 if y < v else 1.05)
        return start, (x + bend, y, u + bend, v, u, v)
    if lane is None:
        bend = (u - x) * (0.78 if abs(y - v) > 1.5 * dx else 0.52)
        return start, (x + bend, y, u - bend, v, u, v)
    arm = min(abs(u - x) * 0.45, dx * 0.87)
    if u < x:
        arm = -arm
    return (
        start,
        (x + arm * 0.8, y, x + arm * 0.2, lane, x + arm, lane),
        (u - arm, lane),
        (u - arm * 0.2, lane, u - arm * 0.8, v, u, v),
    )


class PixelMap:
    """Cache the expensive part of the drawing for the entire viewport."""

    def __init__(self, canvas, size, geometry, lanes):
        w, h = self.size = size
        cols, rows, x0, y0, dx, dy = geometry
        cw, ch = w / cols, h / rows
        self.cell = cw, ch
        ox, oy = canvas.origin
        layout = canvas.layout
        self.scale = min(cw / 10, ch / 19)
        self.radius = min(self.scale * 4.1, 0.19 * dx * cw, 0.21 * dy * ch)
        self.edges = defaultdict(list)

        def point(node):
            col, row = layout.pos[node]
            return (
                (x0 + 0.5 + (col - ox) * dx) * cw,
                (y0 + 0.5 + (row - oy) * dy) * ch,
            )

        self.points = {n: point(n) for n in canvas.cards}
        with Surface(w, h) as base:
            base.background(PAPER)
            for index in layout.visible_routes(canvas.cards, canvas.viewport, margin=8):
                a, b, kind = layout.edges[index]
                if kind == "reference":
                    continue
                lane = lanes.get(index)
                if lane is not None:
                    lane = (y0 + 0.5 + (lane - oy) * dy) * ch
                pitch = cw * dx
                if layout.pos[a][0] == layout.pos[b][0] == layout.width - 1:
                    # The last column can be flush against the inspector.
                    # Bend cycles inwards even when the user pans away.
                    pitch = -min(pitch, w / 2)
                path = curve(point(a), point(b), pitch, lane)
                lineage = kind != "dependency"
                if index not in layout.folded_routes:
                    ink = LINEAGE if lineage else SHORTCUT if lane is not None else WIRE
                    base.stroke(path, ink, self.scale * 1.25, self.dash(lineage))
                # Even a folded stroke keeps its lane and full focus geometry.
                for node in (a, b):
                    self.edges[node].append((a, b, path, lineage))
        self.base = base.pixels
        self.nodes = None

    def dash(self, lineage):
        if lineage:
            return self.scale * 3, self.scale * 4

    def highlighted(self, view):
        """Keep the ordinary neighbors and trace only actual review dependencies."""
        focus = view.canvas.hover or view.node
        yield from self.edges.get(focus, ())
        nodes = view.canvas.review_trace
        for n in sorted(nodes):
            if n == focus:
                continue
            for edge in self.edges.get(n, ()):
                a, b, _, lineage = edge
                if a == n and b in nodes and b != focus and not lineage:
                    yield edge

    def bounds(self, view):
        """Smallest whole-cell rectangle enclosing the selection and its curves."""
        focus = view.canvas.hover or view.node
        points = [self.points[focus], self.points[view.node]]
        points.extend(
            self.points[n] for n in view.canvas.review_nodes if n in self.points
        )
        for _, _, path, _ in self.highlighted(view):
            for p in path:
                points.extend(zip(p[::2], p[1::2]))
        return self.box(points)

    def box(self, points, step=1):
        """Align horizontal cuts with the client's physical cell boundaries."""
        x, y = zip(*points)
        cw, ch = self.cell
        margin = 2.1 * self.radius + 2 * self.scale
        left = max(0, floor((min(x) - margin) / (cw * step)) * step)
        top = max(0, floor((min(y) - margin) / ch))
        end = min(
            round(self.size[0] / cw), ceil((max(x) + margin) / (cw * step)) * step
        )
        bottom = min(round(self.size[1] / ch), ceil((max(y) + margin) / ch))
        return left, top, end - left, bottom - top

    def render(self, view, *, layer="full", box=None, background=None):
        focus = view.canvas.hover or view.node
        if layer == "base":
            focus = None
        s = self.scale
        accents = {}
        if box is None:
            surface = Surface(*self.size, self.base)
        else:
            left, top, cols, rows = box
            cw, ch = self.cell
            surface = Surface(round(cols * cw), round(rows * ch), background)
        with surface as image:
            if box is not None:
                image.c.translate(image.ctx, -left * cw, -top * ch)
            # A narrow dark border keeps the highlighted path visible at crossings.
            paths = list(self.highlighted(view)) if layer == "full" else ()
            for a, b, path, lineage in paths:
                image.stroke(path, PAPER, 4.7 * s)
            for a, b, path, lineage in paths:
                ink = ORIGIN if lineage else OUTGOING if a == focus else INCOMING
                peer = a if b == focus else b
                if focus in (a, b) and (not lineage or peer not in accents):
                    accents[peer] = ink
                image.stroke(path, ink, 2.25 * s, self.dash(lineage))
            if layer == "full":
                accents.update(dict.fromkeys(view.canvas.review_nodes, INCOMING))

            # The dots cover any crossing wires. Cache them as a transparent
            # layer and repaint only selected nodes and their neighbors.
            cached = layer == "full" and box is None and len(self.points) >= 32
            if cached:
                if self.nodes is None:
                    with Surface(*self.size) as dots:
                        self.draw_nodes(view, dots, None, {})
                    self.nodes = dots
                image.overlay(self.nodes)
            self.draw_nodes(
                view, image, focus, accents, highlights_only=cached or box is not None
            )
        return image

    def draw_nodes(self, view, image, focus, accents, *, highlights_only=False):
        s, r = self.scale, self.radius
        for node, (x, y) in self.points.items():
            active = node == focus
            selected = focus is not None and node == view.node
            if highlights_only and not (active or selected or node in accents):
                continue
            key = node in view.graph.keys
            if node in view.picks:
                ink = PICK
            elif node < 0:
                ink = ORIGIN
            elif node in view.panel.held:
                ink = WIRE
            elif view.board.rows[node].get("needs_review"):
                ink = REVIEW
            else:
                ink = KEY if key else TEXT
            if active or selected or node in accents:
                ring = SELECTED if active else accents.get(node, PICK)
                radius = r * (2.05 if active else 1.65)
                image.dot(x, y, radius + s, PAPER)
                image.dot(x, y, radius, ring)
                image.dot(x, y, radius - 1.65 * s, PAPER)
            else:
                image.dot(x, y, r * 1.45, PAPER, key)
            if focus is not None and node in view.canvas.review_nodes:
                ink = INCOMING
            image.dot(x, y, r * (1.3 if key else 1), SELECTED if active else ink, key)
