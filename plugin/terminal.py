"""PTY front-end. Keep Codex in charge of rendering and editing the conversation."""

import asyncio
import codecs
import errno
import os
import re
import signal
import termios
import tty

from bridge import ERRORS
from completion import Completion
from panel import Panel, LEFT, RIGHT, HOME, END, ENTER, ESC, DELETE, RESET, fit

COMMANDS = (
    "/decisions",
    "/decisions on",
    "/decisions off",
    "/decisions clear",
    "/decisions undo",
)
MASK_OTHER = re.compile("[^" + re.escape("".join(COMMANDS)) + "]")
COMMAND_LIMIT = 32
WORD_MASK = bytes(32 if i in b" \t\r\n" else 63 for i in range(256))
PASTE, PASTE_END = "\033[200~", "\033[201~"
# Terminals can answer color and capability queries while the user types.
REPLY = re.compile(r"\033(?:\]|P).*?(?:\x07|\033\\)", re.DOTALL)
CSI = re.compile(r"\033(?:\[[0-?]*[ -/]*[@-~]|O.)")
MOUSE = re.compile(r"\033\[<(\d{1,3});(\d{1,6});(\d{1,6})([Mm])")
MOUSE_MODE = re.compile(rb"\033\[\?(1000|1002|1003|1006)([hl])")
DISPLAY_MODE = re.compile(rb"\033\[\?(1049|2004)([hl])")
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
    "\033[1;1C": RIGHT,
    "\033[1;1D": LEFT,
}
# Ratatui clears from an explicit column to EOL. ECH confines that erase
# to the child pane, so typing or updating the footer never repaints the rail.
EOL = re.compile(rb"(\x1b\[[0-9]+;([0-9]+)H(?:\x1b\[[0-9;]*m)*)\x1b\[(?:0)?K")
ERASE = re.compile(rb"\x1b\[[0-9;?]*[JKST]|\n|\x1b[DM]")


def emit(fd, data):
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view) :]


