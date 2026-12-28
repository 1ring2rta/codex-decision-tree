"""Inline images for the zoomed-out graph. Leave text and input to the PTY."""

import base64
import fcntl
import os
import re
import struct
import subprocess
import termios
import time

from pixel_map import PixelMap, map_palette, tracks
from raster import Surface
import sixel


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


TMUX_TEXT = "Text map in tmux."


def explain_display(display):
    """Get the current client details only when the user opens Pixel map."""
    if display != TMUX_TEXT:
        return display
    reason = "Inline images need one attached SIXEL client with whole-cell pixel sizes."
    try:
        clients = tmux_clients(os.environ.get("TMUX_PANE", ""))
        if len(clients) != 1:
            reason = f"Attached clients · {len(clients)}. Inline images need a single client."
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
    return (
        display + "\n" + reason + "\n"
        "In VS Code, enable terminal.integrated.enableImages and open a new terminal outside tmux."
    )


def display_status(env, device, attributes):
    """Explain the last negotiation without sending another terminal query."""
    if device:
        protocol = {"sixel": "SIXEL", "iterm2": "inline PNG", "kitty": "Kitty graphics"}
        return "Pixel map via " + protocol[device[0]] + "."
    option = env.get("CODEX_DECISIONS_GRAPHICS", "auto").lower()
    if option == "text":
        return "CODEX_DECISIONS_GRAPHICS=text selects the text map."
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

    def __init__(self):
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
            import socket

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
        self.base = self.replay = b""
        self.tiles = {}

    def demo_cell(self):
        try:
            self.demo.sendall(b"?")
            return struct.unpack("!HH", self.demo.recv(4))
        except (OSError, struct.error):
            self.demo.close()
            self.demo = None
            return None

    def multiplexed(self):
        return self.demo is not None or bool(os.environ.get("TMUX"))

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
        return f"\033[{i+1};{col+1}H\033[0m{line[col:]}{end}"

    @staticmethod
    def erase(top, w, h):
        return b"".join(
            position(0, r) + b"\033[0m\033[%dX" % w for r in range(top, top + h)
        )

    def clear(self, size=None):
        if not self.rect:
            return b""
        top, w, h = self.rect
        self.rect = self.key = self.focus = self.scene = self.layout = None
        self.base = self.replay = b""
        self.tiles.clear()
        data = b""
        if self.ids:
            data = b"".join(b"\033_Ga=d,d=I,i=%d,q=2;\033\\" % n for n in self.ids)
            self.ids = None
        if size:
            h = min(h, size[0] - top)
            w = min(w, size[1])
        return saved(data + self.erase(top, w, h))

    def draw(self, view, size, render, *args, **kwargs):
        canvas = view.canvas
        enabled = (
            canvas.overview
            and not view.modal
            and view.board.enabled
            and size[0] >= 6
            and size[1] >= 32
        )
        if not enabled:
            self.checked = None
            if canvas.overview and not view.modal:
                canvas.display = (
                    "Enlarge the terminal for inline images."
                    if view.board.enabled
                    else "Inline images require an active graph."
                )
        elif self.checked != (size, self.attributes) or (
            self.multiplexed() and time.monotonic() >= self.recheck
        ):
            self.checked = size, self.attributes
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
        canvas.pixels = bool(enabled and self.device)
        canvas.geometry = None
        lines = render(*args, **kwargs)
        if not canvas.geometry:
            return lines, self.clear(size)
        try:
            return lines, self.update(view)
        except (OSError, ValueError, ImportError, AttributeError, MemoryError):
            # A missing rasterizer, an excessive size or a failed allocation
            # must leave the same interactive map available in text.
            self.device = None
            canvas.display = (
                "Inline rendering failed. Check that libcairo.so.2 is installed "
                "on the CLI host or try a smaller terminal."
            )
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
            canvas.layout,
            canvas.measure_key,
            top,
            frozenset(view.picks),
            frozenset(view.panel.held),
        )
        focus = view.node, canvas.hover or view.node
        if self.key == key and self.focus == focus:
            return b""
        cleanup = b""
        if self.rect and (self.rect != (top, w, h) or self.key[0] != self.device):
            cleanup = self.clear()
        if not self.rect:
            cleanup += saved(self.erase(top, w, h))
        changed = key != self.key
        if changed:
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
        if protocol == "kitty":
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
            self.replay = saved(self.base + overlay)
        else:
            delta = self.image_tiles(scene.render(view), protocol)
        self.key, self.focus = key, focus
        return cleanup + saved(delta)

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
        delta, tiles = [], {}
        for y in range(0, h, height):
            for x in range(0, w, width):
                pw, ph = min(width, w - x) * cw, min(height, h - y) * ch
                if protocol == "sixel":
                    ph -= ph % 6
                start = 4 * (y * ch * image.width + x * cw)
                pitch = 4 * image.width
                raw = b"".join(
                    image.pixels[i : i + 4 * pw]
                    for i in range(start, start + pitch * ph, pitch)
                )
                old = self.tiles.get((x, y))
                if old and old[0] == raw:
                    tiles[x, y] = old
                    continue
                at = position(x, y + top)
                tile = Surface(pw, ph, raw)
                if protocol == "sixel":
                    # A text write evicts a superseded image in tmux before
                    # it can displace unchanged tiles on the next refresh.
                    data = at + b" " + at + sixel.encode(tile)
                else:
                    data = at + iterm(tile.png(map_palette()), pw // cw, ph // ch)
                tiles[x, y] = raw, data
                delta.append(data)
        self.tiles = tiles
        self.replay = saved(b"".join(data for _, data in tiles.values()))
        return b"".join(delta)
