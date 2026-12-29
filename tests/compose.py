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
from compose import Composer, closure, packed, packet, snapshot_tag
from components import Components
from hosts import HELPERS, MANIFEST, backend, identity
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

    def add(self, text, *deps, origins=None):
        c, b = self.c, self.board
        before = b.rows.copy()
        result = b.record(
            dict(
                decisions=[
                    dict(
                        decision=text,
                        reason="Reason",
                        impact="Impact",
                        depends_on=list(deps),
                    )
                ]
            ),
            origins=c.focus if origins is None else origins,
        )
        c.changed(before, result["saved"])
        return result["saved"][0]["id"]

    def test_follow_across_batches_and_resume(self):
        c = self.c
        c.use([4])
        c.project("main", 128000)
        self.add("First", 4)
        self.add("Second", 4)
        self.add("Joined", 7, 8)
        self.add("Independent")
        self.assertEqual(c.project("main", 128000)["context"]["work"], ["D09", "D10"])
        self.assertEqual(c.work, (4,))
        self.assertEqual(Composer(self.board).work, (4,))
        c.finish("main", True)
        self.assertEqual(c.work, (9, 10))
        self.assertEqual(Composer(self.board).work, (9, 10))
        self.assertEqual(c.project("next", 128000)["context"]["work"], ["D09", "D10"])
        n = self.add("Advance only the second", 10)
        self.assertEqual(self.board.rows[n]["derived_from"], [9, 10])
        self.assertEqual(c.project("next", 128000)["context"]["work"], ["D11", "D09"])
        c.finish("next", True)
        self.assertEqual(c.work, (n, 9))
        self.assertEqual(Composer(self.board).work, c.work)

    def test_new_branch_reads_only_its_dependencies_before_completion(self):
        c, b = self.c, self.board
        for n in (4, 6):
            c.use([n])
            c.project(str(n), 128000)
            c.reply = f"Evidence for {n}"
            c.finish(str(n), True)
        c.use([4])
        old = c.project("check", 128000, 1)
        self.assertEqual(old["recalled"], [["4", "Evidence for 4"]])
        version = c.sources[4]
        self.add("Verify the split", 6)
        current = c.project("check", 128000, 1)
        self.assertEqual(current["context"]["work"], ["D07"])
        self.assertEqual(
            [r["id"] for r in current["context"]["choices"]], ["D07", "D06", "D05"]
        )
        self.assertEqual(current["recalled"], [["6", "Evidence for 6"]])
        self.assertEqual(current["omit"], ["4"])
        self.assertIs(current, c.project("check", 128000, 1))
        self.assertEqual(c.patch_scope(), (7,))
        self.assertEqual(c.focus, (4,))
        self.assertEqual(Composer(b).work, (4,))
        # The earlier prompt is still evidence. It cannot claim an edit
        # to the old path made after that path left the request.
        b.correct(b.rows[4], "New report")
        self.assertNotIn("New report", packed(c.project("check", 128000, 1)))
        self.assertEqual(c.sources[4], version)
        c.reply = "Joint conclusion"
        c.finish("check", True)
        self.assertEqual(Composer(b).work, (7,))
        self.assertNotIn("Joint conclusion", packed(c.project("later", 128000, 2)))

    def test_branch_reply_follows_the_delivered_branch_and_checks_its_origin(self):
        c, b = self.c, self.board
        c.use([4])
        c.project("viewer", 128000)
        version = c.sources[4]
        branch = self.add("Log viewer", 6)
        c.project("viewer", 128000)
        c.reply = "Show the newest log entries first."
        c.finish("viewer", True)

        # The branch can recover its own answer without importing D04.
        current = Composer(b)
        plan = current.project("defaults", 128000, 1, complete_window=True)
        self.assertEqual(plan["reply_nodes"], {"viewer": ["D07"]})
        self.assertEqual(
            plan["recalled"], [["viewer", "Show the newest log entries first."]]
        )
        self.assertNotIn("D04", packed(plan))
        self.assertEqual(current.cache.delivered_basis(plan).paths[4], version)
        current.use([4])
        back = current.project("export", 128000, 1, assistant_turns=["viewer"])
        self.assertEqual(back["omit"], ["viewer"])
        self.assertFalse(back["recalled"])

        # A change to the earlier prompt must still invalidate the answer.
        current.use([branch])
        b.correct(b.rows[4], "Revise the report")
        changed = current.project("later", 128000, 1, assistant_turns=["viewer"])
        self.assertEqual(changed["omit"], ["viewer"])
        self.assertFalse(current.project("later", 128000, 1)["recalled"])

    def test_independent_parallel_choices_share_the_reply_only_with_each_other(self):
        c = self.c
        c.use([4])
        c.project("two", 128000)
        left = self.add("Search logs")
        c.project("two", 128000)
        right = self.add("Filter entries", 5)
        current = c.project("two", 128000)
        self.assertEqual(current["context"]["work"], ["D07", "D08"])
        c.reply = "Both tools accept standard input."
        c.finish("two", True)

        def check(work, omit, labels):
            c.use(work)
            self.assertEqual(
                c.project("visible", 128000, 1, assistant_turns=["two"])["omit"], omit
            )
            recalled = c.project("after", 128000, 1)
            self.assertEqual(recalled.get("reply_nodes", {}).get("two"), labels)

        check([4], ["two"], None)
        check([left], [], None)
        check([right], [], None)
        check([left, right], [], ["D07", "D08"])

    def test_real_dependency_and_explicit_join_keep_their_original_owners(self):
        c = self.c
        for turn, work, parents in (
            ("direct", [4], [4]),
            ("transitive", [5], [6]),
            ("join", [4, 5], []),
        ):
            c.use(work)
            c.project(turn, 128000)
            tip = self.add(f"Export {turn}", *parents)
            c.project(turn, 128000)
            c.reply = turn
            c.finish(turn, True)
            reply = c.history(1).replies[0]
            self.assertEqual(reply.ref, turn)
            self.assertEqual(list(reply.owners), [*work, tip])
            self.assertFalse(reply.evidence)
            c.use(work)
            visible = c.project("again", 128000, 1, assistant_turns=[turn])
            self.assertNotIn(turn, visible["omit"])
            self.assertNotIn(turn, c.project("again", 128000, 1).get("reply_nodes", {}))

    def test_reply_uses_the_last_request_even_if_work_moves_before_completion(self):
        c = self.c
        c.use([4])
        c.project("answer", 128000)
        branch = self.add("Log viewer")
        c.project("answer", 128000)
        c.use([6])
        c.reply = "Show recent errors."
        c.finish("answer", True)
        self.assertEqual(Composer(self.board).work, (6,))
        reply = c.history(1).replies[0]
        self.assertEqual(list(reply.owners), [branch])
        self.assertEqual(list(reply.evidence[branch]), [4])

    def test_request_keeps_joint_and_private_material_then_cancels_follow(self):
        c, b = self.c, self.board
        note = c.parts.add(4, b.rows[4], "Scope of the comparison")
        sibling = c.parts.add(4, b.rows[4], "Unselected evidence")
        c.use([4, 6, note])
        c.project("join", 128000)
        self.add("Independent proposal")
        current = c.project("join", 128000)["context"]
        self.assertEqual(current["work"], ["D07", "D04", "D06", f"C{-note:02}"])
        self.assertIn("Scope of the comparison", packed(current))
        self.assertNotIn("Unselected evidence", packed(current))
        self.assertEqual(c.patch_scope(), (4, 6, note, 7))
        c.finish("join", False)
        self.assertEqual(Composer(b).work, (4, 6, note))
        self.assertNotIn("Independent proposal", packed(c.project("resume", 128000)))
        self.add("Another proposal")
        c.use([sibling])
        self.assertNotIn("Another proposal", packed(c.project("resume", 128000)))
        c.finish("resume", True)
        self.assertEqual(Composer(b).work, (sibling,))

    def test_temporary_questions_and_full_chat_do_not_follow_mid_turn(self):
        c = self.c
        c.use([6])
        c.start("ask", (4,))
        c.project("ask", 128000)
        self.add("Temporary", 5)
        self.assertNotIn("Temporary", packed(c.project("ask", 128000)))
        c.finish("ask", True)
        c.use([])
        c.project("full", 128000)
        self.add("Unselected", 5)
        self.assertFalse(c.project("full", 128000))
        c.finish("full", True)
        self.assertTrue(Composer(self.board).full)

    def test_no_jump_for_other_turns_or_changes(self):
        b, c = self.board, self.c
        c.start("unfocused")
        self.add("Full history")
        c.finish("unfocused", True)
        self.assertFalse(c.work)
        c.use([6])
        for i, (once, success) in enumerate(
            [((6,), True), ((1,), True), (None, False)]
        ):
            c.start(str(i), once)
            self.add(f"Temporary {i}")
            c.finish(str(i), success)
            self.assertEqual(c.work, (6,))
        c.start("metadata")
        before = b.rows.copy()
        result = b.record(dict(decisions=[dict(id=1, revision=1, key=True)]))
        c.changed(before, result["saved"])
        self.add("Full history")
        self.add("Elsewhere", origins=[4])
        c.finish("metadata", True)
        self.assertEqual(c.work, (6,))
        c.start("flagged")
        self.add("Needs review", 6)
        b.correct(b.rows[6], "Change")
        c.finish("flagged", True)
        self.assertEqual(Composer(b).work, (6,))

    def test_manual_selection_during_work_wins(self):
        c = self.c
        for i, targets in enumerate([(6,), (4,), ()]):
            c.use([6])
            c.start(str(i))
            self.add(f"Automatic {i}")
            c.use(targets)
            c.finish(str(i), True)
            self.assertEqual(Composer(self.board).work, targets)
        c.use([6])
        c.start("another writer")
        self.add("Candidate")
        Composer(self.board).use([4])
        c.finish("another writer", True)
        self.assertEqual(Composer(self.board).work, (4,))

    def test_follow_without_delivery_keeps_material_and_skips_indexing(self):
        c, b = self.c, self.board
        note = Components(b).add(4, b.rows[4], "Keep this")
        c.use([4, note])
        c.start("portable")
        n = self.add("Derived without dependency")
        c.finish("portable", True)
        self.assertEqual(Composer(b).work, (n, note))
        self.assertIn("Keep this", packed(c.context(c.work, 32000)[1]))
        self.assertFalse(c.history(0).replies)
        c.start("too many")
        for i in range(8):
            self.add(f"Another route {i}")
        self.assertIn("limit", c.finish("too many", True))
        self.assertEqual(Composer(b).work, (n, note))

    def test_steered_correction_has_only_temporary_focus(self):
        ui = Panel(Mock())
        ui.bridge = bridge = Bridge(self.home, ui)
        bridge.select(self.board.thread)
        bridge.writer = Mock()
        bridge.writer.is_closing.return_value = False
        self.c = c = bridge.composer
        self.board = bridge.board
        c.use([4])
        bridge.turn = "in-progress"
        c.start(bridge.turn)
        c.project(bridge.turn, 128000)
        bridge.correct(self.board.rows[6], "Revised")
        req = next(iter(bridge.submissions))
        self.assertFalse(
            bridge.server(encode(dict(id=req, result={"turnId": bridge.turn})))
        )
        self.assertEqual(c.focus, (4,))
        self.assertFalse(c.repair)
        self.assertFalse(c.receipts)
        previous = self.add("Running tool result", 4)
        self.assertEqual(self.board.rows[previous]["derived_from"], [4])
        self.assertIn(previous, c.owned)
        sent = json.loads(bridge.writer.write.call_args.args[0])
        bridge.server(
            encode(
                dict(
                    method="item/completed",
                    params=dict(
                        threadId=self.board.thread,
                        turnId=bridge.turn,
                        item=dict(type="userMessage", content=sent["params"]["input"]),
                    ),
                )
            )
        )
        self.assertTrue(c.repair)
        event = sent["params"]["additionalContext"]["decision_event"]["value"]
        tag = snapshot_tag(bridge.turn, "decision_event", event)
        self.assertIn(tag, c.receipts)
        self.assertFalse(c.replaced_inputs([tag]))
        self.assertEqual(tuple(c.user_texts), ("Revised",))
        self.assertEqual(c.focus, (6,))
        self.assertFalse(c.owned)
        self.assertFalse(c.sources)
        self.add("One-shot result", 6)
        c.project(bridge.turn, 128000)
        self.assertNotIn(previous, c.sources)
        c.finish(bridge.turn, True)
        self.assertEqual(Composer(self.board).work, (4,))
        self.assertEqual(Composer(self.board).replaced_inputs([tag]), [0])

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
        wide, _ = packet(selected, tuple(selected), {}, 12000)
        self.assertLessEqual(len(packed(wide).encode()), 1024)
        self.assertEqual(len(wide["work"]) + wide["omitted_work_count"], len(selected))
        self.assertTrue(wide["choices"])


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
            for name in (*HELPERS, MANIFEST):
                (root / name).touch()
                (host / name).symlink_to(root / name)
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