class Terminal:
    def __init__(self):
        self.loop = asyncio.get_running_loop()
        self.done = self.loop.create_future()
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
        self.caret = b""
        self.completion = Completion()
        self.child_alt = False
        self.released = False
        self.mode_prefix = b""
        self.project_size = None
        self.project_mouse = False
        self.child_mouse = set()
        self.project_lines = []
        self.background = bytearray()
        self.unknown_draft = False
        self.native_prefix = False
        self.lines = []
        self.hint = ""
        self.pending_draw = False
        self.panel = Panel(self.repaint)
        self.handoff = None
        self.handoff_timer = None

    def repaint(self):
        if self.master is not None and not self.pending_draw:
            self.pending_draw = True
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
            or bridge.submissions
            or bridge.pending
            or bridge.questions
            or bridge.answers
            or self.mask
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
        if self.master is None or self.released:
            return
        if self.panel.stock_requested and self.handoff_timer is None:
            self.handoff_timer = self.loop.call_later(0.18, self.try_stock)
        height, width = termios.tcgetwinsize(0)
        if height < 3 or width < 12:
            if self.project_mouse:
                emit(1, self.mouse_mode(False))
            return
        if self.panel.project:
            self.draw_project(height, width)
            return
        if self.project_size:
            self.close_project()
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
            if self.panel.caret is not None:
                row, col = self.panel.caret
                caret = f"\033[{row+1};{width-side+3+col}H\033[?25h".encode()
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

    def mouse_mode(self, enabled):
        if enabled == self.project_mouse:
            return b""
        self.project_mouse = enabled
        if enabled:
            return b"\033[?1006h\033[?1002h"
        restore = b"\033[?1002l\033[?1006l"
        for mode in sorted(self.child_mouse):
            restore += b"\033[?" + mode + b"h"
        return restore

    def draw_project(self, height, width):
        if self.notice_timer:
            self.notice_timer.cancel()
            self.notice_timer = None
        prefix = b""
        if self.project_size is None:
            # Save the normal terminal including scrollback. A child using
            # its own alternate screen must instead redraw on return.
            self.own_alt = not self.child_alt
            self.redraw_chat = self.child_alt
            if self.own_alt:
                prefix = b"\033[?1049h"
        if self.project_size != (height, width):
            self.panel.project.drag = None
            if self.redraw_chat:
                # Ensure returning always triggers a real resize, including
                # when the user resizes the window while reading the map.
                termios.tcsetwinsize(self.master, (height - 1, self.size[1]))
            self.project_size = height, width
            self.project_lines = []
            prefix += b"\033[2J"
        lines = self.panel.project.render(height, width - 1)
        prefix += self.mouse_mode(self.panel.project.bar is not None)
        diff = "".join(
            f"\033[{i+1};1H{RESET}{line}"
            for i, line in enumerate(lines)
            if i >= len(self.project_lines) or self.project_lines[i] != line
        )
        self.project_lines = lines
        cursor = "\033[?25l"
        if self.panel.caret:
            r, c = self.panel.caret
            cursor = f"\033[{r+1};{c+1}H\033[?25h"
        emit(1, prefix + (diff + RESET + cursor).encode())

    def close_project(self):
        emit(
            1,
            self.mouse_mode(False)
            + b"\033[0m\033[?25h"
            + (b"\033[?1049l" if self.own_alt else b"\033[2J"),
        )
        self.project_size = None
        self.project_lines = []
        if self.redraw_chat:
            self.size = None
        elif self.background:
            self.relay_output(bytes(self.background))
        self.background.clear()

    def menu_frame(self, refresh=False):
        query = self.command if self.panel.board and not self.panel.focus else ""
        return self.completion.draw(query, self.size[1], refresh)

    def present(self, data, caret):
        # The host IME follows the terminal cursor, not a painted glyph.
        # Give every child write its original cursor (including for DSR),
        # then put the real cursor back in the suggestion field.
        if self.caret:
            data = b"\0338" + data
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
        start = data.rfind(b"\033", -7)
        if start >= 0 and (
            b"\033[?1049".startswith(data[start:])
            or b"\033[?2004".startswith(data[start:])
        ):
            self.mode_prefix = data[start:]
            data = data[:start]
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
                offset = match.end()
            data = data[offset:]
        if data:
            self.forward(data)

    def release_display(self, *, inline):
        if self.released:
            return
        self.released = True
        if self.project_size:
            if self.own_alt:
                self.close_project()
            else:
                self.project_size = None
                self.project_mouse = False
                emit(1, b"\033[?1002l\033[?1006l")
        # Without the alternate screen Codex disables bracketed paste before
        # printing its exit text. Remove only the adapter's visible cells.
        cleanup = b""
        if inline and self.size:
            height, cols, _ = self.size
            cleanup = self.completion.draw("", cols)
            if self.paint and self.rail:
                column, count = self.rail
                cleanup += self.frame(
                    f"\033[{row};{column}H\033[0m\033[{count}X"
                    for row in range(1, height + 1)
                )
            elif self.hint:
                cleanup += self.frame([f"\033[{height};1H\033[0m\033[{cols-1}X"])
        if cleanup or self.caret:
            self.present(cleanup, b"")
        self.lines = []
        self.paint = b""
        self.hint = ""

    def forward(self, data):
        if self.released:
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

    def relay_output(self, data):
        if b"\033[?100" in data:
            for mode, state in MOUSE_MODE.findall(data):
                if state == b"h":
                    self.child_mouse.add(mode)
                else:
                    self.child_mouse.discard(mode)
        if self.size and (
            self.completion.edge is None or self.command or b"\x1b[?25h" in data
        ):
            self.completion.observe(data, self.size[0], bool(self.command))
        if self.paint:
            if self.size[2] and not self.hint and not self.overlay and b"K" in data:
                data = EOL.sub(self.bound_erase, data)
            if self.hint or self.overlay or ERASE.search(data):
                data += self.paint
        if self.size and (self.command or self.completion.painted):
            data += self.menu_frame(refresh=True)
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
        if len(self.mask) <= COMMAND_LIMIT and self.mask.startswith(b"/"):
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
            self.unknown_draft = key == "\t"
        elif key in ("\033[A", "\033[B", "\x10", "\x0e"):
            self.unknown_draft = True
        elif key.isprintable():
            self.track_text(key)
        self.send(raw)

    def handle(self, raw):
        if self.project_mouse and raw.startswith("\033[<"):
            match = MOUSE.fullmatch(raw)
            if match and self.panel.project:
                self.panel.project.mouse(
                    int(match[1]), int(match[2]) - 1, int(match[3]) - 1, match[4] == "m"
                )
            return
        # Terminal replies belong to the child even when the sidebar has focus.
        if raw.startswith(ESC + "[") and raw[-1] in "RcnyIO":
            self.send(raw)
            return
        key = KEYS.get(raw, raw)
        if self.panel.stock_requested:
            self.chat(raw, key)
            return
        if self.panel.focus:
            self.panel.key(key)
            return
        # The native workspace leader owns the next stroke, including Right.
        if self.native_prefix or key == "\x18":
            self.native_prefix = not self.native_prefix
            self.send(raw)
            return
        if self.hint:
            self.panel.notice("")
        if self.panel.board and self.command and self.completion.handle(self, key):
            self.repaint()
            return
        # Codex owns the composer and its built-in commands.
        if key == ENTER and (command := self.command):
            name = " ".join(command.split())
            if name in COMMANDS:
                self.submit_command(name.partition(" ")[2])
                return
        self.chat(raw, key)
        if self.panel.board and (self.command or self.completion.painted):
            self.repaint()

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
                if self.panel.focus:
                    if not self.panel.dialog:
                        self.panel.key(" ".join(pasted.splitlines()))
                else:
                    self.track_text(pasted)
                    self.send(PASTE + pasted + PASTE_END)
                    if self.panel.board and (self.command or self.completion.painted):
                        self.repaint()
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
                or (not self.panel.focus and self.left and not self.native_prefix)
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
                # Only the display client. Keep the backend and user shells untouched.
                os.environ.setdefault(
                    "TOKIO_WORKER_THREADS", str(min(4, os.cpu_count() or 1))
                )
                os.execv(args[0], args)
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
            try:
                if self.child_alt:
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
