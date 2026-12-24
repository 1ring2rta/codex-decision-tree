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

COMMANDS = ("/decisions", "/decisions on", "/decisions off")
MASK_OTHER = re.compile("[^" + re.escape("".join(COMMANDS)) + "]")
COMMAND_LIMIT = 32
WORD_MASK = bytes(32 if i in b" \t\r\n" else 63 for i in range(256))
PASTE, PASTE_END = "\033[200~", "\033[201~"
# Terminals can answer color and capability queries while the user types.
REPLY = re.compile(r"\033(?:\]|P).*?(?:\x07|\033\\)", re.DOTALL)
CSI = re.compile(r"\033(?:\[[0-?]*[ -/]*[@-~]|O.)")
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
    "\033[127u": "\x7f",
    "\033[1;1C": RIGHT,
    "\033[1;1D": LEFT,
    "\n": ENTER,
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
        self.paint = b""
        self.caret = b""
        self.completion = Completion()
        self.lines = []
        self.hint = ""
        self.pending_draw = False
        self.panel = Panel(self.repaint)

    def repaint(self):
        if self.master is not None and not self.pending_draw:
            self.pending_draw = True
            self.loop.call_soon(self.draw)

    def draw(self):
        self.pending_draw = False
        if self.master is None:
            return
        height, width = termios.tcgetwinsize(0)
        if height < 3 or width < 12:
            return
        side = (
            min(48, max(34, width // 3)) if self.panel.visible and width >= 100 else 0
        )
        if self.panel.visible and self.panel.focus and not side:
            side = min(44, width - 1)
        cols = width - side if width >= 100 else width
        self.overlay = bool(side and width < 100)
        # On narrow terminals the focused panel overlays the right edge.
        size = (height, cols, side)
        if self.size != size:
            self.paint = b""
            self.lines = []
            self.completion = Completion()
            if self.size and self.size[2] and not side:
                emit(1, b"\x1b[2J")
            old = self.size
            self.size = size
            if old and old[:2] == size[:2]:
                termios.tcsetwinsize(self.master, (height, cols - 1))
            termios.tcsetwinsize(self.master, (height, cols))
        out = []
        caret = b""
        if side:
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
            return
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
        if key == RIGHT and not self.right and self.panel.visible:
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
        elif key.isprintable():
            self.track_text(key)
        self.send(raw)

    def handle(self, raw):
        # Terminal replies belong to the child even when the sidebar has focus.
        if raw.startswith(ESC + "[") and raw[-1] in "RcnyIO":
            self.send(raw)
            return
        key = KEYS.get(raw, raw)
        if self.panel.focus:
            self.panel.key(key)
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
                self.panel.editing or (not self.panel.focus and self.left)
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
            if code is None:
                os.kill(self.pid, signal.SIGHUP)
                return 1
            return code
        finally:
            self.loop.remove_reader(master)
            self.loop.remove_writer(master)
            self.loop.remove_reader(0)
            for sig in handlers:
                self.loop.remove_signal_handler(sig)
            os.close(master)
            self.master = None
            try:
                termios.tcsetattr(0, termios.TCSADRAIN, saved)
                emit(1, b"\033[0m\033[?25h")
            except (OSError, termios.error):
                pass  # An outer PTY can already be gone on SIGHUP.
