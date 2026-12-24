"""Terminal-independent panel model. Navigation keys never pass through to Codex."""

import unicodedata
from board import STAGES
from bridge import ERRORS

ESC, ENTER, UP, DOWN, RIGHT, LEFT = "\033", "\r", "\033[A", "\033[B", "\033[C", "\033[D"
HOME, END, DELETE = "\033[H", "\033[F", "\033[3~"
RESET = "\033[0m"
ACCENT, DIM, BOLD, ACTIVE = "\033[1;36m", "\033[90m", "\033[1m", "\033[30;46m"


def width(ch):
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in "WF" else 1


def wrap(text, limit):
    line, used = "", 0
    for ch in text:
        if unicodedata.category(ch).startswith("C"):
            continue
        size = width(ch)
        if used + size > limit:
            yield line
            line, used = "", 0
        line += ch
        used += size
    yield line


def fit(text, limit):
    line = next(wrap(text, limit))
    if len(line) < len(text):
        line = next(wrap(line, limit - 1)) + "…"
    return line + " " * max(0, limit - sum(map(width, line)))


class Panel:
    def __init__(self, repaint):
        self.repaint = repaint
        self.bridge = None
        self.select(None)

    def select(self, board):
        self.board = board
        self.visible = bool(board and board.enabled)
        self.focus = self.history = False
        self.index = self.scroll = 0
        self.opened = set()
        self.cache_key = None
        self.editing = None
        self.message = ""
        self.text = ""
        self.repaint()

    def notice(self, text):
        self.message = text
        self.repaint()

    def command(self, arg):
        try:
            if self.board is None:
                return self.notice("Waiting for Main. Try again.")
            if arg in ("on", "off"):
                if arg == "on" and not self.bridge.experimental:
                    return self.notice("CLI lacks the required App Server API")
                self.board.toggle(arg == "on")
                self.select(self.board)
                if arg == "off":
                    self.notice("Decisions disabled")
            else:
                self.board.refresh()
                self.visible = self.focus = True
                self.notice("")
        except ERRORS:
            self.notice("Cannot open decisions")

    def tree(self):
        key = self.board.seq, self.history, frozenset(self.opened)
        if self.cache_key != key:
            self.cached_rows = self.build_tree()
            self.cache_key = key
        self.index = max(0, min(self.index, len(self.cached_rows) - 1))
        return self.cached_rows

    def build_tree(self):
        root = {}
        for key, row in sorted(self.board.rows.items()):
            if row["aligned"] != self.history:
                continue
            node = root
            for part in row["value"]["group"]:
                node = node.setdefault(part, {})
            node[key] = row

        def descend(node, path):
            indent = "  " * min(5, len(path))
            for key, value in node.items():
                if isinstance(key, str):
                    child = (*path, key)
                    expanded = child in self.opened
                    yield child, indent + ("▾ " if expanded else "▸ ") + key
                    if expanded:
                        yield from descend(value, child)
                else:
                    yield key, f"{indent}D{key:02} " + value["value"]["decision"]

        rows = list(descend(root, ()))
        aligned = sum(r["aligned"] for r in self.board.rows.values())
        if self.history or aligned:
            rows.append(
                (
                    None,
                    "↩ Back to pending" if self.history else f"✓ Accepted  {aligned}",
                )
            )
        self.count = aligned if self.history else len(self.board.rows) - aligned
        return rows

    def editor(self, key):
        if key == ESC:
            self.editing = None
            self.text = ""
        elif key == ENTER:
            self.bridge.correct(self.editing, self.text)
            self.editing = None
            self.text = ""
            self.message = "Sent · awaiting Main"
        elif key in (HOME, "\x01"):
            self.pos = 0
        elif key in (END, "\x05"):
            self.pos = len(self.text)
        elif key == LEFT:
            self.pos = max(0, self.pos - 1)
        elif key == RIGHT:
            self.pos = min(len(self.text), self.pos + 1)
        elif key in ("\x7f", "\x08") and self.pos:
            self.text = self.text[: self.pos - 1] + self.text[self.pos :]
            self.pos -= 1
        elif key == DELETE:
            self.text = self.text[: self.pos] + self.text[self.pos + 1 :]
        elif key == "\x15":
            self.text = self.text[self.pos :]
            self.pos = 0
        elif key.isprintable() and len(key) + len(self.text) <= 1200:
            self.text = self.text[: self.pos] + key + self.text[self.pos :]
            self.pos += len(key)

    def key(self, key):
        self.message = ""
        try:
            if self.editing:
                self.editor(key)
            elif key in (LEFT, ESC):
                self.focus = False
                if key == ESC:
                    self.visible = False
            elif key in (UP, DOWN, HOME, END):
                rows = self.tree()
                if key in (HOME, END):
                    self.index = 0 if key == HOME else max(0, len(rows) - 1)
                else:
                    self.index = min(
                        max(0, len(rows) - 1),
                        max(0, self.index + (1 if key == DOWN else -1)),
                    )
            elif key in ("\033[5~", "\033[6~"):
                self.scroll = max(0, self.scroll + (4 if key == "\033[6~" else -4))
            elif key in (ENTER, " ") and (rows := self.tree()):
                target = rows[self.index][0]
                if isinstance(target, tuple):
                    if key == ENTER:
                        self.opened.symmetric_difference_update([target])
                elif target is None:
                    if key == ENTER:
                        self.history = not self.history
                        self.index = 0
                elif self.board.enabled:
                    row = self.board.rows[target]
                    if key == " " or self.history:
                        self.board.change(row, aligned=not row["aligned"])
                        self.message = "Restored" if self.history else "Accepted"
                        if self.history and not any(
                            r["aligned"] for r in self.board.rows.values()
                        ):
                            self.history = False
                            self.index = 0
                    else:
                        self.editing = row
                        self.text, self.pos = "", 0
            if key not in ("\033[5~", "\033[6~"):
                self.scroll = 0
        except ValueError as exc:
            self.message = str(exc)
        except ERRORS:
            self.message = "Could not update this decision"
        self.repaint()

    def render(self, height, cols):
        board = self.board
        enabled = board.enabled
        rows = self.tree()
        count = self.count
        title = "Accepted" if self.history else "Pending"
        state = "ON" if enabled else "OFF · read-only"
        top = [
            (ACCENT if self.focus else BOLD, "Decisions   " + state),
            (DIM, f"{title} · {count}"),
        ]
        if self.editing:
            help_text = "Enter send · Esc cancel"
        elif self.focus:
            help_text = (
                ("Enter restore" if self.history else "Enter open/edit · Space accept")
                if enabled
                else "Enter expand · read-only"
            )
        else:
            help_text = "→ Focus sidebar"
        bottom = [
            (ACCENT, help_text),
            (
                DIM,
                (
                    "← Chat · Esc hide"
                    if self.focus
                    else "/decisions off to stop tracking"
                ),
            ),
        ]
        if self.message:
            bottom.insert(0, (BOLD, self.message))
        content = []
        cursor = 0
        if not count:
            content.append(
                (DIM, "No decisions yet" if enabled else "/decisions on to start")
            )
        offset = max(0, self.index - height)
        for i, (target, label) in enumerate(rows[offset : self.index + height], offset):
            selected = self.index == i
            if selected:
                cursor = len(content)
            if selected and self.editing:
                quote = (
                    f"> D{self.editing['id']:02} " + self.editing["value"]["decision"]
                )
                content.extend((BOLD, s) for s in wrap(quote, cols))
            else:
                content.append(
                    (
                        ACTIVE if selected and self.focus else "",
                        ("› " if selected else "  ") + label,
                    )
                )
            if selected and isinstance(target, int):
                row = self.editing or board.rows[target]
                value = row["value"]
                if self.editing:
                    bottom[-1] = (DIM, "Sends a user message to Main")
                    before = "[Suggestion] " + self.text[: self.pos]
                    cursor = len(content) + len(list(wrap(before + "▏", cols))) - 1
                    content.extend(
                        ("", s)
                        for s in wrap(before + "▏" + self.text[self.pos :], cols)
                    )
                else:
                    content.append(
                        (
                            ACCENT,
                            (
                                "Awaiting Main"
                                if row["correction"]
                                else STAGES[value["stage"]]
                            ),
                        )
                    )
                    for prefix, field in (
                        ("Choice", "decision"),
                        ("Reason", "reason"),
                        ("Impact", "impact"),
                        ("Suggestion", None),
                    ):
                        text = value[field] if field else row["correction"]
                        if text and (
                            field != "decision"
                            or len(list(wrap("  " + label, cols))) > 1
                        ):
                            content.extend(
                                ("", s) for s in wrap(prefix + "  " + text, cols)
                            )
        room = max(1, height - len(top) - len(bottom))
        start = min(
            max(0, cursor + self.scroll - (room - 1 if self.editing else 2)),
            max(0, len(content) - room),
        )
        body = content[start : start + room]
        lines = top + body + [("", "")] * max(0, room - len(body)) + bottom
        return [style + fit(s, cols) + RESET for style, s in lines[:height]]
