"""Add one keyboard-selectable row at the bottom of the stock slash popup."""

import re

from panel import DOWN, UP, ENTER, ESC, RESET, fit

NAME = "/decisions"
# Only inspect cursor positioning and the composer edge. Chat and menu text
# stay under Codex's control. CUP coordinates are one-based.
CURSOR = re.compile(rb"\x1b\[([0-9]+);([0-9]+)H\x1b\[\?25h")
RULE = re.compile(rb"\x1b\[([0-9]+);1H((?:\x1b\[[0-9;]*m)*)(\xe2\x94\x80| )\3{7}")
SELECTED = re.compile(rb"\x1b\[([0-9]+);1H(?:\x1b\[[0-9;]*m)*\xe2\x80\xba /[a-z]")
LINE = "─".encode()


class Completion:
    def __init__(self):
        self.edge = None
        self.column = None
        self.edges = {}
        self.painted = None
        self.reset()

    def reset(self):
        self.hidden = False
        self.index = 0
        self.bottom = None
        self.passed = False
        self.return_to = None

    def observe(self, data, height, active):
        if LINE in data or b"        " in data:
            for match in RULE.finditer(data):
                row = int(match[1])
                if height - 10 <= row < height:
                    self.edges[row] = (match[2], match[3])
        if b"\033[?25h" in data:
            for match in CURSOR.finditer(data):
                row = int(match[1])
                if max(2, height - 9) <= row <= height:
                    self.edge = row - 1
                    self.column = int(match[2])
        if active and self.edge and b"/" in data:
            for match in SELECTED.finditer(data):
                row = int(match[1])
                if row < self.edge and not self.index:
                    # The first selected match tells us how many rows the
                    # native popup has, even after filtering or a resize.
                    self.bottom = self.edge - row - 1
                elif row == self.edge - 1:
                    self.bottom = self.index

    def draw(self, query, cols, refresh=False):
        # The extra row occupies the composer's top rule, directly below
        # the native matches. Restore its original fill when filtering ends.
        target = None
        if self.edge and not self.hidden and query and NAME.startswith(query):
            target = (self.edge, cols, len(query) >= 4)
        if target == self.painted and not (refresh and target):
            return b""
        out = b""
        if self.painted and (not target or self.painted[0] != target[0]):
            row, width, _ = self.painted
            style, fill = self.edges.get(row, (b"", b" "))
            out += f"\033[{row};1H\033[0m".encode() + style + fill * width
        if target:
            row, width, selected = target
            lead = "› " if selected else "  "
            hint = (
                "project graph · Enter" if selected else "review decisions · /dec + Tab"
            )
            text = fit(lead + NAME.ljust(15) + hint, width)
            style = "\033[7;1m" if selected else "\033[36m"
            out += f"\033[{row};1H{RESET}{style}{text}".encode()
        self.painted = target
        return b"\0337" + out + b"\033[0m\0338" if out else b""

    def handle(self, term, key):
        query = term.command
        if not query or not NAME.startswith(query) or term.right:
            self.reset()
            return False
        if key == ESC:
            self.hidden = True
            self.return_to = None
            return len(query) >= 4
        if self.hidden:
            if key.isprintable() or key in ("\x7f", "\b"):
                self.reset()
            return False
        if self.return_to and key in (UP, DOWN):
            # Return to the native selection after visiting the extra row.
            prefix, index, direction = self.return_to
            self.reset()
            count = len(NAME) - len(prefix)
            del term.mask[-count:]
            term.left -= count
            if direction == UP:
                index = 0 if key == DOWN else -1
            elif key == DOWN:
                index += 1
                self.passed = True
            self.index = index
            term.send("\x7f" * count + (DOWN * index if index >= 0 else UP))
            return True
        self.return_to = None
        if len(query) >= 4:
            if key in (UP, DOWN):
                # Only one match. Avoid pulling chat history into the draft.
                return True
            if key == ENTER and query != NAME:
                term.submit_command("")
                return True
            if key == "\t":
                suffix = NAME[len(query) :] or " "
                term.chat(suffix, suffix)
                return True
        elif key in (DOWN, UP):
            if (key == UP and self.index == 0) or (
                key == DOWN and not self.passed and self.index == self.bottom
            ):
                self.return_to = (query, self.index, key)
                suffix = NAME[len(query) :]
                term.chat(suffix, suffix)
                return True
            self.index += 1 if key == DOWN else -1
        else:
            self.reset()
        return False
