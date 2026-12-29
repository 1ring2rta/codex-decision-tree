"""Terminal-independent panel model. Navigation keys never pass through to Codex."""

from contextlib import contextmanager
from functools import lru_cache
from itertools import islice
from typing import NamedTuple
import re
import unicodedata
from board import clean, processed
from bridge import ERRORS
from graph import Graph, card_address, tag, is_key
from compose import MAX_WORK, Composer
from components import Components, label as card_label
from wording import EditSource

from keys import (
    Picker,
    ESC,
    ENTER,
    UP,
    DOWN,
    RIGHT,
    LEFT,
    HOME,
    END,
    DELETE,
    LIST,
    PGUP,
    PGDN,
)

RESET = "\033[0m"
ACCENT, DIM, BOLD = "\033[1;36m", "\033[38;5;245m", "\033[1m"
RULE = "\033[38;5;240m"
ACTIVE = "\033[1;48;5;235;38;5;123m"
INPUT = "\033[48;5;237;38;5;255m"
REVIEW = "\033[1;33m"


@lru_cache(maxsize=1024)
def width(ch):
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in "WF" else 1


def cell_width(text):
    return len(text) if text.isascii() else sum(map(width, text))


def pair(left, right, cols):
    if not right:
        return left
    gap = cols - cell_width(left + right)
    return left + " " * gap + right if gap > 0 else left


def names(nodes, width, separator=" ", *, format_id=card_label):
    """Show complete IDs and the number of hidden IDs."""
    result = ""
    for i, n in enumerate(nodes):
        candidate = (result + separator if result else "") + format_id(n)
        left = len(nodes) - i - 1
        if len(candidate) + (len(f" +{left}") if left else 0) > width:
            return (result + f" +{left+1}").strip()
        result = candidate
    return result


def preview_ids(affected, cols):
    prefix = f"Affects {len(affected)}  "
    return prefix + names(affected, cols - len(prefix))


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
    # Keep common CJK sentence marks with the character they follow.
    pattern = (
        r"[!-~]+|.[\u3001\u3002\u300d\u300f\uff01\uff09\uff0c\uff1a\uff1b\uff1f]?"
        if limit >= 4
        else r"[!-~]+|."
    )
    for token in re.findall(pattern, text):
        if unicodedata.category(token[0]).startswith("C"):
            continue
        size = cell_width(token)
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


def fit(text, limit, *, pad=True):
    if limit > 0 and text.isprintable():
        # The last column of a PTY row can rely on erase-to-end. Short
        # strings then need neither padding nor a per-character width scan.
        if not pad and len(text) * (1 if text.isascii() else 2) <= limit:
            return text
        if text.isascii():
            return text.ljust(limit) if len(text) <= limit else text[: limit - 1] + "…"
        # Most card rows are already wrapped. Measure them once, including
        # wide characters, combining marks and single-cell box borders.
        if len(text) <= limit and (used := cell_width(text)) <= limit:
            return text + " " * (limit - used) if pad else text
    line = next(wrap(text, limit))
    if len(line) < len(text):
        line = next(wrap(line, limit - 1)) + "…"
    return line + " " * max(0, limit - cell_width(line)) if pad else line


def wording_note(item):
    """A submitted edit can be a picked suggestion, not a user quotation."""
    if item.get("status") == "user_edit" or item.get("correction"):
        return "Edit pending"
    if item.get("aligned"):
        return "You agreed"
    if item.get("edit") == "as_submitted":
        if item.get("edit_source") == "picked_suggestion":
            return "You picked"
        if item.get("edit_source") == "edited_suggestion":
            return "Edited suggestion"
        if item.get("edit_source") == "saved_trial":
            return "Saved alternative"
        return "Edit as sent"
    if item.get("edit") == "reworded":
        return "Main reworded"
    return ""


class ChoiceLine(NamedTuple):
    number: str
    title: str
    decision: str
    relation: str = ""
    marker: str = ""
    style: str = ""

    @property
    def prefix(self):
        note = " · " + self.relation if self.marker and self.relation else ""
        return self.marker + self.number + note + "  "

    @property
    def heading(self):
        if self.marker:
            return self.prefix + self.title
        return self.number.ljust(5) + " " + self.title

    def lines(self, cols, room):
        # Allow one spare cell per wrap before a wide character. Avoid
        # measuring off-screen decisions whose upper bound already fits.
        bound = len(self.decision) * (1 if self.decision.isascii() else 2)
        height = 1 + (bound - 1) // (cols - 1)
        if height <= room:
            return height
        return sum(1 for _ in islice(wrap(self.decision, cols), room + 1))


