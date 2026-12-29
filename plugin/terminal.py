"""PTY front-end. Keep Codex in charge of rendering and editing the conversation."""

import asyncio
import codecs
import errno
import os
import re
import signal
import termios
import time
import tty
from functools import cached_property

from bridge import ERRORS
from completion import Completion, FOCUS, NAME
from compose import MAX_WORK
from graph import card_address
from graphics import Graphics
from keys import UP, DOWN
from panel import Panel, LEFT, RIGHT, HOME, END, ENTER, ESC, DELETE, RESET, fit
from viewport import CLEAR, Viewport

COMMANDS = (
    FOCUS,
    NAME,
    "/decisions on",
    "/decisions off",
    "/decisions clear",
    "/decisions undo",
)
MASK_OTHER = re.compile("[^DC+0-9" + re.escape("".join(COMMANDS)) + "]")
# A prefix, eight 19-digit card numbers with labels, separators and padding.
COMMAND_LIMIT = 32 + (MAX_WORK - 1) * 21
WORD_MASK = bytes(32 if i in b" \t\r\n" else 63 for i in range(256))
PASTE, PASTE_END = "\033[200~", "\033[201~"
# Terminals can answer color and capability queries while the user types.
REPLY = re.compile(r"\033(?:\]|P).*?(?:\x07|\033\\)", re.DOTALL)
CSI = re.compile(r"\033(?:\[[0-?]*[ -/]*[@-~]|O.)")
DEVICE_ATTRIBUTES = re.compile(r"\033\[\?[0-9;]*c")
DEVICE_QUERY = re.compile(rb"\033\[[0-?]*[ -/]*c\Z")
MOUSE = re.compile(r"\033\[<(\d{1,3});(\d{1,6});(\d{1,6})([Mm])")
MOUSE_MODE = re.compile(rb"\033\[\?(1000|1002|1003|1006)([hl])")
DISPLAY_MODE = re.compile(rb"\033\[\?(1049|2004)([hl])")
CURSOR_MODE = re.compile(rb"\033\[\?(25|2026)([hl])")
KEYS = {
    "\033OH": HOME,
    "\033OF": END,
    "\033OD": LEFT,
    "\033OC": RIGHT,
    "\033OA": "\033[A",
    "\033OB": "\033[B",
    "\033[1~": HOME,
    "\033[4~": END,
    "\033[13u": ENTER,
    "\033[13;1u": ENTER,
    "\033[27;1;13~": ENTER,
    "\033[27u": ESC,
    "\033[9;2u": "\033[Z",
    "\033[1;2Z": "\033[Z",
    "\033[9u": "\t",
    "\033[127u": "\x7f",
    "\033[1;1A": UP,
    "\033[1;1B": DOWN,
    "\033[1;1C": RIGHT,
    "\033[1;1D": LEFT,
}
# Ratatui clears from an explicit column to EOL. ECH confines that erase
# to the child pane, so typing or updating the footer never repaints the rail.
EOL = re.compile(rb"(\x1b\[[0-9]+;([0-9]+)H(?:\x1b\[[0-9;]*m)*)\x1b\[(?:0)?K")
ERASE = re.compile(rb"\x1b\[[0-9;?]*[JKST]|\n|\x1b[DM]")


def display_env():
    """Limit the extra TUI's worker and jemalloc pools on large hosts."""
    return {
        "TOKIO_WORKER_THREADS": str(min(4, os.cpu_count() or 1)),
        "_RJEM_MALLOC_CONF": "narenas:2",
        **os.environ,
    }


def emit(fd, data):
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view) :]


