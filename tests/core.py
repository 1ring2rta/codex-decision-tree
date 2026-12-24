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
        sent = json.loads(bridge.writer.write.call_args.args[0])
        self.assertEqual(sent["method"], "turn/start")
        self.assertEqual(
            sent["params"]["input"][0]["text"],
            "> D01 Use CSV only (revision 2)\n[Suggestion] Keep nesting",
        )
        self.assertFalse(bridge.server(encode(dict(id=sent["id"], error={"code": -1}))))
        self.assertIsNone(bridge.board.rows[1]["correction"])


class TestPaint(unittest.IsolatedAsyncioTestCase):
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
