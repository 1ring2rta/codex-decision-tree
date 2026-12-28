"""Explain inline rendering and request a live map in this terminal."""

import os

from components import label
from graphics import explain_display
from impact import Page
from keys import ENTER, ESC
from panel import ACCENT, BOLD, DIM


class MapView(Page):
    def __init__(self, view):
        self.canvas = view.canvas
        self.display = explain_display(self.canvas.display)
        self.active = self.canvas.protocol is not None
        self.tmux = self.canvas.can_passthrough
        self.transient = self.canvas.protocol == "tmux"
        super().__init__("Pixel map   " + label(view.node))

    def content(self, ui):
        heading, *details = self.display.splitlines()
        yield BOLD, heading
        for text in details:
            yield DIM, text
        if self.active:
            yield ACCENT, "Move with the arrow keys or hover to trace a connection."
            if self.transient:
                yield DIM, "Leaving the graph restores this pane’s passthrough setting."
            return
        if self.tmux:
            yield ACCENT, "Live map in VS Code"
            yield DIM, "Enable terminal.integrated.enableImages. Use one terminal and one tmux pane."
            yield DIM, "While the map has focus, all programs in this pane can use passthrough."
            yield DIM, "If you still see only nodes, reattach from a new VS Code terminal."
        elif os.environ.get("TERM_PROGRAM") == "vscode":
            yield DIM, "Enable terminal graphics acceleration and open a new terminal."

    def footer(self, ui, cols):
        if self.transient:
            return "Enter Nodes only   Esc back"
        if self.tmux and not self.active:
            return (
                "Enter Try live map   Esc back"
                if self.canvas.tmux_images
                else "Enter Allow live map   Esc back"
            )
        return "Esc back"

    def key(self, ui, key):
        if key in (ESC, "\x03"):
            ui.dialog = None
        elif key != ENTER:
            self.move(key)
        elif ui.project and ui.project.canvas is self.canvas:
            if self.tmux and (self.transient or not self.active):
                self.canvas.tmux_images = not self.transient
                self.canvas.retry_images = True
            ui.dialog = None
