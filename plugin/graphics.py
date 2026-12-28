"""Inline images for the zoomed-out graph. Leave text and input to the PTY."""

import asyncio
import base64
import fcntl
from math import gcd
import os
import re
import socket
import struct
import subprocess
import termios
import time

from pixel_map import PixelMap, map_palette, tracks
from raster import Surface
import sixel
from tmux_images import PaneImages, WindowChanges, wrap


def cell_size(fd):
    try:
        win = fcntl.ioctl(fd, termios.TIOCGWINSZ, bytes(8))
        rows, cols, width, height = struct.unpack("HHHH", win)
        if rows and cols:
            return width // cols, height // rows
    except OSError:
        pass
    return 0, 0


def tmux_clients(pane):
    # A client attached over SSH can differ from the one that launched tmux.
    # Only ask about the active pane. Never enable passthrough or send a probe.
    if not re.fullmatch(r"%[0-9]+", pane):
        raise ValueError("Unknown tmux pane")
    return subprocess.check_output(
        [
            "tmux",
            "list-clients",
            "-t",
            pane,
            "-F",
            "#{client_termfeatures}|#{client_cell_width}|#{client_cell_height}|"
            "#{client_tty}|#{client_termtype}",
        ],
        timeout=0.2,
        stdin=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ).splitlines()


def tmux_sixel(pane):
    try:
        # tmux can return DA1 feature 4 even without a capable client.
        # Two clients may have incompatible protocols or different cell sizes.
        (client,) = tmux_clients(pane)
        features, w, h, tty, termtype = client.split(b"|")
        if b"sixel" not in features.split(b",") or not int(w) or not int(h):
            return None
        # tmux rounds down to whole pixels. A fractional cell (e.g. 9.63px
        # in a browser) leaves gaps between tiles and shifts mouse targets.
        # Only query the window size of this user's attached PTY. No I/O.
        if not re.fullmatch(rb"/dev/pts/[0-9]+", tty):
            return None
        fd = os.open(tty, os.O_RDONLY | os.O_NOCTTY | os.O_NONBLOCK | os.O_NOFOLLOW)
        try:
            if os.fstat(fd).st_uid != os.geteuid():
                return None
            size = fcntl.ioctl(fd, termios.TIOCGWINSZ, bytes(8))
            rows, cols, width, height = struct.unpack("HHHH", size)
            # XTerm includes its two-pixel border on all four sides.
            padding = width - cols * int(w), height - rows * int(h)
            border = termtype.startswith(b"XTerm(") and padding == (4, 4)
            if rows and cols and (padding == (0, 0) or border):
                return int(w), int(h)
        finally:
            os.close(fd)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return None


def through_mux(env, tmux_reply):
    return (
        tmux_reply
        or env.get("TMUX")
        or env.get("TERM", "").startswith(("tmux", "screen"))
        or env.get("TERM_PROGRAM") == "tmux"
    )


def capabilities(env, reported, cell, *, tmux_reply=False, demo=None):
    option = env.get("CODEX_DECISIONS_GRAPHICS", "auto").lower()
    if option not in ("auto", "kitty", "iterm2", "sixel"):
        return None
    term = env.get("TERM", "")
    program = env.get("TERM_PROGRAM", "")
    if through_mux(env, tmux_reply):
        if not reported or option not in ("auto", "sixel"):
            return None
        if env.get("TMUX"):
            cell = tmux_sixel(env.get("TMUX_PANE", ""))
        elif demo is not None:
            cell = demo()
        else:
            return None
        if not cell:
            return None
        option = "sixel"
    elif program == "vscode":
        # The image addon advertises SIXEL in DA1 only when enabled. Its
        # PNG placement also works on a remote PTY with no pixel metrics
        # or with fractional cell widths. Ignore stale shell hints.
        if not reported or option == "kitty":
            return None
        option = "iterm2"
    elif option == "auto":
        if term in ("xterm-kitty", "xterm-ghostty") or program in ("kitty", "ghostty"):
            option = "kitty"
        elif program in ("iTerm.app", "WezTerm") or env.get("LC_TERMINAL") == "iTerm2":
            option = "iterm2"
        elif reported:
            option = "sixel"
        else:
            return None
    cw, ch = cell
    if not (4 <= cw <= 64 and 8 <= ch <= 128):
        if option == "sixel":
            return None  # Sixel has no fit-to-cell placement.
        cw, ch = 10, 20
    return option, cw, ch


