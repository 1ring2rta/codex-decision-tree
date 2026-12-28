"""Explain the active display and export a text-free snapshot on request."""

from copy import copy
from math import sqrt
from pathlib import Path
from tempfile import NamedTemporaryFile

from components import label, plain
from graphics import explain_display
from impact import Page
from keys import ENTER, ESC
from panel import ACCENT, BOLD, DIM
from pixel_map import PixelMap, tracks


def full_map(view):
    """Use the live layout and selection without moving the viewport or hover."""
    snapshot = copy(view)
    canvas = snapshot.canvas = copy(view.canvas)
    layout = canvas.layout
    canvas.origin = (0, 0)
    canvas.viewport = (0, 0, layout.width, layout.height)
    canvas.cards = layout.pos
    canvas.hover = canvas.review_key = None
    canvas.review_scope(snapshot)
    # Keep a margin for the selection ring, cycles and long curves. Fit
    # the entire map inside the same surface budget as the live renderer.
    cols, rows = 3 * layout.width + 3, 4 * layout.height + 4
    width, height = cols * 14, rows * 28
    scale = min(1, 8192 / width, 4096 / height, sqrt(4000000 / (width * height)))
    size = max(1, int(width * scale)), max(1, int(height * scale))
    geometry = cols, rows, 2.5, 3.5, 3, 4
    scene = PixelMap(canvas, size, geometry, tracks(layout))
    return scene.render(snapshot).png()


class MapView(Page):
    def __init__(self, view):
        self.node = view.node
        self.version = view.canvas.layout_key(view)
        self.display = explain_display(view.canvas.display)
        self.file = None
        super().__init__("Pixel map   " + label(self.node))

    def content(self, ui):
        if self.file:
            yield ACCENT, "PNG saved on the CLI host"
            yield BOLD, plain(str(self.file))
            yield DIM, "Open the file in your editor or image viewer."
            return
        heading, *details = self.display.splitlines()
        yield BOLD, heading
        for text in details:
            yield DIM, text
        yield ACCENT, f"Save the whole map with {label(self.node)} selected"
        yield DIM, "Includes nodes and connections outside the viewport. No decision text or chat."
        yield DIM, "The PNG stays in this thread’s local directory."

    def footer(self, ui, cols):
        return "Esc back" if self.file else "Enter Save PNG   Esc back"

    def key(self, ui, key):
        if key in (ESC, "\x03"):
            ui.dialog = None
        elif key != ENTER:
            self.move(key)
        elif not self.file:
            view = ui.project
            ui.board.refresh()
            view.sync()
            if (
                not ui.board.enabled
                or view.node != self.node
                or view.canvas.layout_key(view) != self.version
                or view.canvas.token != self.version
            ):
                raise ValueError("Map changed. Reopen Pixel map.")
            try:
                data = full_map(view)
            except (
                OSError,
                AttributeError,
                ImportError,
                ValueError,
                MemoryError,
            ) as exc:
                raise ValueError(
                    "Cannot draw PNG. Check libcairo.so.2 on the CLI host."
                ) from exc
            output = None
            try:
                with NamedTemporaryFile(
                    dir=ui.board.path,
                    prefix=f"map-{label(self.node)}-",
                    suffix=".png",
                    delete=False,
                ) as out:
                    output = Path(out.name)
                    out.write(data)
            except OSError as exc:
                if output:
                    output.unlink(missing_ok=True)
                raise ValueError(
                    "Could not save PNG in this thread’s directory."
                ) from exc
            self.file = output
            self.top = 0
