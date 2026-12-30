"""Fast regressions for persistence, thread boundaries, relay and terminal painting."""

from concurrent.futures import ThreadPoolExecutor
import asyncio
import gc
import os
from pathlib import Path
import json
import sqlite3
import sys
import termios
import tty
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

BASE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(BASE / "plugin"), str(BASE / "dist/deps")]
from board import Board, RULES, ORGANIZE
from actions import MoreOptions
from bridge import Bridge, encode
from compose import Composer
from mcp import TOOL
from graph import Graph, is_key
from panel import HOME, END, DOWN, UP, LEFT, RIGHT, ENTER, ESC
from panel import INPUT, RESET, Panel, prose
from terminal import Terminal, display_env

CHOICE = dict(
    group=["Export", "Format"],
    decision="Use CSV only",
    reason="Easy to read",
    impact="Loses nesting",
)


class TestBoard(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.thread = str(uuid4())
        self.board = Board(self.home, self.thread)

    def test_native_handoff_scope(self):
        from main import native_args

        board = self.board
        board.toggle(True)
        board.record({"decisions": [CHOICE]})
        board.disable_native()
        self.assertTrue(board.stock.exists())
        self.assertFalse(board.enabled)
        startup = Bridge(self.home, Mock())
        startup.redirect = Mock()
        self.assertIsNone(
            startup.client(
                encode(
                    dict(
                        id=4, method="thread/resume", params=dict(threadId=board.thread)
                    )
                )
            )
        )
        startup.redirect.assert_called_once_with(board.thread)
        self.assertFalse(startup.pending)
        self.assertEqual(
            native_args(["resume", "--last"], board.thread, picker=True),
            ["resume", board.thread],
        )
        for selector, prompt in (("project-name", "--last"), ("--last", board.thread)):
            self.assertEqual(
                native_args(
                    ["resume", selector, "--", prompt], board.thread, picker=True
                ),
                ["resume", board.thread, "--", prompt],
            )
        self.assertEqual(
            native_args(
                ["-c", "x=true", "resume", "project-name", "initial message"],
                board.thread,
                picker=True,
            ),
            ["-c", "x=true", "resume", board.thread, "--", "initial message"],
        )
        for reopen in (False, True):
            ui = Panel(Mock())
            bridge = Bridge(self.home, ui)
            ui.bridge = bridge
            bridge.reopen = reopen
            bridge.client(encode(dict(id=5, method="thread/resume", params={})))
            bridge.server(
                encode(
                    dict(
                        id=5, result=dict(thread=dict(id=board.thread, preview="Saved"))
                    )
                )
            )
            self.assertTrue(bridge.has_history)
            self.assertEqual(ui.stock_requested, not reopen)
        self.assertEqual(
            native_args(
                [
                    "-m",
                    "name",
                    "resume",
                    "--last",
                    "original prompt",
                    "--image",
                    "pic.png",
                    "--enable",
                    "test",
                    "--no-daemon",
                ],
                board.thread,
            ),
            ["-m", "name", "--enable", "test", "--no-daemon", "resume", board.thread],
        )
        self.assertEqual(
            native_args(["--disable", "flag", "fork", "id", "--", "--another"], ""),
            ["--disable", "flag", "--no-daemon"],
        )
        board.toggle(True)
        self.assertFalse(board.stock.exists())
        self.assertEqual(len(board.rows), 1)

    def test_clear_is_thread_local_reversible_and_stale_safe(self):
        self.board.toggle(True)
        self.board.record({"decisions": [CHOICE]})
        original = self.board.rows[1]
        other = Board(self.home, self.thread)
        unrelated = Board(self.home, str(uuid4()))
        unrelated.toggle(True)
        unrelated.record({"decisions": [CHOICE]})
        self.board.clear(self.board.seq)
        self.assertTrue(self.board.enabled)
        self.assertEqual(self.board.record({"decisions": []})["total"], 0)
        self.assertFalse(self.board.organize)
        self.assertEqual(unrelated.record({"decisions": []})["total"], 1)
        self.assertEqual(other.record({"decisions": []})["total"], 0)
        with self.assertRaises(ValueError):
            other.change(original, aligned=True)
        reopened = Board(self.home, self.thread)
        self.assertFalse(reopened.rows)
        reopened.undo_clear()
        self.board.refresh()
        self.assertEqual(self.board.rows[1], original)
        seq = self.board.seq
        reopened.change(original, processed=True)
        with self.assertRaisesRegex(ValueError, "Decisions changed"):
            self.board.clear(seq)
        self.board.clear(self.board.seq)
        saved = self.board.record({"decisions": [CHOICE]})["saved"]
        self.assertEqual(saved, [dict(id=2, revision=1)])
        with self.assertRaises(ValueError):
            self.board.undo_clear()
        self.board.clear(self.board.seq)
        self.board.undo_clear()
        self.assertEqual(list(Board(self.home, self.thread).rows), [2])

    def test_organize_existing_choices_once(self):
        self.board.toggle(True)
        self.board.record(
            {"decisions": [CHOICE, dict(CHOICE, decision="Flatten fields")]}
        )
        self.board.toggle(False)
        self.board.toggle(True)
        self.assertTrue(self.board.organize)
        self.board.record(
            {
                "decisions": [
                    dict(id=1, revision=1, key=True),
                    dict(id=2, revision=1, depends_on=[1]),
                ]
            }
        )
        self.assertEqual(self.board.rows[1]["value"]["decision"], CHOICE["decision"])
        self.assertEqual(self.board.rows[2]["value"]["depends_on"], [1])
        self.board.toggle(True)
        self.assertFalse(self.board.organize)
        self.assertEqual(len(self.board.rows), 2)

    def test_trial_reader_can_return_from_worker_to_ui(self):
        self.board.toggle(True)
        self.board.record({"decisions": [CHOICE]})
        with patch.object(sys, "unraisablehook") as unraisable:
            with ThreadPoolExecutor(max_workers=1) as worker:
                preview = worker.submit(Board, self.home, self.thread).result()
            self.board.correct(self.board.rows[1], "Use JSON")
            preview.refresh()
            self.assertEqual(preview.rows[1]["value"]["decision"], "Use JSON")
            del preview
            gc.collect()
            unraisable.assert_not_called()

    def test_legacy_and_concurrent_edits(self):
        self.assertFalse(self.board.path.exists())
        self.board.path.mkdir(parents=True)
        self.board.flag.write_bytes(b"1")
        legacy = dict(CHOICE, stage="applied", group=[])
        entry = dict(id=1, revision=1, value=legacy, correction=None, aligned=False)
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
        ui = Panel(Mock())
        ui.select(self.board)
        screen = "".join(ui.render(25, 36))
        self.assertIn("Use CSV only", screen)
        self.assertNotIn("Applied", screen)
        self.assertNotIn("stage", self.board.record({"decisions": []})["records"][0])
        other = Board(self.home, self.thread)
        self.board.change(entry, correction="Also export JSON")
        with self.assertRaises(ValueError):
            other.change(entry, aligned=True)
        self.assertEqual(other.rows[1]["correction"], "Also export JSON")
        self.assertEqual(other.rows[1]["value"]["decision"], "Also export JSON")
        self.assertEqual(other.rows[1]["value"]["impact"], "")
        with sqlite3.connect(self.board.db) as db:
            original = db.execute("SELECT payload FROM events WHERE seq=1").fetchone()[
                0
            ]
            self.assertEqual(json.loads(original), entry)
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
        self.assertEqual(ui.board.rows[1]["value"]["decision"], "Export JSON too")
        req = next(iter(bridge.submissions))
        bridge.server(encode(dict(id=req, result={})))
        ui.board.record(
            {"decisions": [dict(id=1, revision=2, decision="Export CSV and JSON")]}
        )
        self.assertEqual(ui.tree(), [(None, "✓ Processed  1")])
        self.assertTrue(Board(self.home, self.thread).rows[1]["processed"])
        ui.key("\r")
        history = "".join(ui.render(25, 36))
        self.assertIn("D01 Export CSV and JSON", history)
        self.assertNotIn("Use CSV only", history)
        self.assertNotIn("Export JSON too", history)
        self.assertNotIn(CHOICE["impact"], history)
        ui.key("\r")
        self.assertFalse(ui.board.rows[1]["processed"])
        ui.key(" ")
        self.assertTrue(ui.board.rows[1]["processed"])
        self.assertTrue(ui.board.rows[1]["aligned"])
        bridge.writer.write.assert_called_once()

    def test_choice_and_correction_contract(self):
        self.board.toggle(True)
        schema = TOOL["inputSchema"]["properties"]["decisions"]["items"]
        choice, correction, review, reconnect, metadata = schema["anyOf"]
        self.assertEqual(set(metadata["required"]), {"id", "revision"})
        self.assertIn("links", metadata["properties"])
        self.assertIn("key", metadata["properties"])
        self.assertEqual(set(review["required"]), {"id", "revision", "review"})
        self.assertEqual(
            set(reconnect["required"]), {"id", "revision", "review", "depends_on"}
        )
        self.assertEqual(reconnect["properties"]["review"]["enum"], ["keep"])
        self.assertNotIn("depends_on", review["properties"])
        self.assertIn("depends_on", choice["properties"])
        self.assertNotIn("depends_on", choice["required"])
        self.assertEqual(set(choice["required"]), {"decision", "reason", "impact"})
        self.assertEqual(set(correction["required"]), {"id", "revision", "decision"})
        self.assertNotIn("stage", choice["properties"])
        self.assertNotIn("alternative", choice["properties"])
        self.assertIn("multiple reasonable choices", RULES)
        self.assertIn("progress, test results and completion reports", RULES)
        with self.assertRaises(ValueError):
            self.board.record({"decisions": [dict(CHOICE, stage="running")]})
        self.board.record({"decisions": [CHOICE]})
        edit = dict(id=1, revision=1, decision="Export nested JSON")
        with self.assertRaisesRegex(ValueError, "No correction"):
            self.board.record({"decisions": [edit]})
        self.board.change(
            self.board.rows[1], correction="Preserve nesting", processed=True
        )
        with self.assertRaisesRegex(ValueError, "only id, revision"):
            self.board.record(
                {
                    "decisions": [
                        dict(CHOICE, id=1, revision=2, decision="Exported the data")
                    ]
                }
            )
        with self.assertRaisesRegex(ValueError, "Stale"):
            self.board.record({"decisions": [edit]})
        self.board.record({"decisions": [dict(edit, revision=2)]})
        (row,) = self.board.record({"decisions": []})["records"]
        self.assertEqual(row["decision"], "Export nested JSON")
        self.assertEqual(row["group"], CHOICE["group"])
        self.assertEqual((row["reason"], row["impact"]), ("", ""))
        self.assertEqual(row["revision"], 3)
        self.assertIsNone(row["correction"])
        self.assertTrue(row["processed"])
        self.assertFalse(row["aligned"])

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

    def test_thread_tool_keeps_client_overrides(self):
        bridge = Bridge(self.home, Mock())
        tool = bridge.tool_config = {"command": "/adapter", "args": ["tool.sock"]}
        bridge.writer = Mock()
        bridge.writer.write.side_effect = lambda raw: bridge.server(
            encode(dict(id=json.loads(raw)["id"], result=dict(config={})))
        )
        other = {"command": "/existing", "enabled": False}
        for method, config, expected in (
            ("thread/start", None, {"mcp_servers.codex_decisions": tool}),
            (
                "thread/resume",
                {"mcp_servers.codex_tui": other, "model": "demo"},
                {
                    "mcp_servers.codex_tui": other,
                    "mcp_servers.codex_decisions": tool,
                    "model": "demo",
                },
            ),
            (
                "thread/fork",
                {"mcp_servers": {"existing": other}},
                {"mcp_servers": {"existing": other, "codex_decisions": tool}},
            ),
        ):
            with self.subTest(method=method):
                params = dict(threadSource="user", config=config, cwd="/project")
                if method != "thread/start":
                    params["threadId"] = self.thread
                raw = encode(dict(method=method, id=0, params=params))
                self.assertEqual(
                    json.loads(asyncio.run(bridge.from_client(raw)))["params"],
                    dict(params, config=expected),
                )
        self.assertEqual(bridge.writer.write.call_count, 3)
        bridge.writer.write.reset_mock()
        for config in (
            {"mcp_servers.codex_decisions": other},
            {"mcp_servers.codex_decisions.enabled": False},
            {"mcp_servers": {"codex_decisions": other}},
            {"mcp_servers": None},
        ):
            raw = encode(dict(method="thread/start", id=1, params=dict(config=config)))
            self.assertEqual(asyncio.run(bridge.from_client(raw)), raw)
            self.assertTrue(bridge.pending[1].read_only)
        bridge.writer.write.assert_not_called()

    def test_background_open_never_claims_the_foreground_or_tool(self):
        bridge = Bridge(self.home, Mock())
        bridge.tool_config = {"command": "/adapter"}
        bridge.client(encode(dict(id=0, method="thread/start", params={})))
        for method, req, params in (
            ("thread/start", 1, {"ephemeral": True}),
            ("thread/start", 2, {"threadSource": "thread_title"}),
            ("thread/start", 3, {"threadSource": "guardian_review"}),
            ("thread/start", 4, {"isolatedDynamicTools": True}),
            ("thread/fork", 5, {"threadSource": "tui_side_chat"}),
            ("thread/fork", 6, {"attachToSource": True}),
            ("thread/start", "tui-dynamic-a", {"threadSource": "user"}),
            ("thread/fork", "tui-dynamic-b", {"beforeTurnId": "latest"}),
            ("thread/resume", "tui-dynamic-c", {"threadId": str(uuid4())}),
        ):
            with self.subTest(method=method, req=req):
                raw = encode(dict(id=req, method=method, params=params))
                self.assertEqual(bridge.client(raw), raw)
                self.assertEqual(list(bridge.pending), [0])
                result = dict(thread=dict(id=str(uuid4())))
                self.assertTrue(bridge.server(encode(dict(id=req, result=result))))
                self.assertIsNone(bridge.board)
        bridge.server(encode(dict(id=0, result=dict(thread=dict(id=self.thread)))))
        self.assertEqual(bridge.board.thread, self.thread)
        bridge.board.toggle(True)
        for hints in (
            dict(attachedToThreadId=self.thread),
            dict(threadSource="tui_side_chat"),
            dict(ephemeral=True),
        ):
            child = str(uuid4())
            request = dict(
                id=1, method="thread/fork", params=dict(threadId=self.thread)
            )
            bridge.client(encode(request))
            result = dict(thread=dict(id=child, **hints))
            self.assertTrue(bridge.server(encode(dict(id=1, result=result))))
            self.assertFalse(bridge.pending)
            self.assertEqual(bridge.board.thread, self.thread)
            self.assertFalse((self.home / "decisions" / child).exists())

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
        self.assertEqual(attached["codex_decisions"]["value"], RULES)
        self.assertTrue(bridge.board.organize)
        params["input"] = [dict(type="text", text="Organize the project")]
        raw = encode(dict(id=3, method="turn/start", params=params))
        second = json.loads(bridge.client(raw))["params"]["additionalContext"]
        self.assertEqual(second["codex_decisions"], attached["codex_decisions"])
        self.assertNotIn("codex_decisions_map", attached)
        self.assertIn(ORGANIZE, second["codex_decisions_map"]["value"])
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
        self.assertEqual(bridge.board.rows[1]["value"]["decision"], "Keep nesting")
        sent = json.loads(bridge.writer.write.call_args.args[0])
        self.assertEqual(sent["method"], "turn/start")
        fields = sent["params"]["additionalContext"]
        self.assertEqual(fields["codex_decisions"], attached["codex_decisions"])
        self.assertNotIn("codex_decisions_map", fields)
        self.assertIn("decision_event", fields["codex_decisions_repair"]["value"])
        self.assertNotIn("Keep nesting", fields["codex_decisions_repair"]["value"])
        self.assertEqual(
            sent["params"]["input"][0]["text"],
            "Edit D01\nKeep nesting",
        )
        self.assertFalse(bridge.server(encode(dict(id=sent["id"], error={"code": -1}))))
        self.assertIsNone(bridge.board.rows[1]["correction"])
        self.assertFalse(bridge.board.rows[1]["processed"])
        self.assertEqual(bridge.board.rows[1]["value"], CHOICE)
        bridge.writer.write.side_effect = BrokenPipeError()
        with self.assertRaisesRegex(ValueError, "Send failed"):
            bridge.correct(bridge.board.rows[1], "Retry")
        self.assertFalse(bridge.board.rows[1]["processed"])
        self.assertEqual(bridge.board.rows[1]["value"], CHOICE)
        self.assertFalse(bridge.submissions)

    def test_per_input_guidance_preserves_client_keys_and_the_base_rules(self):
        bridge = Bridge(self.home, Mock())
        self.board.toggle(True)
        bridge.select(self.thread)
        bridge.experimental = bridge.native = True
        shared = {"kind": "untrusted", "value": "From another application"}
        client = dict.fromkeys(
            (
                "codex_decisions_map",
                "codex_decisions_map_",
                "codex_decisions_repair",
                "codex_decisions_replay",
                "decision_event",
            ),
            shared,
        )
        params = {"additionalContext": client}
        self.assertTrue(bridge.context(params, organize=True, history=True))
        mapping = params["additionalContext"]
        base = mapping["codex_decisions"]
        self.assertEqual(base["kind"], "application")
        self.assertIn(RULES, base["value"])
        self.assertNotIn(ORGANIZE, base["value"])
        self.assertIn(ORGANIZE, mapping["codex_decisions_map__"]["value"])
        self.assertIn('source="history"', mapping["codex_decisions_map__"]["value"])
        self.assertNotIn("codex_decisions_map__", client)
        bridge.board.consume_organize()
        for action in ("Edit", "Review", "Ask"):
            with self.subTest(action=action):
                request = bridge.envelope(action, 91, "Only this user's message")
                fields = request["additionalContext"]
                self.assertEqual(fields["codex_decisions"], base)
                self.assertNotIn("codex_decisions_map__", fields)
                for key in client:
                    self.assertEqual(fields[key], shared)
                if action == "Ask":
                    self.assertNotIn("codex_decisions_repair_", fields)
                else:
                    guidance = fields["codex_decisions_repair_"]
                    self.assertEqual(guidance["kind"], "application")
                    self.assertIn("record_decision is available", guidance["value"])
                    self.assertNotIn("D91", guidance["value"])
                    self.assertNotIn("Only this user's message", guidance["value"])
                name, data = bridge.event(request, dict(action=action))
                self.assertEqual(name, "decision_event")
                self.assertEqual(fields[name], shared)
                self.assertEqual(
                    fields[name + "_"], dict(kind="untrusted", name=name, value=data)
                )
        raw = encode(
            dict(
                id=21,
                method="turn/start",
                params=dict(
                    threadId=self.thread,
                    input=[dict(type="text", text="Review D91\nAgain")],
                ),
            )
        )
        replay = json.loads(bridge.client(raw))["params"]["additionalContext"]
        self.assertEqual(replay["codex_decisions"], base)
        self.assertEqual(replay["codex_decisions_replay"], shared)
        self.assertIn("ordinary chat", replay["codex_decisions_replay_"]["value"])
        self.assertNotIn("codex_decisions_repair_", replay)
        self.assertNotIn("decision_event_", replay)
        self.assertEqual(bridge.foreign_context, client)
        self.assertEqual(
            shared, {"kind": "untrusted", "value": "From another application"}
        )

    def test_unavailable_tracking_never_attaches_action_guidance(self):
        bridge = Bridge(self.home, Mock())
        bridge.select(self.thread)
        bridge.board.toggle(True)
        for experimental, foreign in (
            (False, {}),
            (True, {"codex_decisions": {"kind": "application", "value": "Client"}}),
        ):
            bridge.experimental = experimental
            bridge.foreign_context = foreign
            self.assertNotIn("additionalContext", bridge.envelope("Edit", 1, "Draft"))
        bridge.foreign_context = {}
        bridge.tracking = True
        bridge.board.toggle(False)
        fields = bridge.envelope("Review", 1, "Retry")["additionalContext"]
        self.assertEqual(set(fields), {"codex_decisions"})
        self.assertIn("tracking is OFF", fields["codex_decisions"]["value"])


class TestGraph(unittest.TestCase):
    def hop(self, *arrows):
        for key in (ENTER, *arrows, ENTER, ESC):
            self.ui.key(key)

    def choose(self, action):
        ui = self.ui
        ui.key(ENTER)
        menu = ui.project.menu
        self.assertIsNotNone(menu)
        while True:
            for i, (command, name, _) in enumerate(menu.picker.rows):
                if (
                    command == action
                    or (
                        command is menu.explore
                        and action in {"next", "next_key", "frontier"}
                    )
                    or (
                        isinstance(command, (list, MoreOptions))
                        and any(row[0] == action for row in command)
                    )
                ):
                    for _ in range(i):
                        ui.key(DOWN)
                    ui.key(ENTER)
                    if command == action:
                        return
                    break
            else:
                self.fail(f"Missing action {action}")

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home, thread = Path(tmp.name), str(uuid4())
        self.board = board = Board(home, thread)
        board.toggle(True)
        self.nodes = [
            dict(CHOICE, decision=f"Option {i}", depends_on=parents)
            for i, parents in enumerate(([], [], [1], [3, 2], [3], [4, 5], []), 1)
        ]
        board.record({"decisions": self.nodes})
        self.ui = Panel(Mock())
        self.bridge = Bridge(home, self.ui)
        self.ui.bridge = self.bridge
        self.bridge.board = board
        self.bridge.composer = Composer(board)
        self.ui.select(board)
        self.ui.focus = True
        self.bridge.writer = Mock()
        self.bridge.writer.is_closing.return_value = False

    def test_feedback_loop_and_reference(self):
        self.board.record(
            {"decisions": [dict(id=1, revision=1, depends_on=[6], links=[7], key=True)]}
        )
        graph = Graph(self.board.rows)
        self.assertEqual(graph.timeline, list(range(1, 8)))
        self.assertEqual(len(list(graph.visible(set()))), 7)
        self.assertEqual(graph.links(1)[0], 7)
        self.assertIn(1, graph.links(7))
        self.assertEqual(set(graph.affected(1)), {3, 4, 5, 6})
        self.assertEqual(set(graph.affected(3)), {1, 4, 5, 6})
        self.assertEqual(graph.priorities({n: False for n in graph.timeline})[0], 1)
        self.assertEqual(set(self.board.reviews.pending(1)), {3, 4, 5, 6})
        for n in [3, 4, 5, 6]:
            self.assertEqual(self.board.rows[n]["revision"], 2)
        self.board.correct(self.board.rows[1], "New direction")
        self.assertFalse(self.board.rows[1].get("needs_review"))
        self.assertFalse(self.board.rows[7].get("needs_review"))
        self.assertTrue(is_key(self.board.rows[1]))
        for n in [3, 4, 5, 6]:
            self.assertEqual(self.board.rows[n]["revision"], 3)
            self.assertTrue(self.board.rows[n]["needs_review"])

    def test_optional_edit_choices_and_revision_guard(self):
        ui, board = self.ui, self.board
        options = ["Export JSON for nested data", "Keep both formats"]
        board.record({"decisions": [dict(id=1, revision=1, options=options, key=True)]})
        self.assertEqual(
            Board(self.bridge.home, board.thread).rows[1]["value"]["options"], options
        )
        ui.command("")
        v = ui.project
        self.assertIn("Impact  " + CHOICE["impact"], "".join(v.render(36, 148)))
        self.choose("edit")
        for h, w in ((9, 19), (16, 44), (32, 100)):
            screen = v.render(h, w)
            self.assertEqual(len(screen), h)
            self.assertIsNone(ui.caret)
        self.assertIn("3. Other", "".join(screen))
        self.assertIn("Affects 4", "".join(screen))
        ui.key("2")
        self.assertEqual((ui.text, ui.pos), (options[1], len(options[1])))
        ui.key("\x17")
        self.assertEqual(ui.text, "Keep both ")
        ui.key("\x19")
        ui.key("\x01")
        ui.key("\x06")
        ui.key("\x02")
        ui.key("\x0b")
        self.assertEqual(ui.text, "")
        ui.key("\x19")
        self.assertEqual(ui.text, options[1])
        ui.key(ESC)
        self.bridge.writer.write.assert_not_called()
        self.assertEqual(board.seq, 8)
        self.choose("edit")
        ui.key(UP)
        ui.key(ENTER)
        self.assertIsNone(ui.options)
        self.assertEqual(ui.text, "")
        ui.key("Use a database")
        board.change(board.rows[1], key_override=False)
        ui.key(ENTER)
        self.assertIn("changed", ui.message)
        self.assertEqual(ui.text, "Use a database")
        self.bridge.writer.write.assert_not_called()
        ui.key(ESC)
        self.choose("edit")
        ui.key(ENTER)
        ui.key(" only")
        ui.key(ENTER)
        self.assertIn("Review impact", "".join(v.render(24, 82)))
        self.bridge.writer.write.assert_not_called()
        ui.key(ENTER)
        req = json.loads(self.bridge.writer.write.call_args.args[0])
        self.assertEqual(
            req["params"]["input"][0]["text"], "Edit D01\n" + options[0] + " only"
        )
        event = json.loads(
            req["params"]["additionalContext"]["decision_event"]["value"]
        )
        self.assertEqual(event["edit_source"], "edited_suggestion")
        self.assertEqual(
            event["typed_ranges"], [[len(options[0]), len(options[0]) + 5]]
        )
        self.assertNotIn("typed_ranges", board.rows[1])
        self.assertFalse(ui.suggested)
        self.assertNotIn("options", board.rows[1]["value"])
        self.bridge.reject(req["id"])
        self.assertNotIn("edit_source", board.rows[1])
        self.assertEqual(board.rows[1]["value"]["options"], options)

    def test_options_are_bounded_and_distinct(self):
        for choices in (
            "text",
            ["A", "B", "C", "D"],
            ["other"],
            ["a", " A "],
            ["Option 1"],
            ["a\nb"],
            ["a" * 121],
        ):
            with self.subTest(choices=choices), self.assertRaises(ValueError):
                self.board.record(
                    {"decisions": [dict(id=1, revision=1, options=choices)]}
                )
        self.assertEqual(self.board.seq, 7)
        schema = TOOL["inputSchema"]["properties"]["decisions"]["items"]["anyOf"]
        self.assertEqual(schema[0]["properties"]["options"]["maxItems"], 3)
        self.assertNotIn("options", schema[0]["required"])
        for prompt in (RULES, ORGANIZE):
            self.assertIn("final deliverable", prompt)
        self.assertIn("clarifying questions", RULES)

    def test_native_picker_navigation_and_context(self):
        ui = self.ui
        ui.command("")
        v = ui.project
        v.render(27, 92)
        original = v.canvas.origin
        for key in "akKgifz+mtcv[]":
            ui.key(key)
        self.assertFalse(ui.editing or v.menu or v.reading or v.clear_seq)
        self.assertEqual(self.board.seq, 7)
        ui.key(ENTER)
        ui.key("j")
        self.assertIn("› 2. Edit decision", "".join(v.render(22, 82)))
        ui.key("\x10")
        self.assertIn("› 1. Work from here", "".join(v.render(16, 39)))
        ui.key(UP)
        ui.key(ENTER)
        self.assertIn("› 1. Read all", "".join(v.render(21, 88)))
        ui.key(ESC)
        self.assertIn("Explore project", "".join(v.render(28, 130)))
        ui.key(ESC)
        self.assertEqual(v.canvas.origin, original)
        ui.key(ENTER)
        ui.key("3")
        self.assertEqual(self.board.seq, 7)
        self.assertIn("› 3. Accept locally", "".join(v.render(21, 88)))
        ui.key(ENTER)
        self.assertTrue(self.board.rows[1]["aligned"])
        self.bridge.writer.write.assert_not_called()
        ui.key(ENTER)
        self.assertNotIn("Accept locally", "".join(v.render(26, 99)))
        self.board.change(self.board.rows[1], key_override=True)
        v.render(24, 80)
        self.assertIsNone(v.menu)
        ui.key("\x14")
        v.render(8, 40)
        ui.key("\x04")
        self.assertEqual(v.read_top, 2)
        ui.key("\x14")
        self.assertFalse(v.reading)
        ui.key(ESC)
        self.board.toggle(False)
        ui.command("")
        ui.key(ENTER)
        screen = "".join(ui.project.render(20, 80))
        self.assertIn("Turn on tracking", screen)
        self.assertNotIn("Edit decision", screen)
        self.assertNotIn("Work from here", screen)
        self.assertFalse(self.board.enabled)

    def test_user_key_precedence_and_project_path(self):
        self.board.record(
            {
                "decisions": [
                    dict(id=3, revision=1, key=True),
                    dict(id=7, revision=1, links=[1], key=True),
                ]
            }
        )
        self.ui.focus = False
        self.ui.command("")
        ui = self.ui
        view = ui.project
        self.choose("timeline")
        ui.key(HOME)
        ui.key(RIGHT)
        self.assertEqual(view.number, 3)
        self.choose("mark")
        self.assertFalse(is_key(self.board.rows[3]))
        self.board.record(
            {
                "decisions": [
                    dict(CHOICE, id=3, revision=3, key=True, decision="Change 3")
                ]
            }
        )
        self.assertFalse(is_key(Board(self.bridge.home, self.board.thread).rows[3]))
        self.choose("auto")
        self.assertTrue(is_key(self.board.rows[3]))
        ui.key(RIGHT)
        self.assertEqual(view.number, 7)
        self.hop(RIGHT)
        self.assertEqual(view.number, 1)
        self.choose("return")
        self.assertEqual(view.number, 7)
        ui.key(ENTER)
        ui.key(DOWN)
        ui.key(ENTER)
        ui.key("One")
        for height, width in ((7, 19), (15, 40), (24, 81), (38, 147), (83, 153)):
            lines = view.render(height, width)
            self.assertEqual(len(lines), height)
            self.assertIn(INPUT, lines[ui.caret[0]])
        ui.key(ESC)
        ui.key(ESC)
        self.assertIsNone(ui.project)
        self.assertFalse(ui.focus)

    def test_map_follows_real_links_and_preserves_visual_width(self):
        from panel import width
        import re

        board, ui = self.board, self.ui
        board.record(
            {
                "decisions": [
                    dict(id=3, revision=1, key=True, title="Output"),
                    dict(id=1, revision=1, depends_on=[6], links=[7]),
                ]
            }
        )
        ui.focus = False
        ui.command("")
        view = ui.project
        self.assertEqual(view.number, 3)
        display = "".join(view.render(36, 136))
        self.assertIn("Output", display)
        self.assertNotIn(CHOICE["reason"], display)
        self.assertNotIn("▶", display)
        self.assertIn("┏", display)
        self.assertEqual(len(set(view.canvas.layout.pos.values())), 7)
        prev = view.canvas.layout
        ui.key(RIGHT)
        # The terminal cycle shares the rightmost column.
        self.assertEqual(view.node, 3)
        ui.key(DOWN)
        self.assertNotEqual(view.node, 3)
        view.render(36, 136)
        self.assertIs(view.canvas.layout, prev)
        self.choose("next_key")
        self.assertEqual(view.node, 3)
        self.choose("details")
        self.assertIn(CHOICE["reason"], "".join(view.render(36, 136)))
        ui.key(ESC)
        self.assertIs(ui.project, view)
        for key in ("scale", "scale", "?", "?", "timeline", "timeline"):
            if key == "?":
                ui.key(key)
            else:
                self.choose(key)
            for height, cols in (
                (4, 12),
                (8, 20),
                (12, 40),
                (22, 82),
                (32, 129),
                (38, 148),
            ):
                lines = view.render(height, cols)
                self.assertEqual(len(lines), height)
                for line in lines:
                    plain = re.sub(r"\x1b\[[\d;]*m", "", line)
                    self.assertEqual(sum(map(width, plain)), cols, (key, plain))

    def test_multiple_card_bodies_and_zoom_round_trip(self):
        board, ui = self.board, self.ui
        board.record(
            {
                "decisions": [
                    dict(id=1, revision=1, title="Choice A"),
                    dict(id=3, revision=1, title="Choice B", key=True),
                    dict(
                        CHOICE,
                        id=4,
                        revision=1,
                        decision="Keep every nested record in the output",
                        title="Preserve nesting",
                    ),
                ]
            }
        )
        ui.command("")
        v = ui.project
        v.select(1)
        normal = "".join(v.render(38, 147)[2:-3])
        for text in (
            "Choice A",
            "Option 1",
            "Choice B",
            "Option 3",
            "Preserve nesting",
            "Keep every nested",
            "output",
        ):
            self.assertIn(text, normal)
        bands = v.canvas.bands
        v.select(3)
        self.assertIn("Keep every nested", "".join(v.render(38, 147)))
        self.assertIs(v.canvas.bands, bands)
        self.choose("scale")
        self.assertTrue(v.canvas.overview)
        self.assertNotIn("Preserve nesting", "".join(v.render(38, 147)))
        self.choose("scale")
        self.assertIn("Preserve nesting", "".join(v.render(38, 147)))
        previous = v.number
        long_text = chr(0x4E2D) * 125 + " last"
        board.record(
            {
                "decisions": [
                    dict(CHOICE, id=1, revision=2, title="Wide", decision=long_text)
                ]
            }
        )
        self.assertIn("…", "".join(v.render(24, 82)[2:-3]))
        self.assertEqual(previous, v.number)
        punctuation = chr(0x3002)
        self.assertEqual(
            list(prose(chr(0x4E2D) * 3 + punctuation, 6)),
            [chr(0x4E2D) * 2, chr(0x4E2D) + punctuation],
        )

    def test_read_entire_map_without_changing_selection(self):
        import re
        from panel import width

        ui = self.ui
        ui.command("")
        v = ui.project
        v.select(3)
        self.choose("pick")
        part = ui.parts.add(2, self.board.rows[2], "Second branch")
        ui.parts.finish(part, "done", "A saved reply.\nNext line.")
        v.render(24, 82)
        origin = v.canvas.origin
        ui.key("\x14")
        self.assertIn("Read all", "".join(v.render(12, 70)))
        ui.key("\033[6~")
        self.assertIn("Option 7", "".join(v.render(12, 70)))
        ui.key(HOME)
        full = "".join(v.render(38, 147))
        for text in ["Second branch", "A saved reply.", "Next line."] + [
            f"Option {n}" for n in range(1, 8)
        ]:
            self.assertIn(text, full)
        self.board.record({"decisions": [dict(CHOICE, decision="New choice")]})
        ui.key(END)
        self.assertIn("New choice", "".join(v.render(11, 42)))
        for h, w in ((6, 12), (24, 80), (36, 147)):
            screen = v.render(h, w)
            self.assertEqual(len(screen), h)
            for line in screen:
                self.assertEqual(sum(map(width, re.sub(r"\x1b\[[\d;]*m", "", line))), w)
        ui.key(ESC)
        self.assertFalse(v.reading)
        self.assertEqual(v.node, 3)
        self.assertEqual(list(v.picks), [3])
        self.assertEqual(v.canvas.origin, origin)

    def test_component_branches_resume_and_clear(self):
        ui = self.ui
        ui.command("")
        view = ui.project
        ui.key(HOME)
        for title in ["Project notes", "Other branch"]:
            self.choose("note")
            ui.key(title)
            ui.key(ENTER)
            self.assertLess(view.node, 0)
            self.hop(LEFT)
            self.assertEqual(view.node, 1)
        self.choose("return")
        self.assertEqual(view.node, -2)
        self.choose("note")
        ui.key("Child")
        ui.key(ENTER)
        self.assertEqual(view.node, -3)
        self.assertEqual(ui.parts.items[-3]["parent"], -2)
        self.assertEqual(self.board.seq, 7)
        self.assertEqual(self.board.record({"decisions": []})["total"], 7)
        self.bridge.writer.write.assert_not_called()
        ui.key(ESC)
        ui.command("")
        self.assertEqual(ui.project.node, -3)
        ui.command("clear")
        ui.key("y")
        self.assertIn("No active decisions", "".join(ui.project.render(18, 72)))
        ui.key(ENTER)
        ui.project.render(18, 72)
        self.assertIn(-3, ui.project.canvas.layout.pos)
        self.assertEqual(ui.parts.items[-3]["text"], "Child")
        ui.command("clear")
        ui.key("y")
        self.board.record({"decisions": [CHOICE]})
        ui.key(ESC)
        ui.command("")
        self.assertFalse(ui.parts.items)
        self.assertEqual(ui.project.node, 8)

    def test_ask_is_scoped_to_parent_and_matching_turn(self):
        ui, bridge = self.ui, self.bridge
        ui.command("")
        view = ui.project
        ui.key(HOME)
        ui.key(ENTER)
        ui.key(DOWN)
        ui.key(ENTER)
        ui.key("Explain the tradeoff")
        self.assertIn("Affects 4", "".join(view.render(24, 82)))
        ui.key(ESC)
        self.choose("ask")
        ui.key("Explain the tradeoff")
        self.assertEqual(ui.action, "Ask")
        self.assertNotIn("Affects 4", "".join(view.render(24, 82)))
        bridge.turn = "busy"
        ui.key(ENTER)
        self.assertEqual(ui.text, "Explain the tradeoff")
        self.assertFalse(ui.parts.items)
        bridge.turn = None
        ui.key(ENTER)
        msg = json.loads(bridge.writer.write.call_args.args[0])
        self.assertEqual(
            msg["params"]["input"][0]["text"], "Ask D01\nExplain the tradeoff"
        )
        self.assertEqual(self.board.seq, 7)
        self.assertEqual(view.node, -1)
        self.assertFalse(
            bridge.server(encode(dict(id=msg["id"], result={"turn": {"id": "a"}})))
        )
        for method, params in [
            ("turn/started", dict(turn=dict(id="a"))),
            (
                "item/completed",
                dict(
                    turnId="a",
                    item=dict(type="userMessage", content=msg["params"]["input"]),
                ),
            ),
        ]:
            bridge.server(
                encode(
                    dict(
                        method=method, params=dict(threadId=self.board.thread, **params)
                    )
                )
            )

        def reply(turn, text, phase="final_answer"):
            bridge.server(
                encode(
                    dict(
                        method="item/completed",
                        params=dict(
                            threadId=self.board.thread,
                            turnId=turn,
                            item=dict(type="agentMessage", phase=phase, text=text),
                        ),
                    )
                )
            )

        reply("a", "This is a response")
        reply("b", "Wrong turn")
        reply("a", "Just progress", "commentary")
        bridge.server(
            encode(
                dict(
                    method="turn/completed",
                    params=dict(
                        threadId=self.board.thread,
                        turn=dict(id="a", status="completed"),
                    ),
                )
            )
        )
        ui.parts.refresh()
        self.assertEqual(ui.parts.items[-1]["answer"], "This is a response")
        self.assertEqual(ui.parts.items[-1]["state"], "done")
        view.select(1)
        self.choose("note")
        ui.key("Private alternative")
        ui.key(ENTER)
        view.select(-1)
        self.choose("ask")
        ui.key("Continue")
        ui.key(ENTER)
        msg = json.loads(bridge.writer.write.call_args.args[0])
        fields = msg["params"]["additionalContext"]
        event = fields["decision_event"]
        self.assertEqual(event["kind"], "untrusted")
        self.assertEqual(
            json.loads(event["value"]), dict(action="ask", targets=["C01"])
        )
        self.assertEqual(fields["decision_context"]["kind"], "untrusted")
        self.assertEqual(json.dumps(fields).count("This is a response"), 1)
        self.assertNotIn("Private alternative", json.dumps(fields))
        self.assertFalse(bridge.server(encode(dict(id=msg["id"], error={"code": -1}))))
        self.assertEqual(ui.parts.items[-3]["state"], "failed")
        self.assertFalse(any(r.get("needs_review") for r in self.board.rows.values()))

    def test_combine_unrelated_sources_without_review(self):
        ui = self.ui
        ui.command("")
        v = ui.project
        v.select(1)
        self.choose("note")
        ui.key("Branch A")
        ui.key(ENTER)
        self.choose("pick")
        v.select(2)
        self.choose("note")
        ui.key("Branch B")
        ui.key(ENTER)
        self.choose("ask")
        ui.key("Compare")
        self.assertIn("Ask · C02 + C01", "".join(v.render(30, 113)))
        ui.key(ENTER)
        msg = json.loads(self.bridge.writer.write.call_args.args[0])
        self.assertEqual(msg["params"]["input"][0]["text"], "Ask C02 + C01\nCompare")
        fields = msg["params"]["additionalContext"]
        data = json.loads(fields["decision_context"]["value"])
        self.assertEqual(
            json.loads(fields["decision_event"]["value"])["targets"], ["C02", "C01"]
        )
        self.assertEqual(
            [card["note"] for card in data["material"]], ["Branch B", "Branch A"]
        )
        for note in ("Branch A", "Branch B"):
            self.assertEqual(json.dumps(fields).count(note), 1)
        self.assertEqual(v.node, -3)
        self.assertFalse(v.picks)
        ui.parts.refresh()
        v.render(30, 113)
        self.assertIn((-1, -3, "component"), v.canvas.layout.edges)
        self.assertIn((-2, -3, "component"), v.canvas.layout.edges)
        self.assertEqual(self.board.seq, 7)
        self.assertEqual(list(v.graph.affected(1)), [3, 4, 5, 6])
        self.hop(LEFT)
        self.assertEqual(v.node, -2)
        self.choose("return")
        self.hop(LEFT, DOWN)
        self.assertEqual(v.node, -1)
        self.choose("pick")
        self.choose("unpick_all")
        self.assertFalse(v.picks)

    def test_review_feedback_and_editor_modes(self):
        ui = self.ui
        ui.command("")
        view = ui.project
        view.select(3)
        ui.key(ENTER)
        ui.key(DOWN)
        ui.key(ENTER)
        ui.key("Update")
        ui.key(ENTER)
        self.assertIn("Downstream review · 3", "".join(view.render(24, 106)))
        self.bridge.writer.write.assert_not_called()
        ui.key(ENTER)
        self.assertEqual(ui.review_status(3), "3 pending")
        self.board.record(
            {
                "decisions": [
                    dict(id=3, revision=2, decision="Updated"),
                    dict(id=4, revision=2, review="keep"),
                    dict(id=5, revision=2, review="retire"),
                    dict(CHOICE, id=6, revision=2, decision="Changed", depends_on=[4]),
                ]
            }
        )
        self.assertEqual(ui.review_status(3), "1 kept   1 retired   1 changed")
        self.assertIn("1 kept", "".join(view.render(24, 106)))
        self.assertFalse(ui.review_status(1))

    def test_impact_order_survives_resume_without_building_a_navigation_graph(self):
        board = self.board
        # Join D04 and D05 at D06, then loop back to D03. D07 is only a link.
        board.record(
            dict(decisions=[dict(id=3, revision=1, depends_on=[1, 6], links=[7])])
        )
        board.change(board.rows[4], key_override=True)
        with patch.object(
            Graph, "__init__", side_effect=AssertionError("Navigation graph")
        ):
            before = board.impact(board.rows[1])
        self.assertEqual([r["id"] for r in before], [1, 3, 4, 5, 6])
        resumed = Board(board.home, board.thread)
        self.addCleanup(resumed._reader.close)
        self.assertEqual(resumed.impact(resumed.rows[1]), before)
        resumed.change(resumed.rows[5], retired=True)
        self.assertEqual(
            [r["id"] for r in resumed.impact(resumed.rows[1])], [1, 3, 4, 6]
        )
        with self.assertRaisesRegex(ValueError, "Impact changed"):
            board.correct(before[0], "Changed", expected=before)

    def test_impact_guard_and_resumed_review(self):
        ui = self.ui
        ui.command("")
        ui.project.select(3)
        self.choose("edit")
        ui.key("Keep draft")
        ui.key(ENTER)
        self.board.record(
            dict(decisions=[dict(CHOICE, decision="New downstream", depends_on=[3])])
        )
        ui.key(ENTER)
        self.assertIn("Impact changed", ui.message)
        self.bridge.writer.write.assert_not_called()
        ui.key(ESC)
        self.assertEqual(ui.text, "Keep draft")
        ui.key(ENTER)
        self.assertIn("D08", "".join(ui.project.render(40, 82)))
        ui.key(ENTER)
        request = next(iter(self.bridge.submissions))
        self.bridge.server(encode(dict(id=request, result={})))
        self.board.record(
            dict(
                decisions=[
                    dict(id=3, revision=2, decision="Updated"),
                    dict(id=4, revision=2, review="keep"),
                ]
            )
        )
        self.bridge.select(None)
        self.bridge.select(self.board.thread)
        ui.command("")
        ui.project.select(3)
        self.choose("review")
        self.assertIn("D04   kept", "".join(ui.project.render(25, 65)))
        ui.key(ENTER)
        req = json.loads(self.bridge.writer.write.call_args.args[0])
        event = json.loads(
            req["params"]["additionalContext"]["decision_event"]["value"]
        )
        self.assertEqual(event["action"], "review")
        self.assertEqual([r["id"] for r in event["review"]], [5, 8, 6])
        self.bridge.reject(req["id"])
        self.assertEqual(ui.review_status(3), "1 kept   3 pending")

    def test_existing_correction_stays_out_of_review(self):
        ui = self.ui
        self.board.correct(self.board.rows[6], "Already being edited")
        ui.command("")
        ui.project.select(4)
        self.choose("edit")
        ui.key("New rule")
        ui.key(ENTER)
        self.assertIn("Already being edited · D06", "".join(ui.project.render(28, 80)))
        ui.key(ENTER)
        self.assertEqual(self.board.rows[6]["correction"], "Already being edited")
        self.assertFalse(self.board.rows[6]["needs_review"])

    def test_later_edit_takes_only_the_card_edited_directly(self):
        from impact import Impact

        self.board.correct(self.board.rows[3], "First edit")
        self.board.correct(self.board.rows[4], "Independent edit")
        receipt = Impact(self.ui, self.board.review_before(3))
        self.assertEqual([r["id"] for r in receipt.pending(self.ui)], [3, 5, 6])
        self.assertEqual(self.board.reviews.sources[6], 3)
        self.assertEqual(self.board.rows[6]["revision"], 3)
        self.assertIn("D04   superseded", "".join(receipt.render(self.ui, 28, 80)))

    def test_graph_validity_and_atomicity(self):
        board = self.board
        for parents in ([1], [999], [2, 2], [True], ["2"], 0, None):
            with self.subTest(parents=parents), self.assertRaises(ValueError):
                board.record(
                    {
                        "decisions": [
                            dict(CHOICE, decision="Ghost"),
                            dict(CHOICE, id=1, revision=1, depends_on=parents),
                        ]
                    }
                )
        board.refresh()
        self.assertEqual(board.seq, 7)
        with self.assertRaises(ValueError):
            board.record({"decisions": [dict(id=1, revision=1, review="keep")]})
        with self.assertRaises(ValueError):
            board.record({"decisions": [dict(CHOICE, review="retire")]})
        board.record(
            {"decisions": [dict(CHOICE, id=3, revision=1, decision="Revised")]}
        )
        self.assertEqual(board.rows[3]["value"]["depends_on"], [1])
        board.record({"decisions": [dict(CHOICE, id=3, revision=2, depends_on=[])]})
        self.assertEqual(list(Graph(board.rows).affected(1)), [])
        self.assertEqual(
            board.record({"decisions": []})["records"][2]["depends_on"], []
        )

    def test_diamond_navigation(self):
        ui = self.ui
        self.assertEqual([n for n, _ in ui.tree()], [1, 3, 4, 6, 5, 2, 7])
        self.assertEqual(ui.affected(1), (3, 4, 5, 6))
        ui.key(RIGHT)
        ui.key(LEFT)
        self.assertEqual([n for n, _ in ui.tree()], [1, 3, 2, 7])
        for _ in range(2):
            ui.key(HOME)
            ui.key(RIGHT)
            ui.key(ENTER)
            self.assertEqual(ui.tree()[ui.index][0], 3)
        ui.key("k")
        self.assertEqual(ui.tree()[ui.index][0], 1)
        ui.key(ENTER)
        ui.key("test")
        for height in [5, 9, 12, 15, 18, 24, 38]:
            lines = ui.render(height, 31)
            self.assertEqual(len(lines), height)
            self.assertIn(INPUT, lines[ui.caret[0]])
        self.assertIn("Affects 4  D03 D04 D05 D06", "".join(lines))
        ui.key(ESC)
        self.assertEqual(self.board.seq, 7)

    def test_correction_review_and_resume(self):
        board = self.board
        board.change(board.rows[3], processed=True, aligned=True)
        board.change(board.rows[6], processed=True, aligned=True)
        self.bridge.correct(board.rows[3], "Revised choice")
        req = next(iter(self.bridge.submissions))
        sent = json.loads(self.bridge.writer.write.call_args.args[0])
        self.assertEqual(sent["params"]["input"][0]["text"], "Edit D03\nRevised choice")
        meta = sent["params"]["additionalContext"]["decision_event"]
        self.assertEqual(meta["kind"], "untrusted")
        self.assertEqual(
            json.loads(meta["value"]),
            dict(
                action="edit",
                id=3,
                revision=3,
                previous="Option 3",
                previous_aligned=True,
                review=[
                    dict(id=4, revision=2),
                    dict(id=5, revision=2),
                    dict(id=6, revision=3),
                ],
            ),
        )
        self.bridge.server(encode(dict(id=req, result={})))
        other = Board(self.bridge.home, board.thread)
        self.assertFalse(other.rows[3]["aligned"])
        self.assertEqual(other.rows[3]["value"]["depends_on"], [1])
        self.assertEqual(
            [
                r["id"]
                for r in other.record({"decisions": []})["records"]
                if r.get("needs_review")
            ],
            [4, 5, 6],
        )
        self.ui.command("")
        self.choose("next")
        self.assertEqual(self.ui.project.node, 4)
        self.ui.key(ESC)
        other.record(
            {
                "decisions": [
                    dict(id=3, revision=3, decision="Revised choice"),
                    dict(id=4, revision=2, review="keep"),
                    dict(id=5, revision=2, review="retire"),
                    dict(
                        CHOICE,
                        id=6,
                        revision=3,
                        decision="Reconsidered",
                        depends_on=[4],
                    ),
                ]
            }
        )
        board.refresh()
        self.assertEqual(len(board.rows), 7)
        self.assertEqual(board.rows[3]["value"]["depends_on"], [1])
        self.assertTrue(board.rows[5]["retired"])
        self.assertNotIn(5, Graph(board.rows).parents)
        self.assertFalse(board.rows[6]["processed"])
        self.assertFalse(board.rows[6]["aligned"])
        self.assertFalse(any(r.get("needs_review") for r in board.rows.values()))
        for n in [1, 2, 7]:
            self.assertEqual(board.rows[n]["revision"], 1)
        for key in (HOME, RIGHT, ENTER):
            self.ui.key(key)
        self.ui.go_to(5)
        self.ui.key(ENTER)
        self.assertIn(5, Graph(board.rows).parents)

    def test_failure_rollback_and_concurrent_change(self):
        board = self.board
        board.change(board.rows[3], processed=True, aligned=True)
        self.bridge.correct(board.rows[3], "Change this")
        board.change(board.rows[4], aligned=True, processed=True, needs_review=False)
        req = next(iter(self.bridge.submissions))
        self.bridge.server(encode(dict(id=req, error={"code": -1})))
        self.assertTrue(board.rows[3]["aligned"])
        self.assertTrue(board.rows[3]["processed"])
        self.assertEqual(board.rows[3]["value"], self.nodes[2])
        self.assertTrue(board.rows[4]["aligned"])
        self.assertFalse(any(r.get("needs_review") for r in board.rows.values()))
        self.assertEqual(board.rows[6]["revision"], 3)

    def test_deep_chain(self):
        rows = {
            n: {"value": {"depends_on": [n - 1] if n > 1 else []}}
            for n in range(1, 1501)
        }
        graph = Graph(rows)
        self.assertEqual(len(list(graph.visible(set()))), 1500)
        self.assertEqual(len(list(graph.affected(1))), 1499)
        self.assertEqual(
            graph.priorities({1: False, 1500: True, 40: True}), [40, 1500, 1]
        )


class TestAppStartup(unittest.IsolatedAsyncioTestCase):
    def test_display_defaults_are_local_and_respect_explicit_settings(self):
        with patch.dict(os.environ, {"TERM": "xterm"}, clear=True):
            env = display_env()
            self.assertEqual(env["_RJEM_MALLOC_CONF"], "narenas:2")
            self.assertEqual(
                env["TOKIO_WORKER_THREADS"], str(min(4, os.cpu_count() or 1))
            )
            self.assertEqual(dict(os.environ), {"TERM": "xterm"})
            os.environ.update(_RJEM_MALLOC_CONF="narenas:8", TOKIO_WORKER_THREADS="3")
            self.assertEqual(display_env(), dict(os.environ))

    async def asyncSetUp(self):
        from main import app_servers

        self.open = app_servers
        self.term = Terminal()
        self.enterContext(patch("terminal.emit"))

    async def test_wait_for_interactive_output_once_even_when_split(self):
        for mode in (b"\033[?2004h", b"\033[?1049h"):
            for split in range(len(mode) + 1):
                term = Terminal()
                start = term.on_interactive = Mock()
                term.child_output(b"error: invalid config\r\n\033[?25h\033[6n")
                term.child_output(mode[:split])
                if split < len(mode):
                    start.assert_not_called()
                term.child_output(mode[split:] + b"\033[?2004h\033[?1049h")
                start.assert_called_once_with()

    async def test_no_process_for_argument_errors_or_terminal_failures(self):
        with patch("asyncio.create_subprocess_exec") as start:
            async with self.open(self.term, ["codex"], {}):
                self.term.child_output(b"invalid argument\r\n\033[?2004l")
            start.assert_not_called()
            self.assertIsNone(self.term.on_interactive)

    async def test_first_socket_claims_prepared_server_and_picker_gets_its_own(self):
        command = ["codex", "app-server", "--listen", "stdio://", "-c", 'x="y"']
        env = {"CODEX_DECISIONS_SOCKET": "/private/context.sock"}
        first, second = Mock(returncode=None), Mock(returncode=None)
        with patch(
            "asyncio.create_subprocess_exec", side_effect=[first, second]
        ) as run:
            async with self.open(self.term, command, env) as connect:
                self.term.child_output(b"\033[?2004h")
                await asyncio.sleep(0)
                run.assert_awaited_once()
                self.assertEqual(run.await_args.args, tuple(command))
                self.assertIs(run.await_args.kwargs["env"], env)
                first.stdin.write.assert_not_called()
                self.assertIs(await connect(), first)
                self.term.child_output(b"\033[?1049h")
                self.assertIs(await connect(), second)
            self.assertEqual(run.await_count, 2)
            # Cleanup of a claimed process belongs to the WebSocket handler.
            first.stdin.close.assert_not_called()
            second.stdin.close.assert_not_called()

    async def test_client_without_mode_signal_uses_one_server_per_socket(self):
        with patch("asyncio.create_subprocess_exec") as start:
            async with self.open(self.term, ["codex"], {}) as connect:
                await connect()
                self.term.child_output(b"\033[?2004h")
                await connect()
            self.assertEqual(start.await_count, 2)

    async def test_failed_prepare_still_allows_normal_connection(self):
        app = Mock(returncode=None)
        for failure in (OSError(), Mock(returncode=1)):
            with patch(
                "asyncio.create_subprocess_exec", side_effect=[failure, app]
            ) as start:
                async with self.open(self.term, ["codex"], {}) as connect:
                    self.term.child_output(b"\033[?2004h")
                    self.assertIs(await connect(), app)
                self.assertEqual(start.await_count, 2)
                app.stdin.write.assert_not_called()

    async def test_exit_during_start_closes_unclaimed_server_without_sending(self):
        with TemporaryDirectory() as tmp:
            receipt = Path(tmp) / "stdin"
            program = (
                "import sys,pathlib; "
                "pathlib.Path(sys.argv[1]).write_bytes(sys.stdin.buffer.read())"
            )
            command = [sys.executable, "-IS", "-c", program, str(receipt)]
            with self.assertRaisesRegex(RuntimeError, "terminal closed"):
                async with self.open(self.term, command, {}):
                    self.term.child_output(b"\033[?2004h")
                    raise RuntimeError("terminal closed")
            self.assertEqual(receipt.read_bytes(), b"")
            self.assertIsNone(self.term.on_interactive)

    async def test_cancelled_client_during_launch_cannot_orphan_the_server(self):
        ready = asyncio.Event()
        app = Mock(returncode=None)

        async def launch(*args, **kwargs):
            await ready.wait()
            return app

        app.wait = AsyncMock(return_value=0)
        with patch("asyncio.create_subprocess_exec", launch):
            async with self.open(self.term, ["codex"], {}) as connect:
                self.term.child_output(b"\033[?2004h")
                client = asyncio.create_task(connect())
                await asyncio.sleep(0)
                client.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await client
                ready.set()
            app.stdin.close.assert_called_once_with()
            app.stdin.write.assert_not_called()


class TestPaint(unittest.IsolatedAsyncioTestCase):
    async def test_late_device_reply_after_the_child_restores_echo(self):
        terminal = Terminal()
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        terminal.master = master
        terminal.send = Mock()
        normal = termios.tcgetattr(slave)
        normal[3] |= termios.ECHO | termios.ICANON
        termios.tcsetattr(slave, termios.TCSANOW, normal)
        reply = "\033[?1;2;4c"
        terminal.handle(reply)
        terminal.send.assert_called_once_with(reply)

        terminal.released = True
        for cut in range(1, len(reply)):
            terminal.send.reset_mock()
            terminal.keys = reply[:cut]
            terminal.consume()
            terminal.keys += reply[cut:] + "\033[2;8R\033[>0;1c"
            terminal.consume()
            self.assertEqual(
                [call.args[0] for call in terminal.send.call_args_list],
                ["\033[2;8R", "\033[>0;1c"],
            )
        # A temporary handoff to another raw-mode app still needs replies.
        tty.setraw(slave)
        terminal.send.reset_mock()
        terminal.handle(reply)
        terminal.send.assert_called_once_with(reply)

    async def test_no_terminal_mode_lookups_while_typing(self):
        terminal = Terminal()
        terminal.master = 99
        terminal.send = Mock()
        with patch("terminal.termios.tcgetattr", side_effect=AssertionError):
            for key in ("a", "\033[?1;2c", "\033[3;4R", "\033[I"):
                terminal.handle(key)
                terminal.send.assert_called_with(key)

    async def test_exit_report_never_repaints_over_the_restored_shell(self):
        end = b"\033[?1049l\033[<u\033[?2004l\033[?1004l"
        report = b"resume thread-id\r\nToken usage: total=30\r\n"
        for split in range(len(end) + 1):
            with self.subTest(split=split), patch("terminal.emit") as emit:
                term = Terminal()
                term.child_output(b"\033[?104")
                term.child_output(b"9h")
                self.assertTrue(term.child_alt)
                emit.reset_mock()
                term.paint = b"Decisions"
                term.size = (38, 100, 48)
                term.rail = (101, 47)
                term.child_output(end[:split])
                term.child_output(end[split:] + report)
                term.child_output(b"done\r\n")
                # A scheduled repaint can run after the child released its TTY.
                term.master = 99
                term.draw()
                self.assertFalse(term.child_alt)
                self.assertTrue(term.released)
                self.assertEqual(
                    b"".join(c.args[1] for c in emit.call_args_list),
                    end + report + b"done\r\n",
                )

    async def test_inline_exit_erases_only_the_sidebar_before_the_report(self):
        with patch("terminal.emit") as emit:
            term = Terminal()
            term.size = (3, 100, 48)
            term.rail = (101, 47)
            term.paint = b"Decisions"
            term.child_output(b"\033[?200")
            term.child_output(b"4lToken usage:\r\n")
            data = b"".join(c.args[1] for c in emit.call_args_list)
            for row in range(1, 4):
                self.assertIn(f"\033[{row};101H\033[0m\033[47X".encode(), data)
            self.assertNotIn(b"\033[2J", data)
            self.assertNotIn(b"Decisions", data)
            self.assertTrue(data.endswith(b"\033[?2004lToken usage:\r\n"))
            term.child_output(b"\033[?2004h")
            self.assertFalse(term.released)

    async def test_ctrl_d_does_not_hide_a_live_composer(self):
        with patch("terminal.emit") as emit:
            term = Terminal()
            term.send = Mock()
            term.size = (38, 100, 48)
            term.overlay = False
            term.paint = b"Decisions"
            term.handle("a")
            term.handle(LEFT)
            term.handle("\x04")
            term.send.assert_called_with("\x04")
            term.child_output(b"\033[3;1H\033[J")
            self.assertFalse(term.released)
            self.assertTrue(emit.call_args.args[1].endswith(term.paint))

    async def test_mouse_capture_follows_map_and_neighbor_controls(self):
        with TemporaryDirectory() as tmp, patch("terminal.emit") as emit:
            term = Terminal()
            term.send = Mock()
            term.size = (28, 74, 0)
            panel = term.panel
            panel.bridge = bridge = Bridge(Path(tmp), panel)
            bridge.experimental = True
            bridge.select(str(uuid4()))
            panel.command("on")
            bridge.board.record(
                {
                    "decisions": [
                        dict(
                            CHOICE,
                            decision=f"Node {n}",
                            depends_on=[n - 1] if n > 1 else [],
                        )
                        for n in range(1, 10)
                    ]
                }
            )
            term.relay_output(b"\033[?1000h")
            panel.command("")
            term.draw_project(28, 74)
            view = panel.project
            self.assertIn(b"\033[?1006h\033[?1002h", emit.call_args.args[1])
            self.assertTrue(term.project_mouse)
            self.assertEqual(view.canvas.origin[0], view.bar.limit)
            term.keys = "\033[<66;15;"
            term.consume()
            term.keys += "8M\033[<66;15;8M"
            term.consume()
            self.assertEqual(view.canvas.origin[0], view.bar.limit - 2)
            term.send.assert_not_called()
            term.draw_project(28, 74)
            self.assertNotIn(b"\033[?1002h", emit.call_args.args[1])
            term.handle(ENTER)
            term.draw_project(28, 74)
            self.assertIn(
                b"\033[?1002l\033[?1006l\033[?1006h\033[?1003h", emit.call_args.args[1]
            )
            self.assertEqual(term.project_mouse, b"1003")
            local = view.neighbors
            y = min(local.hits)
            x, _, entry = local.hits[y][0]
            term.handle(f"\033[<35;{x+1};{y+1}M")
            self.assertEqual(local.hover, entry)
            self.assertNotEqual(view.node, entry[2])
            term.handle(f"\033[<0;{x+1};{y+1}M")
            self.assertEqual(view.node, entry[2])
            self.assertTrue(view.menu)
            term.send.assert_not_called()
            term.handle(ESC)
            term.draw_project(28, 74)
            self.assertTrue(term.project_mouse)
            term.draw_project(28, 400)
            self.assertFalse(term.project_mouse)
            term.draw_project(28, 74)
            term.handle(ESC)
            term.close_project()
            self.assertFalse(term.project_mouse)
            self.assertIn(b"\033[?1002l", emit.call_args.args[1])
            term.handle("\033[<66;15;8M")
            term.send.assert_called_once_with("\033[<66;15;8M")

    async def test_handoff_waits_for_turn_and_draft(self):
        term = Terminal()
        term.panel.board = Mock(thread="id")
        term.panel.bridge = Mock(
            turn="busy",
            inputs={},
            submissions={},
            pending={},
            questions={},
            answers={},
            native_prompt=False,
            side_open=False,
            has_history=True,
        )
        term.panel.stock_requested = True
        term.send = Mock()
        with patch.object(term.loop, "call_later"), patch.object(
            term.loop, "remove_reader"
        ):
            term.try_stock()
            term.send.assert_not_called()
            term.panel.bridge.turn = None
            term.panel.bridge.inputs[3] = "Submitted"
            term.try_stock()
            term.send.assert_not_called()
            term.panel.bridge.inputs.clear()
            term.mask = bytearray(b"draft")
            term.try_stock()
            term.send.assert_not_called()
            term.mask.clear()
            term.unknown_draft = True
            term.try_stock()
            term.send.assert_not_called()
            term.unknown_draft = False
            term.panel.bridge.native_prompt = True
            term.try_stock()
            term.send.assert_not_called()
            term.panel.bridge.native_prompt = False
            term.panel.bridge.side_open = True
            term.try_stock()
            term.send.assert_not_called()
            term.panel.bridge.side_open = False
            term.try_stock()
            term.send.assert_called_once_with("\x04")
            self.assertEqual(term.handoff, "id")

    async def test_native_keys_stay_in_chat(self):
        term = Terminal()
        term.send = Mock()
        term.panel.board = Mock(enabled=True, rows={}, seq=0, trial=None)
        term.panel.visible = True
        keys = "\033[17~\x14\x18" + RIGHT + "\x18s\x18z"
        term.keys = keys
        term.consume()
        self.assertFalse(term.panel.focus)
        self.assertIsNone(term.panel.project)
        self.assertEqual("".join(c.args[0] for c in term.send.call_args_list), keys)

    async def test_right_with_a_draft_or_history(self):
        term = Terminal()
        term.send = Mock()
        term.panel.board = Mock(enabled=True, rows={}, seq=0)
        term.panel.visible = True
        for keys in ("draft", " ", "\033[200~pasted\033[201~", "\033[A", "\t"):
            term.keys = keys + RIGHT
            term.consume()
            self.assertFalse(term.panel.focus)
            term.send.assert_called_with(RIGHT)
            term.handle("\x15")
        term.handle(RIGHT)
        self.assertTrue(term.panel.focus)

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

    async def test_card_command_uses_a_complete_address_in_an_open_workspace_only(self):
        for keys, expected in [
            ("/decision D52", "D52"),
            ("/decision  d52 ", "D52"),
            ("/decision C045", None),
            ("/decision c45", "C45"),
            ("/decision D59\x7f2", "D52"),
            ("\033[200~/decision D52\033[201~", "D52"),
            ("/decisions D52", None),
            ("/decision D00", None),
            ("/decision D52 summary", None),
            ("/decision D52+D03", "D52+D03"),
            ("/decision c45+d17", "C45+D17"),
            ("/decision D52+D03\x7f5", "D52+D05"),
            ("/decision D52+D03+", None),
            ("/decision D52+d52", None),
            ("/decision D52+D03 continue", None),
            ("/decision D01+D02+D03+D04+D05+D06+D07+D08+D09", None),
            (
                "/decision D01+D02+D03+D04+D05+D06+D07+D08",
                "D01+D02+D03+D04+D05+D06+D07+D08",
            ),
            ("draft /decision D52", None),
            ("/decision D9223372036854775807", "D9223372036854775807"),
        ]:
            for enabled in (False, True):
                with self.subTest(keys=keys, enabled=enabled):
                    term = Terminal(graph_native=True)
                    term.panel.board = Mock(tracking_requested=enabled)
                    term.panel.project = Mock(modal=False)
                    term.panel.bridge = Mock(native_prompt=False)
                    term.send = Mock()
                    term.panel.command = Mock()
                    term.repaint = Mock()
                    term.keys = keys + "\r"
                    term.consume()
                    if enabled and expected:
                        term.panel.command.assert_called_once_with(expected)
                        self.assertEqual(
                            (term.command, term.left, term.right), ("", 0, 0)
                        )
                    else:
                        term.panel.command.assert_not_called()
                        self.assertEqual(
                            "".join(c.args[0] for c in term.send.call_args_list),
                            keys + "\r",
                        )

    async def test_command_edits_and_terminal_replies(self):
        for keys, arg in [
            ("/decision\r", ""),
            ("/decision   \r", ""),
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
            "/decision off",
            "/decision-making",
            "mention /decision",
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
        term.panel.board = Mock(enabled=True, rows={}, seq=0, trial=None)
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