TMUX_TEXT = "Nodes only in tmux."


def explain_display(display):
    """Get the current client details only when the user opens Pixel map."""
    if display != TMUX_TEXT:
        return display
    reason = "Native tmux graphics need one attached SIXEL client with whole-cell pixel sizes."
    try:
        clients = tmux_clients(os.environ.get("TMUX_PANE", ""))
        if len(clients) != 1:
            reason = f"Attached clients · {len(clients)}. Attach from one terminal to use images."
        else:
            features, w, h, _, _ = clients[0].split(b"|")
            if b"sixel" not in features.split(b",") or not int(w) or not int(h):
                sixel = (
                    "available" if b"sixel" in features.split(b",") else "unconfirmed"
                )
                reason = f"Client SIXEL · {sixel}    Cell size · {int(w)}×{int(h)} px"
            else:
                reason = "Could not confirm SIXEL with whole-cell placement through this pane."
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return display + "\n" + reason


def display_status(env, device, attributes):
    """Explain the last negotiation without sending another terminal query."""
    if device:
        protocol = {
            "sixel": "SIXEL",
            "iterm2": "inline PNG",
            "kitty": "Kitty graphics",
            "tmux": "VS Code through tmux",
        }
        return "Pixel map via " + protocol[device[0]] + "."
    option = env.get("CODEX_DECISIONS_GRAPHICS", "auto").lower()
    if option == "text":
        return "CODEX_DECISIONS_GRAPHICS=text shows nodes only."
    if option != "auto":
        return (
            "The requested protocol is unavailable. Try CODEX_DECISIONS_GRAPHICS=auto."
        )
    if through_mux(env, attributes == "1;2;4"):
        return TMUX_TEXT
    if env.get("TERM_PROGRAM") == "vscode":
        return (
            "VS Code did not confirm image support. Enable "
            "terminal.integrated.enableImages and open a new terminal."
        )
    if "4" in attributes.split(";")[1:]:
        return "No usable SIXEL cell size. Try a terminal with inline PNG support."
    return (
        "No supported image protocol detected. Try a terminal with inline PNG support."
    )


def position(x, y):
    return b"\033[%d;%dH" % (y + 1, x + 1)


def kitty(png, number, width, height, z):
    data = base64.b64encode(png)
    intro = b"a=T,f=100,i=%d,c=%d,r=%d,z=%d,C=1," % (number, width, height, z)
    chunks = []
    for i in range(0, len(data), 4096):
        more = int(i + 4096 < len(data))
        chunks.append(
            b"\033_G" + intro + b"q=2,m=%d;" % more + data[i : i + 4096] + b"\033\\"
        )
        intro = b""
    return b"".join(chunks)


def iterm(png, width, height):
    return (
        b"\033]1337;File=inline=1;size=%d;width=%d;height=%d;preserveAspectRatio=0:"
        % (len(png), width, height)
        + base64.b64encode(png)
        + b"\007"
    )


def saved(data):
    return b"\0337" + data + b"\0338" if data else b""


