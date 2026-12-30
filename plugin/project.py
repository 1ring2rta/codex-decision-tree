"""Spatial project workspace with an optional chronological view."""

from bisect import bisect_left, bisect_right
from collections import defaultdict, deque
from copy import copy
from itertools import islice
from typing import NamedTuple

from actions import (
    Actions,
    BlockerTarget,
    BranchTarget,
    InputTarget,
    OriginTarget,
    RemoveLink,
    ReviewTarget,
)
from board import processed
from graph import CARD, card_ids, is_key, tag
from panel import (
    ACCENT,
    BOLD,
    DIM,
    DOWN,
    END,
    ENTER,
    ESC,
    HOME,
    LEFT,
    RESET,
    REVIEW,
    RIGHT,
    RULE,
    UP,
    ChoiceList,
    cell_width,
    fit,
    pair,
    prose,
    wording_note,
)

from canvas import Canvas, Scrollbar, TEAL, GOLD, PURPLE, TEXT, BG, SELECTED, SKY
from components import label
from compose import MAX_WORK
from context_selector import source_issue
from neighbors import card_summary
from preview import ContextPreview, column_pair, joined_names
from questions import Reask

from keys import LIST, TRANSCRIPT, PGUP, PGDN, Picker, scroll


def cell(style, text, width):
    return style + fit(text, width) + RESET


def ids(numbers):
    return "  ".join(map(label, numbers))


class CardLinks(NamedTuple):
    text: str
    work: tuple = ()

    def at(self, offset):
        for match in CARD.finditer(self.text):
            if match.start() <= offset < match.end():
                return match[0]


class Inspection:
    """Use the same scroll bounds for rendering and consecutive keystrokes."""

    def __init__(self, key, inputs, column, targets):
        self.key, self.inputs = key, inputs
        self.column, self.targets = column, targets
        self.cursor = bool(inputs.tray or targets)
        self.first = (
            min(next(iter(inputs.anchors)), inputs.page - 1)
            if self.cursor and inputs.left
            else 0
        )
        # The shorter column stays at its end as the other one scrolls.
        self.card_limit = max(0, len(column) - inputs.height)
        self.last = len(inputs.rows) - 1 if self.cursor else inputs.limit
        self.limit = self.last + max(0, self.card_limit - inputs.limit)

    def clamp(self, page):
        return max(self.first, min(page, self.limit))

    def selected(self, cursor):
        return self.inputs.anchors.get(min(cursor, self.last))

    def target(self, cursor):
        return self.targets.get(self.selected(cursor))

    def on_card(self, cursor):
        # The action menu belongs to the card on the left, not a read-only row.
        return not self.cursor or self.selected(cursor) in (None, label(self.key[0]))