class ChoiceList:
    """Shared reading layout for a review or the next request."""

    def __init__(self, rows, cols, height, capacity, *, before=(), left=0):
        self.cols = cols
        self.height = height
        self.left = left
        self.rows = list(before)
        self.start = len(self.rows)
        self.anchors = {}
        self.top = self.shown = 0
        tray = 0
        for style, text in rows:
            if isinstance(text, ChoiceLine):
                if text.marker:
                    self.anchors[len(self.rows)] = text.number
                if not text.decision:
                    self.rows.extend((style, s) for s in prose(text.heading, cols))
                    continue
                prefix = text.prefix
                if text.marker and len(prefix) + cell_width(text.decision) <= cols:
                    self.rows.append((style, prefix + text.decision))
                    continue
                size = text.lines(cols, capacity) if capacity else 1
                if size <= capacity:
                    tray = max(tray, size)
                    self.anchors[len(self.rows)] = text.number
                    self.rows.append((style, text))
                    continue
                # Long decisions remain readable in the main scrollback.
                if text.marker:
                    for line in prose(prefix + text.decision, cols):
                        self.anchors[len(self.rows)] = text.number
                        self.rows.append((style, line))
                    continue
                self.rows.append((BOLD, f"{text.number}   {text.relation}"))
                text = text.decision
            self.rows.extend((style, s) for s in prose(text, cols))
        self.tray = tray
        self.page = height - (tray + 1 if tray else 0)
        self.limit = max(0, len(self.rows) - self.page)

    def locate(self, number):
        return next((i for i, n in self.anchors.items() if n == number), None)

    def hit(self, x, y):
        """Only select visible entries, never the reading area underneath."""
        x -= self.left
        i = self.top + y
        if 0 <= y < self.shown and 0 <= x < self.cols and i in self.anchors:
            text = self.rows[i][1]
            if x < cell_width(text.heading if isinstance(text, ChoiceLine) else text):
                return i

    def visible(self, cursor):
        # Only move the list at an edge. On slow links most keystrokes
        # should repaint two rows and the reader below the list.
        if cursor < self.start:
            self.top = min(cursor, self.limit)
        elif not self.top <= cursor < self.top + self.page:
            self.top = min(self.limit, max(0, cursor - self.page // 2))
        choice = self.rows[cursor][1]
        reading = isinstance(choice, ChoiceLine)
        room = self.page if reading else self.height
        lines = self.rows[self.top : self.top + room]
        self.shown = len(lines)
        for i, (style, text) in enumerate(lines):
            selected = self.top + i == cursor and cursor >= self.start
            if isinstance(text, ChoiceLine):
                pointer = "" if text.marker else ("› " if selected else "  ")
                text = pointer + text.heading
            lines[i] = (BOLD + ACCENT if selected else style, text)
        if reading:
            title = "── " + choice.number
            if choice.relation and not choice.marker:
                title += " · " + choice.relation
            lines.append((DIM, title))
            body = list(prose(choice.decision, self.cols))
            if len(body) > self.tray:
                body = wrap(choice.decision, self.cols)
            lines.extend(("", s) for s in body)
        return lines


class Panel:
    def __init__(self, repaint, *, graph_native=False):
        self.repaint = repaint
        self.graph_native = graph_native
        self._frame_tracking = None
        self.bridge = None
        self.select(None)

    def select(self, board):
        self.project = None
        self.dialog = None
        self.board = board
        self.held = set()
        self.stock_requested = False
        # One material index per open thread. The graph and composer must
        # see the same completed answers, including local edits and rewinds.
        composer = self.composer
        if composer and composer.board is board:
            self.parts = composer.parts
        else:
            self.parts = Components(board) if board else None
        self.last_node = None
        self.action = "Edit"
        self.visible = bool(board and board.tracking_requested)
        self.focus = self.history = False
        self.index = self.scroll = 0
        self.opened = set()
        self.graph_mode = None
        self.in_graph = False
        self.graph_seq = self.preview_key = None
        self.review_key = None
        self.collapsed = set()
        self.toolbar = None
        self.killed = "", b""
        self.wide = False
        self.graph_start = 0
        self.page_step = 4
        self.cache_key = None
        self.editing = None
        self.edit_input = None
        self.options = None
        self.caret = None
        self.message = ""
        self.clear_draft()
        if self.graph_native and self.visible:
            self.open_project()
        self.repaint()

    @contextmanager
    def drawing(self):
        """Use one flag read across the synchronous layout, image and text passes."""
        previous = self._frame_tracking
        if self.project:
            self._frame_tracking = self.board.tracking_requested
        try:
            yield
        finally:
            self._frame_tracking = previous

    @property
    def tracking(self):
        if self._frame_tracking is not None:
            return self._frame_tracking
        return self.board.tracking_requested

    @property
    def workspace(self):
        return bool(self.graph_native and self.project and self.tracking)

    @property
    def side_open(self):
        return getattr(self.bridge, "side_open", False) is True

    @property
    def native_input(self):
        return self.side_open or bool(
            self.bridge and self.bridge.native_prompt and self.workspace
        )

    @property
    def captured(self):
        """The native editor owns input until the user focuses the graph."""
        # Typing in chat needs no filesystem check. Only a modal without
        # focus depends on the thread's persistent workspace flag.
        return bool(
            (self.focus or (self.project and self.project.modal and self.workspace))
            and not self.native_input
        )

    @property
    def fullscreen(self):
        return bool(
            self.project
            and self.captured
            and (self.project.modal or not self.workspace)
        )

    def open_project(self):
        from project import Project

        self.parts.refresh()
        rows = self.tree() if self.focus or not self.graph_native else ()
        current = rows[self.index][0] if self.focus and rows else self.last_node
        if current is None and self.composer and self.composer.caption:
            current = self.composer.valid(self.composer.work)[0]
        self.project = Project(self, current)
        self.focus = not self.workspace

    @property
    def composer(self):
        return (
            self.bridge.composer
            if self.bridge and isinstance(self.bridge.composer, Composer)
            else None
        )

    def notice(self, text):
        self.message = text
        self.repaint()

    def command(self, arg):
        try:
            if self.board is None:
                return self.notice("Waiting for Main. Try again.")
            if self.board.read_only and arg not in ("", "off"):
                return self.notice(self.board.read_only)
            if arg in ("on", "off"):
                if arg == "on" and not self.bridge.experimental:
                    return self.notice("CLI lacks the required App Server API")
                if arg == "off":
                    self.board.disable_native()
                    self.bridge.forget_inputs()
                    self.bridge.composer = None
                    self.select(self.board)
                    self.stock_requested = True
                    self.notice("Decisions off · Returning to stock Codex when idle")
                else:
                    self.board.toggle(True, has_history=self.bridge.has_history is True)
                    if not self.composer:
                        self.bridge.composer = Composer(self.board)
                    self.select(self.board)
            else:
                self.board.refresh()
                if not self.workspace:
                    self.open_project()
                if not arg:
                    self.focus = True
                elif self.workspace and card_address(arg, MAX_WORK):
                    self.parts.refresh()
                    self.project.sync()
                    return self.project.open_address(arg, focus=True)
                elif arg == "clear":
                    self.project.ask_clear()
                elif arg == "undo":
                    self.project.undo()
                    return self.repaint()
                self.notice("" if self.workspace else self.board.read_only)
        except ValueError as exc:
            self.notice(str(exc))
        except ERRORS:
            self.notice("Cannot open decisions")

    def sync_graph(self):
        """The map and inspector share the graph without building sidebar rows."""
        version = (self.board.seq, self.parts.version if self.parts else None)
        if self.graph_seq != version:
            self.graph = Graph(
                self.board.rows,
                self.parts.items if self.parts else None,
                reviews=self.board.reviews,
            )
            self.graph_seq = version
            self.held = self.board.workspace_paths.held
            self.candidates = {
                n: bool(row.get("needs_review"))
                for n, row in self.board.rows.items()
                if not row.get("retired")
                and (row.get("needs_review") or not processed(row))
                and n not in self.held
            }
            self.review_count = sum(self.candidates.values())

    def tree(self):
        self.sync_graph()
        self.in_graph = (
            (self.in_graph or self.graph.linked)
            if self.graph_mode is None
            else self.graph_mode
        )
        key = (
            self.graph_seq,
            self.in_graph,
            self.history,
            frozenset(self.opened),
            frozenset(self.collapsed),
        )
        if self.cache_key != key:
            if self.in_graph:
                previous = None
                if (
                    self.cache_key
                    and self.cache_key[0] != self.graph_seq
                    and self.cached_rows
                ):
                    previous = self.cached_rows[self.index][0]
                self.cached_rows = list(self.graph_rows())
                self.positions = {n: i for i, (n, _) in enumerate(self.cached_rows)}
                self.count = len(self.graph.parents)
                if previous is not None:
                    self.index = self.positions.get(previous, self.index)
            else:
                self.cached_rows = self.build_tree()
            self.cache_key = key
        self.index = max(0, min(self.index, len(self.cached_rows) - 1))
        return self.cached_rows

    def card_text(self, number):
        if number in self.held:
            if number in self.board.workspace_paths.repairable:
                return "Mixed workspaces"
            return "Unavailable here"
        return self.board.rows[number]["value"]["decision"]

    def hold_hint(self, number):
        if (
            self.project
            and (cause := self.board.workspace_paths.nearest.get(number))
            and cause != number
        ):
            return f"Enter · Go to {tag(cause)}"
        if number in self.board.workspace_paths.repairable:
            return (
                "Enter · Repair dependencies"
                if self.project
                else "Enter · Preview repair"
            )
        return "Open in original directory"

    def preview_repair(self, number):
        from impact import RepairPreview

        self.dialog = RepairPreview(self, number)

    def card_status(self, number, *, pending="○"):
        if number in self.held:
            return "–"
        row = self.board.rows[number]
        return "?" if row.get("needs_review") else "✓" if processed(row) else pending

    def graph_rows(self):
        for number, prefix in self.graph.visible(self.collapsed):
            row = self.board.rows[number]
            status = self.card_status(number) + " "
            if is_key(row):
                status = "★ " + status
            yield number, prefix + status + tag(number) + " " + self.card_text(number)

    def affected(self, number):
        key = self.graph_seq, number
        if self.preview_key != key:
            self.preview = tuple(self.graph.affected(number))
            self.preview_set = set(self.preview)
            self.preview_key = key
        return self.preview

    def go_to(self, number):
        if self.in_graph:
            if number not in self.graph.parents:
                return
            self.collapsed.difference_update(self.graph.path(number))
            self.tree()
            self.index = self.positions[number]
            return
        else:
            row = self.board.rows[number]
            self.history = processed(row)
            group = row["value"]["group"]
            self.opened.update(tuple(group[: i + 1]) for i in range(len(group)))
        self.index = next(
            (i for i, (target, _) in enumerate(self.tree()) if target == number), 0
        )

    def navigate_graph(self, key, target):
        children = self.graph.branches.get(target, ())
        parent = self.graph.primary[target]
        if key == RIGHT and children:
            if target in self.collapsed:
                self.collapsed.remove(target)
            else:
                self.go_to(children[0])
        elif key == LEFT:
            if children and target not in self.collapsed:
                self.collapsed.add(target)
            elif parent is not None:
                self.go_to(parent)
            else:
                self.focus = False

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
                    mark = (
                        "? "
                        if value.get("needs_review")
                        else "× " if value.get("retired") else ""
                    )
                    if is_key(value):
                        mark = "★ " + mark
                    yield key, f"{indent}{mark}D{key:02} " + self.card_text(key)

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

    def review_status(self, number):
        # The graph redraws while Codex streams. Count a large review
        # only when its choices or detached constraints change.
        key = self.board.seq, self.board.intent_version, number
        if key != self.review_key:
            self.review_text = self._review_status(number)
            self.review_key = key
        return self.review_text

    def _review_status(self, number):
        from impact import outcome

        before = self.board.review_before(number)
        quotes = len(self.board.pending_intents(number))
        if len(before) < 2 and not quotes:
            return ""
        counts = {}
        for old in before[1:]:
            row = self.board.rows.get(old["id"])
            if not row:
                continue
            state = outcome(old, row)
            if state == "pending" and old["id"] in self.held:
                state = "in original directory"
            counts[state] = counts.get(state, 0) + 1
        parts = [f"{count} {name}" for name, count in counts.items()]
        if quotes:
            parts.append(f"{quotes} constraint{'s' if quotes > 1 else ''} to review")
        return "   ".join(parts)

    @property
    def edit_tip(self):
        return self.edit_input.tip if self.edit_input else None

    @property
    def edit_also(self):
        return self.edit_input.also if self.edit_input else ()

    def begin(self, row, action="Edit", node=None, *, edit_input=None):
        if not self.board.enabled:
            raise ValueError("Use /decisions on to edit this thread")
        if action in ("Edit", "Trial"):
            self.board.check_review_workspace(row["id"])
        self.editing = row
        self.edit_input = edit_input
        self.target = node or row["id"]
        self.also = []
        if action == "Ask" and self.project:
            for n in self.project.picks:
                if n != self.target:
                    self.also.append((n, self.board.rows[self.parts.root(n)]))
        self.action = action
        options = row["value"].get("options") if action in ("Edit", "Trial") else None
        self.options = Picker([*options, "Other"]) if options else None
        self.clear_draft()

    def clear_draft(self):
        self.text, self.pos = "", 0
        self.picked, self.suggested = "", b""

    def send_edit(self, before, text, origin, *, path=None):
        self.bridge.correct(before[0], text, expected=before, path=path, origin=origin)
        if self.workspace:
            self.project.resume_work()
        self.message = "Edit sent"
        self.editing = self.dialog = None
        self.edit_input = None
        self.clear_draft()

    def confirm_edit(self):
        return self.action == "Edit" and (
            self.edit_tip is not None
            or is_key(self.editing)
            or bool(self.affected(self.editing["id"]))
        )

    def splice(self, start, end, text="", mask=b"", *, cut=False):
        """Move suggestion provenance with edits, including a cut and later yank."""
        if len(self.text) - (end - start) + len(text) > 1200:
            return
        if cut:
            self.killed = self.text[start:end], self.suggested[start:end]
        if self.suggested or mask:
            # Plain typing allocates no mask. A draft has at most 1,200 characters.
            bits = self.suggested or bytes(len(self.text))
            bits = bits[:start] + (mask or bytes(len(text))) + bits[end:]
            self.suggested = bits if b"\x01" in bits else b""
        self.text = self.text[:start] + text + self.text[end:]
        self.pos = start + len(text)

    def editor(self, key):
        if key in (ESC, "\x03"):
            if self.action == "Trial":
                from trial_view import Alternatives

                self.dialog = Alternatives(self, self.editing)
            self.editing = self.options = None
            self.edit_input = None
            self.clear_draft()
        elif self.options:
            choice = self.options.choose(key)
            if choice is not None:
                self.options = None
                self.text = "" if choice == "Other" else choice
                self.pos = len(self.text)
                self.picked = self.text
                self.suggested = b"\x01" * self.pos
        elif key == ENTER:
            if self.action == "Trial":
                from trial_view import Alternatives
                from trials import save

                trial = save(
                    self.board, self.editing, self.text, self.project.picks, self.parts
                )
                self.dialog = Alternatives(self, self.editing, trial.number)
                self.editing = None
                self.clear_draft()
                self.message = f"{trial.name} saved locally"
                return
            if self.action == "Edit":
                from impact import Impact

                text = clean(self.text, 1200)
                origin = EditSource.from_draft(self.text, self.suggested, self.picked)
                if self.edit_input:
                    self.edit_input.refresh(self.project)
                else:
                    self.board.refresh()
                before = self.board.impact(self.editing)
                self.sync_graph()
                if self.edit_tip is not None:
                    path = self.board.edit_path(
                        before, self.edit_tip, also=self.edit_also
                    )
                    self.dialog = Impact(self, before, text, path=path, origin=origin)
                elif self.confirm_edit():
                    self.dialog = Impact(self, before, text, origin=origin)
                else:
                    self.send_edit(before, text, origin)
                return
            else:
                if self.action == "Add":
                    node = self.parts.add(self.target, self.editing, self.text)
                    self.message = "Saved locally"
                else:
                    node = self.bridge.ask(
                        self.parts, self.target, self.editing, self.text, self.also
                    )
                    self.message = "Sent to Main"
                self.last_node = node
                if self.project:
                    if self.action == "Ask":
                        self.project.picks.clear()
                    self.project.timeline = False
                    self.project.select(node)
                    if self.workspace and self.action == "Ask":
                        self.project.resume_work()
            self.editing = None
            self.clear_draft()
        elif key in (HOME, "\x01"):
            self.pos = 0
        elif key in (END, "\x05"):
            self.pos = len(self.text)
        elif key in (LEFT, "\x02"):
            self.pos = max(0, self.pos - 1)
        elif key in (RIGHT, "\x06"):
            self.pos = min(len(self.text), self.pos + 1)
        elif key in ("\x7f", "\x08") and self.pos:
            self.splice(self.pos - 1, self.pos)
        elif key in (DELETE, "\x04"):
            self.splice(self.pos, self.pos + 1)
        elif key in ("\x1b[1;5D", "\x1b[1;3D", "\x17"):
            start = len(self.text[: self.pos].rstrip())
            while start and not self.text[start - 1].isspace():
                start -= 1
            if key == "\x17":
                self.splice(start, self.pos, cut=True)
            self.pos = start
        elif key in ("\x1b[1;5C", "\x1b[1;3C"):
            while self.pos < len(self.text) and self.text[self.pos].isspace():
                self.pos += 1
            while self.pos < len(self.text) and not self.text[self.pos].isspace():
                self.pos += 1
        elif key == "\x15":
            self.splice(0, self.pos, cut=True)
        elif key == "\x0b":
            self.splice(self.pos, len(self.text), cut=True)
        elif key == "\x19":
            self.splice(self.pos, self.pos, *self.killed)
        elif key.isprintable():
            self.splice(self.pos, self.pos, key)

    def tools(self):
        return ["Map", "Groups" if self.in_graph else "Branches"] + (
            ["Narrow" if self.wide else "Wide"] if self.in_graph else []
        )

    def use_tool(self, key, target):
        if key in (LEFT, RIGHT):
            self.toolbar = (self.toolbar + (1 if key == RIGHT else -1)) % len(
                self.tools()
            )
        elif key in (DOWN, END):
            self.toolbar = None
            self.index = len(self.tree()) - 1 if key == END else 0
        elif key == ESC:
            self.toolbar = None
        elif key == ENTER:
            option, self.toolbar = self.toolbar, None
            if option == 0:
                self.command("")
            elif option == 1:
                self.graph_mode = not self.in_graph
                self.history = False
                self.index = 0
                self.tree()
                if isinstance(target, int):
                    self.go_to(target)
            else:
                self.wide = not self.wide

    def key(self, key):
        self.message = ""
        try:
            if self.dialog:
                self.dialog.key(self, key)
                self.repaint()
                return
            if self.project:
                self.project.key(key)
                self.repaint()
                return
            rows = self.tree()
            target = rows[self.index][0] if rows else None
            if self.editing:
                self.editor(key)
                self.repaint()
                return
            key = LIST.get(key, key)
            if self.toolbar is not None:
                self.use_tool(key, target)
            elif (
                key == HOME
                or (key == UP and not self.index)
                or (key == ENTER and not rows)
            ):
                self.toolbar = 0
            elif self.in_graph and target and key in (LEFT, RIGHT):
                self.navigate_graph(key, target)
            elif key in (LEFT, ESC):
                self.focus = False
                if key == ESC:
                    self.visible = False
            elif key in (UP, DOWN, END):
                if key == END:
                    self.index = max(0, len(rows) - 1)
                else:
                    self.index = min(
                        max(0, len(rows) - 1),
                        max(0, self.index + (1 if key == DOWN else -1)),
                    )
            elif key in (PGUP, PGDN):
                step = self.page_step if self.in_graph else 4
                self.scroll = max(0, self.scroll + (step if key == PGDN else -step))
            elif key in (ENTER, " ") and rows:
                if isinstance(target, tuple):
                    if key == ENTER:
                        self.opened.symmetric_difference_update([target])
                elif target is None:
                    if key == ENTER:
                        self.history = not self.history
                        self.index = 0
                elif self.board.enabled:
                    row = self.board.rows[target]
                    restore = self.history and not self.in_graph
                    if (
                        target in self.held
                        and key == ENTER
                        and target in self.board.workspace_paths.repairable
                    ):
                        self.preview_repair(target)
                    elif key == " " or restore:
                        if (
                            self.in_graph
                            and processed(row)
                            and not row.get("needs_review")
                        ):
                            return
                        self.board.change(
                            row,
                            aligned=not restore,
                            processed=not restore,
                            needs_review=False,
                            retired=False,
                        )
                        self.message = "Restored" if restore else "Processed"
                        if restore and not any(
                            processed(r) for r in self.board.rows.values()
                        ):
                            self.history = False
                            self.index = 0
                    else:
                        self.begin(row)
            if key not in (PGUP, PGDN):
                self.scroll = 0
        except ValueError as exc:
            self.message = str(exc)
        except ERRORS:
            self.message = "Could not update this decision"
        self.repaint()

    def editor_lines(self, height, cols, *, origin=None):
        # Reserve the bottom of the panel for the editor independently of
        # the selected row. Keep the caret visible in long suggestions.
        if self.action == "Edit":
            quote = f"> D{self.editing['id']:02} " + self.editing["value"]["decision"]
        else:
            parent = (
                self.editing["value"]["decision"]
                if self.target > 0
                else self.parts.items[self.target]["text"]
            )
            others = "".join(" + " + card_label(n) for n, _ in self.also)
            quote = f"{self.action} · {card_label(self.target)}{others}   " + parent
        # The project passes the available space. The sidebar shares its
        # height with the decision list and a separate status line.
        max_rows = max(1, height // 2) if origin else min(3, max(1, height - 12))
        quoted = list(islice(prose(quote, cols), max_rows + 1))
        if len(quoted) > max_rows:
            quoted = quoted[:max_rows]
            quoted[-1] += "…"
        block = [(BOLD, line) for line in quoted]
        room = height - len(block)
        if self.options:
            room = max(1, room if origin else room - 5)
            for i, (active, prefix, choice) in enumerate(
                self.options.visible(room), self.options.first(room)
            ):
                text = prefix + (
                    "Other (type your own)" if choice == "Other" else choice
                )
                if origin:
                    y, x = origin
                    self.project.controls.append(
                        (y + len(block), x, x + min(cols, cell_width(text)), i)
                    )
                block.append((ACTIVE if active else "", text))
            return block, None
        limit = max(1, cols - 2)
        before = self.text[: self.pos]
        # Include the cell under the cursor when wrapping. A wide character
        # at the right margin can move the cursor onto the next line.
        after = self.text[self.pos :] or " "
        prefix = list(wrap(before + after[0], limit))
        caret = len(prefix) - 1
        column = 1 + sum(map(width, prefix[-1][:-1]))
        lines = list(wrap(before + after, limit))
        if not origin:
            room = min(5, max(1, height - 10))
        start = max(0, caret - room + 1)
        if self.project and not self.text:
            prompt = {
                "Ask": "Ask about these choices without changing them…",
                "Edit": "What should change?",
                "Add": "Add a note or file path…",
                "Trial": "Describe an alternative decision…",
            }[self.action]
            block.append((INPUT + DIM, " " + prompt))
        else:
            block.extend((INPUT, " " + line) for line in lines[start : start + room])
        return block, (len(quoted) + caret - start, column)

    def shortcuts(self, rows, enabled, cols):
        if not self.focus:
            return [(ACCENT, "→ Focus sidebar"), (DIM, "/decisions  Project graph")]
        if self.toolbar is not None:
            return [
                (ACCENT, "← → Choose    Enter select"),
                (DIM, "↓ Decisions    Esc back"),
            ]
        if not rows:
            return [(ACCENT, "Enter options"), (DIM, "Esc hide")]
        target = rows[self.index][0] if rows else None
        if enabled and target in self.held:
            return [
                (REVIEW, self.hold_hint(target)),
                (DIM, pair("← Chat", "Esc hide", cols)),
            ]
        if self.in_graph:
            action = (
                "Enter edit"
                if enabled and target
                else "Read-only" if not enabled else ""
            )
            accept = "Space accept" if enabled and target in self.candidates else ""
            return [
                (ACCENT, pair(action, accept, cols)),
                (DIM, pair("← Back", "Esc hide", cols)),
            ]
        if isinstance(target, tuple):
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

    def graph_details(self, number, cols, room):
        if number in self.held:
            lines = [(REVIEW, f"{tag(number)} · {self.card_text(number)}")]
            lines.extend((DIM, line) for line in prose(self.hold_hint(number), cols))
            return lines[:room]
        row = self.board.rows[number]
        value = row["value"]
        affected = self.affected(number)
        parents = self.graph.parents[number]
        state = (
            "Needs review"
            if row.get("needs_review")
            else "Processed" if processed(row) else "Pending"
        )
        lines = [
            (
                REVIEW if row.get("needs_review") else ACCENT,
                pair(
                    f"{tag(number)} · {state}",
                    value["group"][-1] if value["group"] else "",
                    cols,
                ),
            )
        ]
        if parents:
            lines.extend(
                (DIM, s) for s in prose("From  " + "  ".join(map(tag, parents)), cols)
            )
        if affected:
            lines.append((DIM, preview_ids(affected, cols)))
        for lead, field in (
            ("", "decision"),
            ("Why  ", "reason"),
            ("Impact  ", "impact"),
        ):
            if value[field]:
                lines.extend(
                    (BOLD if not lead else "", s)
                    for s in prose(lead + value[field], cols)
                )
        self.page_step = max(1, room - 1)
        self.scroll = min(self.scroll, max(0, len(lines) - room))
        visible = lines[self.scroll : self.scroll + room]
        if self.scroll + room < len(lines) and room >= 3:
            visible[-1] = (DIM, "PgDn · More")
        return visible + [("", "")] * (room - len(visible))

    def graph_body(self, rows, room, cols):
        if not rows:
            return [(DIM, "No active decisions")] + [("", "")] * (room - 1)
        target = rows[self.index][0]
        self.affected(target)
        related = self.preview_set
        parents = self.graph.parents[target]
        start = min(self.graph_start, self.index, max(0, len(rows) - room))
        self.graph_start = max(start, self.index - room + 1)
        body = []
        for n, label in rows[self.graph_start : self.graph_start + room]:
            row = self.board.rows[n]
            selected = n == target and self.toolbar is None
            style = DIM if processed(row) else ""
            if n in related:
                style = "\033[36m"
            if n in parents:
                style = BOLD
            if row.get("needs_review"):
                style = REVIEW
            if selected:
                style = ACTIVE if self.focus else ACCENT
            extra = [
                p for p in self.graph.parents[n] if p != self.graph.primary[n]
            ] + self.graph.references[n]
            badge = ""
            if extra:
                badge = (
                    " ↗ "
                    + tag(extra[0])
                    + (f" +{len(extra)-1}" if len(extra) > 1 else "")
                )
            if n in self.collapsed and self.graph.branches.get(n):
                badge += f" +{len(self.graph.branches[n])}"
            line = ("› " if selected else "  ") + label
            if badge and cols >= len(badge) + 12:
                line = fit(line, cols - len(badge)) + badge
            body.append((style, line))
        return body + [("", "")] * (room - len(body))

    def render(self, height, cols):
        self.caret = None
        if self.dialog:
            return self.dialog.render(self, height, cols)
        board = self.board
        enabled = board.enabled
        rows = self.tree()
        count = self.count
        title = "Processed" if self.history else "Pending"
        state = "● ON" if enabled else "OFF · read-only"
        rule = (RULE, "─" * cols)
        top = [
            (
                ACCENT if self.focus else BOLD,
                pair(
                    (
                        f"Decisions · Trial T{board.trial:02}"
                        if board.trial
                        else "Decisions"
                    ),
                    state,
                    cols,
                ),
            ),
            (
                DIM,
                pair(
                    f"{title} · {count}",
                    (
                        "↑ Options"
                        if self.focus and not self.editing and not self.index
                        else ""
                    ),
                    cols,
                ),
            ),
        ]
        if self.composer and self.composer.caption:
            top.append(
                (
                    ACCENT,
                    ("Working · " if self.bridge.native else "Chat only · ")
                    + self.composer.caption,
                )
            )
        if self.in_graph:
            top[1] = (
                DIM,
                pair(
                    f"Graph · {count}",
                    (
                        "↑ Options"
                        if self.focus and not self.editing and not self.index
                        else ""
                    ),
                    cols,
                ),
            )
            if height >= 13:
                pending = len(self.candidates) - self.review_count
                done = count - len(self.candidates) - len(self.held)
                held = f"   – {len(self.held)}" if self.held else ""
                top.append(
                    (
                        REVIEW if self.review_count else DIM,
                        f"? {self.review_count} review   ○ {pending} open   ✓ {done}{held}",
                    )
                )
        if self.toolbar is not None:
            top[1] = (
                ACCENT,
                "  ".join(
                    ("›" if i == self.toolbar else " ") + s
                    for i, s in enumerate(self.tools())
                ),
            )
        if height >= 10:
            top.append(rule)
        if self.editing:
            bottom, cursor = self.editor_lines(height, cols)
            send = "Enter send to Main" if cols >= 29 else "Enter send"
            if self.confirm_edit():
                send = "Enter review"
            if self.options:
                send = "Enter preview"
            if height >= 8:
                bottom.extend([rule, (ACCENT, pair(send, "Esc cancel", cols))])
            if cursor:
                self.caret = (height - len(bottom) + cursor[0], cursor[1])
        else:
            bottom = self.shortcuts(rows, enabled, cols)
        if height >= 10:
            bottom.insert(0, rule)
        if self.editing and self.action == "Edit" and height >= 12:
            affected = self.affected(self.editing["id"])
            if affected:
                bottom.insert(0, (REVIEW, preview_ids(affected, cols)))
        if self.in_graph and rows and not self.editing and height >= 15:
            receipt = self.review_status(rows[self.index][0])
            if receipt:
                bottom.insert(0, (ACCENT, receipt))
        if self.message:
            if len(bottom) + 1 < height:
                bottom.insert(0, (BOLD, self.message))
        if self.in_graph:
            if not self.editing and rows and height >= 15:
                room = min(9, height // 4)
                bottom = (
                    [rule]
                    + self.graph_details(rows[self.index][0], cols, room)
                    + bottom
                )
            if not self.editing:
                bottom = bottom[: max(0, height - 2)]
            top = top[: max(0, height - len(bottom) - 1)]
            body = self.graph_body(rows, height - len(top) - len(bottom), cols)
            return [style + fit(s, cols) + RESET for style, s in top + body + bottom]
        content = []
        cursor = 0
        if not rows:
            content.append(
                (DIM, "No decisions yet" if enabled else "/decisions on to start")
            )
        offset = max(0, self.index - height)
        for i, (target, label) in enumerate(rows[offset : self.index + height], offset):
            selected = self.index == i and self.toolbar is None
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
                if target in self.held:
                    content.append((DIM, "  " + self.hold_hint(target)))
                    continue
                row = board.rows[target]
                value = row["value"]
                indent = " " * min(cols // 4, 2 + len(label) - len(label.lstrip()))
                for prefix, field in (
                    ("Choice", "decision"),
                    ("Reason", "reason"),
                    ("Impact", "impact"),
                ):
                    text = value[field]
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
