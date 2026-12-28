"""Spatial project workspace with an optional chronological view."""

from bisect import bisect_left, bisect_right
from collections import defaultdict, deque
from copy import copy
from itertools import islice

from actions import (
    Actions,
    BlockerTarget,
    BranchTarget,
    InputTarget,
    RemoveLink,
    ReviewTarget,
)
from board import processed
from graph import card_ids, is_key, tag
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
    fit,
    pair,
    prose,
)

from canvas import Canvas, Scrollbar, TEAL, GOLD, PURPLE, TEXT, BG, SELECTED, SKY
from components import label, plain
from compose import MAX_WORK
from preview import ContextPreview

from keys import LIST, TRANSCRIPT, PGUP, PGDN, Picker, scroll


def cell(style, text, width):
    return style + fit(text, width) + RESET


def ids(numbers):
    return "  ".join(map(label, numbers))


class Routes:
    """Pack non-overlapping arcs into vertical lanes, indexed by visible row."""

    def __init__(self, graph, limit):
        arcs = []
        for n in graph.timeline:
            for a, b, reference in [
                *((p, n, False) for p in graph.parents[n]),
                *((n, p, True) for p in graph.references[n]),
            ]:
                start, end = graph.position[a], graph.position[b]
                if not reference and end == start + 1:
                    continue
                arcs.append((min(start, end), max(start, end), start, end, reference))
        self.lanes = []
        self.starts = []
        for arc in sorted(arcs):
            lane = next(
                (
                    i
                    for i, segments in enumerate(self.lanes)
                    if segments[-1][1] < arc[0]
                ),
                len(self.lanes),
            )
            if lane >= limit:
                continue  # The menu retains every link.
            if lane == len(self.lanes):
                self.lanes.append([])
                self.starts.append([])
            self.lanes[lane].append(arc)
            self.starts[lane].append(arc[0])

    def line(self, index, selected, gap=False):
        result = []
        across = False
        for starts, segments in reversed(list(zip(self.starts, self.lanes))):
            item = bisect_right(starts, index) - 1
            lo, hi, source, dest, ref = segments[item]
            if item < 0 or index > hi or (gap and index == hi):
                result.append("──" if across else "  ")
                continue
            shade = (PURPLE if ref else TEAL) if selected in (source, dest) else DIM
            if not gap and index in (lo, hi):
                line = (
                    ("┬" if index == lo else "┴")
                    if across
                    else ("╭" if index == lo else "╰")
                )
                line += "▶" if index == dest else "─"
                across = True
            else:
                line = "┼─" if across else ("┊ " if ref else "│ ")
            result.append(shade + line + RESET)
        return "".join(result), 2 * len(self.lanes)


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
        self.page = self.start = 0
        self.page_size = 1
        self.trail = deque(maxlen=256)
        self.link_index = {}
        self.picks = {}
        self.route_key = None
        self.seen = None
        self.refresh_alternatives()
        self.sync()

    def refresh_alternatives(self):
        from trials import alternatives

        self.routes_by_id = defaultdict(list)
        for trial in alternatives(self.board):
            if not trial.data.get("archived") and trial.data["state"] != "merged":
                self.routes_by_id[trial.root].append((trial.name, trial.data["text"]))
        self.route_rows = min(3, max(map(len, self.routes_by_id.values()), default=0))

    def sync(self):
        self.panel.tree()
        self.graph = self.panel.graph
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
        self.picks = {
            n: None for n in self.picks if self.parts.root(n) in self.graph.position
        }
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

    def visit(self, n):
        """Browse a branch and preserve the previous preview for Return."""
        self.trail.append((self.node, (tuple(self.picks), self.browsed)))
        self.picks.clear()
        self.select(n)

    def select(self, n):
        self.canvas.hover = None
        self.preview_revision += 1
        self.browsed = True
        self.open_right = False
        self.node = n
        self.number = self.parts.root(n)
        self.page = 0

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

    def open_address(self, cards, *, focus=False):
        """Restore an explicit, one-use preview. Never commit a partial selection."""
        try:
            nodes = card_ids(cards, MAX_WORK)
        except ValueError as exc:
            return self.panel.notice(str(exc))
        for node in nodes:
            if (
                node < 0
                and node not in self.parts.items
                or self.parts.root(node) not in self.graph.position
            ):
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
        """A one-off question or correction consumes the cursor preview."""
        self.panel.focus = False
        self.browsed = False
        self.following = None
        self.picks.clear()

    def workspace_lines(self, height, width, *, inline=False):
        ui = self.panel
        ui.caret = None
        if not ui.captured:
            self.canvas.hover = None
        self.sync()
        opening = self.open_right
        lines = self.context_preview.workspace(self, max(1, height - 1), width)
        if opening:
            self.browsed = False
        if ui.captured and height <= 2:
            # A short split can leave room for a title but no map. Keep
            # both the focused card and the way back to chat visible.
            card = "No active decisions"
            if self.node:
                text = self.canvas.body(self, self.node).replace("\n", " ")
                card = f"{label(self.node)}  {text}"
            if height == 1:
                card = ("Esc  " if width < 14 else "Esc Chat  ") + card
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
                hint += "   ↑↓←→ Move   Enter Actions"
                if self.canvas.overview and width >= 54:
                    hint += " · Pixel map"
                elif width >= 48:
                    hint += " & zoom"
            elif self.board.enabled and self.board.undo_cutoff is not None:
                hint += "   Enter Restore"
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
    def pointing(self):
        return bool(
            self.canvas.overview and not self.modal and self.node and self.canvas.points
        )

    def mouse(self, button, x, y, released):
        bar = self.bar
        if released:
            self.drag = None
            return
        if (
            self.menu
            or self.panel.editing
            or self.timeline
            or self.reading
            or self.inspect
            or self.help
            or self.clear_seq is not None
            or not self.canvas.token
            or self.canvas.token != (self.board.seq, self.parts.version)
        ):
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

    def link(self):
        if self.node < 0:
            item = self.parts.items[self.node]
            targets = [item["parent"]] + [
                n for n in item["also"] if self.parts.root(n) in self.graph.position
            ]
        else:
            targets = self.graph.links(self.number)
        if self.timeline:
            targets = [t for t in targets if t > 0]
        else:
            if self.node < 0:
                targets.extend(self.graph.derived.get(self.node, ()))
            targets.extend(
                n
                for n, v in self.parts.items.items()
                if v["root"] in self.graph.position
                and (v["parent"] == self.node or self.node in v["also"])
            )
        if targets:
            return targets[self.link_index.get(self.node, 0) % len(targets)]

    def undo(self):
        self.board.undo_clear()
        self.parts.refresh()
        self.panel.message = "Decisions restored"

    def key(self, key):
        ui = self.panel
        self.drag = None
        self.canvas.hover = None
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
                self.link_index.clear()
                self.start = 0
                ui.message = "Cleared this thread"
            else:
                ui.message = "Clear cancelled"
            return
        if ui.editing:
            ui.editor(key)
            return
        self.sync()
        graph, n = self.graph, self.number
        if self.menu:
            command = self.menu.choose(key)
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
        if self.inspect:
            if key in (ESC, "q", "\x03"):
                self.inspect = False
                return
            if (page := scroll(key, self.page, self.page_size)) is not None:
                self.page = page
                return
        key = LIST.get(key, key)
        if key == ENTER:
            if n is not None:
                self.menu = Actions(self)
                return
            if not self.board.enabled:
                ui.command("on")
                return
            if self.board.undo_cutoff is not None:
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
        elif isinstance(action, (BranchTarget, BlockerTarget, InputTarget)):
            action.open(self)
        elif isinstance(action, RemoveLink):
            self.board.remove_link(
                action.source,
                action.source_revision,
                action.target,
                action.target_revision,
            )
            self.link_index.pop(action.source, None)
            self.link_index.pop(action.target, None)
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
            self.timeline = False
            self.inspect = not self.inspect
            self.page = 0
        elif action == "zoom":
            self.timeline = self.inspect = False
            self.canvas.compact = not self.canvas.compact
        elif action == "scale":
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
            elif len(self.picks) >= 7:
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
        elif action == "link":
            target = self.link()
            if target:
                self.trail.append((self.node, None))
                self.link_index[self.node] = self.link_index.get(self.node, 0) + 1
                self.select(target)
            else:
                ui.message = "No links for this decision"
        elif action == "return":
            while self.trail:
                previous, preview = self.trail.pop()
                if previous in graph.position or (
                    not self.timeline
                    and previous in self.parts.items
                    and self.parts.root(previous) in graph.position
                ):
                    if preview:
                        picks, browsed = preview
                        if any(
                            (p < 0 and p not in self.parts.items)
                            or self.parts.root(p) not in graph.position
                            for p in picks
                        ):
                            continue
                        self.picks = dict.fromkeys(picks)
                    self.select(previous)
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
        limit = max(0, min(8, (width - 30) // 3))
        if self.route_key != (self.seen, limit):
            self.routes = Routes(graph, limit)
            self.route_key = (self.seen, limit)
        result = []
        for i in range(self.start, min(self.start + capacity, len(graph.timeline))):
            number = graph.timeline[i]
            row = self.board.rows[number]
            active = number == self.number
            key = is_key(row)
            state = self.panel.card_status(number)
            arc, used = self.routes.line(i, selected)
            mark = "★" if key else "●" if active else "◇"
            tone = GOLD if key else TEAL if active else DIM
            base = SELECTED if active else DIM if processed(row) else TEXT
            start = ("› " if active else "  ") + arc + tone + mark + " " + RESET
            available = width - used - 4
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
                arc, used = self.routes.line(i, selected, True)
                following = graph.timeline[i + 1]
                direct = number in graph.parents[following]
                result.append(
                    "  "
                    + arc
                    + cell(
                        TEAL if direct else RULE,
                        "▼" if direct else " ",
                        width - used - 2,
                    )
                )
        return result[:height]

    def detail(self, height, width):
        ui, n = self.panel, self.number
        if n is None:
            return []
        if n in ui.held:
            lines = [(REVIEW, f"{tag(n)}   {ui.card_text(n)}")]
            lines.extend((DIM, s) for s in prose(ui.hold_hint(n), width))
            return self.paginate(lines, height, width)
        row = self.board.rows[n]
        val = row["value"]
        group = " / ".join(val["group"])
        state = (
            "REVIEW"
            if row.get("needs_review")
            else "PROCESSED" if processed(row) else "PENDING"
        )
        manual = row.get("key_override") is not None
        mark = "★ KEY" if is_key(row) else "DECISION"
        source = "You" if manual else "Main"
        title = pair(f"{tag(n)}   {mark} · {source}", state, width)
        lines = [(GOLD if is_key(row) else ACCENT, title)]
        if group:
            lines.append((DIM, group))
        lines += [(BOLD, line) for line in prose(val["decision"], width)]
        if self.inspect and ui.composer and self.board.intents:
            for ref in ui.composer.intent_refs((n,)):
                item = self.board.intents[ref]
                scope = "Project" if item.get("project") else ids(item["nodes"])
                lines.extend([("", ""), (TEAL, f"USER INTENT   I{ref:02} · {scope}")])
                for text in plain(item["quote"]).splitlines():
                    lines.extend((TEXT, line) for line in prose(text, width))
        affected = ui.affected(n)
        for heading, value in (
            ("WHY", val["reason"]),
            ("IMPACT", val["impact"]),
            ("DEPENDS ON", ids(self.graph.parents[n])),
            ("AFFECTS", ids(affected)),
            ("DERIVED FROM", ids(self.graph.origins[n])),
            ("LED TO", ids(self.graph.derived.get(n, ()))),
            ("RELATED", ids(self.graph.related(n))),
        ):
            if value:
                lines.extend(
                    [("", ""), (PURPLE if heading == "RELATED" else TEAL, heading)]
                )
                lines.extend((TEXT, line) for line in prose(value, width))
        if self.timeline and self.graph.key_path and height - len(lines) >= 5:
            room = min(6, height - len(lines) - 2)
            keys = self.graph.key_path
            offset = max(0, min(len(keys) - room, bisect_left(keys, n) - room // 2))
            lines.extend([("", ""), (GOLD, "KEY DECISIONS    ← →")])
            for other in keys[offset : offset + room]:
                choice = ui.card_text(other)
                lines.append(
                    (
                        GOLD if other == n else DIM,
                        ("› " if other == n else "  ") + tag(other) + "  " + choice,
                    )
                )
        return self.paginate(lines, height, width)

    def material(self, height, width):
        item = self.parts.items[self.node]
        lines = [
            (
                SKY,
                f"{label(self.node)}   {item['state'].upper()}    ← {label(item['parent'])}",
            ),
            ("", ""),
        ]
        lines.extend((BOLD, s) for s in prose(item["text"], width))
        if derived := self.graph.derived.get(self.node):
            lines.append((SKY, "LED TO  " + ids(derived)))
        if item["answer"]:
            lines.extend([("", ""), (TEAL, "MAIN")])
            for line in item["answer"].splitlines():
                lines.extend((TEXT, s) for s in prose(line, width))
        return self.paginate(lines, height, width)

    def paginate(self, lines, height, width):
        if len(lines) > height and height >= 3:
            self.page_size = height - 1
            self.page = min(self.page, len(lines) - self.page_size)
            lines = lines[self.page : self.page + self.page_size] + [
                (DIM, "↑↓ Scroll" if self.inspect else "View details for more")
            ]
        else:
            self.page = 0
        return [cell(style, s, width) for style, s in lines[:height]]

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
        key = self.seen, self.parts.version, width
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
        hints = pair(
            "  ↑↓ Scroll   Esc Back",
            "More ↓  " if more else "End  ",
            width,
        )
        return (
            [cell(ACCENT, info, width), cell(RULE, "─" * width, width)]
            + visible
            + [" " * width] * (self.read_page - len(visible))
            + [cell(TEAL, hints, width)]
        )[:height]

    @staticmethod
    def hints(width, move, action, back):
        hints = f"  {move}    Enter {action}    Esc {back}"
        if len(hints) <= width:
            return hints
        if width >= len(action) + 17:
            return f" ↑↓  Enter {action}  Esc"
        return f"Enter {action}" if width >= len(action) + 6 else "↑↓ Enter Esc"

    def render(self, height, width):
        ui = self.panel
        ui.caret = None
        self.bar = None
        self.sync()
        if ui.dialog:
            return ui.dialog.render(ui, height, width)
        if self.reading:
            return self.read_all(height, width)
        graph = self.graph
        overview = self.canvas.overview and not self.modal and bool(graph.timeline)
        out = []

        def line(style, text):
            out.append(cell(style, text, width))

        state = "● ON" if self.board.enabled else "OFF · read-only"
        mode = (
            "Timeline"
            if self.timeline
            else (
                self.canvas.map_mode
                if overview
                else "Compact" if self.canvas.compact else "Map"
            )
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
        if height >= 17 and size and not overview and not (self.menu and width < 76):
            if self.timeline:
                line(
                    DIM,
                    pair(
                        "  PATH   │ Dependency    ┊ Reference",
                        "Oldest → newest  ",
                        width,
                    ),
                )
            else:
                line(
                    DIM,
                    pair(
                        (
                            "  ★ Key    ━▶ Dependency    ╌▷ Derived from    ┄┄ Related    + Material    ↳ Discussion"
                            if width >= 92
                            else "  ★ Key   ━▶ Dependency   ╌▷ Derived from   ┄┄ Related"
                        ),
                        "○ Open   ✓ Processed  ",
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
        elif self.menu:
            footer.append((ACCENT, self.hints(width, "↑↓ Choose", "Select", "Back")))
        elif ui.editing:
            editor, cursor = ui.editor_lines(max(3, height - 3), width - 4)
            footer = [(style, "  " + s) for style, s in editor]
            verb = (
                "Enter save locally"
                if ui.action in ("Add", "Trial")
                else "Enter send to Main"
            )
            if ui.confirm_edit():
                verb = "Enter review impact"
            if ui.options:
                verb = "↑↓ Choose   Enter preview"
            footer.append((ACCENT, f"  {verb}   Esc cancel"))
            if cursor:
                ui.caret = (height - len(footer) + cursor[0], cursor[1] + 2)
            affected = ui.affected(ui.editing["id"]) if ui.action == "Edit" else ()
            if ui.edit_tip is not None and height >= 10:
                footer.insert(
                    0,
                    (
                        REVIEW,
                        f"  Edit {tag(ui.target)}   Review path to {tag(ui.edit_tip)}",
                    ),
                )
            elif affected and height >= 10:
                footer.insert(
                    0, (REVIEW, f"  Affects {len(affected)}   " + ids(affected))
                )
        else:
            if size and height >= 10 and not overview:
                if self.node < 0:
                    item = self.parts.items[self.node]
                    lead = f"{label(self.node)}   {item['state'].upper()} · {label(item['parent'])}"
                    text = item["answer"].replace("\n", " ") or item["text"]
                    footer.append((SKY, f"  {lead}    {text}"))
                else:
                    row = self.board.rows[self.number]
                    mark = "★ KEY" if self.number in graph.keys else "DECISION"
                    source = "You" if row.get("key_override") is not None else "Main"
                    summary = ui.card_text(self.number)
                    if (
                        self.number in graph.keys
                        and self.number not in ui.held
                        and not self.canvas.compact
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
                        if self.board.undo_cutoff is not None
                        else "Go to chat"
                    )
                )
                footer.append((ACCENT, f"  Enter {action}   Esc Back"))
            elif self.inspect:
                footer.append(
                    (ACCENT, self.hints(width, "↑↓ Scroll", "Actions", "Back"))
                )
            else:
                move = "↑↓ Move   ←→ Key" if self.timeline else "↑↓←→ Move"
                footer.append((ACCENT, self.hints(width, move, "Actions", "Chat")))
        if (
            ui.board.organize
            and size
            and not self.menu
            and height >= 13
            and not ui.editing
            and self.clear_seq is None
        ):
            footer.insert(
                0, (TEAL, "  Main will organize existing choices on the next turn.")
            )
        if ui.composer and ui.composer.caption and height >= 13 and not ui.editing:
            footer.insert(
                0,
                (
                    TEAL,
                    ("  Working · " if ui.bridge.native else "  Chat only · ")
                    + ui.composer.caption,
                ),
            )
        if self.picks and height >= 13 and not ui.editing and not self.menu:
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
            and not (
                self.menu
                or self.inspect
                or self.help
                or ui.editing
                or self.clear_seq is not None
            )
        )
        available = height - len(out) - len(footer) - 1
        side = show_context and not self.timeline and width >= 112 and available >= 13
        map_width = width - min(42, max(34, width // 4)) - 5 if side else width
        browsing = size and not (
            self.timeline
            or self.inspect
            or self.menu
            or self.help
            or ui.editing
            or self.clear_seq is not None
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
        if not self.menu and not self.inspect and not self.help:
            self.visible_rows = max(
                1, room // (2 if self.timeline else 3 if self.canvas.compact else 5)
            )
        if overview and room > 0:
            out.extend(self.context_preview.overview(self, room, width, len(out)))
        elif self.menu and room > 0:
            if width < 76:
                out.extend(self.menu.render(room, width))
            else:
                right = min(53, max(44, width * 2 // 5))
                left = width - right - 3
                drawing = (
                    self.path(room, left)
                    if self.timeline
                    else self.menu.canvas.arrange(self, room, left)
                )
                choices = self.menu.render(room, right)
                for i, entry in enumerate(choices):
                    strip = drawing[i] if i < len(drawing) else " " * left
                    out.append(strip + RULE + "  │" + RESET + entry)
        elif self.help and room > 0:
            for entry in (
                "PROJECT GRAPH",
                "Arrow keys move between cards. Enter opens actions. Esc goes back.",
                "Choose Zoom out for symbols. Hover to read, click to select.",
                "Drag the bar below a wide map or scroll horizontally to pan.",
                (
                    "Work from here sets chat and /goal context. Ask once keeps it unchanged."
                    if ui.bridge and ui.bridge.native
                    else "Work from here adds context to chat. Ask once keeps the selection unchanged."
                ),
                "Inputs sit left, results right. A join follows its deepest input.",
                "Solid arrows add context. Dashed arrows show origins.",
                "Related links appear automatically. Remove one under More actions.",
                (
                    "Select a card, press Esc, then type in Codex. Sending the prompt commits the preview."
                    if ui.workspace
                    else "Preview follows the cursor. Only Work from here changes the working position."
                ),
                "History counts estimate indexed replies. User input and tools stay.",
                "Edit decision sends a correction. Accept locally sends nothing.",
                "More actions adds notes, selects cards and changes key marks.",
                "Explore project changes views and follows links.",
                "",
                "Ctrl+T opens the project transcript. Scroll with ↑↓ or PgUp/PgDn.",
                "Branches share the current conversation and working directory.",
                "Press any key to return.",
            )[:room]:
                line(TEAL if entry.isupper() else TEXT, "  " + entry)
        elif size and room > 0 and not self.timeline:
            # An editor or inspector can temporarily use the full terminal.
            # Its different viewport must not scroll the map behind it.
            canvas = self.canvas if browsing else copy(self.canvas)
            info = self.material if self.node < 0 else self.detail
            if self.inspect and width < 92:
                out.extend(info(room, width))
            elif side:
                right = min(42, max(34, width // 4))
                left = width - right - 5
                drawing = canvas.arrange(self, room, left)
                preview = self.context_preview.render(self, room, right)
                for strip, entry in zip(drawing, preview):
                    out.append(strip + RULE + "  │  " + RESET + entry)
            elif self.inspect:
                right = min(58, width * 2 // 5)
                left = width - right - 5
                drawing = canvas.arrange(self, room, left)
                notes = info(room, right)
                for i, strip in enumerate(drawing):
                    out.append(
                        strip
                        + RULE
                        + "  │  "
                        + RESET
                        + (notes[i] if i < len(notes) else " " * right)
                    )
            else:
                out.extend(canvas.arrange(self, room, width))
            if not self.inspect and height >= 11 and width >= 52:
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
                extra = min(8, room // 3) if room >= 9 and not ui.editing else 0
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
            elif self.board.undo_cutoff is not None:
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
        for style, text in footer:
            line(style, text)
        return out[:height]
