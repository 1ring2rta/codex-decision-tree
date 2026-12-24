"""Decision ownership, native request views, adapter compatibility and recovery."""

from pathlib import Path
import json
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / p) for p in ("plugin", "dist/deps", "scripts")]
from board import Board
from bridge import Bridge, encode
from compose import Composer, closure, packed, packet
from components import Components
from main import backend, identity
from panel import Panel, ENTER, END, ESC
from prepare import adapt


class TestCompose(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.board = b = Board(self.home, str(uuid4()))
        b.toggle(True)
        b.record(
            dict(
                decisions=[
                    dict(
                        decision=f"Choice {n}",
                        reason="Reason",
                        impact="Impact",
                        depends_on=parents,
                        links=[5] if n == 1 else [],
                    )
                    for n, parents in enumerate(([3], [1], [1, 2], [2, 3], [], [5]), 1)
                ]
            )
        )
        self.c = Composer(b)

    def test_closure_cycle_diamond_merge_and_browse(self):
        c = self.c
        c.use((4, 6, 4))
        p = c.project("one", 128000)
        self.assertEqual(p["context"]["work"], ["D04", "D06"])
        self.assertEqual(
            [d["id"] for d in p["context"]["choices"]],
            ["D04", "D06", "D02", "D03", "D05", "D01"],
        )
        c.use((4,))
        self.assertEqual(c.project("one", 128000), p)
        q = c.project("two", 128000)
        self.assertEqual(len(q["context"]["choices"]), 4)
        self.assertNotIn("D05", packed(q))
        self.assertIs(q, c.project("two", 128000))
        self.assertEqual(Composer(self.board).work, (4,))
        c.use(())
        self.assertFalse(c.project("three", 128000))

    def test_corrections_and_compaction(self):
        b, c = self.board, self.c
        for n in (4, 5):
            c.use([n])
            c.project(str(n), 128000, 2)
            c.reply = f"Review of decision {n}"
            c.finish(str(n), True)
        c.use([4])
        p = c.project("review", 128000, 2)
        self.assertEqual(p["omit"], ["5"])
        self.assertFalse(p["recalled"])
        self.assertEqual(
            c.project("review", 128000, 3)["recalled"], [["4", "Review of decision 4"]]
        )
        before = b.correct(b.rows[1], "New position")
        p = c.project("review", 128000, 3)
        self.assertEqual(set(p["omit"]), {"4", "5"})
        self.assertIn("New position", packed(p))
        self.assertNotIn("Choice 1", packed(p))
        self.assertNotIn("Choice 4", packed(p))
        self.assertIn("needs_review", packed(p))
        self.assertFalse(p["recalled"])
        b.rollback(before)
        self.assertIn("Choice 1", packed(c.project("review", 128000, 3)))

    def test_local_material_and_one_shot(self):
        b, c = self.board, self.c
        notes = Components(b)
        private = notes.add(4, b.rows[4], "Private draft")
        other = notes.add(4, b.rows[4], "Selected text")
        c.use([4])
        self.assertNotIn("draft", packed(c.project("main", 65536)))
        c.start("ask", (other,))
        packet = c.project("ask", 65536)
        self.assertIn("Selected text", packed(packet))
        self.assertNotIn("Private draft", packed(packet))
        self.assertEqual(c.project("resume", 65536)["context"]["work"], ["D04"])
        c.use([private])
        b.clear(b.seq)
        self.assertFalse(c.project("new", 65536))
        b.undo_clear()
        self.assertFalse(Composer(b).work)

    def test_fork_is_independent(self):
        b = self.board
        self.c.use([2])
        child = str(uuid4())
        ui = Panel(Mock())
        bridge = Bridge(self.home, ui)
        bridge.native = True
        bridge.select(b.thread)
        bridge.client(
            encode(dict(method="thread/fork", id=11, params=dict(threadId=b.thread)))
        )
        bridge.server(
            encode(
                dict(id=11, result=dict(thread=dict(id=child, forkedFromId=b.thread)))
            )
        )
        self.assertEqual(bridge.composer.work, (2,))
        bridge.board.correct(bridge.board.rows[2], "Child only")
        bridge.composer.use([5])
        bridge.select(b.thread)
        self.assertEqual(bridge.composer.work, (2,))
        self.assertEqual(bridge.board.rows[2]["value"]["decision"], "Choice 2")
        bridge.select(str(uuid4()))
        self.assertFalse(bridge.board.enabled)
        self.assertIsNone(bridge.composer)

    def test_map_activation_and_portable_context(self):
        ui = Panel(Mock())
        ui.bridge = bridge = Bridge(self.home, ui)
        bridge.experimental = True
        bridge.select(self.board.thread)
        ui.command("")
        ui.key(END)
        ui.key(ENTER)
        ui.key(ENTER)
        self.assertIsNone(ui.project)
        self.assertFalse(ui.focus)
        self.assertEqual(bridge.composer.work, (6,))
        ui.command("")
        ui.key("\033[H")
        ui.key(ESC)
        self.assertEqual(bridge.composer.work, (6,))
        original = dict(
            threadId=self.board.thread,
            input=[dict(type="text", text="My exact draft")],
            additionalContext={"test": {"kind": "application", "value": "keep"}},
        )

        def turn():
            return json.loads(
                bridge.client(encode(dict(method="turn/start", params=original)))
            )["params"]

        view = turn()
        self.assertEqual(view["input"], original["input"])
        self.assertEqual(view["additionalContext"]["test"]["value"], "keep")
        attached = view["additionalContext"]["decision_context"]
        self.assertEqual(attached["kind"], "untrusted")
        self.assertIn("Choice 5", attached["value"])
        self.assertNotIn("Choice 4", attached["value"])
        bridge.native = True
        self.assertNotIn("decision_context", turn()["additionalContext"])
        ui.command("off")
        self.assertIsNone(bridge.composer)
        self.assertTrue(bridge.board.stock.exists())

    def test_limits(self):
        rows = {
            i: dict(
                id=i,
                revision=1,
                value=dict(
                    decision="Long message " * 40, depends_on=[i - 1] if i > 1 else []
                ),
            )
            for i in range(1, 1600)
        }
        selected = closure(rows, [1599])
        self.assertEqual(len(selected), 1599)
        small, _ = packet(selected, [1599], {}, 16000)
        large, _ = packet(selected, [1599], {}, 256000)
        self.assertGreater(small["omitted_count"], large["omitted_count"])
        self.assertLessEqual(len(packed(small).encode()), 16000 // 12)
        self.assertLessEqual(len(packed(large).encode()), 16384)


class TestCompatibility(unittest.TestCase):
    def test_source_adapter(self):
        source = "  let mut prompt_input = projected.into_iter()\n     .map(ResponseItemEnvelope::into_item).collect();"
        patched = adapt(source)
        self.assertEqual(adapt(patched), patched)
        self.assertEqual(patched.count("decision_projection::project"), 1)
        for invalid in ("unrelated", source + "\n" + source):
            with self.assertRaises(ValueError):
                adapt(invalid)

    def test_automatic_upgrade_fallback(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            host = root / "private"
            server = host / "bin/codex"
            exe = root / "bin/codex"
            for p in (server, exe):
                p.parent.mkdir(parents=True)
                p.write_text("test")
                p.chmod(0o700)
            manifest = {"version": "new"}
            (root / "codex-package.json").write_text(json.dumps(manifest))
            config = host / "binding.json"
            config.write_text(
                json.dumps(
                    dict(
                        protocol=1,
                        stock=identity(exe),
                        server=identity(server),
                        package=manifest,
                    )
                )
            )
            self.assertEqual(backend(str(exe), host), str(server))
            exe.write_text("upgraded")
            self.assertEqual(backend(str(exe), host), str(exe))
            config.write_text("broken")
            self.assertEqual(backend(str(exe), host), str(exe))


if __name__ == "__main__":
    unittest.main()
