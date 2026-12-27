"""A shared graph must remain editable from the directories that own its reports."""

from contextlib import chdir
from copy import deepcopy
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parent))
from result_test import Board, Composer, agent_results, change_result, choice, select
from workspaces import WorkspacePaths


class Checkouts(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, CODEX_HOME=str(self.home)))
        self.thread = str(uuid4())
        self.first, self.second, self.third = [
            self.home / name for name in ("a", "b", "c")
        ]
        for root in (self.first, self.second, self.third):
            root.mkdir()
        a = self.open(self.first)
        a.toggle(True)
        a.record(
            dict(
                decisions=[
                    choice("Hold out participants"),
                    choice("Measure accuracy", 1),
                    choice("Use the reference score", 2),
                    choice("Make a chart", 3),
                ]
            )
        )
        self.attach(self.first, "First checkout score")
        self.write(
            a,
            choice("Scale", 4, uses_results=[3]),
            choice("Labels", 5),
            choice("Independent", 4),
            choice("Release", 6, 7),
        )
        self.attach(self.second, "Second checkout score")
        self.b = self.open(self.second)
        self.assertEqual(self.b.workspace_paths.held, {5, 6, 8})
        self.assertEqual(self.b.seq, 8)

    def open(self, root):
        return Board(self.home, self.thread, cwd=root)

    def attach(self, root, text):
        with chdir(root):
            plan = dict(thread=self.thread, work=["D03"])
            change_result(plan, select(plan)["handoff"], text)

    def write(self, board, *items):
        board.refresh()
        packet = Composer(board).portable_selection([3])[0]
        return board.record(
            dict(decisions=list(items)),
            turn="edit",
            received_results=agent_results.received(packet),
        )

    def reject(self, *items, reason="unavailable|different working directories"):
        before = deepcopy(self.b.rows)
        seq = self.b.seq
        with self.assertRaisesRegex(ValueError, reason):
            self.write(self.b, *items)
        current = self.open(self.second)
        self.assertEqual(current.seq, seq)
        self.assertEqual(current.rows, before)
        self.assertEqual(self.b.rows, before)

    def test_new_descendants_and_simultaneous_joins_roll_back_every_write(self):
        base = choice("Scratch", 7)
        for parents in ([6], [3, 6], [6, 3]):
            with self.subTest(parents=parents):
                self.reject(base, choice("Mixed", *parents, uses_results=[3]))
        self.reject(base, choice("No report", 6))
        self.reject(base, dict(id=7, revision=1, depends_on=[6]))
        for reverse in (True, False):
            change = [
                choice("New score", 7, 3, uses_results=[3]),
                dict(id=7, revision=1, depends_on=[6]),
            ]
            self.reject(*(reversed(change) if reverse else change))
        self.reject(choice("Top", 10), choice("Loop", 9, 6))
        self.assertFalse(self.b.reviews.sources)

    def test_distant_untouched_join_and_final_graph_in_both_orders(self):
        # The changed choice in this checkout is available. D08 would be
        # stranded because D06 on its other path refers to the first score.
        self.reject(
            choice("Independent", 4, id=7, revision=1, uses_results=[3]),
            reason="D08 would combine",
        )
        self.write(self.b, choice("Own scale", 4, uses_results=[3]))
        self.reject(dict(id=7, revision=1, depends_on=[9]), reason="D08 would combine")
        self.reject(dict(id=4, revision=1, depends_on=[3, 9]), reason="would combine")
        result = self.write(
            self.b,
            dict(id=7, revision=1, depends_on=[9]),
            dict(id=7, revision=2, depends_on=[4]),
            choice("Caption", 9, links=[6]),
        )
        self.assertNotIn("reviews", result)
        self.assertEqual(self.b.workspace_paths.held, {5, 6, 8})
        self.assertEqual(self.open(self.first).workspace_paths.held, {9, 10})
        self.assertEqual(self.open(self.third).workspace_paths.held, {5, 6, 8, 9, 10})

    def test_new_leaf_and_navigation_reuse_the_existing_snapshot(self):
        with patch.object(
            WorkspacePaths,
            "children",
            property(lambda _: self.fail("Unexpected graph walk")),
        ):
            self.write(self.b, choice("Standalone", 7, links=[6]))
        self.assertEqual(self.b.rows[9]["value"]["links"], [6])
        self.write(self.b, dict(id=6, revision=1, key=True, links=[9]))
        self.assertEqual(self.b.workspace_paths.held, {5, 6, 8})

    def test_reload_inside_transaction_and_restore_after_a_concurrent_join(self):
        b = self.b
        self.write(b, choice("Own scale", 4, uses_results=[3]))
        b.change(b.rows[9], retired=True)
        a = self.open(self.first)
        with self.assertRaisesRegex(ValueError, "original working directory"):
            a.change(a.rows[9], retired=False)
        self.write(a, dict(id=7, revision=1, depends_on=[9]))
        with self.assertRaisesRegex(ValueError, "would combine"):
            b.change(b.rows[9], retired=False)
        self.assertTrue(self.open(self.second).rows[9]["retired"])
        self.assertEqual(b.rows[7]["value"]["depends_on"], [9])

    def legacy(self, *parents, cited):
        # Older clients let D09 cite B and depend on A, or simply join the
        # two paths. Preserve the original event and reopen with a new reader.
        b = self.b
        self.write(b, choice("Use second score", 3, uses_results=[3]))
        if not cited:
            self.write(b, choice("Combined", 9))
        n = b.high_id
        self.write(b, choice("Caption", n))
        row = b.rows[n]
        with b.write() as db:
            b.append(
                db,
                dict(
                    row, revision=2, value=dict(row["value"], depends_on=list(parents))
                ),
            )
        self.b = self.open(self.second)
        return n

    def test_old_mixed_citation_requires_exact_repair_without_rebinding(self):
        n = self.legacy(6, 7, cited=True)
        b = self.b
        original = deepcopy(b.rows)
        record = b.record(dict(decisions=[], after_id=n - 1))["records"][0]
        self.assertEqual(
            record,
            dict(
                id=9,
                revision=2,
                status="unavailable",
                reason="other_workspace",
                repair_depends_on=[7],
            ),
        )
        self.assertIsNone(self.open(self.first).workspace_paths.repair(n))
        self.assertIsNone(self.open(self.third).workspace_paths.repair(n))
        self.assertIsNone(b.workspace_paths.repair(n + 1))
        for fields in (
            dict(depends_on=[]),
            dict(depends_on=[1, 7]),
            dict(depends_on=[7], key=True),
        ):
            self.reject(
                dict(id=n, revision=2, **fields), reason="original working directory"
            )
        self.reject(
            choice("Overwrite", 7, id=n, revision=2),
            reason="original working directory",
        )
        self.write(b, dict(id=n, revision=2, depends_on=record["repair_depends_on"]))
        other = self.open(self.first)
        b = self.open(self.second)
        self.assertEqual(b.rows[n]["result_refs"], original[n]["result_refs"])
        self.assertEqual(b.rows[n]["value"], dict(original[n]["value"], depends_on=[7]))
        self.assertEqual(b.reviews.sources, {n + 1: n})
        self.assertEqual(b.rows[5], original[5])
        self.assertEqual(other.workspace_paths.held, {n, n + 1})
        self.assertNotIn(
            "Second checkout score", str(Composer(other).context([n], 128000))
        )

    def test_repair_can_keep_a_report_whose_only_path_was_the_wrong_checkout(self):
        n = self.legacy(2, 6, cited=True)
        b = self.b
        self.assertEqual(b.workspace_paths.repair(n), [2, 3])
        self.write(b, dict(id=n, revision=2, depends_on=[2, 3]))
        self.assertNotIn(n, b.workspace_paths.held)
        self.assertFalse(b.rows[n].get("needs_review"))
        self.assertEqual(agent_results.cited(b.rows[n]), [3])
        self.assertIn("Second checkout score", str(Composer(b).context([n], 128000)))

    def test_old_unbound_join_can_be_split_from_either_report_directory(self):
        n = self.legacy(6, 9, cited=False)
        a, b = self.open(self.first), self.b
        self.assertEqual(a.workspace_paths.repair(n), [6])
        self.assertEqual(b.workspace_paths.repair(n), [9])
        self.assertIsNone(self.open(self.third).workspace_paths.repair(n))
        self.write(b, dict(id=n, revision=2, depends_on=[9]))
        with self.assertRaisesRegex(ValueError, "Stale"):
            self.write(a, dict(id=n, revision=2, depends_on=[6]))
        self.assertEqual(a.rows[n]["value"]["depends_on"], [9])
        self.assertEqual(a.workspace_paths.held, {9, 10, 11})


if __name__ == "__main__":
    unittest.main()
