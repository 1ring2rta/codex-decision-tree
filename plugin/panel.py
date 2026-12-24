"""Terminal-independent panel model. Navigation keys never pass through to Codex."""

import re
import unicodedata
from board import STAGES, processed
from bridge import ERRORS

ESC, ENTER, UP, DOWN, RIGHT, LEFT = "\033", "\r", "\033[A", "\033[B", "\033[C", "\033[D"
HOME, END, DELETE = "\033[H", "\033[F", "\033[3~"
RESET = "\033[0m"
ACCENT, DIM, BOLD = "\033[1;36m", "\033[38;5;245m", "\033[1m"
RULE = "\033[38;5;240m"
ACTIVE = "\033[1;48;5;235;38;5;123m"
INPUT = "\033[48;5;237;38;5;255m"


def width(ch):
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in "WF" else 1


def pair(left, right, cols):
    gap = cols - sum(map(width, left + right))
    return left + " " * gap + right if gap > 0 else left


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


def prose(text, limit):
    # Keep short words together in read-only text. The editable field
    # uses exact cell wrapping so typing never moves earlier words.
    limit = max(1, limit)
    line, used = "", 0
    for token in re.findall(r"[!-~]+|.", text):
        if unicodedata.category(token[0]).startswith("C"):
            continue
        size = len(token) if token.isascii() else width(token)
        if used and used + size > limit:
            yield line.rstrip()
            line, used = "", 0
        if not line and token.isspace():
            continue
        while size > limit and len(token) > 1:
            yield token[:limit]
            token, size = token[limit:], size - limit
        line += token
        used += size
    if line:
        yield line.rstrip()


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
        self.caret = None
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
            if processed(row) != self.history:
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
        handled = sum(processed(r) for r in self.board.rows.values())
        if self.history or handled:
            rows.append(
                (
                    None,
                    "↩ Back to pending" if self.history else f"✓ Processed  {handled}",
                )
            )
        self.count = handled if self.history else len(self.board.rows) - handled
        return rows

    def editor(self, key):
        if key == ESC:
            self.editing = None
            self.text = ""
        elif key == ENTER:
            self.bridge.correct(self.editing, self.text)
            self.editing = None
            self.text = ""
            self.message = "Suggestion sent"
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
                        self.board.change(
                            row, aligned=not self.history, processed=not self.history
                        )
                        self.message = "Restored" if self.history else "Processed"
                        if self.history and not any(
                            processed(r) for r in self.board.rows.values()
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

    def editor_lines(self, height, cols):
        # Reserve the bottom of the panel for the editor independently of
        # the selected row. Keep the caret visible in long suggestions.
        quote = f"> D{self.editing['id']:02} " + self.editing["value"]["decision"]
        limit = max(1, cols - 2)
        before = self.text[: self.pos]
        # Include the cell under the cursor when wrapping. A wide character
        # at the right margin can move the cursor onto the next line.
        after = self.text[self.pos :] or " "
        prefix = list(wrap(before + after[0], limit))
        caret = len(prefix) - 1
        column = 1 + sum(map(width, prefix[-1][:-1]))
        lines = list(wrap(before + after, limit))
        room = min(5, max(1, height - 10))
        start = max(0, caret - room + 1)
        quoted = list(prose(quote, cols))
        max_rows = min(3, max(1, height - 12))
        if len(quoted) > max_rows:
            quoted = quoted[:max_rows]
            quoted[-1] += "…"
        block = [(BOLD, line) for line in quoted]
        block.extend((INPUT, " " + line) for line in lines[start : start + room])
        return block, (len(quoted) + caret - start, column)

    def shortcuts(self, rows, enabled, cols):
        if not self.focus:
            return [
                (ACCENT, "→ Focus sidebar"),
                (DIM, "/decisions off to stop tracking"),
            ]
        target = rows[self.index][0] if rows else None
        if not rows:
            action = ""
        elif isinstance(target, tuple):
            action = "Enter collapse" if target in self.opened else "Enter expand"
        elif target is None:
            action = "Enter back to pending" if self.history else "Enter view processed"
        elif not enabled:
            action = "Read-only"
        elif self.history:
            action = "Enter restore"
        else:
            action = pair("Enter edit", "Space accept", cols)
        return [(ACCENT, action), (DIM, pair("← Chat", "Esc hide", cols))]

    def render(self, height, cols):
        self.caret = None
        board = self.board
        enabled = board.enabled
        rows = self.tree()
        count = self.count
        title = "Processed" if self.history else "Pending"
        state = "● ON" if enabled else "OFF · read-only"
        rule = (RULE, "─" * cols)
        top = [
            (ACCENT if self.focus else BOLD, pair("Decisions", state, cols)),
            (DIM, f"{title} · {count}"),
        ]
        if height >= 10:
            top.append(rule)
        if self.editing:
            bottom, (row, column) = self.editor_lines(height, cols)
            send = "Enter send to Main" if cols >= 29 else "Enter send"
            if height >= 8:
                bottom.extend([rule, (ACCENT, pair(send, "Esc cancel", cols))])
            self.caret = (height - len(bottom) + row, column)
        else:
            bottom = self.shortcuts(rows, enabled, cols)
        if height >= 10:
            bottom.insert(0, rule)
        if self.message:
            if len(bottom) + 1 < height:
                bottom.insert(0, (BOLD, self.message))
        content = []
        cursor = 0
        if not rows:
            content.append(
                (DIM, "No decisions yet" if enabled else "/decisions on to start")
            )
        offset = max(0, self.index - height)
        for i, (target, label) in enumerate(rows[offset : self.index + height], offset):
            selected = self.index == i
            if target is None and content and height >= 12:
                content.append(rule)
            if selected:
                cursor = len(content)
            style = BOLD if isinstance(target, tuple) else DIM if target is None else ""
            content.append(
                (
                    ACTIVE if selected and self.focus and not self.editing else style,
                    ("› " if selected else "  ") + label,
                )
            )
            if selected and isinstance(target, int):
                row = board.rows[target]
                value = row["value"]
                indent = " " * min(cols // 4, 2 + len(label) - len(label.lstrip()))
                stage = (
                    "Suggestion sent" if row["correction"] else STAGES[value["stage"]]
                )
                content.append((ACCENT, indent + stage))
                for prefix, field in (
                    ("Choice", "decision"),
                    ("Reason", "reason"),
                    ("Impact", "impact"),
                    ("Suggestion", None),
                ):
                    text = value[field] if field else row["correction"]
                    if text and (
                        field != "decision" or len(list(wrap("  " + label, cols))) > 1
                    ):
                        available = cols - len(indent)
                        lead = prefix + "  "
                        if available - len(lead) < 12:
                            text, lead = lead + text, ""
                        for line in prose(text, available - len(lead)):
                            content.append(("", indent + lead + line))
                            lead = " " * len(lead)
                if i + 1 < len(rows) and rows[i + 1][0] is not None and height >= 14:
                    content.append(("", ""))
        if len(top) + len(bottom) >= height:
            top = top[: max(0, height - len(bottom) - 1)]
        room = max(1, height - len(top) - len(bottom))
        start = min(
            max(0, cursor + self.scroll - min(2, room - 1)),
            max(0, len(content) - room),
        )
        body = content[start : start + room]
        lines = top + body + [("", "")] * max(0, room - len(body)) + bottom
        return [style + fit(s, cols) + RESET for style, s in lines[:height]]
