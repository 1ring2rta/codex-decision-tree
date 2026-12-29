"""Exercise real image bytes and keyboard handoff without a window server."""

import asyncio
import base64
import fcntl
import os
import pty
from pathlib import Path
import re
import struct
import sys
import termios
import time
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / p) for p in ("plugin", "dist/deps")]
from bridge import Bridge
from canvas import Layout
from graph import Graph
from graphics import capabilities, cell_size, display_status, explain_display, kitty
from keys import ENTER, ESC
from pixel_map import map_palette, tracks, curve
from raster import Surface, cairo
import sixel
from terminal import Terminal
from tmux_images import PaneImages, WindowChanges, wrap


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
        with (
            patch.dict(os.environ, dict(TMUX="mux", TMUX_PANE="%24"), clear=True),
            patch("graphics.subprocess.check_output") as read,
        ):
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

    def test_only_crowded_backgrounds_fold_redundant_forward_routes(self):
        def row(n, *parents, origins=(), links=()):
            value = dict(decision="Example", depends_on=parents, links=links)
            return dict(id=n, value=value, derived_from=origins)

        rows = {i: row(i, *range(1, i)) for i in range(1, 4)}
        self.assertFalse(Layout(Graph(rows), {}).folded_routes)
        rows.update({i: row(i, *range(1, i)) for i in range(4, 16)})
        rows.update(
            {
                16: row(16, 1, origins=(15,)),
                17: row(17, 16, 18, origins=(2,)),
                18: row(18, 17),
                19: row(19, 3, 17, links=(15,)),
            }
        )
        layout = Layout(Graph(rows), {})
        folded = {layout.edges[i] for i in layout.folded_routes}
        # The origin at D16 carries no dependency. A browsing link cannot
        # stand in for D03 → D19. Both directions of the cycle stay visible.
        self.assertEqual(
            folded,
            {(a, b, "dependency") for b in range(3, 16) for a in range(1, b - 1)}
            | {(2, 17, "origin")},
        )
        self.assertTrue(layout.folded_routes <= tracks(layout).keys())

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


