"""Add one keyboard-selectable row at the bottom of the stock slash popup."""

import re

from panel import DOWN, UP, ENTER, ESC, RESET, fit

NAME = "/decisions"
FOCUS = "/decision"
# Only inspect cursor positioning and the composer edge. Chat and menu text
# stay under Codex's control. CUP coordinates are one-based.
POSITION = rb"\x1b\[([0-9]+);([0-9]+)H"
CURSOR = re.compile(POSITION + rb"\x1b\[\?25h")
RULE = re.compile(rb"\x1b\[([0-9]+);1H((?:\x1b\[[0-9;]*m)*)(\xe2\x94\x80| )\3{7}")
PARTIAL = re.compile(POSITION + rb"(?:\x1b\[[0-9;]*m)*(?:\xe2\x94\x80| ){0,7}\Z")
SELECTED = re.compile(rb"\x1b\[([0-9]+);1H(?:\x1b\[[0-9;]*m)*\xe2\x80\xba /[a-z]")
LINE = "─".encode()
PROMPT_CONTROL = re.compile(rb"\x1b\[(?:([0-9]+);([13])H|([0-9;]*)m|\?25h)")
PROMPTS = ("›".encode(), "»".encode())


class Completion:
    def __init__(self, *, workspace=False):
        self.primary = FOCUS if workspace else NAME
        self.edge = None
        self.column = None
        self.edges = {}
        self.prefix = b""
        self.painted = None
        self.reset()

    def reset(self):
        self.hidden = False
        self.index = 0
        self.bottom = None
        self.passed = False
        self.return_to = None
        self.reset_prompt()

    def reset_prompt(self):
        self.location = self.dim_row = None
        self.dim = False

    def prompt_cells(self, data, start, end):
        """Keep only the coordinates and style of a possible placeholder."""
        if not self.location or start == end:
            return
        row, column = self.location
        self.location = None
        # An inline redraw starts at the prompt glyph. Incremental updates
        # usually move straight to column 3. SGR changes can split the two.
        if column == 1:
            for glyph in PROMPTS:
                if data.startswith(glyph, start, end):
                    start += len(glyph)
                    column = 2
                    break
            else:
                return
        if column == 2 and start < end:
            if data[start] != 32:
                return
            start += 1
            column = 3
        if start == end:
            self.location = row, column
        elif column == 3 and data[start] >= 32:
            if self.dim:
                self.dim_row = row
            elif self.dim_row == row:
                self.dim_row = None

    def empty_prompt(self, data):
        """Require both dim text and the editor cursor at its start."""
        # Tab can leave the previous row dim. A placeholder can also arrive
        # several PTY reads before the visible cursor. Home alone is ambiguous.
        start = 0
        empty = False
        for match in PROMPT_CONTROL.finditer(data):
            self.prompt_cells(data, start, match.start())
            start = match.end()
            if match[1]:
                self.location = int(match[1]), int(match[2])
            elif match[3] is not None:
                if match[3] == b"2":
                    self.dim = True
                elif match[3] in (b"22", b"0", b""):
                    self.dim = False
            else:
                empty = self.location == (self.dim_row, 3)
                self.reset_prompt()
        self.prompt_cells(data, start, len(data))
        return empty

    def observe(self, data, height, active, *, inline=False):
        # A PTY read can stop between the position, color, fill and cursor.
        # Retain only an unfinished cursor or rule, never the transcript.
        data = self.prefix + data
        self.prefix = b""
        if data.endswith((b"H", b"m", b" ", LINE)):
            tail = PARTIAL.search(data, max(0, len(data) - 96))
            if tail:
                self.prefix = tail[0]
        # In inline mode the prompt follows the transcript, which may occupy
        # just a few lines even when the child PTY is tall.
        first = 2 if inline else max(2, height - 9)
        column = None
        if b";1H" in data:
            for match in RULE.finditer(data):
                row = int(match[1])
                if first - 1 <= row < height:
                    self.edges[row] = (match[2], match[3])
        if b"\033[?25h" in data:
            for match in CURSOR.finditer(data):
                row = int(match[1])
                if first <= row <= height:
                    self.edge = row - 1
                    self.column = column = int(match[2])
        if active and self.edge and b"/" in data:
            for match in SELECTED.finditer(data):
                row = int(match[1])
                if row < self.edge and not self.index:
                    # The first selected match tells us how many rows the
                    # native popup has, even after filtering or a resize.
                    self.bottom = self.edge - row - 1
                elif row == self.edge - 1:
                    self.bottom = self.index
        return column

    def draw(self, query, cols, refresh=False):
        # The extra row occupies the composer's top rule, directly below
        # the native matches. Restore its original fill when filtering ends.
        target = None
        if self.edge and not self.hidden and query and NAME.startswith(query):
            name = NAME if query == NAME else self.primary
            target = (self.edge, cols, len(query) >= 4, name)
        if target == self.painted and not (refresh and target):
            return b""
        out = b""
        if self.painted and (not target or self.painted[0] != target[0]):
            row, width = self.painted[:2]
            style, fill = self.edges.get(row, (b"", b" "))
            out += f"\033[{row};1H\033[0m".encode() + style + fill * width
        if target:
            row, width, selected, name = target
            lead = "› " if selected else "  "
            if name == FOCUS:
                hint = "focus graph · Enter" if selected else "focus graph · /dec + Tab"
            else:
                hint = (
                    "project graph · Enter"
                    if selected
                    else "review decisions · /dec + Tab"
                )
            text = fit(lead + name.ljust(15) + hint, width)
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
            count = len(query) - len(prefix)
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
            if key == ENTER and query not in (NAME, FOCUS):
                term.submit_command("")
                return True
            if key == "\t":
                suffix = self.primary[len(query) :] or " "
                term.chat(suffix, suffix)
                return True
        elif key in (DOWN, UP):
            if (key == UP and self.index == 0) or (
                key == DOWN and not self.passed and self.index == self.bottom
            ):
                self.return_to = (query, self.index, key)
                suffix = self.primary[len(query) :]
                term.chat(suffix, suffix)
                return True
            self.index += 1 if key == DOWN else -1
        else:
            self.reset()
        return False