class Project:
    def __init__(self, panel, current=None):
        self.panel = panel
        self.board = panel.board
        self.parts = panel.parts
        self.canvas = Canvas()
        # Opening a card from the sidebar is an explicit jump. A plain
        # /decisions starts at the right edge of the map.
        self.open_right = not panel.focus
        self.browsed = panel.focus and isinstance(current, int)
        self.preview_revision = 0
        self.following = None
        self.bar = self.drag = None
        self.hits = []
        self.controls = []
        self.context_preview = ContextPreview()
        self.menu = None
        self.timeline = self.inspect = self.help = False
        self.reading = False
        self.reader_key = None
        self.read_top = 0
        self.read_page = 1
        self.node = current if isinstance(current, int) else None
        self.number = (
            self.parts.root(self.node)
            if self.node and (self.node > 0 or self.node in self.parts.items)
            else None
        )
        self.clear_seq = None
        self.inspection = None
        self.page = self.start = 0
        self.page_size = 1
        self.trail = deque(maxlen=256)
        self.picks = {}
        self.review_key = self.review_action = None
        self.seen = None
        self.answer_key = None
        self.answer_notices = {}
        self.refresh_alternatives()
        self.sync()

    def refresh_alternatives(self):
        from trials import alternatives

        self.routes_by_id = defaultdict(list)
        for trial in alternatives(self.board):
            if not trial.data.get("archived") and trial.data["state"] != "merged":
                self.routes_by_id[trial.root].append((trial.name, trial.data["text"]))
        self.route_rows = min(3, max(map(len, self.routes_by_id.values()), default=0))

    def available(self, node):
        return node in self.graph.position or (
            node in self.parts.items and self.parts.root(node) in self.graph.position
        )

    def answer_notice(self, node, *, width=None):
        """Use the same version check as Main, only for visible discussions."""
        # A final message can arrive before a turn fails, or remain on disk
        # after a rewind. Neither case still has live source versions.
        item = self.parts.items.get(node)
        if item and item["state"] in (
            "interrupted",
            "failed",
            "reverted",
            "unverified",
        ):
            return item["state"].capitalize()
        link = self.parts.links.get(node)
        if not link or not link.sources:
            return ""
        composer = self.panel.composer
        if not composer:
            return "Unverified"
        key = self.board.seq, self.board.input_version, self.parts.version
        if key != self.answer_key:
            self.answer_key = key
            self.answer_notices.clear()
        if node not in self.answer_notices:
            issue = source_issue(composer.decision_index(), link.sources)
            short = note = ""
            if issue:
                state, source = issue
                if state == "superseded":
                    short = f"Outdated · {label(source)}"
                    note = short + " context changed"
                else:
                    short = f"Unverified · {label(source)}"
                    note = short + " unavailable"
            self.answer_notices[node] = short, note
        short, note = self.answer_notices[node]
        return short if width is not None and len(note) > width else note

    def sync(self):
        if not self.inspect:
            self.inspection = None
        self.panel.sync_graph()
        self.graph = self.panel.graph
        if self.neighbors and self.neighbors.version != self.panel.graph_seq:
            self.menu = None
            self.panel.message = "Connections changed. Open the card again."
        if self.menu and self.menu.inputs_changed(self.board):
            self.menu = None
            self.panel.message = "Inputs changed. Open the card again."
        if self.panel.graph_native and self.panel.composer:
            work = self.panel.composer.valid(self.panel.composer.work)
            if work != self.following and not self.modal and not self.panel.focus:
                self.following = work
                if work and not self.browsed and not self.picks:
                    self.select(work[0])
                    self.browsed = False
        if self.seen == self.board.seq:
            return
        self.seen = self.board.seq
        self.has_reviews = any(
            len(span) > 1 and span[1] > 1
            for row in self.board.rows.values()
            if (span := row.get("review_span"))
        )
        if self.menu and (
            self.number not in self.graph.position
            or self.board.rows[self.number]["revision"] != self.menu.revision
        ):
            self.menu = None
            self.panel.message = "Card changed. Open its actions again."
        self.order = None
        self.picks = {n: None for n in self.picks if self.available(n)}
        if self.number not in self.graph.position:
            self.inspect = False
            self.browsed = False
            self.number = next(
                (n for n in self.graph.timeline if self.panel.candidates.get(n)), None
            )
            if self.number is None and self.graph.key_path:
                self.number = self.graph.key_path[0]
            if self.number is None:
                self.number = next(
                    (n for n in self.graph.timeline if n in self.panel.candidates), None
                )
            if self.number is None and self.graph.timeline:
                self.number = self.graph.timeline[-1]
            self.node = self.number
            self.page = 0

    def ask_clear(self):
        if self.board.empty:
            raise ValueError("Nothing to clear in this thread")
        if self.panel.bridge and (
            self.panel.bridge.submissions
            or self.panel.bridge.questions
            or self.panel.bridge.answers
        ):
            raise ValueError("Wait for the current request to finish")
        self.clear_seq = self.board.seq, self.board.input_version
        self.clear_picker = Picker(["Cancel", "Clear this chat’s map"])

    def remember(self, preview=None):
        self.trail.append((self.node, preview, self.canvas.overview, self.canvas.origin))

    def visit(self, n):
        """Browse a branch and preserve the previous preview for Return."""
        self.remember((tuple(self.picks), self.browsed))
        self.picks.clear()
        self.select(n)

    def select(self, n):
        self.controls.clear()
        self.hits.clear()
        self.canvas.hover = None
        self.preview_revision += 1
        self.browsed = True
        self.open_right = False
        self.node = n
        self.number = self.parts.root(n)
        self.page = 0

    @property
    def single_card(self):
        return len(self.graph.timeline) == 1 and not self.parts.items

    @property
    def showing_details(self):
        return self.inspect and not (
            self.reading
            or self.help
            or self.panel.editing
            or self.clear_seq is not None
        )

    @property
    def covers_map(self):
        return (
            self.canvas.overview
            and self.panel.captured
            and bool(self.menu or self.showing_details)
        )

    @property
    def modal(self):
        return bool(
            self.panel.editing
            or self.panel.dialog
            or self.menu
            or self.reading
            or self.inspect
            or self.help
            or self.timeline
            or self.clear_seq is not None
        )

    def prompt_selection(self):
        """Snapshot the preview, leaving it in place until Codex consumes the input."""
        if (self.browsed or self.picks) and self.node:
            return tuple(dict.fromkeys((self.node, *self.picks)))

    @property
    def action_nodes(self):
        """An untouched cursor represents the saved fork. A preview wins in full."""
        if selected := self.prompt_selection():
            return selected
        work = self.panel.composer.work if self.panel.composer else ()
        return work if work and work[0] == self.node else (self.node,)

    @property
    def review_picks(self):
        """Notes can belong to a selection, but never to a joined review."""
        return self.review_group(self.action_nodes)

    def review_group(self, nodes):
        if (
            not (self.picks or self.panel.graph_native)
            or not 1 < len(nodes) <= MAX_WORK
        ):
            return ()
        return nodes[1:] if all(n > 0 for n in nodes) else ()

    @property
    def selected_review(self):
        """One map, one selection. Never use just the first card of a group."""
        if (
            not self.node
            or self.node < 0
            or not (self.panel.review_count or self.board.reviews.corrections)
        ):
            return None
        nodes = self.action_nodes
        if len(nodes) > 1:
            if not self.review_group(nodes):
                return None
        elif not self.panel.candidates.get(self.node):
            return None
        saved = bool(
            not self.browsed
            and not self.picks
            and self.panel.composer
            and nodes == self.panel.composer.work
        )
        key = self.panel.graph_seq, nodes, saved
        if self.review_key != key:
            paths = self.board.path_reviews(
                self.node, also=nodes[1:], parents=self.graph.parents
            )
            path = next(paths, None)
            self.review_action = None
            if path and (path.also or not path.read_only_tip) and not next(paths, None):
                self.review_action = ReviewTarget.for_path(path, saved=saved)
            self.review_key = key
        return self.review_action

    def refresh_targets(self, tip, also):
        """Recheck an implicit group against the saved work, including other clients."""
        saved = (tip, *also) if also and not self.prompt_selection() else None
        self.board.refresh(expected_nodes=saved)
        if self.node != tip or (also and self.review_picks != also):
            raise ValueError("Inputs changed. Open this card again.")

    def open_address(self, cards, *, focus=False):
        """Restore an explicit, one-use preview. Never commit a partial selection."""
        try:
            nodes = card_ids(cards, MAX_WORK)
        except ValueError as exc:
            return self.panel.notice(str(exc))
        for node in nodes:
            if not self.available(node):
                return self.panel.notice(f"{label(node)} unavailable · Check the graph")
        if focus:
            self.visit(nodes[0])
            self.panel.focus = True
            self.panel.message = ""
        else:
            self.select(nodes[0])
        self.picks = dict.fromkeys(nodes[1:])
        self.panel.repaint()

    def consume_preview(self, nodes, revision):
        # The cursor can move again while Codex waits for a tool to finish.
        if self.preview_revision == revision and self.prompt_selection() == nodes:
            self.picks.clear()
            self.browsed = False
        self.panel.repaint()

    def resume_work(self):
        """Leave the working position and any submitted input alone."""
        self.preview_revision += 1
        self.inspect = False
        self.inspection = None
        self.panel.focus = False
        self.browsed = False
        self.following = None
        self.picks.clear()

    def fits_workspace(self, height, width, *, fullscreen):
        """Keep short interactions above chat and restore the list after Esc."""
        ui = self.panel
        if ui.editing and not ui.dialog:
            return True
        if height < 10:
            return False
        if not ui.dialog:
            return self.showing_details or (not fullscreen and self.menu)
        if fullscreen:
            return False
        if getattr(ui.dialog, "shortcut", None):
            if len(ui.dialog.path.nodes) > height - 4:
                return False
        elif not getattr(ui.dialog, "allow_split", False):
            return False
        # Keep the confirmation above chat only if all of its wrapped text fits.
        ui.dialog.render(ui, height, width, erase=True)
        return not ui.dialog.limit

    def workspace_lines(self, height, width, *, inline=False, split=False):
        ui = self.panel
        ui.caret = None
        self.hits.clear()
        self.controls.clear()
        captured = ui.captured
        if not captured:
            self.canvas.hover = None
        self.sync()
        if captured and ui.dialog:
            self.bar = None
            return ui.dialog.render(ui, height, width, erase=split)
        if captured and ui.editing:
            self.bar = None
            return self.editor(height, width)
        if captured and (self.menu or self.showing_details):
            self.bar = None
            return (
                self.action_lines(height, width)
                if self.menu
                else self.inspector(height, width, split=split)
            )
        opening = self.open_right
        lines = self.context_preview.workspace(
            self, max(1, height - 1), width, split=split
        )
        if opening:
            self.browsed = False
        if captured and height <= 2:
            self.hits.clear()
            self.controls.clear()
            # A short split can leave room for a title but no map. Keep
            # both the focused card and the way back to chat visible.
            card = "No active decisions"
            if self.node:
                text = self.canvas.body(self, self.node).replace("\n", " ")
                card = f"{label(self.node)}  {text}"
            if height == 1:
                hint = "Esc" if width < 14 else "Esc Chat"
                self.navigation(hint, height, width)
                card = hint + "  " + card
            lines[0] = cell(TEAL + BOLD, card, width)
        if height == 1:
            return lines
        if ui.bridge.native_prompt:
            hint = "Codex is waiting for your response below"
        elif ui.side_open:
            hint = "Close the side chat to use /decision"
        elif ui.focus:
            hint = "Esc Chat"
            if ui.message:
                hint += "   " + ui.message
            elif self.node:
                if not self.single_card:
                    hint += "   ↑↓←→ Move"
                hint += "   Enter"
                if height > 2:
                    linked = self.canvas.layout.routes.get(self.node)
                    action = " Connections" if linked else " Actions"
                    if len(hint + action) + 2 <= width:
                        hint += action
            elif self.tracking and self.board.can_undo_clear:
                hint += "   Enter Restore"
            self.navigation(
                "  Esc Chat" if ui.message else "  " + hint,
                height,
                width,
                enter=ENTER if self.node else None,
            )
            # Keep the word Zoom in the same cells in both views.
            start = width - len("Zoom out") - 2
            if (
                self.node
                and not ui.message
                and height > 2
                and start >= len(hint) + 6
                and (zoom := self.zoom_label)
            ):
                # A jump out of an existing preview can be reversed without
                # reopening Connections. Keep Zoom in the same cells.
                if self.browsed and self.trail:
                    previous, preview, _, _ = self.trail[-1]
                    back = "‹ Back"
                    x = start - len(back) - 4
                    if (
                        x >= len(hint) + 6
                        and preview
                        and any(preview)
                        and self.available(previous)
                        and all(map(self.available, preview[0]))
                    ):
                        hint = hint.ljust(x - 2) + back
                        self.controls.append((height - 1, x, x + len(back), "return"))
                hint = hint.ljust(start - 2) + zoom
                self.controls.append((height - 1, start, start + len(zoom), "scale"))
        elif ui.message:
            hint = ui.message
        else:
            hint = "/decision Graph"
            if self.board.read_only and self.node:
                hint += "   " + self.board.read_only
            elif self.node and (self.browsed or self.picks):
                names = " + ".join(map(label, dict.fromkeys((self.node, *self.picks))))
                hint += f"   Next input · {names}"
            else:
                hint += "   ↑↓ Inputs"
                hint += "   Ctrl+T Chat" if inline else "   PgUp/PgDn Chat"
        style = REVIEW if ui.message else TEAL + BOLD if ui.captured else DIM
        lines.append(cell(style, "  " + hint, width))
        return lines

    @property
    def zoom_label(self):
        if self.timeline or self.inspect:
            return None
        # Keep the way back even if a map shrinks to a single card.
        if self.canvas.overview:
            return "Zoom in"
        return None if self.single_card else "Zoom out"

    @property
    def clickable(self):
        return bool(self.controls or self.bar or self.hits)

    def addresses(self, x, y, text, *, work=()):
        """Register a generated label run. Resolve the clicked ID only on press."""
        if text and self.panel.focus and not self.board.read_only:
            self.controls.append((y, x, x + len(text), CardLinks(text, work)))

    def navigation(self, hint, height, width, *, enter=None):
        """Only register visible navigation labels. A confirmation still needs Enter."""
        for caption, key in (("Esc", ESC), ("Enter", enter)):
            if key is None:
                continue
            start = hint.find(caption)
            if start >= 0 and start + len(caption) <= width:
                name = hint[start:].partition("  ")[0]
                self.controls.append(
                    (height - 1, start, min(start + len(name), width), key)
                )

    @property
    def map_current(self):
        return not self.modal and self.canvas.token == (
            self.board.seq,
            self.parts.version,
        )

    @property
    def tracking(self):
        """Display only. Input and writes check the live board."""
        return not self.board.read_only and self.panel.tracking

    @property
    def pointing(self):
        if self.neighbors:
            return bool(self.neighbors.hits)
        return bool(
            self.canvas.overview and not self.modal and self.node and self.canvas.points
        )

    @property
    def neighbors(self):
        if self.menu and not self.menu.parent:
            return self.menu.neighbors

    def open_neighbor(self, node):
        """Only a confirmed hop updates the one-use preview."""
        local = self.neighbors
        self.board.refresh()
        self.parts.refresh(if_changed=True)
        self.sync()
        if (
            not local
            or local is not self.neighbors
            or self.panel.graph_seq != local.version
            or self.node != local.node
        ):
            self.menu = None
            self.panel.message = "Connections changed. Open the card again."
            return
        self.remember()
        if node < 0:
            self.timeline = False
        self.select(node)
        self.menu = Actions(self)

    def mouse(self, button, x, y, released):
        bar = self.bar
        if released:
            self.drag = None
            return
        if self.panel.dialog or self.clear_seq is not None:
            return
        if button == 0 and self.panel.focus:
            for row, left, right, key in self.controls:
                if row == y and left <= x < right:
                    if isinstance(key, CardLinks):
                        address = key.at(x - left)
                        if (
                            not address
                            or not self.map_current
                            or not self.board.enabled
                        ):
                            return
                        # Work can advance without changing the displayed graph.
                        c = self.panel.composer
                        if key.work and (not c or key.work != c.valid(c.work)):
                            return
                        if (
                            self.picks
                            or not self.browsed
                            or address != label(self.node)
                        ):
                            self.open_address(address, focus=True)
                    elif key in ("details", "scale", "pixels", "return"):
                        self.controls.clear()
                        if not self.map_current:
                            return
                        self.canvas.hover = None
                        self.act(key)
                        if key == "details":
                            # Context links land on the input list. Its row
                            # depends on the width of the first details frame.
                            self.page = None
                        self.panel.repaint()
                    else:
                        self.panel.key(key)
                    return
            if self.showing_details and self.inspection and not self.menu:
                if self.inspection.key[1] == (self.board.seq, self.parts.version):
                    if (row := self.inspection.inputs.hit(x, y)) is not None:
                        self.page = row
                        self.panel.repaint()
                return
        if local := self.neighbors:
            item = local.hit(x, y)
            if button == 35 and item != local.hover:
                local.hover = item
                self.panel.repaint()
            elif button == 0 and item:
                from bridge import ERRORS

                try:
                    self.open_neighbor(item[2])
                except ERRORS:
                    self.panel.message = "Could not open the card"
                self.panel.repaint()
            return
        if self.panel.editing or not self.map_current:
            return
        if button == 0 and self.panel.focus:
            for left, right, top, bottom, node in self.hits:
                if left <= x < right and top <= y < bottom:
                    if node is None:
                        self.act("cancel_preview")
                    else:
                        self.select(node)
                    self.panel.repaint()
                    return
        if self.pointing:
            point = self.canvas.points.get((x, y - self.canvas.offset))
            if button == 35:
                if point != self.canvas.hover:
                    self.canvas.hover = point
                    self.panel.repaint()
                return
            if button == 0 and point is not None:
                self.select(point)
                self.panel.repaint()
                return
        if not bar:
            self.drag = None
            return
        current = self.canvas.origin[0]
        if button == 0 and y == bar.row and 0 <= x < bar.width:
            thumb = bar.width - bar.travel
            grip = x - bar.start(current)
            if 0 <= grip < thumb:
                self.drag = grip
                return
            self.drag = thumb // 2
            offset = bar.offset(x - self.drag)
        elif button == 32 and self.drag is not None:
            offset = bar.offset(x - self.drag)
        elif button in (66, 67, 68, 69) or (y == bar.row and button in (64, 65)):
            # Horizontal wheel, shifted vertical wheel, or wheel over the bar.
            offset = current + (1 if button % 2 else -1)
        else:
            return
        offset = max(0, min(offset, bar.limit))
        if offset != current:
            self.canvas.slide(self, offset, bar.shown)
            self.panel.repaint()

    def undo(self):
        self.board.undo_clear()
        self.parts.refresh()
        self.panel.message = "Decisions restored"

    def key(self, key):
        ui = self.panel
        self.controls.clear()
        self.drag = None
        self.canvas.hover = None
        if isinstance(key, ReviewTarget):
            if self.map_current and self.tracking:
                key.open(ui, shortcut=True)
            return
        if self.clear_seq is not None:
            choice = self.clear_picker.choose(key)
            if choice is None and key not in ("y", "Y", "n"):
                return
            if key == "2":
                return
            (seq, version), self.clear_seq = self.clear_seq, None
            if key in ("y", "Y") or (key == ENTER and self.clear_picker.index == 1):
                self.board.clear(
                    seq, intent_version=version[0], result_version=version[1]
                )
                if ui.composer:
                    ui.bridge.forget_inputs()
                    ui.composer.drop_focus()
                    ui.composer.work = ()
                    ui.composer.full = False
                self.trail.clear()
                self.start = 0
                ui.message = "Map cleared"
            else:
                ui.message = "Clear cancelled"
            return
        if ui.editing:
            ui.editor(key)
            return
        menu = self.menu
        if isinstance(key, int):
            if not menu:
                return
            self.board.refresh()
            self.parts.refresh(if_changed=True)
        self.sync()
        if menu and not self.menu:
            return
        graph, n = self.graph, self.number
        if self.menu:
            if isinstance(key, int):
                if menu.neighbors.version != ui.graph_seq:
                    self.menu = None
                    ui.message = "Card changed. Open its actions again."
                    return
            elif local := self.neighbors:
                if local.move(key):
                    return
                if key == ENTER and local.current:
                    self.open_neighbor(local.current[2])
                    return
            command = self.menu.choose(key, self)
            if command:
                self.menu = None
                if command != ESC:
                    self.act(command)
            return
        if self.reading:
            if key in (TRANSCRIPT, ESC, "q", "\x03"):
                self.reading = False
            elif (top := scroll(key, self.read_top, self.read_page)) is not None:
                self.read_top = top
            return
        if key == "?" or self.help:
            self.help = not self.help
            return
        key = LIST.get(key, key)
        if self.inspect and key != TRANSCRIPT:
            if key in (ESC, "q"):
                self.inspect = False
                return
            if key != ENTER:
                if (page := scroll(key, self.page or 0, self.page_size)) is not None:
                    self.page = self.inspection.clamp(page) if self.inspection else page
                return
            if self.inspection:
                if target := self.inspection.target(self.page):
                    return target.open(self)
                if not self.inspection.on_card(self.page):
                    return
        if key == ENTER:
            if n is not None:
                self.menu = Actions(self)
                return
            if not self.board.enabled:
                ui.command("on")
                return
            if self.board.can_undo_clear:
                self.undo()
                return
            key = ESC
        if key in (ESC, "q"):
            if self.timeline and ui.workspace:
                self.timeline = False
                return
            if ui.workspace:
                ui.focus = False
                return
            ui.last_node = self.node
            ui.project = None
            ui.focus = False
            if n is not None and ui.in_graph:
                ui.go_to(n)
            return
        if n is None:
            return
        if key == TRANSCRIPT:
            self.act("read")
        elif key in (UP, DOWN, LEFT, RIGHT) and not self.timeline:
            if self.canvas.token != self.canvas.layout_key(self):
                # A burst of arrows can arrive before the next frame.
                # Refresh changed data without painting a throwaway map.
                self.canvas.prepare(self, 80, workspace=ui.workspace)
            self.canvas.move(
                self, int(key in (UP, DOWN)), 1 if key in (RIGHT, DOWN) else -1
            )
        elif key in (HOME, END, UP, DOWN, PGUP, PGDN):
            pos = graph.position[n]
            step = getattr(self, "visible_rows", 1)
            pos = {
                HOME: 0,
                END: len(graph.timeline) - 1,
                UP: pos - 1,
                DOWN: pos + 1,
                PGUP: pos - step,
                PGDN: pos + step,
            }[key]
            self.select(graph.timeline[max(0, min(pos, len(graph.timeline) - 1))])
        elif key in (LEFT, RIGHT):
            self.jump_key(key == RIGHT)

    def jump_key(self, forward):
        keys = self.graph.key_path
        if not keys:
            self.panel.message = "No key decisions"
            return
        i = (
            bisect_right(keys, self.number)
            if forward
            else bisect_left(keys, self.number) - 1
        )
        self.select(keys[i % len(keys)])

    def act(self, action):
        """Dispatch named menu actions separately from input bytes."""
        ui, graph, n = self.panel, self.graph, self.number
        row = self.board.rows[n]
        if isinstance(action, ReviewTarget):
            action.open(ui, at=n)
        elif isinstance(action, Reask):
            from impact import ReaskPage

            ui.dialog = ReaskPage(self.parts, action)
        elif isinstance(
            action, (BranchTarget, BlockerTarget, InputTarget, OriginTarget)
        ):
            action.open(self)
        elif isinstance(action, RemoveLink):
            self.board.remove_link(
                action.source,
                action.source_revision,
                action.target,
                action.target_revision,
            )
            ui.message = f"Removed link {tag(action.source)} ↔ {tag(action.target)}"
        elif action == "trials":
            from trial_view import Alternatives

            ui.dialog = Alternatives(ui, row)
        elif action == "repair":
            ui.preview_repair(n)
        elif action == "review":
            from impact import Impact

            ui.dialog = Impact(ui, self.board.review_before(n))
        elif action == "enable":
            ui.command("on")
        elif action == "cancel_preview":
            self.timeline = self.inspect = False
            self.drag = self.canvas.hover = None
            self.resume_work()
        elif action in ("work", "unfocus"):
            ui.composer.use((self.node, *self.picks) if action == "work" else ())
            self.picks.clear()
            self.browsed = False
            self.inspect = False
            if ui.workspace:
                self.timeline = False
                ui.focus = False
            else:
                self.key(ESC)
                ui.visible = True
            ui.message = (
                ("Applies to your next input" if ui.bridge.turn else "")
                if ui.composer.caption
                else "Full conversation"
            )
        elif action == "read":
            self.reading = True
            self.read_top = 0
        elif action == "timeline":
            self.timeline = not self.timeline
            self.inspect = False
            self.select(n)
        elif action == "details":
            self.inspect = not self.inspect
            self.inspection = None
            self.page = 0
        elif action == "scale":
            self.inspect = False
            self.canvas.zoom()
            self.bar = self.drag = None
        elif action == "pixels":
            from map_view import MapView

            ui.dialog = MapView(self)
        elif action == "unpick_all":
            self.preview_revision += 1
            self.picks.clear()
        elif action == "pick":
            self.preview_revision += 1
            if self.node in self.picks:
                del self.picks[self.node]
            elif len(self.picks) >= MAX_WORK - 1:
                ui.message = "Up to seven selected cards plus the current card"
            else:
                self.picks[self.node] = None
        elif action in ("ask", "note", "edit"):
            ui.begin(
                row, {"ask": "Ask", "note": "Add", "edit": "Edit"}[action], self.node
            )
        elif action == "frontier":
            tips = graph.frontier_path
            if tips:
                self.select(
                    tips[(tips.index(n) + 1) % len(tips)]
                    if n in graph.frontier
                    else tips[0]
                )
        elif action == "next_key":
            self.jump_key(True)
        elif action == "return":
            while self.trail:
                previous, preview, overview, origin = self.trail.pop()
                if self.available(previous) and (previous > 0 or not self.timeline):
                    if preview:
                        picks, browsed = preview
                        if not all(map(self.available, picks)):
                            continue
                        self.picks = dict.fromkeys(picks)
                    self.select(previous)
                    # Pan will still clamp the position after a resize.
                    if overview == self.canvas.overview:
                        self.canvas.origin = origin
                    if preview:
                        self.browsed = browsed
                    return
            ui.message = "No earlier jump"
        elif action == "next":
            first = self.order is None
            if first:
                self.order = graph.priorities(ui.candidates)
            if not self.order:
                ui.message = "All decisions processed"
            else:
                idx = (
                    self.order.index(n) + 1
                    if n in self.order and (not first or self.order[0] == n)
                    else 0
                )
                self.select(self.order[idx % len(self.order)])
        elif action in ("mark", "auto") and self.node > 0:
            self.board.change(
                row, key_override=None if action == "auto" else not is_key(row)
            )
            ui.message = (
                "Key status follows Main"
                if action == "auto"
                else "Key status set by you"
            )
        elif action == "accept" and self.node > 0 and n in ui.candidates:
            accepted = self.board.change(
                row, aligned=True, processed=True, needs_review=False
            )
            ui.message = f"{tag(n)} accepted locally"
            if accepted.get("review_span") != row.get("review_span"):
                ui.message += f" · {len(self.board.reviews.pending(n))} to review"

    def path(self, height, width):
        graph = self.graph
        if not graph.timeline:
            return [cell(DIM, "  No active decisions", width)]
        selected = graph.position[self.number]
        stride = 2 if height >= 12 else 1
        capacity = max(1, (height + stride - 1) // stride)
        self.start = max(0, min(self.start, selected, len(graph.timeline) - capacity))
        self.start = max(self.start, selected - capacity + 1)
        result = []
        for i in range(self.start, min(self.start + capacity, len(graph.timeline))):
            number = graph.timeline[i]
            row = self.board.rows[number]
            active = number == self.number
            key = is_key(row)
            state = self.panel.card_status(number)
            mark = "★" if key else "●" if active else "◇"
            tone = GOLD if key else TEAL if active else DIM
            base = SELECTED if active else DIM if processed(row) else TEXT
            start = ("› " if active else "  ") + tone + mark + " " + RESET
            available = width - 4
            label = f"{tag(number)}  {self.panel.card_text(number)}"
            extras = graph.references[number] or [
                p
                for p in graph.parents[number]
                if graph.position[number] != graph.position[p] + 1
            ]
            badge = (
                ("↗ " + tag(extras[0]) + "  " if extras and available >= 24 else "")
                + state
                + " "
            )
            shade = (
                REVIEW
                if state == "?"
                else PURPLE if extras else TEAL if state == "✓" else DIM
            )
            result.append(
                start
                + cell(base, label, max(1, available - len(badge)))
                + cell((BG if active else "") + shade, badge, len(badge))
            )
            if stride == 2 and i + 1 < len(graph.timeline):
                result.append(" " * width)
        return result[:height]

    def card_info(self, height, width):
        ui, n = self.panel, self.number
        if n is None:
            return []
        if n in ui.held:
            lines = [(REVIEW, f"{tag(n)}   {ui.card_text(n)}")]
            lines.extend((DIM, s) for s in prose(ui.hold_hint(n), width))
            return lines
        row = self.board.rows[n]
        val = row["value"]
        group = " / ".join(val["group"])
        note = wording_note(row) if not row.get("needs_review") else ""
        state = (
            "Review"
            if row.get("needs_review")
            else "Processed"
            if processed(row)
            else ""
        )
        title = tag(n) + (" ★" if is_key(row) else "")
        if val.get("title") and val["title"] != val["decision"]:
            title += "  " + val["title"]
        if note and not val.get("title"):
            state = note
        if state and width > len(state) + 5:
            title = fit(title, width - len(state) - 1) + " " + state
        lines = [(GOLD if is_key(row) else ACCENT, title)]
        if group:
            lines.append((DIM, group))
        body = val["decision"]
        if note and val.get("title"):
            body = note + " · " + body
        lines += [(BOLD, line) for line in prose(body, width)]
        for heading, value in (("Why", val["reason"]), ("Impact", val["impact"])):
            if value:
                lines.extend([("", ""), (TEAL, heading)])
                lines.extend((TEXT, line) for line in prose(value, width))
        links = []
        for heading, nodes in (
            ("Depends on", self.graph.parents[n]),
            ("Affects", ui.affected(n)),
            ("Derived from", self.graph.origins[n]),
            ("Led to", self.graph.derived.get(n, ())),
            ("Related", self.graph.related(n)),
        ):
            if nodes:
                shade = PURPLE if heading == "Related" else TEAL
                links.extend(
                    (shade, s) for s in prose(f"{heading:14}{ids(nodes)}", width)
                )
        if links:
            lines.append(("", ""))
            lines.extend(links)
        if not self.inspect and self.graph.key_path and height - len(lines) >= 5:
            room = min(6, height - len(lines) - 2)
            keys = self.graph.key_path
            offset = max(0, min(len(keys) - room, bisect_left(keys, n) - room // 2))
            lines.extend([("", ""), (GOLD, "Key decisions    ← →")])
            for other in keys[offset : offset + room]:
                choice = ui.card_text(other)
                lines.append(
                    (
                        GOLD if other == n else DIM,
                        ("› " if other == n else "  ") + tag(other) + "  " + choice,
                    )
                )
        return lines

    def material(self, width):
        item = self.parts.items[self.node]
        notice = self.answer_notice(self.node)
        status = notice or item["state"].upper()
        lines = [
            (
                REVIEW if notice else SKY,
                f"{label(self.node)}   {status}    ← {label(item['parent'])}",
            ),
            ("", ""),
        ]
        lines.extend((BOLD, s) for s in prose(item["text"], width))
        if derived := self.graph.derived.get(self.node):
            lines.append((SKY, "LED TO  " + ids(derived)))
        if item["answer"]:
            heading = (REVIEW, "Earlier answer") if notice else (TEAL, "MAIN")
            if item["state"] == "unverified":
                heading = (REVIEW, "Local reply · Inputs unverified")
            lines.extend([("", ""), heading])
            for line in item["answer"].splitlines():
                lines.extend((TEXT, s) for s in prose(line, width))
        for answer in self.parts.earlier_answers(self.node):
            lines.extend([("", ""), (DIM, "Earlier answer")])
            for line in answer.splitlines():
                lines.extend((DIM, s) for s in prose(line, width))
        return lines

    def detail(self, height, width):
        lines = self.card_info(height, width)
        if len(lines) > height and height >= 3:
            lines[height - 1] = (DIM, "View details for more")
        return [cell(style, s, width) for style, s in lines[:height]]

    def inspector(self, height, width, *, split=False):
        """Keep one layout until the selected request, graph or screen changes."""
        preview = self.context_preview
        enabled = self.panel.composer and self.tracking
        if enabled:
            preview.update(self, workspace=self.panel.workspace)
        right = min(72, width * 2 // 5) if enabled and width >= 100 else 0
        left = width - right - 5 if right else width
        room, cols = max(1, height - 1), right or width
        request = (
            (preview.key, preview.nodes, preview.history_error) if enabled else None
        )
        key = self.node, self.panel.graph_seq, height, width, request
        if self.node < 0 and self.parts.items[self.node]["reply_meta"].get("reasked"):
            # Withdrawing an older turn can leave the active answer untouched.
            key += (self.board.read_version,)
        if not self.inspection or key != self.inspection.key:
            selected = self.inspection.selected(self.page) if self.inspection else None
            card = (
                self.material(left) if self.node < 0 else self.card_info(height, left)
            )
            if enabled and not right:
                card.append(("", ""))
            inputs = ChoiceList(
                preview.details(self, cols) if enabled else (),
                cols,
                room,
                min(6, room // 3) if room >= 9 and cols >= 34 else 0,
                before=() if right else card,
                left=width - cols,
            )
            column = [cell(style, text, left) for style, text in card] if right else []
            targets = (
                InputTarget.projected(self, preview)
                if enabled and room >= 3 and cols >= 20
                else {}
            )
            self.inspection = Inspection(key, inputs, column, targets)
            if selected:
                self.page = inputs.locate(selected)
            if self.page is None:
                # Context opens at the request. The menu starts at the card.
                inputs.top = min(inputs.limit, inputs.start)
                self.page = inputs.top
                if self.inspection.cursor:
                    self.page = min(
                        next(iter(inputs.anchors)), self.page + inputs.page - 1
                    )

        layout = self.inspection
        inputs, column = layout.inputs, layout.column
        self.page = layout.clamp(self.page)
        if right and self.page == layout.first:
            inputs.top = 0
        self.page_size = inputs.page
        if layout.cursor:
            rows = inputs.visible(min(self.page, layout.last))
            start = inputs.top + max(0, self.page - layout.last)
        else:
            first = min(self.page, inputs.limit)
            rows = inputs.rows[first : first + room]
            start = self.page
        out = [style + fit(text, cols, pad=not split) + RESET for style, text in rows]
        out += [" " * cols if not split else ""] * (room - len(out))
        if right:
            blank = " " * left
            out = [
                column_pair(
                    column[i] if i < len(column) else blank, line, width - right, split
                )
                for i, line in enumerate(out, min(start, layout.card_limit))
            ]
        hint = "  Enter Actions    Esc Back" if width >= 27 else "Enter  Esc"
        if target := layout.target(self.page):
            action = (
                f"Review {label(target.review)}"
                if target.review
                else f"Edit {label(target.source)}"
            )
            hint = self.hints(width, "↑↓ Scroll", action, "Back")
            tips = (target.tip, *target.also)
            prefix = "For " if target.review else "Review "
            status = prefix + joined_names(tips, width - len(hint + prefix) - 1)
        else:
            status = self.work_caption()
            if not layout.on_card(self.page):
                hint = "  ↑↓ Scroll    Esc Back" if width >= 23 else "↑↓  Esc"
            elif layout.limit:
                hint = self.hints(width, "↑↓ Scroll", "Actions", "Back")
            if layout.limit and not layout.cursor:
                position = (
                    f"{self.page + 1}–{self.page + room} / {layout.limit + room}  "
                )
                status = (
                    status + position
                    if len(hint + status + position) < width
                    else position
                )
        if self.panel.message:
            out.append(cell(REVIEW, self.panel.message, width))
        else:
            self.navigation(hint, height, width, enter=ENTER)
            # Clear the previous action and skip the gap to the right caption.
            if split and status and (gap := width - cell_width(hint + status)) > 10:
                out.append(ACCENT + hint + f"\033[K\033[{gap}C" + status + RESET)
            else:
                out.append(cell(ACCENT, pair(hint, status, width), width))
        return out[-height:]

    def reading_lines(self, width):
        """Full choices in one scroll, with attachments beneath their root."""
        by_root = defaultdict(list)
        for node, item in self.parts.items.items():
            by_root[item["root"]].append(node)
        tag_cols = max(7, len(tag(self.board.high_id)) + 4)
        title_cols = min(25, width // 4) if width >= 66 else 0
        margin = min(width - 4, tag_cols + title_cols)
        body = width - margin
        for n in self.graph.timeline:
            for node in [n, *by_root[n]]:
                if node in self.panel.held:
                    mark, shade = "–", DIM
                    caption = (
                        "Repair inputs"
                        if node in self.board.workspace_paths.repairable
                        else "Original directory"
                    )
                    paragraphs = [self.panel.card_text(node)]
                elif node > 0:
                    row = self.board.rows[node]
                    val = row["value"]
                    mark = (
                        "?" if row.get("needs_review") else "★" if is_key(row) else "◇"
                    )
                    shade = (
                        REVIEW
                        if row.get("needs_review")
                        else GOLD if is_key(row) else TEAL
                    )
                    caption = val.get("title") or (
                        val["group"][-1] if val["group"] else ""
                    )
                    paragraphs = [val["decision"]]
                else:
                    item = self.parts.items[node]
                    shade = SKY
                    mark = "+" if item["state"] == "local" else "↳"
                    caption = "← " + label(item["parent"])
                    paragraphs = [item["text"]]
                    if item["answer"]:
                        if notice := self.answer_notice(node):
                            paragraphs.append(notice + " · Earlier answer")
                        paragraphs.extend(item["answer"].splitlines())
                prefix = fit(f"{mark} {label(node)}", min(margin, tag_cols))
                if title_cols:
                    prefix += fit(caption, title_cols - 2) + "  "
                for index, text in enumerate(paragraphs):
                    for segment in prose(text, body):
                        yield cell(shade, prefix, margin) + cell(
                            TEXT if index == 0 else DIM, segment, body
                        )
                        prefix = ""
            yield " " * width

    def read_all(self, height, width):
        self.read_page = max(1, height - 3)
        key = self.seen, self.parts.version, self.board.input_version, width
        if self.reader_key != key:
            self.reader_key = key
            self.reader = self.reading_lines(width)
            self.read_lines = []
        # Wrap only the requested pages. A long project opens as fast as its first screen.
        if self.read_top == float("inf"):
            self.read_lines.extend(self.reader)
        else:
            want = self.read_top + self.read_page + 1 - len(self.read_lines)
            if want > 0:
                self.read_lines.extend(islice(self.reader, want))
        self.read_top = min(
            self.read_top, max(0, len(self.read_lines) - self.read_page)
        )
        visible = self.read_lines[self.read_top : self.read_top + self.read_page]
        more = self.read_top + len(visible) < len(self.read_lines)
        info = pair(
            "  Project graph   /   Read all",
            f"{len(self.graph.timeline)} choices  ",
            width,
        )
        hint = "  ↑↓ Scroll   Esc Back" if width >= 22 else "↑↓ Esc Back"
        self.navigation(hint, height, width)
        hints = pair(hint, "More ↓  " if more else "End  ", width)
        header = [cell(ACCENT, info, width)]
        if height >= 4:
            header.append(cell(RULE, "─" * width, width))
        return (
            header
            + visible
            + [" " * width] * (self.read_page - len(visible))
            + [cell(TEAL, hints, width)]
        )[-height:]

    @staticmethod
    def hints(width, move, action, back):
        hints = f"  {move}    Enter {action}    Esc {back}"
        if len(hints) <= width:
            return hints
        keys = f"Enter {action}  Esc"
        arrows = move.partition(" ")[0]
        if len(arrows) + len(keys) + 2 <= width:
            return f"{arrows}  {keys}"
        return keys if len(keys) <= width else "Enter  Esc"

    def work_caption(self):
        ui = self.panel
        if ui.composer and (caption := ui.composer.caption):
            scope = "Working" if ui.bridge.native else "Chat only"
            return f"{scope} · {caption}  "
        return ""

    def standalone_actions(self, room, width, work):
        """A card without neighbors can use the space beside its actions."""
        menu = self.menu
        if width >= 72 and room >= 5:
            right = min(56, max(33, width * 2 // 5))
            left = width - right - 3
            card = card_summary(self, self.node, menu.text, left, room)
            card.extend([" " * left] * (room - len(card)))
            actions = menu.render(room, right, x=left + 3, y=1, show_text=False)
            return [a + RULE + " │ " + RESET + b for a, b in zip(card, actions)]
        available = room - len(menu.picker.rows) - 3
        if available >= 4 and width >= 32:
            card = card_summary(self, self.node, menu.text, width, available)
            card.append(cell(RULE, "─" * width, width))
            return card + menu.render(
                room - len(card), width, y=len(card) + 1, show_text=False
            )
        return menu.render(room, width, y=1, work=work)

    def action_lines(self, height, width):
        ui = self.panel
        work = self.work_caption()
        room = max(0, height - 1)
        verb = "Confirm" if self.menu.confirm else "Select"
        enter = None if self.menu.confirm else self.menu.picker.index
        if local := self.neighbors:
            body = local.render(self, self.menu, room, width, work)
            if local.side:
                verb, enter = "Open", ENTER
            hint = self.hints(width, "←→↑↓ Choose", verb, "Map")
            if local.footer_note:
                note = fit(local.footer_note, width - cell_width(hint) - 4, pad=False)
                hint = pair(hint, note + "  ", width)
        else:
            body = []
            if height >= 6 and not self.menu.parent:
                body.append(cell(ACCENT, pair("  Project graph", work, width), width))
                body += self.standalone_actions(room - 1, width, work)
            else:
                body += self.menu.render(room, width, work=work)
            ui.caret = self.menu.caret
            hint = self.hints(width, "↑↓ Choose", verb, "Back")
            if not self.menu.picker.rows:
                hint, enter = "  Esc Back", None
        if not ui.message:
            self.navigation(hint, height, width, enter=enter)
        footer = (
            cell(REVIEW, "  " + ui.message, width)
            if ui.message
            else cell(ACCENT, hint, width)
        )
        return body + [footer]

    def editor(self, height, width):
        """A draft belongs to its target, which may be upstream of the cursor."""
        ui = self.panel
        pad = "  " if width >= 44 else ""
        cols = width - 2 * len(pad)
        value = ui.editing["value"]
        header = []
        if height >= 4 and ui.action == "Edit":
            title = f"Edit {tag(ui.target)}"
            if ui.edit_tip is not None:
                paths = "paths" if ui.edit_also else "path"
                names = " + ".join(map(tag, (ui.edit_tip, *ui.edit_also)))
                title += f"   Review {paths} to {names}"
            elif affected := ui.affected(ui.target):
                title += f"   Affects {len(affected)}"
            header.append((ACCENT, pair(title, value.get("title", ""), cols)))
            if height >= 10:
                for key, name in (("reason", "Why"), ("impact", "Impact")):
                    if text := value.get(key):
                        header.append((DIM, f"{name:<8}{text}"))
                header.append((RULE, "─" * cols))
        origin = len(header), len(pad)
        block, cursor = ui.editor_lines(
            max(2, height - len(header) - 1), cols, origin=origin
        )
        if cursor:
            ui.caret = (len(header) + cursor[0], len(pad) + cursor[1])
        if ui.options:
            verb = "↑↓ Choose   Enter preview"
        elif ui.confirm_edit():
            verb = "Enter review impact"
        elif ui.action in ("Add", "Trial"):
            verb = "Enter save locally"
        else:
            verb = "Enter send to Main"
        hint = pad + f"{verb}   Esc cancel"
        if not ui.message:
            self.navigation(hint, height, width, enter=ENTER if ui.options else None)
        lines = [cell(style, pad + text, width) for style, text in header + block]
        lines += [" " * width] * (height - len(lines) - 1)
        lines.append(
            cell(REVIEW, pad + ui.message, width)
            if ui.message
            else cell(ACCENT, hint, width)
        )
        return lines[:height]

    def render(self, height, width, *, erase=False):
        ui = self.panel
        ui.caret = None
        self.hits.clear()
        self.controls.clear()
        self.bar = None
        self.sync()
        if ui.dialog:
            return ui.dialog.render(ui, height, width, erase=erase)
        if ui.editing:
            return self.editor(height, width)
        if self.menu:
            return self.action_lines(height, width)
        if self.reading:
            return self.read_all(height, width)
        if self.showing_details:
            return self.inspector(height, width)
        graph = self.graph
        overview = self.canvas.overview and not self.modal and bool(graph.timeline)
        out = []

        def line(style, text):
            out.append(cell(style, text, width))

        state = "● ON" if self.board.enabled else "OFF · read-only"
        mode = (
            "Timeline" if self.timeline else self.canvas.map_mode if overview else "Map"
        )
        heading = f"  Project graph   /   {mode}" if width >= 52 else " Project graph"
        if overview and width < 52:
            heading = mode
        size = len(graph.timeline)
        summary = (
            f"{size} choices   ★ {len(graph.keys)} key   ? {ui.review_count} review"
        )
        status = (summary + "    " if width >= 85 else "") + state + "  "
        line(ACCENT, pair(heading, status, width))
        if height >= 17 and size and not overview:
            line(
                DIM,
                pair(
                    (
                        "  Oldest to newest"
                        if self.timeline
                        else "  ★ Key    + Material    ↳ Discussion"
                    ),
                    ("○ Open" if self.timeline else "? Review") + "   ✓ Processed  ",
                    width,
                ),
            )
        line(RULE, "─" * width)
        footer = []
        if self.clear_seq is not None:
            subject = (
                f"{len(self.board.rows)} decisions, their components and saved user intent"
                if self.board.rows
                else "project requirements and withdrawal notices"
            )
            footer = [
                (REVIEW, f"  Clear {subject} in this thread?"),
                *(
                    (SELECTED if selected else TEXT, "  " + prefix + title)
                    for selected, prefix, title in self.clear_picker.visible(2)
                ),
                (ACCENT, self.hints(width, "↑↓ Choose", "Select", "Cancel")),
            ]
        else:
            if size and height >= 10 and not overview:
                if self.node < 0:
                    item = self.parts.items[self.node]
                    status = self.answer_notice(self.node) or item["state"].upper()
                    lead = f"{label(self.node)}   {status} · {label(item['parent'])}"
                    text = self.canvas.body(self, self.node).replace("\n", " ")
                    footer.append((SKY, f"  {lead}    {text}"))
                else:
                    row = self.board.rows[self.number]
                    mark = "★ KEY" if self.number in graph.keys else "DECISION"
                    source = "You" if row.get("key_override") is not None else "Main"
                    summary = ui.card_text(self.number)
                    if (
                        self.number in graph.keys
                        and self.number not in ui.held
                        and not self.timeline
                        and row["value"]["impact"]
                    ):
                        summary = "Impact  " + row["value"]["impact"]
                    footer.append(
                        (
                            GOLD if self.number in graph.keys else TEXT,
                            f"  {tag(self.number)}   {mark} · {source}    {summary}",
                        )
                    )
            if height >= 14 and self.node and not overview:
                # A selection can change the footer, never the map's height.
                receipt = ui.review_status(self.node) if self.node > 0 else ""
                if receipt or self.has_reviews or self.board.intent_reviews:
                    footer.append((TEAL, "  Review   " + receipt if receipt else ""))
                if self.route_rows and height >= 19:
                    routes = self.routes_by_id.get(self.node, [])
                    for i, (name, text) in enumerate(routes[:2]):
                        edge = "└─" if i == len(routes) - 1 else "├─"
                        footer.append((SKY, f"    {edge} {name}   {text}"))
                    if len(routes) > 2:
                        footer.append(
                            (
                                DIM,
                                f"    └─ +{len(routes)-2}   More actions → Explore alternatives",
                            )
                        )
                    footer.extend([(DIM, "")] * (self.route_rows - len(routes)))
            if not size and self.board.read_only:
                footer.append((ACCENT, "  Esc Back"))
            elif not size:
                action = (
                    "Turn on tracking"
                    if not self.board.enabled
                    else (
                        "Restore decisions"
                        if self.board.can_undo_clear
                        else "Go to chat"
                    )
                )
                footer.append((ACCENT, f"  Enter {action}   Esc Back"))
            else:
                move = "↑↓ Move   ←→ Key" if self.timeline else "↑↓←→ Move"
                back = "Map" if self.timeline and ui.workspace else "Chat"
                footer.append((ACCENT, self.hints(width, move, "Actions", back)))
        if ui.board.organize and size and height >= 13 and self.clear_seq is None:
            footer.insert(
                0, (TEAL, "  Main will organize existing choices on the next turn.")
            )
        if height >= 13 and (work := self.work_caption()):
            footer.insert(0, (TEAL, "  " + work.rstrip()))
        if self.picks and height >= 13:
            selected = "  ".join(label(n) for n in self.picks)
            footer.insert(
                0,
                (
                    PURPLE,
                    f"  ◆ {selected}    Selected for your next request",
                ),
            )
        if ui.message and height >= 11:
            footer.insert(0, (REVIEW, "  " + ui.message))
        show_context = (
            size
            and ui.composer
            and self.board.enabled
            and not self.help
            and self.clear_seq is None
        )
        available = height - len(out) - len(footer) - 1
        side = show_context and not self.timeline and width >= 112 and available >= 13
        map_width = width - min(42, max(34, width // 4)) - 5 if side else width
        browsing = size and not (
            self.timeline or self.help or self.clear_seq is not None
        )
        if overview:
            map_width = self.context_preview.map_width(width)
        if browsing and not overview and self.open_right and available > 0:
            self.open_right = False
            columns, _ = self.canvas.prepare(self, map_width)
            last = self.canvas.layout.width - columns
            if last:
                old = self.node
                self.canvas.slide(self, last, columns, opening=True)
                if self.node != old:
                    # Rebuild the footer for the new preview before painting.
                    return self.render(height, width)
        if (
            show_context
            and not side
            and not overview
            and width >= 28
            and available >= 5
        ):
            footer[0:0] = self.context_preview.compact(
                self, width, min(3, available - 4)
            )
        if height < 8:
            out = []
            footer = footer[-height:]
        room = height - len(out) - len(footer) - 1
        if not self.help:
            self.visible_rows = max(1, room // (2 if self.timeline else 5))
        if overview and room > 0:
            out.extend(self.context_preview.overview(self, room, width, len(out)))
        elif self.help and room > 0:
            for entry in (
                "PROJECT GRAPH",
                "Arrows move. Enter opens actions and connections. Esc goes back.",
                "Use ← and → to choose a side. Press again for the next group.",
                "Choose a card with ↑ or ↓. Enter centers it. Esc returns to the map.",
                "Zoom out shows one symbol per card. Hover to read, click to select.",
                (
                    "Work from here sets the context for chat and /goal."
                    if ui.bridge and ui.bridge.native
                    else "Work from here adds context to chat."
                ),
                (
                    "Select a card, press Esc, then type in Codex. Sending the prompt commits the preview."
                    if ui.workspace
                    else "Preview follows the cursor. Only Work from here changes the working position."
                ),
                "Edit decision sends a correction. Accept locally sends nothing.",
                "More actions includes Ask once, notes and multi-selection.",
                "Explore project opens details, other views and previous cards.",
                "Ctrl+T opens the project transcript. Scroll with ↑↓ or PgUp/PgDn.",
                "Press any key to return.",
            )[:room]:
                line(TEAL if entry.isupper() else TEXT, "  " + entry)
        elif size and room > 0 and not self.timeline:
            # An editor can temporarily use the full terminal.
            # Its different viewport must not scroll the map behind it.
            canvas = self.canvas if browsing else copy(self.canvas)
            if side:
                right = min(42, max(34, width // 4))
                left = width - right - 5
                drawing = canvas.arrange(self, room, left)
                preview = self.context_preview.render(self, room, right)
                for strip, entry in zip(drawing, preview):
                    out.append(strip + RULE + "  │  " + RESET + entry)
            else:
                out.extend(canvas.arrange(self, room, width))
            if height >= 11 and width >= 52:
                start, _, shown, _ = canvas.viewport
                total = canvas.layout.width
                if shown < total:
                    stop = start + shown
                    span = str(stop) if shown == 1 else f"{start+1}–{stop}"
                    page = "   " + ("‹ " if start else "") + f"{span} / {total}"
                    if stop < total:
                        page += " ›"
                    out[0] = cell(ACCENT, pair(heading + page, status, width), width)
        elif size and room > 0:
            if width >= 86:
                right = min(64, max(35, width * 2 // 5))
                left = width - right - 5
                path = self.path(room, left)
                detail = self.detail(room, right)
                for i in range(room):
                    out.append(
                        (path[i] if i < len(path) else " " * left)
                        + RULE
                        + "  │  "
                        + RESET
                        + (detail[i] if i < len(detail) else " " * right)
                    )
            else:
                extra = min(8, room // 3) if room >= 9 else 0
                body = self.path(room - extra, width)
                out += body + [" " * width] * (room - extra - len(body))
                if extra:
                    line(RULE, "─" * width)
                    out.extend(self.detail(extra - 1, width))
        elif room > 0:
            line(BOLD, "  No active decisions")
            if self.board.read_only:
                prompt = self.board.read_only
            elif not self.board.enabled:
                prompt = "Track choices that shape your project. Turning this on sends no message."
            elif self.board.can_undo_clear:
                prompt = "Restore the cleared map or return to chat to start fresh."
            else:
                prompt = "Tell Main your goal in chat. Choices Main makes on your behalf will appear here."
            for text in islice(prose(prompt, width - 4), room - 1):
                line(DIM, "  " + text)
        out += [" " * width] * max(0, height - len(out) - len(footer) - 1)
        if len(out) + len(footer) < height:
            if browsing and room > 0 and map_width >= 8:
                _, _, shown, _ = self.canvas.viewport
                total = self.canvas.layout.width
                if shown < total:
                    self.bar = Scrollbar(len(out), map_width, shown, total)
            if self.bar:
                out.append(self.bar.render(self.canvas.origin[0], width))
            else:
                line(RULE, "─" * width)
        if not self.bar:
            self.drag = None
        if self.timeline and not self.help and self.clear_seq is None:
            self.navigation(
                footer[-1][1],
                len(out) + len(footer),
                width,
                enter=ENTER if size else None,
            )
        for style, text in footer:
            line(style, text)
        return out[:height]