class PaneSettings(unittest.TestCase):
    client = b"%7|41|135|49|135|48|1|1|0|0|0|bottom|on|off|xterm.js(1)"

    def test_refuse_unknown_or_ambiguous_geometry_before_setting_any_option(self):
        pane = PaneImages("%7")
        with patch("tmux_images.tmux") as run:
            self.assertIsNone(PaneImages("-g").open())
            run.assert_not_called()
            for row in (
                b"",
                self.client + b"\n" + self.client,
                self.client.replace(b"%7", b"%8"),
                self.client.replace(b"|1|1|0|", b"|2|1|0|"),
                self.client.replace(b"|1|1|0|", b"|1|2|0|"),
                self.client.replace(b"|1|1|0|", b"|1|1|1|"),
                self.client.replace(b"|135|48|", b"|134|48|"),
                self.client.replace(b"bottom", b"top"),
                self.client.replace(b"xterm.js(1)", b"unknown"),
            ):
                run.reset_mock()
                run.return_value = row
                self.assertIsNone(pane.open())
                pane.close()
                run.assert_called_once()
                self.assertEqual(run.call_args.args[:3], ("list-clients", "-t", "%7"))

    def test_preserve_existing_pane_and_inherited_settings(self):
        for original, restore in (
            (b"", ("-pu", "-t", "%7", "allow-passthrough")),
            (b"off", ("-p", "-t", "%7", "allow-passthrough", "off")),
        ):
            pane = PaneImages("%7")
            on = self.client.replace(b"|off|", b"|on|")
            with patch(
                "tmux_images.tmux",
                side_effect=[self.client, original, b"", on, on, b"on", b""],
            ) as run:
                self.assertEqual(pane.open(), (41, 135, 49, 48))
                self.assertEqual(pane.open(), (41, 135, 49, 48))
                pane.close()
                pane.close()
            writes = [c.args for c in run.call_args_list if c.args[0] == "set-option"]
            self.assertEqual(
                writes,
                [
                    ("set-option", "-p", "-t", "%7", "allow-passthrough", "on"),
                    ("set-option", *restore),
                ],
            )
        for value in (b"on", b"all"):
            with patch(
                "tmux_images.tmux",
                return_value=self.client.replace(b"|off|", b"|" + value + b"|"),
            ) as run:
                self.assertEqual(pane.open(), (41, 135, 49, 48))
                pane.close()
                run.assert_called_once()

    def test_restore_on_race_but_leave_later_user_change_alone(self):
        for current in (b"on", b"all", b"off", b""):
            pane = PaneImages("%7")
            with patch(
                "tmux_images.tmux",
                side_effect=[self.client, b"", b"", OSError(), current, b""],
            ) as run:
                self.assertIsNone(pane.open())
                self.assertIsNone(pane.restore)
                writes = [
                    c.args for c in run.call_args_list if c.args[0] == "set-option"
                ]
                self.assertEqual(len(writes), 1 + (current == b"on"))

    def test_respect_a_manual_disable_until_requested_again(self):
        pane = PaneImages("%7")
        on = self.client.replace(b"|off|", b"|on|")
        with patch("tmux_images.tmux", side_effect=[on, self.client, on]) as run:
            self.assertIsNotNone(pane.open())
            self.assertIsNone(pane.open())
            pane.close()
            self.assertIsNone(pane.open())
            self.assertEqual(run.call_count, 2)
            self.assertIsNotNone(pane.open(retry=True))
            pane.close()
            self.assertEqual(run.call_count, 3)

    def test_new_override_while_hidden_is_not_replaced(self):
        pane = PaneImages("%7")
        on = self.client.replace(b"|off|", b"|on|")
        with patch(
            "tmux_images.tmux",
            side_effect=[
                self.client,
                b"",
                b"",
                on,
                b"on",
                b"",
                self.client,
                b"off",
            ],
        ) as run:
            self.assertIsNotNone(pane.open())
            pane.close(hidden=True)
            self.assertIsNone(pane.open())
            self.assertTrue(pane.revoked)
            self.assertEqual(
                [
                    call.args[1]
                    for call in run.call_args_list
                    if call.args[0] == "set-option"
                ],
                ["-p", "-pu"],
            )

    def test_window_changes_filter_fragmented_or_unrelated_messages(self):
        with (
            patch("tmux_images.subprocess.Popen") as launch,
            patch("tmux_images.tmux") as run,
        ):
            cmd = launch.return_value
            cmd.poll.return_value = None
            with open(os.devnull, "rb") as pipe:
                cmd.stdout = pipe
                with self.assertRaises(ValueError):
                    WindowChanges("-g")
                launch.assert_not_called()
                events = WindowChanges("%1")
                with patch(
                    "tmux_images.os.read",
                    side_effect=[
                        b"%begin 3 4 1\n$8 @11\n%end 3 4 1\n%session-window-",
                        b"changed $5 @11\n%session-window-changed $8 @12\n",
                        b"%output %1 unrelated\n%session-window-changed $85 @11\n",
                        b"%session-window-changed $8 @12\n%session-window-changed $8 @11\n",
                        b"",
                    ],
                ):
                    self.assertIsNone(events.read())
                    self.assertIs(events.read(), False)
                    self.assertIsNone(events.read())
                    self.assertIs(events.read(), True)
                    with self.assertRaises(EOFError):
                        events.read()
                events.close()
                events.close()
                run.assert_called_once_with("wait-for", "-S", events.channel)
                cmd.wait.assert_called_once()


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

    async def test_slash_completion_leaves_the_graph_alone(self):
        t = self.t
        self.ui.focus = False
        self.v.act("scale")
        t.master = 1
        size = self.enterContext(
            patch("terminal.termios.tcgetwinsize", return_value=(36, 130))
        )
        t.draw()
        t.completion.edge = t.size[0] - 2
        graph = self.enterContext(patch.object(t, "draw_map", wraps=t.draw_map))

        async def type_keys(keys):
            self.emit.reset_mock()
            t.keys = keys
            t.consume()
            await asyncio.sleep(0)
            return b"".join(call.args[1] for call in self.emit.call_args_list)

        snapshot = t.paint
        self.assertIn(b"/decision ", await type_keys("/"))
        for ch in "decision":
            await type_keys(ch)
        self.assertIn(b"/decisions ", await type_keys("s"))
        self.assertIn(b"/decision ", await type_keys("\x7f"))
        self.assertNotIn(b"/decision", await type_keys("\x15/goal"))
        await type_keys("\x15\033[200~/decision D02\033[201~")
        graph.assert_not_called()
        self.assertIs(snapshot, t.paint)
        self.assertEqual(t.command, "/decision D02")

        # A simultaneous graph notice or resize must still update both areas.
        t.repaint()
        await type_keys("\x7f")
        t.handle("2")
        t.repaint()
        await asyncio.sleep(0)
        self.assertEqual(graph.call_count, 2)
        size.return_value = (34, 110)
        await type_keys("\x7f")
        self.assertEqual(t.size[1], 110)
        await type_keys("2\r")
        self.assertTrue(self.ui.captured)
        self.assertEqual(self.v.prompt_selection(), (2,))
        self.assertEqual(graph.call_count, 4)
        t.master = None

    def open_map(self):
        self.ui.key(ENTER)
        menu = self.v.menu
        self.assertNotIn("pixels", [r[0] for r in menu.picker.rows])
        for title in ("Explore project", "Pixel map"):
            menu.picker.index = next(
                i for i, (_, name, _) in enumerate(menu.picker.rows) if name == title
            )
            self.v.render(36, 129)
            self.ui.key(ENTER)
        return self.ui.dialog

    def mux(self):
        os.environ.update(TERM="tmux-256color", TERM_PROGRAM="tmux", TMUX="local")
        g = self.t.graphics
        self.enterContext(patch("graphics.tmux_sixel", return_value=None))
        self.enterContext(patch("graphics.tmux_clients", return_value=[b"title|0|0||"]))
        self.open = self.enterContext(
            patch.object(g.pane, "open", return_value=(22, 130, 37, 36))
        )
        self.close = self.enterContext(patch.object(g.pane, "close"))
        self.addCleanup(g.disconnect)
        self.t.handle("\033[?1;2;4c")
        self.t.send.reset_mock()
        return g

    async def test_live_map_is_local_to_a_focused_overview_and_opt_in(self):
        self.require_cairo()
        g = self.mux()
        v, ui = self.v, self.ui
        before = v.prompt_selection(), ui.composer.work, ui.board.seq
        self.assertIn(b"Nodes only", self.draw())
        self.assertIn("SIXEL", self.open_map().display)
        self.assertIn("Enter Allow live map", "".join(v.render(36, 129)))
        ui.key(ESC)
        self.draw()
        self.open.assert_not_called()
        self.open_map()
        ui.key(ENTER)
        probe = wrap(b"\033[?2;1;0S")
        self.assertIn(probe, self.draw())
        self.assertIsNotNone(g.waiting)
        self.assertNotIn(probe, self.draw())
        self.t.keys = "\033[?2;0;10"
        self.t.consume()
        self.assertIsNotNone(g.waiting)
        self.t.keys += "40;592S"
        self.t.consume()
        self.t.send.assert_not_called()
        self.assertIsNone(g.waiting)
        first = self.draw()
        self.assertIn(b"Pixel map", first)
        self.assertIn(b"\033Ptmux;\033\0337", first)
        self.assertIn(b"1337;File=inline=1", first)
        self.assertNotIn(probe, self.t.paint)
        self.open.reset_mock()
        self.assertEqual(self.draw(), b"")
        self.open.assert_not_called()
        original = g.replay
        v.canvas.hover = 4
        self.assertIn(b"Hover", self.draw())
        self.assertNotEqual(g.replay, original)
        v.canvas.hover = None
        with patch.object(g.scene, "render", side_effect=AssertionError):
            self.assertIn(b"1337;File=", self.draw())
        self.assertEqual(g.replay, original)
        self.assertEqual(before, (v.prompt_selection(), ui.composer.work, ui.board.seq))
        self.assertFalse(list(ui.board.path.glob("*.png")))
        self.assertFalse(ui.bridge.writer)
        ui.key(ESC)
        self.assertIn(b"Nodes only", self.draw())
        self.assertFalse(g.connection or g.rect or g.replay or g.tiles or g.previous)
        self.close.assert_called_once()
        self.open.reset_mock()
        self.draw()
        self.open.assert_not_called()

    async def test_live_map_reprobes_new_client_and_allows_return_to_text(self):
        self.require_cairo()
        g = self.mux()
        g.opt_in = True
        self.draw()
        self.t.handle("\033[?2;0;1090;592S")
        self.assertIn(b"Pixel map", self.draw())
        g.recheck = 0
        self.open.return_value = (43, 130, 37, 36)
        data = self.draw()
        self.assertIn(b"Nodes only", data)
        self.assertNotIn(b"1337;File=", data)
        self.assertIsNotNone(g.waiting)
        self.t.handle("\033[?2;0;1084;592S")
        self.assertIn(b"Pixel map", self.draw())
        dialog = self.open_map()
        self.assertTrue(dialog.transient)
        self.draw()
        self.close.assert_called_once()
        self.ui.key(ENTER)
        self.draw()
        self.assertIn(b"Nodes only", self.t.paint)
        self.assertFalse(self.v.canvas.tmux_images)
        self.assertFalse(g.connection)

    async def test_missing_or_invalid_image_response_releases_pane_until_retry(self):
        g = self.mux()
        g.opt_in = True
        self.draw()
        self.assertFalse(g.image_reply("\033[1;2S"))
        self.assertFalse(g.image_reply("\033[?2;0;128;9Sx"))
        g.no_reply()
        self.close.assert_called_once()
        self.t.handle("\033[?2;0;1040;592S")
        self.t.send.assert_not_called()
        self.open.reset_mock()
        for _ in range(3):
            g.recheck = 0
            self.assertNotIn(b"tmux;", self.draw())
        self.open.assert_not_called()
        self.assertFalse(g.connection or g.rect or g.waiting)
        self.assertIn("did not confirm", self.open_map().display)
        self.ui.key(ENTER)
        self.draw()
        self.assertIsNotNone(g.waiting)
        self.t.handle("\033[?2;0;0;999999S")
        self.assertFalse(g.connection or g.waiting)
        self.assertEqual(self.close.call_count, 2)

    async def test_pending_probe_is_cancelled_on_menu_resize_and_terminal_exit(self):
        g = self.mux()
        g.opt_in = True
        self.draw()
        self.assertIsNotNone(g.waiting)
        self.ui.key(ENTER)
        self.draw()
        self.assertFalse(g.connection or g.waiting)
        self.ui.key(ESC)
        self.draw()
        self.t.master = 1
        with patch("terminal.termios.tcgetwinsize", return_value=(1, 10)):
            self.t.draw()
        self.t.master = None
        self.assertFalse(g.connection or g.waiting)
        self.draw()
        self.t.release_display(inline=False)
        self.assertFalse(g.connection or g.waiting)
        self.assertEqual(self.close.call_count, 3)

    async def test_no_image_probe_with_text_override_or_disabled_graph(self):
        g = self.mux()
        g.opt_in = True
        os.environ["CODEX_DECISIONS_GRAPHICS"] = "text"
        self.draw()
        self.open_map()
        self.assertNotIn("Allow live", "".join(self.v.render(36, 129)))
        self.ui.key(ENTER)
        os.environ.pop("CODEX_DECISIONS_GRAPHICS")
        self.v.act("scale")
        self.draw()
        self.ui.focus = False
        self.v.act("scale")
        self.draw()
        self.open.assert_not_called()
        self.close.assert_not_called()

    def large_live_map(self):
        self.require_cairo()
        self.wide_text_map()
        self.v.board.record(
            dict(
                decisions=[
                    dict(
                        decision=f"Sibling {i}",
                        reason="Why",
                        impact="Effect",
                        depends_on=[1],
                    )
                    for i in range(9)
                ]
            )
        )
        os.environ.pop("CODEX_DECISIONS_GRAPHICS")
        g = self.mux()
        self.open.return_value = (37, 246, 90, 89)
        g.opt_in = True
        self.draw(89, 246)
        self.t.handle("\033[?2;0;2091;1440S")
        self.draw(89, 246)
        self.assertEqual(g.device, ("tmux", 8, 16))
        return g

    async def test_large_map_reuses_node_layer_and_restores_a_lost_tmux_frame(self):
        g = self.large_live_map()
        nodes = g.scene.nodes
        self.assertIsNotNone(nodes)
        self.assertGreater(len(g.tiles), 1)
        self.assertTrue(all(x % 2 == 0 for x, _ in g.tiles))
        old = g.replay
        self.v.select(101)
        g.last_frame = float("inf")
        move = self.draw(89, 246)
        self.assertIs(g.scene.nodes, nodes)
        self.assertLess(move.count(b"1337;File="), len(g.tiles))
        self.assertNotEqual(g.replay, old)
        # A quick round trip to a different tmux window can clear the
        # entire image without a resize or a focus event.
        g.last_move = g.last_frame = time.monotonic() - 0.5
        self.assertEqual(self.draw(89, 246), b"")
        self.v.select(102)
        with patch.object(g.scene, "render", side_effect=AssertionError):
            self.assertIn(old, self.draw(89, 246))
        self.v.board.change(self.v.board.rows[101], key_override=True)
        self.draw(89, 246)
        self.assertIsNot(g.scene.nodes, nodes)

    async def test_edit_from_zoom_releases_bitmap_and_keeps_the_draft_above_chat(self):
        g = self.large_live_map()
        ui, t = self.ui, self.t
        t.master = 1
        size = self.enterContext(
            patch("terminal.termios.tcgetwinsize", return_value=(89, 246))
        )
        self.v.select(2)
        t.draw()
        before = t.size, self.v.prompt_selection(), ui.board.seq
        ui.key(ENTER)
        t.draw()
        self.assertTrue(g.scene)
        self.v.menu.picker.index = next(
            i for i, item in enumerate(self.v.menu.picker.rows) if item[0] == "edit"
        )
        ui.key(ENTER)
        t.draw()
        self.assertFalse(g.scene or g.connection or g.replay or t.project_size)
        self.assertIn(b"> D02 Score", t.paint)
        self.assertEqual(before[0], t.size)
        ui.key("New score")
        t.draw()
        cursor = t.caret
        self.assertTrue(cursor.endswith(b"\033[?25h"))
        ui.key(ENTER)
        t.draw()
        self.assertTrue(ui.dialog and t.project_size)
        self.assertFalse(t.caret)
        ui.key(ESC)
        t.draw()
        self.assertIsNone(t.project_size)
        self.assertEqual(t.caret, cursor)
        self.assertIn(b"New score", t.paint)
        size.return_value = (16, 65)
        t.draw()
        self.assertTrue(t.project_size)
        self.assertFalse(t.caret)
        size.return_value = (89, 246)
        t.draw()
        self.assertIsNone(t.project_size)
        self.assertEqual(t.caret, cursor)
        ui.key(ESC)
        t.draw()
        self.assertEqual(before, (t.size, self.v.prompt_selection(), ui.board.seq))
        self.assertFalse(t.caret)
        t.send.assert_not_called()

    async def test_connections_cover_one_frame_and_release_tmux_before_reuse(self):
        g = self.large_live_map()
        scene, frame = g.scene, g.replay
        self.open.reset_mock()
        self.close.reset_mock()
        self.ui.key(ENTER)
        self.assertIn(b"Connections", self.draw(89, 246))
        self.close.assert_called_once()
        self.assertFalse(g.connection or g.rect or g.replay or g.previous)
        self.assertIs(g.scene, scene)
        self.assertNotIn(b"1337;File=", self.t.paint)
        self.emit.reset_mock()
        self.t.child_output(b"\033[2J")
        self.assertNotIn(b"1337;File=", self.emit.call_args.args[1])
        with (
            patch("graphics.PixelMap", side_effect=AssertionError),
            patch.object(scene, "render", side_effect=AssertionError),
        ):
            self.ui.key(ESC)
            self.assertIn(frame, self.draw(89, 246))
            self.open.assert_called_once()
            self.assertEqual(self.draw(89, 246), b"")
            self.v.act("details")
            self.draw(89, 246)
            self.assertFalse(g.rect or g.replay or g.connection)
            self.ui.key(ESC)
            self.assertIn(frame, self.draw(89, 246))
        self.v.act("scale")
        self.draw(89, 246)
        self.assertFalse(g.frame or g.scene or g.tiles or g.layout or g.lanes)

    async def test_change_client_while_covered_requires_a_new_confirmation(self):
        g = self.large_live_map()
        old = g.scene
        self.ui.key(ENTER)
        self.draw(89, 246)
        self.open.return_value = (74, 246, 90, 89)
        self.ui.key(ESC)
        pending = self.draw(89, 246)
        self.assertIn(b"[?2;1;0S", pending)
        self.assertNotIn(b"1337;File=", pending)
        self.assertFalse(g.scene or g.frame)
        self.t.handle("\033[?2;0;2091;1440S")
        self.assertIn(b"1337;File=", self.draw(89, 246))
        self.assertIsNot(g.scene, old)

    async def test_hop_inside_connections_restores_every_tile_for_the_new_focus(self):
        g, v = self.large_live_map(), self.v
        self.assertGreater(len(g.tiles), 1)
        scene, original = g.scene, g.replay
        self.ui.key(ENTER)
        self.draw(89, 246)
        v.open_neighbor(101)
        self.draw(89, 246)
        self.ui.key(ESC)
        data = self.draw(89, 246)
        self.assertEqual(g.focus[:2], (101, 101))
        self.assertIs(g.scene, scene)
        self.assertNotEqual(original, g.replay)
        self.assertIn(g.replay, data)
        returned = self.t.paint
        g.clear()
        self.draw(89, 246)
        self.assertEqual(self.t.paint, returned)

    async def test_revision_and_resize_while_reading_drop_the_previous_kitty_layers(
        self,
    ):
        self.require_cairo()
        g = self.t.graphics
        self.draw()
        for resize in (False, True):
            scene = g.scene
            self.v.act("details")
            self.assertEqual(self.draw().count(b"a=d,d=I,"), 2)
            self.assertNotIn(b"\033_G", self.t.paint)
            if not resize:
                self.v.board.change(self.v.board.rows[1], key_override=True)
            self.ui.key(ESC)
            data = self.draw(36, 144 if resize else 130)
            self.assertIsNot(g.scene, scene)
            self.assertEqual(len(kitty_images(data)), 2)
        self.ui.key(ENTER)
        self.draw(36, 144)
        self.assertTrue(g.frame)
        self.t.release_display(inline=True)
        self.assertFalse(g.scene or g.frame or g.ids or g.layout)

    async def test_cached_map_survives_full_screen_menu_in_a_short_terminal(self):
        self.require_cairo()
        t, g = self.t, self.t.graphics
        with (
            patch.object(t, "master", 1),
            patch("terminal.termios.tcgetwinsize", return_value=(18, 90)),
            patch.object(t, "repaint"),
        ):
            t.draw()
            frame = g.replay
            self.assertTrue(frame)
            t.handle(ENTER)
            t.draw()
            self.assertTrue(t.project_size)
            self.assertFalse(g.rect or g.replay)
            t.handle(ESC)
            with patch("graphics.PixelMap", side_effect=AssertionError):
                t.draw()
            self.assertIsNone(t.project_size)
            self.assertEqual(frame, g.replay)

    async def test_switch_returns_the_cached_bitmap_once_after_checking_the_client(
        self,
    ):
        g = self.large_live_map()
        before = (self.v.prompt_selection(), self.ui.composer.work, self.ui.board.seq)
        image = g.replay
        read_fd, write_fd = os.pipe()
        self.addCleanup(os.close, write_fd)
        self.addCleanup(os.close, read_fd)
        events = Mock()
        events.fileno.return_value = read_fd
        # Don't make a real tmux client in this unit test.
        with (
            patch("graphics.WindowChanges", return_value=events),
            patch.object(g.pane, "client", g.connection),
        ):
            g.start_events()
            self.addCleanup(g.disconnect)
            self.assertIs(g.events, events)
            self.open.reset_mock()
            g.visibility(False)
            self.close.assert_called_once_with(hidden=True)
            g.visibility(True)
            self.t.handle("\033[I")
            with patch.object(g.scene, "render", side_effect=AssertionError):
                first = self.draw(89, 246)
            self.open.assert_called_once()
            self.assertIn(image, first)
            self.assertNotIn(b"?2;1;0S", first)
            self.assertEqual(self.draw(89, 246), b"")
            self.assertEqual(
                before,
                (self.v.prompt_selection(), self.ui.composer.work, self.ui.board.seq),
            )
            g.visibility(False)
            self.assertNotIn(b"1337;File=", self.draw(89, 246))
            self.open.return_value = (48, 246, 90, 89)
            g.visibility(True)
            probe = self.draw(89, 246)
            self.assertNotIn(b"1337;File=", probe)
            self.assertIn(b"?2;1;0S", probe)
            self.ui.key(ESC)
            self.draw(89, 246)
            events.close.assert_called_once()
            self.assertIsNone(g.events)
            self.assertFalse(g.hidden)

    async def test_tmux_motion_restores_the_last_marker_and_sleeps(self):
        g = self.large_live_map()
        for node in (101, 100, 98):
            g.last_move = g.last_frame = time.monotonic() - 0.03
            self.v.select(node)
            data = self.draw(89, 246)
            self.assertIsNotNone(g.cursor)
            if node != 101:
                self.assertLess(len(data), len(g.replay) // 2)
            self.assertEqual(self.draw(89, 246), b"")
        g.motion.cancel()
        g.settle()
        self.assertIn(b"1337;File=", self.draw(89, 246))
        self.assertIsNone(g.motion)
        self.assertIsNone(g.cursor)
        self.assertEqual(self.draw(89, 246), b"")
        self.assertEqual(g.image_tiles(g.scene.render(self.v), "tmux"), b"")
        g.last_move = time.monotonic() - 0.03
        self.v.select(100)
        self.draw(89, 246)
        timer = g.motion
        self.ui.key(ENTER)
        self.draw(89, 246)
        self.assertTrue(timer.cancelled())
        self.assertIsNone(g.cursor)
        self.assertFalse(g.replay or g.frame or g.scene)
        self.ui.key(ESC)
        self.assertIn(b"1337;File=", self.draw(89, 246))
        self.assertEqual(g.focus[:2], (100, 100))
        self.assertEqual(g.image_tiles(g.scene.render(self.v), "tmux"), b"")

    async def test_connections_leave_the_chat_and_its_window_size_in_place(self):
        t = self.t
        with (
            patch.object(t, "master", 1),
            patch("terminal.termios.tcgetwinsize", return_value=(38, 148)),
            patch("terminal.termios.tcsetwinsize") as size,
        ):
            t.draw()
            before = t.viewport.top
            size.reset_mock()
            self.emit.reset_mock()
            t.handle(ENTER)
            await asyncio.sleep(0)
            self.assertFalse(t.pending_draw)
            self.assertIsNone(t.project_size)
            self.assertEqual(t.viewport.top, before)
            data = b"".join(call.args[1] for call in self.emit.call_args_list)
            self.assertIn(b"Connections", data)
            self.assertNotIn(b"\033[?1049h", data)
            self.assertIsNone(t.graphics.rect)
            t.handle(ESC)
            await asyncio.sleep(0)
            self.assertFalse(t.pending_draw)
            self.assertFalse(self.v.menu)
            self.assertEqual(t.viewport.top, before)
            size.assert_not_called()
            t.send.assert_not_called()

    async def test_motion_burst_schedules_one_draw_for_the_last_selection(self):
        self.require_cairo()
        t = self.t
        self.draw()
        t.master = 1
        t.next_image = t.loop.time() + 1
        with patch.object(t.loop, "call_later") as schedule:
            self.v.select(4)
            t.repaint()
            self.v.select(3)
            t.repaint()
            schedule.assert_called_once()
            delay, draw = schedule.call_args.args
            self.assertGreater(delay, 0)
            self.assertEqual(draw, t.draw)
        with patch("terminal.termios.tcgetwinsize", return_value=(36, 130)):
            draw()
        t.master = None
        self.assertEqual(t.graphics.focus[0], 3)
        self.assertIn(b"Report", t.paint)
        self.assertFalse(t.pending_draw)

    async def test_overview_label_tracks_the_actual_renderer_and_fallback(self):
        self.require_cairo()
        self.assertIn(b"Pixel map", self.draw())
        self.assertIn("Kitty", self.open_map().display)
        self.ui.key(ESC)
        self.t.graphics.checked = None
        self.t.graphics.clear()
        with patch("graphics.PixelMap", side_effect=OSError):
            self.assertIn(b"Nodes only", self.draw())
        self.assertIn("libcairo", self.open_map().display)
        self.ui.key(ESC)
        os.environ.update(TERM="xterm-256color", TERM_PROGRAM="vscode")
        self.t.graphics.checked = None
        self.draw()
        self.assertIn(b"Nodes only", self.t.paint)
        self.assertIn("enableImages", self.open_map().display)
        self.ui.key(ESC)
        self.t.handle("\033[?62;4;9;22c")
        self.assertIn(b"Pixel map", self.draw())
        self.assertIn("inline PNG", self.open_map().display)

    async def test_folded_strokes_reappear_on_focus_hover_and_review(self):
        self.require_cairo()
        ui, v = self.ui, self.v
        ui.board.record(
            dict(
                decisions=[
                    dict(
                        decision=f"Step {n}",
                        reason="Why",
                        impact="Effect",
                        depends_on=list(range(1, n)),
                    )
                    for n in range(6, 15)
                ]
            )
        )
        v.select(14)
        self.draw()
        scene = self.t.graphics.scene
        layout = v.canvas.layout
        self.assertIn(layout.edges.index((1, 13, "dependency")), layout.folded_routes)

        def highlighted():
            return {(a, b) for a, b, _, _ in scene.highlighted(v)}

        self.assertEqual(highlighted(), {(a, 14) for a in range(1, 14)})
        v.canvas.hover = 13
        self.draw()
        self.assertIs(scene, self.t.graphics.scene)
        self.assertIn((1, 13), highlighted())
        self.assertNotIn((1, 14), highlighted())
        v.canvas.hover = None
        ui.board.correct(ui.board.rows[1], "Keep the two reports separate")
        v.select(13)
        self.draw()
        scene = self.t.graphics.scene
        self.assertIn((1, 12), highlighted())
        self.assertNotIn((1, 14), highlighted())
        self.assertEqual(v.canvas.review.outside, 1)
        self.assertFalse(ui.bridge.writer)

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

    async def test_joined_trace_crosses_a_confirmed_input_without_reopening_it(self):
        self.require_cairo()
        v = self.v
        v.board.correct(v.board.rows[1], "Use held-out groups")
        v.board.record(dict(decisions=[dict(id=2, revision=2, review="keep")]))
        v.sync()
        v.open_address("D03+D04", focus=True)
        before = v.prompt_selection(), v.board.seq
        data = self.draw()
        self.assertIn("2 results · D01".encode(), data + self.t.paint)
        self.assertEqual(v.canvas.review_nodes, {1, 3, 4})
        self.assertEqual(v.canvas.review_trace, {1, 2, 3, 4})
        scene = self.t.graphics.scene
        self.assertEqual(
            {(a, b) for a, b, _, _ in scene.highlighted(v)}, {(1, 2), (2, 3), (2, 4)}
        )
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

    async def test_only_trim_unstyled_padding_cleared_by_the_workspace(self):
        row = self.t.graphics.row
        painted = "\033[48;5;235m選択   \033[0m"
        padded = painted + " " * 120
        self.assertTrue(row(1, padded, workspace=True).endswith(painted + "\033[K"))
        self.assertTrue(row(1, padded).endswith(padded))
        self.assertEqual(row(1, " " * 200, workspace=True), "\033[2;1H\033[0m\033[K")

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

    async def test_demo_switch_interleaved_with_a_query_is_consumed_once(self):
        import socket

        g = self.t.graphics
        parent, g.demo = socket.socketpair(type=socket.SOCK_SEQPACKET)
        self.addCleanup(parent.close)
        self.addCleanup(g.demo.close)
        self.addCleanup(g.disconnect)
        parent.settimeout(0.5)
        g.demo.settimeout(0.25)
        g.repaint = Mock()
        parent.sendall(b"1")
        g.start_events()
        self.assertEqual(parent.recv(1), b"w")
        for notice in (b"<", b">", struct.pack("!HH", 9, 18)):
            parent.sendall(notice)
        self.assertEqual(g.demo_cell(), (9, 18))
        self.assertEqual(parent.recv(1), b"?")
        # This event was queued just before the size query drained the fd.
        g.read_event()
        self.assertIs(g.events, g.demo)
        self.assertFalse(g.hidden)
        g.repaint.assert_called_once_with()
        parent.sendall(b"~")
        g.read_event()
        self.assertIsNone(g.events)
        g.start_events()
        self.assertIsNone(g.events)
        g.disconnect()
        g.read_event()
        g.repaint.assert_called_once_with()

    async def test_unavailable_control_mode_is_tried_once_per_live_map(self):
        g = self.t.graphics
        with (
            patch("graphics.WindowChanges", side_effect=OSError) as start,
            patch.object(g.pane, "client", (100, 80, 24, 23)),
        ):
            g.start_events()
            g.start_events()
            start.assert_called_once()
            self.assertIsNone(g.events)
            g.disconnect()
            g.start_events()
            self.assertEqual(start.call_count, 2)
            g.disconnect()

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