class Terminal:
    def __init__(self, *, graph_native=False):
        self.loop = asyncio.get_running_loop()
        self.done = self.loop.create_future()
        self.on_interactive = None
        self.master = None
        self.queue = bytearray()
        self.decoder = codecs.getincrementaldecoder("utf-8")("surrogateescape")
        self.keys = ""
        self.mask = bytearray()
        self.paste = None
        self.timeout = None
        self.notice_timer = None
        self.left = 0
        self.size = None
        self.rail = None
        self.paint = b""
        self.graphics = Graphics(self.repaint)
        self.kitty_keys = (
            os.environ.get("TERM") == "xterm-kitty"
            and not os.environ.get("TMUX")
            and os.environ.get("TERM_PROGRAM") != "vscode"
        )
        self.graph_keys = False
        self.legacy_key = False
        self.caret = b""
        self.completion = Completion()
        self.viewport = Viewport()
        self.native_cursor = True
        self.frame_cursor = None
        self.graph_cursor_hidden = False
        self.child_alt = False
        self.released = False
        self.mode_prefix = b""
        self.resume_prefix = None
        self.resume_tail = b""
        self.project_size = None
        self.project_mouse = False
        self.child_mouse = set()
        self.project_lines = []
        self.project_cursor = None
        self.background = bytearray()
        self.unknown_draft = False
        self.history_from_empty = False
        self.native_prefix = False
        self.lines = []
        self.hint = ""
        self.pending_draw = False
        self.menu_only = False
        self.delayed_draw = None
        self.next_image = 0.0
        self.panel = Panel(self.repaint, graph_native=graph_native)
        self.handoff = None
        self.handoff_timer = None

    def repaint(self, *, menu_only=False):
        if self.delayed_draw and (self.panel.fullscreen or not self.panel.captured):
            # Enter and Esc leave the inline bitmap. Don't queue the new
            # controls behind a pending cursor frame.
            self.delayed_draw.cancel()
            self.delayed_draw = None
            self.pending_draw = False
        if self.pending_draw:
            # Any graph change in the same input batch wins.
            self.menu_only &= menu_only
        elif self.master is not None:
            self.pending_draw = True
            self.menu_only = menu_only
            # Consume every key, but coalesce rapid motion into the last
            # selection. No timer runs when the image is stationary.
            delay = self.next_image - self.loop.time()
            if (
                self.graphics.rect
                and delay > 0
                and self.panel.captured
                and not self.panel.fullscreen
            ):
                self.delayed_draw = self.loop.call_later(delay, self.draw)
            else:
                self.loop.call_soon(self.draw)

    def redirect_picker(self, thread):
        # No thread is attached yet. Close only the temporary picker.
        if not self.done.done():
            self.handoff = thread
            self.done.set_result("picker")

    def try_stock(self):
        self.handoff_timer = None
        ui = self.panel
        if not ui.stock_requested or not ui.board or self.done.done():
            return
        bridge = ui.bridge
        if (
            bridge.turn
            or bridge.inputs
            or bridge.submissions
            or bridge.pending
            or bridge.questions
            or bridge.answers
            or bridge.native_prompt
            or bridge.side_open
            or self.mask
            or self.unknown_draft
            or self.paste is not None
            or self.keys
            or self.queue
            or ui.focus
        ):
            # Never interrupt a turn or discard an unsent draft.
            self.handoff_timer = self.loop.call_later(0.3, self.try_stock)
            return
        self.handoff = ui.board.thread if bridge.has_history else ""
        self.loop.remove_reader(0)
        self.send("\x04")
        self.handoff_timer = self.loop.call_later(12, self.restore_input)

    def restore_input(self):
        if self.done.done():
            return
        self.handoff_timer = None
        self.handoff = None
        self.panel.stock_requested = False
        self.loop.add_reader(0, self.input)
        self.panel.notice("Decisions off · Exit and resume this thread for stock Codex")

    def draw(self):
        self.pending_draw = False
        menu_only, self.menu_only = self.menu_only, False
        self.delayed_draw = None
        if self.master is None or self.released:
            return
        with self.panel.drawing():
            self.draw_panel(menu_only)

    def draw_panel(self, menu_only):
        if self.kitty_keys:
            self.graph_keyboard(
                self.panel.captured
                or self.graph_command()
                or (self.graph_keys and self.legacy_key)
            )
        if self.panel.stock_requested and self.handoff_timer is None:
            self.handoff_timer = self.loop.call_later(0.18, self.try_stock)
        height, width = termios.tcgetwinsize(0)
        if height < 3 or width < 12:
            if self.graphics.scene or self.graphics.connection:
                emit(1, self.graphics.clear((height, width)))
                self.paint = b""
                self.lines = []
                self.project_lines = []
            if self.project_mouse:
                emit(1, self.mouse_mode(False))
            return
        if (
            menu_only
            and self.panel.workspace
            and not self.panel.captured
            and not self.project_size
            and self.size == (height - self.viewport.top, width, 0)
        ):
            # Slash completion changes one row in the native composer.
            # Leave the graph, its inspector and any cached image alone.
            if menu := self.menu_frame():
                self.present(menu, b"")
            return
        if self.panel.fullscreen:
            # Keep short interactions above chat when they fit.
            view = self.panel.project
            inline = (
                self.panel.workspace
                and not self.panel.dialog
                and width >= 67
                and height >= 20
                and (
                    self.panel.editing
                    or (
                        not self.project_size
                        and self.viewport.top >= 10
                        and (view.menu or view.showing_details)
                    )
                )
            )
            if not inline:
                self.draw_project(height, width)
                return
        if self.project_size:
            self.close_project()
        if self.panel.workspace:
            self.draw_workspace(height, width)
            return
        if self.viewport.top:
            self.present(
                self.graphics.clear((height, width))
                + self.graph_cursor(False)
                + self.mouse_mode(False)
                + self.viewport.resize(0, height),
                b"",
            )
            self.size = None
            self.paint = b""
            self.lines = []
        side = (
            min(48, max(34, width // 3)) if self.panel.visible and width >= 100 else 0
        )
        if self.panel.visible and self.panel.focus and not side:
            side = min(44, width - 1)
        wide = self.panel.wide and self.panel.in_graph and self.panel.focus
        if side and wide:
            side = min(88, width - 48 if width >= 100 else width - 1)
        self.overlay = bool(side and width < 100)
        # Give the child a distinct width in each overlay mode. Two
        # immediate SIGWINCH events can coalesce, leaving the chat blank
        # when dismissing an overlay over an unchanged composer.
        cols = width - (1 + int(wide) if self.overlay else side)
        size = (height, cols, side)
        if self.size != size:
            self.paint = b""
            self.lines = []
            self.completion = Completion()
            if self.size and self.size[2] and not side:
                emit(1, b"\x1b[2J")
            self.size = size
            termios.tcsetwinsize(self.master, (height, cols))
        out = []
        caret = b""
        self.rail = None
        if side:
            self.rail = (width - side + 1, side - 1 + int(self.overlay))
            for i, line in enumerate(self.panel.render(height, side - 3)):
                # Cover the last cell too when the editor overlays chat.
                margin = " " if self.overlay else ""
                out.append(
                    f"\033[{i+1};{width-side+1}H\033[0;90m│ {RESET}{line}{margin}"
                )
            caret = self.editor_cursor(width - side + 2)
        hint = self.panel.message if not side else ""
        if not hint and self.hint:
            emit(1, f"\0337\033[{height};1H\033[{cols-1}X\0338".encode())
        self.hint = hint
        if hint:
            out.append(f"\033[{height};1H\033[0;36m{fit(hint,cols-1)}")
        if self.notice_timer:
            self.notice_timer.cancel()
            self.notice_timer = None
        if self.panel.message and not side:
            self.notice_timer = self.loop.call_later(2.8, self.panel.notice, "")
        changed = [
            line
            for i, line in enumerate(out)
            if i >= len(self.lines) or line != self.lines[i]
        ]
        if self.lines != out:
            self.paint = self.frame(out) if out else b""
            self.lines = out
        menu = self.menu_frame()
        if changed or caret != self.caret or menu:
            self.present((self.frame(changed) if changed else b"") + menu, caret)

    def draw_map(self, *args, **kwargs):
        start = time.thread_time()
        lines, pixels = self.graphics.draw(*args, **kwargs)
        if pixels and self.graphics.rect:
            # Leave CPU time for Codex and the outer terminal on dense maps.
            # A slow PTY write does not count against the CPU budget.
            cost = time.thread_time() - start
            self.next_image = self.loop.time() + min(0.06, max(0.022, 7 * cost))
        return lines, pixels

    def draw_workspace(self, height, width):
        # Leave enough of the original UI for its menus, tool output and
        # composer. Only the child changes size. Its terminal width is intact.
        view = self.panel.project
        top = view.context_preview.workspace_height(view, height, width - 1)
        child = height - top
        size = (child, width, 0)
        self.rail = None
        self.overlay = False
        self.hint = ""
        if self.size != size or self.viewport.top != top:
            # Returning from a full-screen menu can require a child resize
            # even though the map has exactly the same dimensions.
            clear = self.graphics.clear(
                (height, width),
                keep_map=view.canvas.overview and not self.graphics.rect,
            )
            self.present(clear + self.viewport.resize(top, child), b"")
            self.lines = []
            self.size = size
            self.completion = Completion(workspace=True)
            termios.tcsetwinsize(self.master, (child, width))

        lines, pixels = self.draw_map(
            view,
            (height, width),
            view.workspace_lines,
            top,
            width - 1,
            inline=not self.child_alt,
            split=True,
        )
        out = []
        for i, line in enumerate(lines):
            if isinstance(line, tuple):
                left, col, right = line
                # Only the final column may clear to the end of the line.
                out.append(self.graphics.row(i, left))
                out.append(f"\033[{i+1};{col+1}H{RESET}{right}\033[K")
            else:
                out.append(self.graphics.row(i, line, workspace=True))
        changed = [
            s for i, s in enumerate(out) if i >= len(self.lines) or self.lines[i] != s
        ]
        if changed or pixels:
            self.lines = out
            self.__dict__.pop("paint", None)
        if self.notice_timer:
            self.notice_timer.cancel()
            self.notice_timer = None
        if self.panel.message:
            self.notice_timer = self.loop.call_later(2.8, self.panel.notice, "")
        focused = self.panel.captured
        caret = self.editor_cursor()
        mode = self.mouse_mode(
            focused and view.clickable,
            hover=focused and view.pointing,
        ) + self.graph_cursor(focused)
        menu = self.menu_frame()
        if changed or mode or menu or pixels or caret != self.caret:
            text = self.frame(changed) if changed else b""
            # Decode the new inspector before transferring image data on
            # a slow link. Erasures must still precede a return to text.
            update = text + pixels if self.graphics.rect else pixels + text
            self.present(mode + update + menu, caret)

    @cached_property
    def paint(self):
        """Encode the full workspace only if the child clears the terminal."""
        return self.frame(self.lines) + self.graphics.replay

    def graph_cursor(self, focused):
        if focused == self.graph_cursor_hidden:
            return b""
        self.graph_cursor_hidden = focused
        return b"\033[?25l" if focused or not self.native_cursor else b"\033[?25h"

    def editor_cursor(self, offset=0):
        if not self.panel.caret:
            return b""
        row, col = self.panel.caret
        return f"\033[{row+1};{offset+col+1}H\033[?25h".encode()

    def graph_command(self):
        cmd = self.command
        return bool(
            self.panel.board
            and cmd.startswith("/dec")
            and (
                FOCUS.startswith(cmd)
                or NAME.startswith(cmd)
                or cmd.startswith((FOCUS + " ", NAME + " "))
            )
        )

    def graph_keyboard(self, enabled):
        # With release reporting enabled, older kitty versions send a
        # second plain CR on key-up. Request press/repeat only while our
        # command or controls own Enter. Restore the child's exact mode.
        if self.graph_keys != enabled:
            emit(1, b"\033[>5u" if enabled else b"\033[<u")
            self.graph_keys = enabled

    def mouse_mode(self, enabled, *, hover=False):
        mode = b"1003" if hover else b"1002" if enabled else False
        if mode == self.project_mouse:
            return b""
        restore = b""
        if self.project_mouse:
            restore = b"\033[?" + self.project_mouse + b"l\033[?1006l"
        self.project_mouse = mode
        if mode:
            return restore + b"\033[?1006h\033[?" + mode + b"h"
        for child in sorted(self.child_mouse):
            restore += b"\033[?" + child + b"h"
        return restore

    def draw_project(self, height, width):
        if self.notice_timer:
            self.notice_timer.cancel()
            self.notice_timer = None
        view = self.panel.project
        prefix = b""
        if self.project_size != (height, width):
            prefix = self.graphics.clear((height, width), keep_map=view.covers_map)
        if self.project_size is None:
            if self.caret:
                self.present(b"", b"")
            self.paint = b""
            self.graph_cursor_hidden = False
            # Save the normal terminal including scrollback. A child using
            # its own alternate screen must instead redraw on return.
            self.own_alt = not self.child_alt
            self.redraw_chat = self.child_alt
            if self.own_alt:
                prefix += b"\033[?1049h"
            if self.viewport.top:
                prefix += b"\033[r"
        if self.project_size != (height, width):
            self.panel.project.drag = None
            if self.redraw_chat:
                # Ensure returning always triggers a real resize, including
                # when the user resizes the window while reading the map.
                rows = height if self.viewport.top else height - 1
                termios.tcsetwinsize(self.master, (rows, self.size[1]))
            self.project_size = height, width
            self.project_lines = []
            prefix += b"\033[2J"
        lines, pixels = self.draw_map(
            view, (height, width), view.render, height, width - 1
        )
        if not self.panel.fullscreen:
            # Sync can dismiss actions on a revised or retired card.
            self.repaint()
        prefix += self.mouse_mode(view.clickable, hover=view.pointing)
        lines = [self.graphics.row(i, line) for i, line in enumerate(lines)]
        diff = "".join(
            line
            for i, line in enumerate(lines)
            if i >= len(self.project_lines) or self.project_lines[i] != line
        )
        self.project_lines = lines
        cursor = self.editor_cursor() or b"\033[?25l"
        if prefix or pixels or diff or cursor != self.project_cursor:
            self.project_cursor = cursor
            emit(1, prefix + pixels + (diff + RESET).encode() + cursor)

    def close_project(self):
        emit(
            1,
            self.graphics.clear(
                keep_map=self.panel.workspace and not self.graphics.rect
            )
            + self.mouse_mode(False)
            + b"\033[0m\033[?25h"
            + (b"\033[?1049l" if self.own_alt else b"\033[2J"),
        )
        self.project_size = None
        self.project_lines = []
        if self.viewport.top:
            self.lines = []
            emit(1, b"\0337" + self.viewport.margins() + b"\0338")
        if self.redraw_chat:
            self.size = None
        elif self.background:
            self.relay_output(bytes(self.background))
        self.background.clear()

    def menu_frame(self, refresh=False):
        query = self.command if self.panel.board and not self.panel.captured else ""
        menu = self.completion.draw(query, self.size[1], refresh)
        if menu and self.viewport.top:
            return self.viewport.output(menu)
        return menu

    def present(self, data, caret):
        # The host IME follows the terminal cursor, not a painted glyph.
        # Give every child write its original cursor (including for DSR),
        # then put the real cursor back in the suggestion field.
        if self.caret:
            data = b"\0338" + data
            if not caret and self.graph_cursor_hidden:
                data += b"\033[?25l"
        if caret:
            data += b"\0337" + caret
        self.caret = caret
        emit(1, data)

    @staticmethod
    def frame(lines):
        return ("\0337" + "".join(lines) + RESET + "\0338").encode()

    def bound_erase(self, match):
        n = self.size[1] - int(match[2]) + 1
        return match[1] + (f"\033[{n}X".encode() if n > 0 else b"")

    def output(self):
        try:
            data = os.read(self.master, 65536)
        except BlockingIOError:
            return
        except OSError as e:
            if e.errno != errno.EIO:
                raise
            data = b""
        if not data:
            self.loop.remove_reader(self.master)
            if self.resume_tail:
                emit(1, self.resume_tail)
                self.resume_tail = b""
            if self.mode_prefix:
                emit(1, self.mode_prefix)
                self.mode_prefix = b""
            return
        self.child_output(data)
        return True

    def child_output(self, data):
        # The PTY can split a mode switch, or deliver it together with the
        # usage report. Never append a sidebar frame to the restored shell.
        if self.mode_prefix:
            data = self.mode_prefix + data
            self.mode_prefix = b""
        data, self.mode_prefix = self.viewport.split(data)
        if b"\033[?1049" in data or b"\033[?2004" in data:
            offset = 0
            for match in DISPLAY_MODE.finditer(data):
                alt = match[1] == b"1049"
                if not alt and self.child_alt:
                    continue
                if match.start() > offset:
                    self.forward(data[offset : match.start()])
                if match[2] == b"l":
                    self.release_display(inline=not alt)
                elif self.released:
                    self.released = False
                    self.repaint()
                if alt:
                    self.child_alt = match[2] == b"h"
                emit(1, match[0])
                if self.on_interactive and match[2] == b"h":
                    ready, self.on_interactive = self.on_interactive, None
                    ready()
                offset = match.end()
            data = data[offset:]
        if data:
            self.forward(data)

    def release_display(self, *, inline):
        if self.released:
            return
        self.released = True
        self.graph_keyboard(False)
        if self.graphics.scene or self.graphics.connection:
            emit(1, self.graphics.clear())
        self.frame_cursor = None
        if self.graph_cursor_hidden:
            self.graph_cursor_hidden = False
            emit(1, b"\033[?25h")
        if self.project_size:
            if self.own_alt:
                self.close_project()
            else:
                self.project_size = None
                emit(1, self.mouse_mode(False))
        # Without the alternate screen Codex disables bracketed paste before
        # printing its exit text. Remove only the adapter's visible cells.
        cleanup = b""
        if inline and self.size:
            height, cols, _ = self.size
            cleanup = self.completion.draw("", cols)
            if self.viewport.top:
                cleanup = self.viewport.output(cleanup)
            if self.rail and self.paint:
                column, count = self.rail
                cleanup += self.frame(
                    f"\033[{row};{column}H\033[0m\033[{count}X"
                    for row in range(1, height + 1)
                )
            elif self.hint:
                cleanup += self.frame([f"\033[{height};1H\033[0m\033[{cols-1}X"])
        if self.viewport.top:
            cleanup += self.mouse_mode(False) + self.viewport.release(inline)
            self.size = None
        if cleanup or self.caret:
            self.present(cleanup, b"")
        self.lines = []
        self.paint = b""
        self.hint = ""

    def forward(self, data):
        if self.released:
            if prefix := self.resume_prefix:
                data = self.resume_tail + data
                self.resume_tail = b""
                data = data.replace(prefix, self.resume_command)
                # The reconnect command may span two PTY reads.
                for size in range(min(len(data), len(prefix) - 1), 0, -1):
                    if data.endswith(prefix[:size]):
                        # The final c of CSI c is not the start of "codex".
                        # Codex waits for the terminal's reply before exiting.
                        if size == 1 and DEVICE_QUERY.search(data):
                            break
                        self.resume_tail, data = data[-size:], data[:-size]
                        break
            emit(1, data)
            return
        if self.project_size:
            # Drain the PTY without painting over the map. Replay inline
            # updates on return, bounding memory during long-running turns.
            if b"\033[6n" in data:
                # Codex waits for DSR after a resize. Its hidden composer
                # still has its own cursor, independent of the map editor.
                row = (self.completion.edge or 0) + 1
                column = self.completion.column or 1
                self.send(f"\033[{row};{column}R" * data.count(b"\033[6n"))
                data = data.replace(b"\033[6n", b"")
            if not self.redraw_chat:
                if len(self.background) + len(data) <= 2 * 1024 * 1024:
                    self.background.extend(data)
                else:
                    self.redraw_chat = True
                    self.background.clear()
                    termios.tcsetwinsize(
                        self.master, (self.size[0], max(1, self.size[1] - 1))
                    )
            return
        self.relay_output(data)

    def observe_cursor(self, data):
        # A synchronized redraw (?2026) may hide the cursor across several
        # PTY reads. Only the completed frame tells us if a picker is open.
        for mode, state in CURSOR_MODE.findall(data):
            enabled = state == b"h"
            if mode == b"2026":
                if enabled:
                    if self.frame_cursor is None:
                        self.frame_cursor = self.native_cursor
                elif self.frame_cursor is not None:
                    self.native_cursor, self.frame_cursor = self.frame_cursor, None
            elif self.frame_cursor is None:
                self.native_cursor = enabled
            else:
                self.frame_cursor = enabled

    def relay_output(self, data):
        if self.panel.graph_native and b"\033[?2" in data:
            self.observe_cursor(data)
        if b"\033[?100" in data:
            for mode, state in MOUSE_MODE.findall(data):
                if state == b"h":
                    self.child_mouse.add(mode)
                else:
                    self.child_mouse.discard(mode)
        if self.size:
            column = self.completion.observe(
                data, self.size[0], bool(self.command), inline=not self.child_alt
            )
            if self.history_from_empty and column is not None:
                # With no history Codex echoes the original cursor. A recall
                # can paint that same cursor first, then the end of the text.
                self.unknown_draft = column != 3
                if self.unknown_draft:
                    self.history_from_empty = False
        if self.unknown_draft and self.completion.empty_prompt(data):
            # A history walk can end on the empty prompt without any input
            # text travelling through this process. Home alone is ambiguous.
            self.unknown_draft = False
            self.mask.clear()
            self.left = 0
        if self.viewport.top:
            data = self.viewport.output(data)
            if b"J" in data and CLEAR.search(data):
                data += self.paint
        elif self.paint:
            if self.size[2] and not self.hint and not self.overlay and b"K" in data:
                data = EOL.sub(self.bound_erase, data)
            if self.hint or self.overlay or ERASE.search(data):
                data += self.paint
        if self.size and (self.command or self.completion.painted):
            data += self.menu_frame(refresh=True)
        if self.graph_cursor_hidden:
            # Keep the native cursor position for DSR and for Esc. Only its
            # visibility changes while the upper pane owns the keyboard.
            data = data.replace(b"\033[?25h", b"")
        self.present(data, self.caret)

    def send(self, s):
        writable = not self.queue
        self.queue.extend(s.encode("utf-8", "surrogateescape"))
        if writable:
            self.flush()

    def flush(self):
        # A large paste must never block delivery of the child's output.
        try:
            size = os.write(self.master, self.queue)
            del self.queue[:size]
        except BlockingIOError:
            pass
        except OSError:
            self.stop()
            return
        if self.queue:
            self.loop.add_writer(self.master, self.flush)
        else:
            self.loop.remove_writer(self.master)

    @property
    def right(self):
        return len(self.mask) - self.left

    @property
    def command(self):
        if (
            not self.unknown_draft
            and len(self.mask) <= COMMAND_LIMIT
            and self.mask.startswith(b"/")
        ):
            return self.mask.decode("ascii")
        return ""

    def chat(self, raw, key):
        # The composer owns the actual draft.
        if (
            key == RIGHT
            and not self.mask
            and not self.unknown_draft
            and self.completion.column in (None, 3)
            and self.panel.visible
            and not self.panel.workspace
        ):
            try:
                self.panel.board.refresh()
                self.panel.focus = True
                self.panel.notice("")
            except ERRORS:
                self.panel.notice("Cannot read decisions")
            return
        if key in (HOME, "\x01"):
            self.left = 0
        elif key in (END, "\x05"):
            self.left = len(self.mask)
        elif key == LEFT and self.left:
            self.left -= 1
        elif key == RIGHT and self.right:
            self.left += 1
        elif key in ("\x7f", "\b") and self.left:
            self.left -= 1
            del self.mask[self.left]
        elif key == DELETE and self.right:
            del self.mask[self.left]
        elif key == "\x15":
            del self.mask[: self.left]
            self.left = 0
            # Ctrl+U can leave a suffix in a recalled draft. Wait for the
            # prompt repaint when native cursor tracking is available.
            if self.completion.column is None:
                self.unknown_draft = False
        elif key == "\x17" and self.left:
            # Ctrl-W deletes the word left of the cursor.
            end = self.left
            while end and self.mask[end - 1] == ord(" "):
                end -= 1
            start = self.mask.rfind(b" ", 0, end) + 1
            del self.mask[start : self.left]
            self.left = start
        elif key in (ENTER, "\x03", "\t"):
            self.mask.clear()
            self.left = 0
            self.completion.reset_prompt()
            self.unknown_draft = key == "\t"
        elif key in (UP, DOWN, "\x10", "\x0e") and not self.command:
            self.completion.reset_prompt()
            self.history_from_empty = not self.mask and not self.unknown_draft
            self.unknown_draft = True
        elif key.isprintable():
            self.track_text(key)
        self.send(raw)

    def handle(self, raw):
        if raw.endswith("S") and self.graphics.image_reply(raw):
            return
        if (self.project_mouse or self.viewport.top) and raw.startswith("\033[<"):
            match = MOUSE.fullmatch(raw)
            if match and self.panel.project:
                if (
                    self.viewport.top
                    and not self.project_size
                    and int(match[3]) > self.viewport.top
                ):
                    if self.project_mouse == b"1003" and int(match[1]) == 35:
                        self.panel.project.mouse(35, -1, -1, False)
                        if b"1003" not in self.child_mouse:
                            return
                    if self.child_mouse or not self.project_mouse:
                        self.send(
                            f"\033[<{match[1]};{match[2]};{int(match[3])-self.viewport.top}{match[4]}"
                        )
                    return
                if self.panel.captured:
                    self.panel.project.mouse(
                        int(match[1]),
                        int(match[2]) - 1,
                        int(match[3]) - 1,
                        match[4] == "m",
                    )
            return
        # Terminal replies belong to the child even when the sidebar has focus.
        if raw.startswith(ESC + "[") and raw[-1] in "RcnyIO":
            if DEVICE_ATTRIBUTES.fullmatch(raw):
                # Observe Codex's DA1 reply without consuming it or sending a probe.
                attributes = raw[3:-1]
                if self.graphics.attributes != attributes:
                    self.graphics.attributes = attributes
                    if self.graphics.checked:
                        self.repaint()
            elif (
                raw == ESC + "[I"
                and self.graphics.multiplexed()
                and self.graphics.checked
            ):
                self.graphics.checked = None
                self.graphics.failed = None
                # A window notification already owns the replay. Recheck
                # the client identity without probing that same client twice.
                if not self.graphics.events:
                    self.graphics.confirmed = None
                self.repaint()
            # Codex can restore line editing before the last device query
            # returns. Writing that reply to the PTY prints it over the exit
            # report. Keep forwarding replies to any active raw-mode app.
            if self.released and DEVICE_ATTRIBUTES.fullmatch(raw):
                if self.master is None:
                    return
                try:
                    mode = termios.tcgetattr(self.master)[3]
                except (termios.error, OSError):
                    return
                if mode & termios.ICANON and mode & termios.ECHO:
                    return
            self.send(self.viewport.reply(raw))
            return
        key = KEYS.get(raw, raw)
        if self.kitty_keys:
            # A menu can return to chat on key-down. Popping the mode there
            # would turn the same physical release into a chat submission.
            self.legacy_key = key in (ENTER, "\t", "\x7f")
            if (
                self.graph_keys
                and not self.panel.captured
                and not self.legacy_key
                and not self.graph_command()
            ):
                self.graph_keyboard(False)
        self.history_from_empty = False
        if self.panel.side_open:
            # Side and main can both have a parked draft. Wait for an
            # observed empty composer before accepting another local command.
            self.unknown_draft = True
            self.native_prefix = False
            self.completion.reset_prompt()
            self.send(raw)
            return
        if self.panel.stock_requested:
            self.chat(raw, key)
            return
        if self.panel.captured:
            self.panel.key(key)
            return
        # The native workspace leader owns the next stroke, including Right.
        if self.native_prefix or key == "\x18":
            self.native_prefix = not self.native_prefix
            self.send(raw)
            return
        if self.hint:
            self.panel.notice("")
        if self.panel.native_input:
            self.send(raw)
            return
        if self.panel.board and self.command and self.completion.handle(self, key):
            self.repaint(menu_only=True)
            return
        # Codex owns the composer and its built-in commands.
        if key == ENTER and (command := self.command):
            name = " ".join(command.split())
            head, _, arg = name.partition(" ")
            if name in COMMANDS:
                self.submit_command(arg)
                return
            if (
                head == FOCUS
                and self.panel.workspace
                and card_address(arg.upper(), MAX_WORK)
            ):
                self.submit_command(arg.upper())
                return
        if not self.native_cursor and not self.mask and self.panel.workspace:
            # Native pickers (e.g. /model) hide the composer cursor.
            self.send(raw)
            return
        self.chat(raw, key)
        if self.panel.board and (self.command or self.completion.painted):
            self.repaint(menu_only=True)

    def submit_command(self, arg):
        # Erase only the matched command, even after an inline edit.
        self.send((END if self.right else "") + "\x7f" * len(self.mask))
        self.mask.clear()
        self.left = 0
        self.unknown_draft = False
        self.completion.reset()
        self.panel.command(arg)

    def track_text(self, text):
        if not self.mask and text.startswith("/"):
            self.completion.reset()
        # Keep command matching bounded, but never lose word boundaries
        # in a longer draft. Ctrl-W must still be able to empty the composer.
        mask = text.encode("ascii", "replace").translate(WORD_MASK)
        slash = self.mask.startswith(b"/") if self.left else text.startswith("/")
        if slash and self.left < COMMAND_LIMIT:
            prefix = text[: COMMAND_LIMIT - self.left]
            mask = MASK_OTHER.sub("?", prefix).encode("ascii") + mask[len(prefix) :]
        self.mask[self.left : self.left] = mask
        self.left += len(mask)

    def input(self):
        data = os.read(0, 65536)
        if not data:
            self.stop()
            return
        self.keys += self.decoder.decode(data)
        self.consume()

    def consume(self, expired=False):
        if self.timeout:
            self.timeout.cancel()
            self.timeout = None
        while self.keys:
            if self.paste is not None:
                self.paste += self.keys
                self.keys = ""
                if PASTE_END not in self.paste:
                    break
                pasted, _, self.keys = self.paste.partition(PASTE_END)
                self.paste = None
                self.history_from_empty = False
                if self.panel.native_input:
                    self.send(PASTE + pasted + PASTE_END)
                elif self.panel.captured:
                    if not self.panel.dialog:
                        self.panel.key(" ".join(pasted.splitlines()))
                else:
                    self.track_text(pasted)
                    self.send(PASTE + pasted + PASTE_END)
                    if self.panel.board and (self.command or self.completion.painted):
                        self.repaint(menu_only=True)
                continue
            raw = self.keys[0]
            if raw == ESC:
                if self.keys.startswith(("\033]", "\033P")):
                    reply = REPLY.match(self.keys)
                    if reply:
                        self.send(reply[0])
                        self.keys = self.keys[reply.end() :]
                        continue
                    if not expired:
                        self.timeout = self.loop.call_later(0.04, self.consume, True)
                        return
                match = CSI.match(self.keys)
                if match:
                    raw = match[0]
                elif not expired and (len(self.keys) == 1 or self.keys[1] in "[O"):
                    self.timeout = self.loop.call_later(0.04, self.consume, True)
                    return
            elif (
                (self.panel.editing and not self.panel.options)
                or self.panel.native_input
                or (not self.panel.captured and self.left and not self.native_prefix)
            ) and raw.isprintable():
                # Batch ordinary typing and large unbracketed pastes.
                raw = re.match(r"[^\x00-\x1f\x7f]+", self.keys)[0]
            self.keys = self.keys[len(raw) :]
            if raw == PASTE:
                self.paste = ""
            else:
                self.handle(raw)

    def stop(self):
        if not self.done.done():
            self.done.set_result(None)

    def reap(self):
        if self.done.done():
            return
        pid, status = os.waitpid(self.pid, os.WNOHANG)
        if pid and not self.done.done():
            self.done.set_result(os.waitstatus_to_exitcode(status))

    async def run(self, args):
        saved = termios.tcgetattr(0)
        self.pid, master = os.forkpty()
        if not self.pid:
            try:
                signal.set_wakeup_fd(-1)
                for sig in (
                    signal.SIGINT,
                    signal.SIGPIPE,
                    signal.SIGHUP,
                    signal.SIGTERM,
                ):
                    signal.signal(sig, signal.SIG_DFL)
                os.execve(args[0], args, display_env())
            finally:
                os._exit(127)
        os.set_blocking(master, False)
        self.master = master
        handlers = {
            signal.SIGWINCH: self.repaint,
            signal.SIGCHLD: self.reap,
            signal.SIGTERM: self.stop,
            signal.SIGHUP: self.stop,
        }
        try:
            tty.setraw(0)
            for sig, callback in handlers.items():
                self.loop.add_signal_handler(sig, callback)
            self.draw()
            self.loop.add_reader(master, self.output)
            self.loop.add_reader(0, self.input)
            self.reap()
            code = await self.done
            if code is None or code == "picker":
                try:
                    os.kill(self.pid, signal.SIGHUP)
                except ProcessLookupError:
                    pass
                return 1 if code is None else "picker"
            # SIGCHLD may arrive before the last readable PTY event.
            while self.output():
                pass
            return code
        finally:
            if self.handoff_timer:
                self.handoff_timer.cancel()
            self.loop.remove_reader(master)
            self.loop.remove_writer(master)
            self.loop.remove_reader(0)
            for sig in handlers:
                self.loop.remove_signal_handler(sig)
            os.close(master)
            self.master = None
            self.graphics.disconnect()
            self.graphics.pane.close()
            if self.graphics.demo is not None:
                self.graphics.demo.close()
            try:
                self.graph_keyboard(False)
                if self.child_alt:
                    if self.graphics.scene:
                        emit(1, self.graphics.clear())
                    if self.viewport.top:
                        emit(1, self.viewport.release(inline=False))
                    emit(1, b"\033[?1000l\033[?1002l\033[?1003l\033[?1006l\033[?1049l")
                elif not self.released:
                    if self.project_size and self.own_alt:
                        emit(1, self.mouse_mode(False) + b"\033[?1049l")
                        self.project_size = None
                    self.release_display(inline=True)
                termios.tcsetattr(0, termios.TCSADRAIN, saved)
                emit(1, b"\033[0m\033[?25h")
            except (OSError, termios.error):
                pass  # An outer PTY can already be gone on SIGHUP.
