"""Fast regressions for persistence, thread boundaries, relay and terminal painting."""

from pathlib import Path
import json
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

BASE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(BASE / "plugin"), str(BASE / "dist/deps")]
from board import Board
from bridge import Bridge, encode
from panel import INPUT, RESET, Panel, prose
from terminal import Terminal

CHOICE = dict(
    group=["Export", "Format"],
    decision="Use CSV only",
    reason="Easy to read",
    impact="Loses nesting",
    stage="planned",
)


class TestBoard(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.thread = str(uuid4())
        self.board = Board(self.home, self.thread)

    def test_legacy_and_concurrent_edits(self):
        self.assertFalse(self.board.path.exists())
        self.board.path.mkdir(parents=True)
        self.board.flag.write_bytes(b"1")
        entry = dict(id=1, revision=1, value=CHOICE, correction=None, aligned=False)
        with sqlite3.connect(self.board.db) as db:
            db.execute(
                "CREATE TABLE events(seq INTEGER PRIMARY KEY,id INTEGER NOT NULL,payload TEXT NOT NULL,created INTEGER NOT NULL DEFAULT (unixepoch()))"
            )
            db.execute("CREATE INDEX by_id ON events(id,seq)")
            db.execute(
                "INSERT INTO events(id,payload) VALUES(1,?)", (json.dumps(entry),)
            )
        self.board.refresh()
        self.assertEqual(self.board.rows[1], entry)
        other = Board(self.home, self.thread)
        self.board.change(entry, correction="Also export JSON")
        with self.assertRaises(ValueError):
            other.change(entry, aligned=True)
        self.assertEqual(other.rows[1]["correction"], "Also export JSON")
        other.toggle(False)
        with self.assertRaises(ValueError):
            self.board.record({"decisions": []})
        self.assertEqual(other.rows[1]["revision"], 2)

    def test_bottom_editor_and_processed_history(self):
        self.board.toggle(True)
        self.board.record({"decisions": [dict(CHOICE, group=[])]})
        ui = Panel(Mock())
        bridge = Bridge(self.home, ui)
        ui.bridge = bridge
        bridge.select(self.thread)
        bridge.writer = Mock()
        bridge.writer.is_closing.return_value = False
        ui.focus = True
        ui.key("\r")
        for height in (12, 25, 83):
            lines = ui.render(height, 36)
            self.assertIn("D01 Use CSV only", lines[3])
            self.assertIn("> D01 Use CSV only", lines[-4])
            self.assertEqual(lines[-3], INPUT + " " * 36 + RESET)
            self.assertIn("─" * 36, lines[-2])
            self.assertIn("Enter send to Main", lines[-1])
            self.assertIn("Esc cancel", lines[-1])
            self.assertEqual(ui.caret, (height - 3, 1))
        ui.key("x" * 400)
        lines = ui.render(16, 36)
        self.assertNotIn("▏", "".join(lines))
        self.assertEqual(ui.caret, (13, 1 + 400 % 34))
        ui.key("\033")
        ui.render(16, 36)
        self.assertIsNone(ui.caret)
        self.assertEqual(ui.board.seq, 1)
        ui.key("\r")
        ui.key("Export JSON too")
        ui.key("\r")
        self.assertEqual(ui.tree(), [(None, "✓ Processed  1")])
        self.assertFalse(ui.board.rows[1]["aligned"])
        req = next(iter(bridge.submissions))
        bridge.server(encode(dict(id=req, result={})))
        ui.board.record(
            {
                "decisions": [
                    dict(
                        CHOICE,
                        group=[],
                        id=1,
                        revision=2,
                        decision="Export CSV and JSON",
                        stage="applied",
                    )
                ]
            }
        )
        self.assertEqual(ui.tree(), [(None, "✓ Processed  1")])
        self.assertTrue(Board(self.home, self.thread).rows[1]["processed"])
        ui.key("\r")
        ui.key("\r")
        self.assertFalse(ui.board.rows[1]["processed"])
        ui.key(" ")
        self.assertTrue(ui.board.rows[1]["processed"])
        self.assertTrue(ui.board.rows[1]["aligned"])
        bridge.writer.write.assert_called_once()

    def test_sidebar_wrapping(self):
        wide = chr(0x4E2D)
        self.assertEqual(
            list(prose("Easy to open in spreadsheets", 27)),
            ["Easy to open in", "spreadsheets"],
        )
        self.assertEqual(list(prose(wide * 3 + " JSON", 6)), [wide * 3, "JSON"])
        self.assertEqual(list(prose("abcdefghij", 4)), ["abcd", "efgh", "ij"])
        self.board.toggle(True)
        self.board.record({"decisions": [dict(CHOICE, group=[], decision=wide * 100)]})
        ui = Panel(Mock())
        ui.select(self.board)
        ui.focus = True
        ui.key("\r")
        ui.key(wide * 15)
        lines = ui.render(24, 31)
        self.assertIn("> D01 ", lines[-7])
        self.assertIn("…", lines[-5])
        self.assertIn(INPUT + " " + wide * 14, lines[-4])
        self.assertIn(INPUT + " " + wide, lines[-3])
        self.assertEqual(ui.caret, (21, 3))
        ui.key("\033[D")
        ui.render(24, 31)
        self.assertEqual(ui.caret, (21, 1))
        for height in (5, 8, 10, 12, 16, 38, 83):
            lines = ui.render(height, 41)
            self.assertEqual(len(lines), height)
            self.assertIn(INPUT, lines[ui.caret[0]])

    def test_batches(self):
        self.board.toggle(True)
        saved = self.board.record({"decisions": [CHOICE, CHOICE]})["saved"]
        self.assertEqual(saved, [dict(id=1, revision=1)] * 2)
        stale = dict(CHOICE, id=1, revision=3)
        with self.assertRaises(ValueError):
            self.board.record(
                {"decisions": [dict(CHOICE, decision="Alternate"), stale]}
            )
        with self.assertRaises(ValueError):
            self.board.record({"decisions": [dict(CHOICE, decision="bad\033[0m")]})
        self.assertEqual(len(self.board.record({"decisions": []})["records"]), 1)
        for i in range(15):
            self.board.record({"decisions": [dict(CHOICE, decision=f"Choice {i}")]})
        self.assertEqual(len(self.board.record({"decisions": []})["records"]), 12)
        self.assertEqual(
            len(self.board.record({"decisions": [], "after_id": 12})["records"]), 4
        )

    def test_relay(self):
        bridge = Bridge(self.home, Mock())
        bridge.client(
            encode(
                dict(
                    method="initialize",
                    params={"capabilities": {"experimentalApi": True}},
                )
            )
        )
        bridge.client(encode(dict(id=1, method="thread/start", params={})))
        bridge.server(encode(dict(id=1, result={"thread": {"id": self.thread}})))
        bridge.board.toggle(True)
        bridge.client(
            encode(dict(id=2, method="thread/start", params={"ephemeral": True}))
        )
        bridge.server(encode(dict(id=2, result={"thread": {"id": str(uuid4())}})))
        self.assertEqual(bridge.board.thread, self.thread)
        context = {"other": {"kind": "untrusted", "value": "foreign"}}
        params = dict(threadId=self.thread, input=[], additionalContext=context)
        raw = encode(dict(id=3, method="turn/start", params=params))
        attached = json.loads(bridge.client(raw))["params"]["additionalContext"]
        self.assertEqual(attached["other"], context["other"])
        self.assertIn("codex_decisions", attached)
        self.assertNotIn(
            "codex_decisions",
            json.loads(
                bridge.client(raw.replace(self.thread.encode(), str(uuid4()).encode()))
            )["params"]["additionalContext"],
        )
        with patch("bridge.json.loads", side_effect=AssertionError("decoded delta")):
            self.assertTrue(
                bridge.server(b'{"method":"item/agentMessage/delta","params":{}}')
            )
        bridge.board.record({"decisions": [CHOICE]})
        bridge.writer = Mock()
        bridge.writer.is_closing.return_value = False
        bridge.correct(bridge.board.rows[1], "Keep nesting")
        self.assertTrue(bridge.board.rows[1]["processed"])
        sent = json.loads(bridge.writer.write.call_args.args[0])
        self.assertEqual(sent["method"], "turn/start")
        self.assertEqual(
            sent["params"]["input"][0]["text"],
            "> D01 Use CSV only (revision 2)\nKeep nesting",
        )
        self.assertFalse(bridge.server(encode(dict(id=sent["id"], error={"code": -1}))))
        self.assertIsNone(bridge.board.rows[1]["correction"])
        self.assertFalse(bridge.board.rows[1]["processed"])
        bridge.writer.write.side_effect = BrokenPipeError()
        with self.assertRaisesRegex(ValueError, "Send failed"):
            bridge.correct(bridge.board.rows[1], "Retry")
        self.assertFalse(bridge.board.rows[1]["processed"])
        self.assertFalse(bridge.submissions)


class TestPaint(unittest.IsolatedAsyncioTestCase):
    async def test_local_menu_navigation(self):
        term = Terminal()
        term.send = Mock()
        term.panel.board = Mock()
        term.panel.command = Mock()
        term.size = (24, 88, 0)
        term.keys = "/"
        term.consume()
        menu = term.completion
        native = "\033[15;1H› /model\033[20;1H\033[90m" + "─" * 88
        menu.observe((native + "\033[21;4H\033[?25h").encode(), 24, True)
        self.assertIn(b"/decisions", term.menu_frame())
        self.assertEqual(term.menu_frame(), b"")
        term.keys = "\033[B" * 5
        term.consume()
        self.assertEqual(term.command, "/decisions")
        term.keys = "\033[A"
        term.consume()
        self.assertEqual(term.command, "/")
        term.keys = "m"
        term.consume()
        self.assertIn(("─" * 88).encode(), term.menu_frame())
        term.keys = "\x15/dec"
        term.consume()
        term.handle("\033")
        self.assertFalse(term.menu_frame())
        term.keys = "\x15/"
        term.consume()
        self.assertIn(b"/decisions", term.menu_frame())
        term.keys = "dec\033[A\r"
        term.consume()
        term.panel.command.assert_called_once_with("")
        self.assertEqual(term.command, "")

    async def test_command_edits_and_terminal_replies(self):
        for keys, arg in [
            ("/decisioms\x7f\x7fns\r", ""),
            ("/decisons\033[D\033[D\033[Di\r", ""),
            ("draft\x17/decisions  on  \r", "on"),
            ("x" * 40 + "\x17/decisions\r", ""),
            ("x" * 128 + " hello\x17\x17/decisions off\r", "off"),
            ("\033[200~" + "x" * 128 + "\033[201~\x17/decisions\r", ""),
            ("\033]11;rgb:ffff/ffff/ffff\x07/decisions\033[13;1u", ""),
            ("/deci\033[35;3Rsi\033]10;rgb:0/0/0\033\\ons off\r", "off"),
        ]:
            with self.subTest(keys=keys):
                term = Terminal()
                term.send = Mock()
                term.panel.command = Mock()
                term.keys = keys
                term.consume()
                term.panel.command.assert_called_once_with(arg)
                self.assertEqual((term.command, term.left, term.right), ("", 0, 0))
        for text in (
            "mention /decisions",
            "/decisions something",
            "draft text\x17/decisions",
            "x" * 128 + " text\x17/decisions",
            "/decision",
        ):
            term = Terminal()
            term.send = Mock()
            term.panel.command = Mock()
            term.keys = text + "\r"
            term.consume()
            term.panel.command.assert_not_called()
            self.assertEqual(
                "".join(c.args[0] for c in term.send.call_args_list), text + "\r"
            )

    async def test_native_slash_and_local_submit(self):
        term = Terminal()
        term.send = Mock()
        term.panel.command = Mock()
        term.repaint = Mock()
        term.keys = "/"
        term.consume()
        term.send.assert_called_once_with("/")
        term.repaint.assert_not_called()
        term.keys = "diff\r"
        term.consume()
        self.assertEqual(
            "".join(c.args[0] for c in term.send.call_args_list), "/diff\r"
        )
        term.panel.command.assert_not_called()
        term.send.reset_mock()
        paste = "\033[200~/decisions off\033[201~"
        term.keys = paste + "\r"
        term.consume()
        self.assertEqual(
            [c.args[0] for c in term.send.call_args_list],
            [paste, "\x7f" * len("/decisions off")],
        )
        term.panel.command.assert_called_once_with("off")
        self.assertEqual((term.left, term.right, term.command), (0, 0, ""))

    async def test_small_changes(self):
        term = Terminal()
        term.master = 99
        term.panel.board = Mock(enabled=True, rows={}, seq=0)
        term.panel.visible = True
        with patch("terminal.emit") as emit, patch(
            "terminal.termios.tcgetwinsize", return_value=(38, 148)
        ), patch("terminal.termios.tcsetwinsize"):
            term.draw()
            frame = emit.call_args.args[1]
            emit.reset_mock()
            term.draw()
            emit.assert_not_called()
            term.panel.focus = True
            term.draw()
            self.assertLess(len(emit.call_args.args[1]), len(frame) // 3)
            with patch("terminal.os.read", return_value=b"\033[35;4H\033[0m\033[K"):
                term.output()
            self.assertEqual(emit.call_args.args[1], b"\033[35;4H\033[0m\033[97X")
            term.panel.visible = False
            term.draw()
            self.assertFalse(term.paint)


if __name__ == "__main__":
    unittest.main()