class Graphics:
    """Own at most one map. Keep a complete repaint and a small cursor update."""

    def __init__(self, repaint=None):
        self.repaint = repaint
        self.pane = PaneImages(os.environ.get("TMUX_PANE", ""))
        self.events = self.event_loop = None
        self.hidden = False
        self.opt_in = os.environ.pop("CODEX_DECISIONS_TMUX_IMAGES", "") == "1"
        self.connection = self.waiting = self.confirmed = None
        self.reply_until = 0
        self.failed = None
        self.query = b""
        self.attributes = ""
        self.demo = None
        # The isolated demo can ask its parent about the current client,
        # without inheriting a control socket or a stale size on reattach.
        fd = os.environ.pop("CODEX_DECISIONS_DISPLAY_FD", "")
        if (
            os.environ.get("TERM_PROGRAM") == "tmux"
            and re.fullmatch(r"[0-9]{1,7}", fd)
            and int(fd) > 2
        ):
            try:
                link = socket.socket(fileno=int(fd))
                if link.family == socket.AF_UNIX and link.type == socket.SOCK_SEQPACKET:
                    link.set_inheritable(False)
                    link.settimeout(0.25)
                    self.demo = link
                else:
                    link.detach()
            except OSError:
                pass
        self.checked = self.device = None
        self.recheck = 0
        self.ids = None
        self.rect = self.key = self.focus = self.scene = None
        self.layout = None
        self.base = self.frame = b""
        self.tiles = {}
        self.previous = None
        self.last_frame = 0.0
        self.motion = None
        self.cursor = None
        self.last_move = 0.0

    def cancel_motion(self):
        if self.motion:
            self.motion.cancel()
            self.motion = None

    def settle(self):
        self.motion = None
        self.repaint()

    def moving(self, focus, changed):
        """Only a sequence of moves on an expensive map needs a lighter frame."""
        if changed:
            self.cancel_motion()
            self.last_move = 0.0
        elif self.repaint and len(self.replay) > 32_768 and self.focus[:2] != focus[:2]:
            now = time.monotonic()
            self.cancel_motion()
            if self.last_frame and 0 < now - self.last_move < 0.14:
                try:
                    loop = asyncio.get_running_loop()
                except RuntimeError:
                    # Synchronous clients need the final image immediately.
                    return False
                self.motion = loop.call_later(0.11, self.settle)
            self.last_move = now
        return bool(self.motion)

    def demo_request(self, command, fmt):
        try:
            self.demo.sendall(command)
            reply = self.demo.recv(16)
            # A switch can race a synchronous size query on the demo socket.
            while reply in (b"<", b">", b"~"):
                if reply == b"~":
                    self.stop_events()
                else:
                    self.visibility(reply == b">")
                reply = self.demo.recv(16)
            if reply != b"-":
                return struct.unpack(fmt, reply)
        except (OSError, struct.error):
            self.stop_events()
            # The parent holds a duplicate descriptor. Signal EOF even if
            # we time out while it is enabling passthrough.
            try:
                self.demo.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self.demo.close()
            self.demo = None

    def demo_cell(self):
        return self.demo_request(b"?", "!HH")

    def multiplexed(self):
        return self.demo is not None or bool(os.environ.get("TMUX"))

    def pane_images(self, enable, *, retry=False):
        if self.demo is None:
            return self.pane.open(retry=retry) if enable else self.pane.close()
        return self.demo_request(b"!" if retry else b"+" if enable else b"-", "!IIII")

    def start_events(self):
        # Try once per connection, even when this tmux lacks control mode.
        if self.event_loop or not (self.demo or self.pane.client):
            return
        try:
            self.event_loop = asyncio.get_running_loop()
            if self.demo:
                if not self.demo_request(b"w", "!B"):
                    return
                self.events = self.demo
            else:
                self.events = WindowChanges(self.pane.pane)
            self.event_loop.add_reader(self.events, self.read_event)
        except (ValueError, OSError, RuntimeError, subprocess.SubprocessError):
            self.stop_events()

    def stop_events(self):
        if self.events:
            events, self.events = self.events, None
            if not self.event_loop.is_closed():
                self.event_loop.remove_reader(events)
            if events is not self.demo:
                events.close()
        self.hidden = False

    def read_event(self):
        if not self.events:
            return
        try:
            if self.events is self.demo:
                # A synchronous query may have drained the notification
                # since the loop scheduled this callback. Never wait here.
                notice = os.read(self.demo.fileno(), 1)
                if notice not in (b"<", b">"):
                    raise EOFError
                visible = notice == b">"
            else:
                visible = self.events.read()
        except BlockingIOError:
            return
        except (OSError, EOFError):
            self.stop_events()
            return
        if visible is not None:
            self.visibility(visible)

    def visibility(self, visible):
        if not self.events:
            return
        self.hidden = not visible
        self.cancel_motion()
        if not visible:
            if not self.demo:
                self.pane.close(hidden=True)
            return
        # The text grid survived the switch. Revalidate the client before
        # replaying the bitmap, even if the selection hasn't changed.
        self.checked = None
        self.last_frame = self.last_move = 0.0
        self.repaint()

    def disconnect(self):
        self.stop_events()
        self.event_loop = None
        self.query = b""
        if self.waiting:
            self.waiting.cancel()
            self.waiting = None
        if self.connection is not None:
            self.pane_images(False)
            self.connection = None
            self.checked = None

    def no_reply(self):
        self.failed = "VS Code did not confirm image support through tmux."
        self.confirmed = None
        self.disconnect()
        self.repaint()

    def image_reply(self, raw):
        # XTSMGRAPHICS canvas size. It is not an F-key or user input.
        if not self.waiting and time.monotonic() > self.reply_until:
            return False
        match = re.fullmatch(r"\033\[\?2;0;([0-9]{1,6});([0-9]{1,6})S", raw)
        if not match:
            return False
        if self.waiting:
            self.waiting.cancel()
            self.waiting = None
            _, cols, rows, _ = self.connection
            w, h = map(int, match.groups())
            if 4 * cols <= w <= 64 * cols and 8 * rows <= h <= 128 * rows:
                self.confirmed = self.connection, (round(w / cols), round(h / rows)), w
                self.checked = None
                self.repaint()
            else:
                self.no_reply()
        return True

    def connect(self, canvas, size, retry):
        if self.failed:
            canvas.display = self.failed
            return
        client = self.pane_images(True, retry=retry)
        if not client or (client[3], client[1]) != size:
            if client:
                self.pane_images(False)
            self.disconnect()
            self.confirmed = None
            canvas.display = "Live images need one VS Code client, one visible pane and the status bar at the bottom or off."
            return
        if self.connection != client:
            if self.waiting:
                self.waiting.cancel()
                self.waiting = None
            self.connection = client
        if self.confirmed and self.confirmed[0] == client:
            self.device = ("tmux", *self.confirmed[1])
            self.start_events()
            canvas.display = display_status(os.environ, self.device, self.attributes)
            return
        if not self.waiting:
            # Discard a late answer even if Esc just returned to chat.
            self.reply_until = time.monotonic() + 4
            self.query = wrap(b"\033[?2;1;0S")
            self.waiting = asyncio.get_running_loop().call_later(2, self.no_reply)
        canvas.display = "Checking VS Code image support through tmux."

    def row(self, i, line, *, workspace=False):
        # Rewriting spaces over the bitmap deletes it in some terminals.
        # Position the native inspector directly at the edge of the drawing.
        col = 0
        if self.rect:
            top, w, h = self.rect
            if top <= i < top + h:
                col = w
        # tmux 3.4 can drop an entire image on EL anywhere on the same row.
        end = "\033[K" if workspace and not col else ""
        if end:
            # EL already clears the right margin. Leave padding inside a
            # styled span intact, including the selected card background.
            line = line.rstrip(" ")
        return f"\033[{i+1};{col+1}H\033[0m{line[col:]}{end}"

    @staticmethod
    def erase(top, w, h):
        return b"".join(
            position(0, r) + b"\033[0m\033[%dX" % w for r in range(top, top + h)
        )

    @property
    def replay(self):
        """PTY clears must never paint over a menu or the details reader."""
        return self.frame if self.rect else b""

    def clear(self, size=None, *, keep_connection=False, keep_map=False):
        # A menu can cover the current map. Drop all motion state and
        # remove the image from the terminal, including both Kitty layers.
        self.cancel_motion()
        self.last_move = self.last_frame = 0.0
        self.previous = None
        if not keep_connection:
            self.disconnect()
        rect, self.rect = self.rect, None
        ids = self.ids
        if not keep_map or self.cursor:
            self.ids = self.key = self.focus = self.scene = self.layout = None
            self.lanes = None
            self.base = self.frame = b""
            self.tiles.clear()
        self.cursor = None
        if not rect:
            return b""
        top, w, h = rect
        data = b""
        if ids:
            data = b"".join(b"\033_Ga=d,d=I,i=%d,q=2;\033\\" % n for n in ids)
        if size:
            h = min(h, size[0] - top)
            w = min(w, size[1])
        return saved(data + self.erase(top, w, h))

    def draw(self, view, size, render, *args, **kwargs):
        canvas = view.canvas
        if self.opt_in and view.board.enabled and self.multiplexed():
            canvas.tmux_images = True
            self.opt_in = False
        retry = canvas.retry_images
        if retry:
            canvas.retry_images = False
            self.failed = None
            self.confirmed = self.checked = None
        canvas.can_passthrough = (
            self.multiplexed()
            and os.environ.get("CODEX_DECISIONS_GRAPHICS", "auto").lower() == "auto"
        )
        live = canvas.can_passthrough and canvas.tmux_images and view.panel.captured
        if not live:
            self.failed = None
        check = (size, self.attributes, live)
        enabled = (
            canvas.overview
            and not view.modal
            and view.board.enabled
            and size[0] >= 6
            and size[1] >= 32
        )
        covered = enabled and live and self.hidden
        if covered:
            self.device = self.checked = None
        elif not enabled:
            self.checked = None
            if canvas.overview and not view.modal:
                canvas.display = (
                    "Enlarge the terminal for inline images."
                    if view.board.enabled
                    else "Inline images require an active graph."
                )
        elif self.checked != check or (
            self.multiplexed() and time.monotonic() >= self.recheck
        ):
            self.checked = check
            self.recheck = time.monotonic() + 1
            # A same-size reattach need not send SIGWINCH. Recheck on
            # subsequent activity, never by polling an idle conversation.
            # A SIXEL-enabled tmux returns ?1;2;4c even when detached.
            # This reply can outlive the TMUX variable in a clean shell.
            self.device = capabilities(
                os.environ,
                "4" in self.attributes.split(";")[1:],
                cell_size(0),
                tmux_reply=self.attributes == "1;2;4",
                demo=self.demo_cell if self.demo is not None else None,
            )
            canvas.display = display_status(os.environ, self.device, self.attributes)
            if live and not self.device and self.repaint:
                self.connect(canvas, size, retry)
            elif self.connection:
                self.disconnect()
        canvas.pixels = bool(enabled and self.device)
        if not view.modal:
            canvas.protocol = self.device[0] if canvas.pixels else None
        canvas.geometry = None
        lines = render(*args, **kwargs)
        if not canvas.geometry:
            pending = bool(enabled and self.waiting)
            probe, self.query = self.query if pending else b"", b""
            return (
                lines,
                self.clear(
                    size, keep_connection=pending or covered, keep_map=view.covers_map
                )
                + probe,
            )
        try:
            return lines, self.update(view)
        except (OSError, ValueError, ImportError, AttributeError, MemoryError):
            # A missing rasterizer, an excessive size or a failed allocation
            # must leave the same interactive map available in text.
            self.device = None
            canvas.protocol = None
            canvas.display = (
                "Inline rendering failed. Check that libcairo.so.2 is installed "
                "on the CLI host or try a smaller terminal."
            )
            if self.connection:
                self.failed = canvas.display
            canvas.pixels = False
            canvas.geometry = canvas.measure_key = None
            return render(*args, **kwargs), self.clear(size)

    def update(self, view):
        canvas = view.canvas
        protocol, cw, ch = self.device
        w, h = canvas.geometry[:2]
        top = canvas.offset
        key = (
            self.device,
            self.confirmed if protocol == "tmux" else None,
            canvas.layout,
            canvas.measure_key,
            top,
            frozenset(view.picks),
            frozenset(view.panel.held),
        )
        focus = (
            view.node,
            canvas.hover or view.node,
            canvas.review_nodes,
            canvas.review_trace,
        )
        changed = key != self.key
        # A covered map has no visible rectangle. Validate the client,
        # viewport and graph before reusing any cached pixels.
        reveal = self.rect is None and not changed
        if self.rect is None and self.key is not None and changed:
            self.clear(keep_connection=True)
        # Long edges can touch nearly every image tile. Keep their geometry
        # in the base layer and highlight them once when the cursor stops.
        quick = protocol == "tmux" and self.moving(focus, changed)
        focus += (quick,)
        if not changed and self.focus == focus:
            if reveal:
                self.rect = top, w, h
                self.last_frame = time.monotonic()
                return saved(self.erase(top, w, h)) + self.replay
            if protocol == "tmux" and not self.last_frame:
                self.last_frame = time.monotonic()
                return self.replay
            return b""
        cleanup = b""
        if self.rect and (self.rect != (top, w, h) or self.key[0] != self.device):
            cleanup = self.clear(keep_connection=protocol == "tmux")
        if not self.rect:
            cleanup += saved(self.erase(top, w, h))
        if changed:
            self.previous = None
            if self.layout is not canvas.layout:
                self.lanes = tracks(canvas.layout)
                self.layout = canvas.layout
            if protocol != "sixel":
                # Scalable protocols can trade unused density for a smaller
                # transfer. Keep both layers on the same whole-cell grid.
                ratio = max(1, (w * h * cw * ch / 1600000) ** 0.5)
                cw, ch = max(4, round(cw / ratio)), max(8, round(ch / ratio))
            self.scene = PixelMap(canvas, (w * cw, h * ch), canvas.geometry, self.lanes)
        self.rect = top, w, h
        scene = self.scene
        if self.cursor and not quick:
            # Restore the small moving markers before applying a regular
            # tile delta. A marker can sit outside all the changed tiles.
            _, self.frame, restore = self.cursor
            cleanup += saved(restore)
            self.cursor = None
            self.previous = None
        if quick:
            delta = self.move_cursor(view)
        elif protocol == "kitty":
            if not self.ids:
                n = int.from_bytes(os.urandom(3), "big") + 1
                self.ids = n, n + 1
            if changed:
                image = scene.render(view, layer="base")
                self.base = position(0, top) + kitty(
                    image.png(map_palette()), self.ids[0], w, h, 1
                )
            box = scene.bounds(view)
            x, y, width, height = box
            ink = scene.render(view, box=box).png()
            overlay = position(x, y + top) + kitty(ink, self.ids[1], width, height, 2)
            delta = (self.base if changed else b"") + overlay
            self.frame = saved(self.base + overlay)
        else:
            # A quick return (or leaving a hovered node) can reuse the
            # previous frame. Hold at most one extra frame, never a history.
            prior = None if changed else (self.focus, self.tiles, self.replay)
            if self.previous and self.previous[0] == focus:
                _, tiles, self.frame = self.previous
                delta = b"".join(
                    data for k, (raw, data) in tiles.items() if raw != self.tiles[k][0]
                )
                self.tiles = tiles
            else:
                delta = self.image_tiles(scene.render(view), protocol)
            self.previous = prior
        self.key, self.focus = key, focus
        if protocol == "tmux":
            # tmux can restore the text grid but lose passthrough images on
            # a window switch, even when it sends no focus event. Start a
            # new burst with the cached complete map. No idle refresh.
            now = time.monotonic()
            resume = now - self.last_frame >= 0.45
            self.last_frame = now
            if resume:
                return cleanup + self.replay
        # Changing the selection inside Connections can reuse the layout,
        # but the terminal needs every tile on the way back.
        return cleanup + (self.replay if reveal else saved(delta))

    def move_cursor(self, view):
        """Keep the graph on screen. Transfer only the old and new marker cells."""
        if not self.cursor:
            self.previous = None
            base = self.scene.render(view, layer="base")
            delta = self.image_tiles(base, "tmux")
            neutral = self.replay
        else:
            base, neutral, delta = self.cursor
        top, w, h = self.rect
        cw, ch = base.width // w, base.height // h
        client, _, pixels = self.confirmed
        step = client[1] // gcd(client[1], pixels)
        restore, ink = [], []
        for n in dict.fromkeys((view.node, view.canvas.hover or view.node)):
            box = self.scene.box([self.scene.points[n]], step)
            x, y, cols, rows = box
            at = position(x, y + top)
            pw, ph = cols * cw, rows * ch
            patch = Surface(pw, ph, base.region(x * cw, y * ch, pw, ph))
            marker = self.scene.render(
                view, layer="cursor", box=box, background=patch.pixels
            )
            for surface, packets in ((patch, restore), (marker, ink)):
                packets.append(
                    wrap(saved(at + iterm(surface.png(map_palette()), cols, rows)))
                )
        self.cursor = base, neutral, b"".join(restore)
        overlay = b"".join(ink)
        self.frame = neutral + saved(overlay)
        return delta + overlay

    def image_tiles(self, image, protocol):
        top, w, h = self.rect
        cw, ch = image.width // w, image.height // h
        if protocol == "sixel":
            # xterm's default graphic limit is 1000x1000. Each non-final
            # band ends on both a cell and a six-pixel boundary.
            width, height = 960 // cw, 960 // ch // 6 * 6
            if ((w + width - 1) // width) * ((h + height - 1) // height) > 9:
                raise ValueError("Too many image tiles")
        else:
            # Send only changed regions on a slow remote PTY. Whole rows
            # keep adjacent curves aligned even at fractional cell widths.
            width, height = w, max(5, (h + 7) // 8)
            if h < 16 or image.width * image.height < 400_000:
                height = h
            elif protocol == "tmux":
                # A fractional browser cell can leave a one-pixel gap between
                # images. Split only at columns with an exact pixel boundary.
                client, _, pixels = self.confirmed
                cols = client[1]
                step = cols // gcd(cols, pixels)
                width = min(w, ((w + 3 * step - 1) // (3 * step)) * step)
        delta, tiles = [], {}
        for y in range(0, h, height):
            for x in range(0, w, width):
                pw, ph = min(width, w - x) * cw, min(height, h - y) * ch
                if protocol == "sixel":
                    ph -= ph % 6
                raw = image.region(x * cw, y * ch, pw, ph)
                old = self.tiles.get((x, y))
                if old and old[0] == raw:
                    tiles[x, y] = old
                    continue
                # Moving on from a highlight often uncovers exactly the
                # background we sent two frames ago.
                if self.previous:
                    prior = self.previous[1].get((x, y))
                    if prior and prior[0] == raw:
                        tiles[x, y] = prior
                        delta.append(prior[1])
                        continue
                at = position(x, y + top)
                tile = Surface(pw, ph, raw)
                if protocol == "sixel":
                    # A text write evicts a superseded image in tmux before
                    # it can displace unchanged tiles on the next refresh.
                    data = at + b" " + at + sixel.encode(tile)
                else:
                    data = at + iterm(tile.png(map_palette()), pw // cw, ph // ch)
                    if protocol == "tmux":
                        data = wrap(saved(data))
                tiles[x, y] = raw, data
                delta.append(data)
        self.tiles = tiles
        self.frame = saved(b"".join(data for _, data in tiles.values()))
        return b"".join(delta)
