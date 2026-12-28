"""Exercise real image bytes and keyboard handoff without a window server."""

import base64
import fcntl
import os
import pty
from pathlib import Path
import re
import struct
import sys
import termios
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / p) for p in ("plugin", "dist/deps")]
from bridge import Bridge
from graphics import capabilities, cell_size, display_status, explain_display, kitty
from keys import ENTER, ESC
from map_view import full_map
from pixel_map import map_palette, tracks, curve
from raster import Surface, cairo
import sixel
from terminal import Terminal


def unpack_png(data):
    """Decode indexed or RGBA rows independently of the rendering library."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    data = data[8:]
    blocks = {}
    while data:
        count, name = struct.unpack(">I4s", data[:8])
        assert zlib.crc32(data[4 : count + 8]) == int.from_bytes(
            data[count + 8 : count + 12]
        )
        blocks[name] = data[8 : count + 8]
        data = data[count + 12 :]
    w, h, depth, mode, _, _, filter_id = struct.unpack(">2I5B", blocks[b"IHDR"])
    assert depth == 8 and mode in (3, 6) and filter_id == 0
    if mode == 3:
        assert len(blocks[b"PLTE"]) == 768
    step = w * (1 if mode == 3 else 4) + 1
    raw = zlib.decompress(blocks[b"IDAT"])
    assert len(raw) == step * h and not any(raw[::step])
    return (
        w,
        h,
        mode,
        b"".join(raw[pos + 1 : pos + step] for pos in range(0, len(raw), step)),
    )


def kitty_images(data):
    payload = bytearray()
    result = []
    for control, chunk in re.findall(rb"\033_G([^;]+);(.*?)\033\\", data):
        fields = dict(pair.split(b"=") for pair in control.split(b","))
        assert fields[b"q"] == b"2" and len(chunk) <= 4096
        if b"a" in fields:
            if fields[b"a"] == b"d":
                continue
            header = fields
            assert not payload
        payload.extend(chunk)
        if fields[b"m"] == b"0":
            result.append((header, base64.b64decode(payload, validate=True)))
            payload.clear()
    assert not payload
    return result


class Protocol(unittest.TestCase):
    def test_graphics_are_opt_in_by_capability(self):
        for term in ("xterm", "xterm-256color", "linux", "dumb"):
            self.assertIsNone(capabilities({"TERM": term}, False, (9, 18)))
        for term in ("xterm-kitty", "xterm-ghostty"):
            self.assertEqual(
                capabilities({"TERM": term}, True, (8, 16)), ("kitty", 8, 16)
            )
        for program in ("iTerm.app", "WezTerm"):
            self.assertEqual(
                capabilities({"TERM_PROGRAM": program}, False, (0, 0)),
                ("iterm2", 10, 20),
            )
        self.assertIsNone(capabilities({}, True, (0, 0)))
        vscode = {"TERM": "xterm-256color", "TERM_PROGRAM": "vscode"}
        for size in ((0, 0), (9, 17)):
            self.assertIsNone(capabilities(vscode, False, size))
            self.assertEqual(capabilities(vscode, True, size)[0], "iterm2")
        self.assertIsNone(
            capabilities({**vscode, "LC_TERMINAL": "iTerm2"}, False, (8, 16))
        )
        for term in ("screen", "screen-256color", "tmux-256color"):
            self.assertIsNone(capabilities({**vscode, "TERM": term}, True, (8, 16)))
        self.assertEqual(capabilities({}, True, (8, 17)), ("sixel", 8, 17))
        for option in ("text", "unknown"):
            self.assertIsNone(
                capabilities(
                    {"TERM": "xterm-kitty", "CODEX_DECISIONS_GRAPHICS": option},
                    True,
                    (10, 22),
                )
            )
        with patch(
            "graphics.fcntl.ioctl", return_value=struct.pack("HHHH", 40, 120, 1204, 884)
        ):
            self.assertEqual(cell_size(0), (10, 22))

    def test_tmux_must_confirm_the_outer_terminal(self):
        env = {
            "TERM": "tmux-256color",
            "TMUX": "socket",
            "TMUX_PANE": "%12",
            "LC_TERMINAL": "iTerm2",
        }
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        tty = os.ttyname(slave).encode() + b"|"
        with patch("graphics.subprocess.check_output") as read:
            self.assertIsNone(capabilities(env, False, (9, 18)))
            read.assert_not_called()
            for data in [
                b"",
                b"sixel|8|17|/dev/null|",
                b"sixel|8|17|/dev/pts/../0|",
                b"focus,title|8|17|" + tty,
                b"sixel|0|0|" + tty,
                b"sixel|8|17|" + tty + b"\nfocus|9|18|" + tty,
                b"sixel|-5|100|" + tty,
                b"sixel|9|unknown|" + tty,
            ]:
                read.return_value = data
                self.assertIsNone(capabilities(env, True, (9, 18)))
            read.return_value = b"title,sixel|8|17|" + tty + b"\n"
            for w, h in [(0, 0), (843, 680), (800, 698)]:
                fcntl.ioctl(
                    slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 100, w, h)
                )
                self.assertIsNone(capabilities(env, True, (8, 17)))
            fcntl.ioctl(
                slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 100, 800, 680)
            )
            self.assertEqual(capabilities(env, True, (16, 32)), ("sixel", 8, 17))
            fcntl.ioctl(
                slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 100, 804, 684)
            )
            self.assertIsNone(capabilities(env, True, (8, 17)))
            read.return_value = b"title,sixel|8|17|" + tty + b"XTerm(390)\n"
            self.assertEqual(capabilities(env, True, (8, 17)), ("sixel", 8, 17))
            self.assertIn("%12", read.call_args.args[0])
            self.assertEqual(read.call_args.args[0][:2], ["tmux", "list-clients"])
            read.side_effect = OSError
            self.assertIsNone(capabilities(env, True, (10, 20)))
            read.reset_mock()
            for key, value in (
                ("CODEX_DECISIONS_GRAPHICS", "text"),
                ("TMUX_PANE", "-a"),
            ):
                self.assertIsNone(capabilities({**env, key: value}, True, (16, 32)))
            read.assert_not_called()

    def test_diagnostics_are_local_and_never_echo_client_fields(self):
        with patch.dict(
            os.environ, dict(TMUX="mux", TMUX_PANE="%24"), clear=True
        ), patch("graphics.subprocess.check_output") as read:
            message = display_status(os.environ, None, "")
            read.assert_not_called()
            private = b"focus,title|0|0|/dev/pts/99|UNTRUSTED"
            read.return_value = private
            details = explain_display(message)
            self.assertIn("SIXEL · unconfirmed", details)
            self.assertIn("0×0 px", details)
            self.assertNotIn("UNTRUSTED", details)
            self.assertNotIn("/dev/pts", details)
            self.assertEqual(
                read.call_args.args[0][:4], ["tmux", "list-clients", "-t", "%24"]
            )
            read.return_value = private + b"\n" + private
            self.assertIn("Attached clients · 2", explain_display(message))
            read.side_effect = OSError
            self.assertIn("one attached SIXEL client", explain_display(message))

    def test_chunks_are_quiet_and_have_one_placement(self):
        for size in (1, 3072, 3073, 28881):
            original = bytes(i % 256 for i in range(size))
            data = kitty(original, 733, 100, 13, 1)
            (image,) = kitty_images(data)
            fields, decoded = image
            self.assertEqual(decoded, original)
            self.assertEqual(fields[b"C"], b"1")
            self.assertEqual(fields[b"i"], b"733")
            self.assertEqual(fields[b"c"], b"100")
            self.assertEqual(fields[b"r"], b"13")

    def test_pixel_count_and_stride_are_bounded(self):
        for w, h in [(0, 42), (1, 0), (5001, 1000), (9000, 1), (1, 5000)]:
            with self.assertRaises(ValueError):
                Surface(w, h)
        with self.assertRaises(ValueError):
            Surface(5, 1, b"x")

    def test_sixel_last_partial_band(self):
        image = Surface(6, 8, bytes([255]) * 6 * 8 * 4)
        payload = sixel.encode(image)
        self.assertTrue(payload.startswith(b'\033P0;0;0q"1;1;6;8#'))
        self.assertEqual(payload.count(b"-"), 1)
        self.assertTrue(payload.endswith(b"!6B\033\\"))
        self.assertNotIn(b"\n", payload)

    def test_both_protocols_preserve_solid_status_and_direction_colors(self):
        colors = map_palette()
        # Check the actual surface memory order on this host.
        for i in (0, 2, 3, 5, 6, 7, 8, 9, 10, 11, 12):
            rgb = bytes(round(c * 255) for c in sixel.PALETTE[i])
            argb = b"\xff" + rgb
            image = Surface(1, 1, argb[::-1] if sys.byteorder == "little" else argb)
            index = image.indexed()[0]
            self.assertEqual(colors[index * 3 : index * 3 + 3], rgb)
            self.assertEqual(sixel.remap()[index], i)

    def test_long_routes_keep_separate_channels_and_cycles_face_inwards(self):
        layout = SimpleNamespace(
            height=4,
            spans=[(0, 0, 6, 1, 2), (1, 0, 7, 1, 2), (2, 2, 9, 1, 1), (3, 1, 5, 1, 2)],
            edges=[
                (1, 3, "dependency"),
                (1, 4, "dependency"),
                (2, 5, "origin"),
                (2, 3, "reference"),
            ],
        )
        lanes = tracks(layout)
        self.assertEqual(set(lanes), {0, 1, 2})
        self.assertEqual(len(set(lanes.values())), 3)
        self.assertTrue(all(0.25 < y % 1 < 0.75 for y in lanes.values()))
        layout.spans.reverse()
        self.assertEqual(tracks(layout), lanes)
        a, b = (95, 12), (95, 61)
        down, up = curve(a, b, -30, None), curve(b, a, -30, None)
        self.assertLess(up[1][0], down[1][0])
        self.assertLess(down[1][0], a[0])


class Display(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.dict(os.environ, {"TERM": "xterm-kitty"}, clear=True))
        self.enterContext(patch("graphics.cell_size", return_value=(9, 18)))
        self.enterContext(patch("terminal.termios.tcsetwinsize"))
        self.emit = self.enterContext(patch("terminal.emit"))
        self.t = t = Terminal(graph_native=True)
        self.ui = ui = t.panel
        ui.bridge = b = Bridge(Path(tmp.name), ui)
        b.experimental = True
        b.select(str(uuid4()))
        ui.command("on")
        ui.board.organize = False
        ui.board.record(
            dict(
                decisions=[
                    dict(decision="Source", reason="Why", impact="Effect"),
                    dict(
                        decision="Score",
                        reason="Why",
                        impact="Effect",
                        key=True,
                        depends_on=[1],
                        links=[5],
                    ),
                    dict(
                        decision="Report", reason="Why", impact="Effect", depends_on=[2]
                    ),
                    dict(
                        decision="Export", reason="Why", impact="Effect", depends_on=[2]
                    ),
                    dict(decision="Other", reason="Why", impact="Effect"),
                ]
            )
        )
        self.v = ui.project
        ui.focus = True
        self.v.sync()
        self.v.select(2)
        self.v.act("scale")
        t.send = Mock()

    def draw(self, h=36, w=130):
        self.emit.reset_mock()
        self.t.draw_workspace(h, w)
        return b"".join(args.args[1] for args in self.emit.call_args_list)

    def require_cairo(self):
        try:
            cairo()
        except (ImportError, OSError, AttributeError):
            self.skipTest("Install libcairo2 for raster tests")

    def open_map(self):
        self.ui.key(ENTER)
        menu = self.v.menu
        menu.picker.index = next(
            i for i, (_, name, _) in enumerate(menu.picker.rows) if name == "Pixel map"
        )
        self.v.render(36, 129)
        self.ui.key(ENTER)
        return self.ui.dialog

    async def test_text_map_explains_tmux_and_saves_only_on_explicit_confirmation(self):
        self.require_cairo()
        os.environ.update(TERM="tmux-256color", TERM_PROGRAM="tmux")
        ui, view = self.ui, self.v
        before = view.prompt_selection(), ui.composer.work, ui.board.seq
        self.assertIn(b"Text map", self.draw())
        expected = full_map(view)
        view.canvas.hover = 4
        self.assertEqual(full_map(view), expected)
        self.assertEqual(view.canvas.hover, 4)
        dialog = self.open_map()
        self.assertIn("tmux", dialog.display)
        self.assertIn("SIXEL", dialog.display)
        self.assertIn("Enter Save PNG", "".join(view.render(36, 129)))
        ui.key(ESC)
        self.draw()
        self.assertFalse(list(ui.board.path.glob("*.png")))
        dialog = self.open_map()
        ui.key(ENTER)
        self.assertFalse(ui.message, ui.message)
        saved = dialog.file
        self.assertEqual(saved.parent, ui.board.path)
        self.assertEqual(saved.stat().st_mode & 0o777, 0o600)
        self.assertEqual(saved.read_bytes(), expected)
        self.assertEqual(unpack_png(expected)[2], 6)
        for private in (b"Score", b"Report", b"Source", b"tEXt", b"zTXt", b"iTXt"):
            self.assertNotIn(private, expected)
        self.assertIn("PNG saved", "".join(view.render(36, 129)))
        ui.key(ENTER)
        self.assertEqual(list(ui.board.path.glob("*.png")), [saved])
        ui.key(ESC)
        self.assertEqual(
            before, (view.prompt_selection(), ui.composer.work, ui.board.seq)
        )
        self.assertFalse(ui.bridge.writer)
        view.select(3)
        self.assertNotEqual(full_map(view), expected)

    async def test_no_stale_or_partial_file_after_an_update_or_render_failure(self):
        self.draw()
        self.open_map()
        self.v.board.change(self.v.board.rows[3], key_override=True)
        self.ui.key(ENTER)
        self.assertIn("Map changed", self.ui.message)
        self.ui.key(ESC)
        self.draw()
        self.open_map()
        with patch("map_view.full_map", side_effect=OSError):
            self.ui.key(ENTER)
        self.assertIn("libcairo", self.ui.message)
        with patch("map_view.full_map", return_value=b""), patch(
            "map_view.NamedTemporaryFile", side_effect=PermissionError
        ):
            self.ui.key(ENTER)
        self.assertIn("Could not save PNG", self.ui.message)
        self.assertFalse(list(self.ui.board.path.glob("*.png")))

    async def test_overview_label_tracks_the_actual_renderer_and_fallback(self):
        self.require_cairo()
        self.assertIn(b"Pixel map", self.draw())
        self.assertIn("Kitty", self.open_map().display)
        self.ui.key(ESC)
        self.t.graphics.checked = None
        self.t.graphics.clear()
        with patch("graphics.PixelMap", side_effect=OSError):
            self.assertIn(b"Text map", self.draw())
        self.assertIn("libcairo", self.open_map().display)
        self.ui.key(ESC)
        os.environ.update(TERM="xterm-256color", TERM_PROGRAM="vscode")
        self.t.graphics.checked = None
        self.draw()
        self.assertIn(b"Text map", self.t.paint)
        self.assertIn("enableImages", self.open_map().display)
        self.ui.key(ESC)
        self.t.handle("\033[?62;4;9;22c")
        self.assertIn(b"Pixel map", self.draw())
        self.assertIn("inline PNG", self.open_map().display)

    async def test_independent_base_highlight_and_replay(self):
        self.require_cairo()
        v, t = self.v, self.t
        first = self.draw()
        base, overlay = kitty_images(first)
        a, b = (unpack_png(item[1]) for item in (base, overlay))
        self.assertEqual(a[2], 3)
        self.assertEqual(b[2], 6)
        self.assertNotEqual(base[0][b"i"], overlay[0][b"i"])
        self.assertGreater(len(set(b[3][3::4])), 8)
        self.assertIn(b"Depends on", first)
        self.assertIn(b"Feeds", first)
        self.assertNotIn("◉".encode(), first)
        self.assertEqual(self.draw(), b"")
        scene = t.graphics.scene
        points = scene.points.copy()
        self.assertEqual(len(scene.edges[2]), 3)
        self.assertNotIn(5, scene.edges)
        original = v.prompt_selection(), v.node, self.ui.board.seq
        x, y = v.canvas.cards[4]
        v.mouse(35, x, v.canvas.offset + y, False)
        move = self.draw()
        (highlight,) = kitty_images(move)
        self.assertEqual(highlight[0][b"i"], overlay[0][b"i"])
        self.assertNotEqual(highlight[1], overlay[1])
        self.assertIn(b"Hover", move)
        self.assertIn(b"Export", move)
        self.assertEqual(original, (v.prompt_selection(), v.node, self.ui.board.seq))
        self.assertIs(scene, t.graphics.scene)
        self.assertEqual(points, scene.points)
        self.assertFalse(self.ui.bridge.writer)
        self.emit.reset_mock()
        t.relay_output(b"\033[2J")
        self.assertEqual(kitty_images(self.emit.call_args.args[1]), [base, highlight])
        v.mouse(0, x, v.canvas.offset + y, False)
        self.assertEqual(v.node, 4)
        self.assertNotEqual(original[0], v.prompt_selection())
        self.assertEqual(len(kitty_images(self.draw())), 1)
        v.act("scale")
        cleared = self.draw()
        self.assertEqual(cleared.count(b"a=d,d=I,"), 2)
        self.assertNotIn(b"d=A", cleared)
        self.assertIsNone(t.graphics.rect)
        self.assertNotIn(b"\033_G", t.paint)

    async def test_review_highlight_reaches_the_edit_without_coloring_siblings(self):
        self.require_cairo()
        v, t = self.v, self.t
        v.board.correct(v.board.rows[1], "Use held-out groups")
        v.sync()
        v.select(3)
        before = v.prompt_selection(), v.board.seq
        data = self.draw()
        self.assertIn("3 to review · 1 for later".encode(), data)
        scene = t.graphics.scene
        self.assertEqual(v.canvas.review_nodes, {1, 2, 3})
        self.assertEqual(
            {(a, b) for a, b, _, _ in scene.highlighted(v)}, {(1, 2), (2, 3)}
        )
        left, top, w, h = scene.bounds(v)
        cw, ch = scene.cell
        for n in [1, 2, 3]:
            x, y = scene.points[n]
            self.assertTrue(left <= x / cw < left + w)
            self.assertTrue(top <= y / ch < top + h)
        self.assertFalse(self.draw())
        self.assertEqual(before, (v.prompt_selection(), v.board.seq))
        self.assertFalse(self.ui.bridge.writer)

    async def test_iterm_png_and_exit(self):
        self.require_cairo()
        os.environ["TERM"] = "xterm-256color"
        os.environ["TERM_PROGRAM"] = "iTerm.app"
        data = self.draw()
        top, w, h = self.t.graphics.rect
        match = re.search(
            rb"\033]1337;File=inline=1;size=(\d+);width=(\d+);height=(\d+);preserveAspectRatio=0:([A-Za-z0-9+/=]+)\007",
            data,
        )
        self.assertIsNotNone(match)
        png = base64.b64decode(match[4], validate=True)
        self.assertEqual(int(match[1]), len(png))
        self.assertEqual((int(match[2]), int(match[3])), (w, h))
        self.assertEqual(unpack_png(png)[:3], (w * 9, h * 18, 3))
        self.assertEqual(self.draw(), b"")
        self.t.release_display(inline=True)
        self.assertFalse(self.t.graphics.rect)
        self.assertFalse(self.t.paint)
        self.assertFalse(self.t.viewport.top)

    async def test_vscode_requires_the_image_addon_even_with_no_pixel_metrics(self):
        self.require_cairo()
        os.environ.update(TERM="xterm-256color", TERM_PROGRAM="vscode")
        t = self.t
        with patch("graphics.cell_size", return_value=(0, 0)):
            for reply, inline in [
                ("\033[?1;2c", False),
                ("\033[?62;4;9;22c", True),
                ("\033[?1;2c", False),
            ]:
                t.handle(reply)
                t.send.assert_called_with(reply)
                data = self.draw()
                self.assertEqual(b"\033]1337;File=" in data, inline)
                self.assertEqual(bool(t.graphics.rect), inline)
                self.assertEqual("◉".encode() in t.paint, not inline)
                self.assertNotIn(b"\033P", t.paint)
                self.assertNotIn(b"\033_G", t.paint)

    async def test_sixel_client_clear_and_resize(self):
        self.require_cairo()
        os.environ["TERM"] = "xterm"
        t = self.t
        response = "\033[?63;1;2;4;6;9c"
        t.handle(response)
        t.send.assert_called_once_with(response)
        data = self.draw(45, 182)
        self.assertTrue(t.graphics.rect)
        top, w, h = t.graphics.rect
        self.assertGreater(len(t.graphics.tiles), 1)
        self.assertLessEqual(len(t.graphics.tiles), 9)
        self.assertEqual(data.count(b"\033P"), len(t.graphics.tiles))
        self.assertNotIn(
            b"\033[K", self.t.graphics.row(top, " " * 182, workspace=True).encode()
        )
        self.assertEqual(self.draw(45, 182), b"")
        self.assertIn(b"\033P", self.draw(22, 72))
        self.assertNotIn(b"\033_G", t.paint)
        self.v.act("scale")
        self.draw()
        self.assertFalse(t.graphics.tiles)
        self.assertEqual(t.graphics.replay, b"")

    async def test_detached_tmux_in_a_clean_shell_keeps_the_text_map(self):
        t = self.t
        os.environ["TERM"] = "xterm-256color"
        with patch("graphics.cell_size", return_value=(16, 32)):
            for hint in ("", "vscode", "WezTerm", "tmux"):
                os.environ["TERM_PROGRAM"] = hint
                t.handle("\033[?1;2;4c")
                t.send.assert_called_with("\033[?1;2;4c")
                t.graphics.checked = None
                self.draw()
                self.assertIn("◉".encode(), t.paint)
                self.assertIsNone(t.graphics.device)
                self.assertFalse(t.graphics.rect)

    async def test_isolated_demo_rechecks_without_exposing_a_tmux_socket(self):
        import socket
        from graphics import Graphics

        self.require_cairo()
        parent, child = socket.socketpair(type=socket.SOCK_SEQPACKET)
        self.addCleanup(parent.close)
        parent.settimeout(0.5)
        os.environ.update(
            TERM_PROGRAM="tmux", CODEX_DECISIONS_DISPLAY_FD=str(child.detach())
        )
        t = self.t
        t.graphics = g = Graphics()
        self.addCleanup(g.demo.close)
        self.assertFalse(g.demo.get_inheritable())
        self.assertNotIn("CODEX_DECISIONS_DISPLAY_FD", os.environ)
        self.assertNotIn("TMUX", os.environ)
        t.handle("\033[?1;2;4c")
        with patch("graphics.tmux_sixel") as probe:
            for size in [(10, 19), (0, 0), (9, 17)]:
                parent.sendall(struct.pack("!HH", *size))
                t.handle("\033[I")
                self.draw()
                self.assertEqual(parent.recv(1), b"?")
                self.assertEqual(bool(g.rect), bool(size[0]))
            probe.assert_not_called()

    async def test_remote_png_repaints_only_changed_bands(self):
        self.require_cairo()
        os.environ.update(TERM="xterm-256color", TERM_PROGRAM="vscode")
        self.t.handle("\033[?62;4;9;22c")
        v, g = self.v, self.t.graphics
        v.board.record(
            dict(
                decisions=[
                    dict(
                        decision=f"Sibling {i}",
                        reason="Why",
                        impact="Effect",
                        depends_on=[1],
                    )
                    for i in range(6)
                ]
            )
        )
        self.draw(92, 242)
        original = dict(g.tiles)
        self.assertGreater(len(original), 1)
        v.select(4)
        move = self.draw(92, 242)
        changed = [k for k in original if g.tiles[k] != original[k]]
        self.assertGreater(len(changed), 0)
        self.assertLess(len(changed), len(original))
        self.assertEqual(move.count(b"1337;File="), len(changed))
        self.assertEqual(g.replay.count(b"1337;File="), len(original))
        v.select(2)
        self.draw(92, 242)
        self.assertEqual(g.tiles, original)

    def wide_text_map(self):
        os.environ["CODEX_DECISIONS_GRAPHICS"] = "text"
        v = self.v
        for first in range(6, 103, 20):
            v.board.record(
                dict(
                    decisions=[
                        dict(
                            decision=f"Step {n}",
                            reason="Why",
                            impact="Effect",
                            depends_on=[n - 1 if n > 6 else 3],
                        )
                        for n in range(first, min(first + 20, 103))
                    ]
                )
            )
        data = self.draw(89, 246)
        self.assertNotIn(b"\033_G", data)
        self.assertEqual(v.canvas.layout.width, 100)
        self.assertEqual(len(v.canvas.cards), 102)
        self.assertEqual(len(v.canvas.points), len(v.canvas.cards))
        points = v.canvas.cards.copy()
        v.select(102)
        self.draw(89, 246)
        self.assertEqual(v.canvas.cards, points)

    async def test_wide_text_terminal_fits_a_hundred_columns(self):
        self.wide_text_map()

    async def test_export_covers_every_column_independent_of_pan(self):
        self.require_cairo()
        self.wide_text_map()
        view = self.v
        expected = full_map(view)
        self.draw(38, 69)
        self.assertNotIn(1, view.canvas.cards)
        self.assertIn(102, view.canvas.cards)
        before = view.canvas.origin, view.canvas.viewport, view.canvas.cards.copy()
        self.assertEqual(full_map(view), expected)
        self.assertEqual(
            before, (view.canvas.origin, view.canvas.viewport, view.canvas.cards)
        )

    async def test_missing_cairo_and_inactive_views_never_emit_images(self):
        self.v.act("scale")
        with patch("graphics.capabilities", wraps=capabilities) as check:
            self.assertNotIn(b"\033_G", self.draw())
            check.assert_not_called()
        self.v.act("scale")
        with patch("raster.cairo", side_effect=OSError):
            data = self.draw()
            self.assertIn("◉".encode(), data)
            self.assertNotIn(b"\033_G", data)
            self.assertFalse(self.t.graphics.rect)
            self.assertFalse(self.v.canvas.pixels)

    async def test_tmux_reattach_even_when_window_size_is_unchanged(self):
        self.require_cairo()
        os.environ.update(TERM="tmux-256color", TMUX="local", TMUX_PANE="%7")
        t, v = self.t, self.v
        t.handle("\033[?1;2;4c")
        before = v.node, v.prompt_selection(), v.board.seq
        with patch(
            "graphics.tmux_sixel", side_effect=[(10, 20), None, (8, 16)]
        ) as probe:
            self.assertIn(b"\033P", self.draw())
            self.assertEqual(self.draw(), b"")
            probe.assert_called_once_with("%7")
            t.handle("\033[I")
            self.assertIn("◉".encode(), self.draw())
            self.assertNotIn(b"\033P", t.paint)
            self.assertFalse(t.graphics.tiles)
            t.graphics.recheck = 0
            self.assertIn(b"\033P", self.draw())
            self.assertEqual(t.graphics.device, ("sixel", 8, 16))
        self.assertEqual(before, (v.node, v.prompt_selection(), v.board.seq))

    async def test_small_resize_clears_only_rows_that_still_exist(self):
        self.require_cairo()
        self.draw()
        t = self.t
        data = t.graphics.clear((2, 10))
        self.assertIn(b"a=d,d=I", data)
        self.assertNotIn(b"X", data)
        self.assertFalse(t.graphics.replay)

    async def test_off_removes_image_before_return_to_chat(self):
        self.require_cairo()
        t = self.t
        self.assertTrue(kitty_images(self.draw()))
        self.ui.focus = False
        self.ui.command("off")
        self.assertFalse(self.ui.workspace)
        t.master = 1
        self.emit.reset_mock()
        with patch("terminal.termios.tcgetwinsize", return_value=(36, 130)):
            t.draw()
        output = b"".join(call.args[1] for call in self.emit.call_args_list)
        self.assertEqual(output.count(b"a=d,d=I,"), 2)
        self.assertNotIn(b"a=T,", output)
        self.assertFalse(t.graphics.rect or t.graphics.replay)
        t.master = None
        if t.handoff_timer:
            t.handoff_timer.cancel()

    async def test_legacy_enter_release_never_submits_a_second_choice(self):
        t = self.t
        t.master = 1
        with patch("terminal.termios.tcgetwinsize", return_value=(36, 130)):
            t.draw()
            self.assertIn(b"\033[>5u", [c.args[1] for c in self.emit.call_args_list])
            t.handle(ENTER)
            t.draw()
            self.assertTrue(self.v.menu)
            t.handle(ENTER)
            t.draw()
            self.assertFalse(self.ui.captured)
            self.assertTrue(t.graph_keys)
            t.handle("x")
            self.assertFalse(t.graph_keys)
            t.send.assert_called_once_with("x")
            self.assertEqual(
                [c.args[1] for c in self.emit.call_args_list].count(b"\033[<u"), 1
            )
        t.master = None


if __name__ == "__main__":
    unittest.main()
