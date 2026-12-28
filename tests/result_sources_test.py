"""Show the local causes of a stale report without returning its packet."""

from contextlib import chdir, closing
import json
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "plugin"), str(ROOT / "tests")]

import agent_results
from board import Board
from compose import Composer
from context_pages import projected_bytes, tool_bytes
from graph import label
from handoff import change_result, select
from handoff_test import choice
import result_sources
import verify_inputs


def route(n, *sources):
    return dict(id=label(n), by=["project" if v is None else label(v) for v in sources])


class ResultSources(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(TemporaryDirectory())
        self.home = Path(tmp)
        self.enterContext(chdir(tmp))
        self.enterContext(patch.dict(os.environ, CODEX_HOME=tmp))
        self.thread = str(uuid4())
        self.board = b = Board(self.home, self.thread, cwd=self.home)
        b.toggle(True)
        self.add(
            choice("Split by participant"),
            choice("Measure the mean", 1),
            choice("Set a target", 1),
            choice("Compare", 2, 3),
            choice("Draw the chart", 4),
            choice("Audit labels", 1, links=[2, 5]),
        )
        self.view = Composer(b)
        self.view.use([5])

    def add(self, *choices):
        for offset in range(0, len(choices), 32):
            self.board.record(dict(decisions=list(choices[offset : offset + 32])))

    def attach(self, owner, answer="Previous answer", **fields):
        plan = dict(thread=self.thread, work=[label(owner)], **fields)
        return change_result(plan, select(plan)["handoff"], answer)

    def rule(self, *owners, quote="Private rule", turn="rule"):
        scope = dict(nodes=list(owners)) if owners else dict(project=True)
        saved = self.board.record(
            dict(decisions=[], intents=[dict(quote=quote, **scope)]),
            texts=(quote,),
            turn=turn,
        )
        return saved["saved_intents"][0]

    def context(self, *work, view=None, window=128000):
        c = view or self.view
        c.board.refresh()
        return c.context(work or (5,), window)[1]

    def test_direct_cause_survives_reload_and_does_not_follow_a_link(self):
        self.attach(2, "Old mean")
        self.attach(4, "Old comparison")
        self.attach(5, "Old chart")
        self.attach(2, "Revised mean")
        b = Board(self.home, self.thread, cwd=self.home)
        c = Composer(b)
        with patch.object(verify_inputs, "verify", side_effect=AssertionError):
            native = c.project("inspect", 128000)["context"]
            portable, pages = c.portable_selection((5,))
        for data in (native, portable):
            self.assertEqual(data["result_changes"], [route(5, 2), route(4, 2)])
            self.assertEqual(
                [r["text"] for r in data["agent_results"]], ["Revised mean"]
            )
            self.assertNotIn("Old", str(data))
            self.assertNotIn("decision_cursor", data)
        self.assertNotIn("result_changes", self.context(6, view=c))
        self.assertEqual(c.work, (5,))
        self.attach(2, None)
        data = self.context(view=c)
        self.assertEqual(data["result_changes"], [route(5, 2), route(4, 2)])
        self.assertNotIn("agent_results", data)
        self.attach(5, "Updated chart")
        self.assertEqual(self.context(view=c)["result_changes"], [route(4, 2)])

    def test_scoped_changes_releases_project_and_rewind(self):
        self.attach(5)
        self.attach(6)
        shared = self.rule(2, 3, 6)
        self.assertEqual(self.context()["result_changes"], [route(5, 2, 3)])
        self.attach(5, "Reissued")
        self.attach(6, "Unrelated")
        text = "Stop using the old rule."
        self.board.record(
            dict(
                decisions=[],
                intents=[dict(shared, nodes=[2], retire=True, release_quote=text)],
            ),
            texts=(text,),
            turn="release",
        )
        self.assertEqual(self.context(5, 6)["result_changes"], [route(5, 2)])
        self.rule(quote="Project rule", turn="project")
        self.assertEqual(
            self.context(5, 6)["result_changes"], [route(5, None, 2), route(6, None)]
        )
        self.board.revert_turns({"release", "project"})
        self.assertNotIn("result_changes", self.context(5, 6))
        self.assertEqual(len(self.context(5, 6)["agent_results"]), 2)

    def test_release_can_be_the_only_difference_from_the_original(self):
        self.attach(5)
        rule = self.rule(1)
        text = "Discard the temporary rule."
        self.board.record(
            dict(decisions=[], intents=[dict(rule, retire=True, release_quote=text)]),
            texts=(text,),
            turn="release",
        )
        self.assertFalse(self.board.intents)
        self.assertEqual(self.context()["result_changes"], [route(5, 1)])

    def test_link_key_and_reorder_are_inert_but_changing_the_join_counts(self):
        self.attach(4)
        self.add(dict(id=4, revision=1, depends_on=[3, 2], key=True, links=[6]))
        self.assertNotIn("result_changes", self.context(4))
        self.add(dict(id=4, revision=2, depends_on=[2, 6], links=[]))
        self.rule(3, 6)
        # D03 left the path and D06 was never in this report's inputs.
        self.assertEqual(self.context(4, 3)["result_changes"], [route(4, 4)])

    def test_cycle_does_not_blame_its_own_acceptance_or_later_peers(self):
        self.add(choice("Fit", 8), choice("Measure", 7))
        self.attach(7, "First fit")
        self.attach(8, "Earlier score")
        self.attach(7, "Refit")
        self.assertEqual(self.context(8)["result_changes"], [route(8, 7)])
        self.attach(8, "New score")
        self.assertNotIn("result_changes", self.context(7))
        self.rule(7)
        self.assertEqual(self.context(7)["result_changes"], [route(7, 7), route(8, 7)])
        for tip in (7, 8):
            data = self.context(tip)
            self.assertEqual(
                [row["id"] for row in data["choices"] if row.get("refresh_first")],
                ["D07"],
            )
        self.attach(7, "Revised fit")
        self.assertEqual(
            select(dict(thread=self.thread, work=["D08"]))["refresh_first"], ["D08"]
        )
        self.attach(8, "Revised score")
        self.assertNotIn("refresh_first", str(self.context(7)))

    def test_plan_and_main_advance_through_a_join_without_reissuing_other_work(self):
        for n in (2, 3, 4, 5, 6):
            self.attach(n)
        audit = dict(thread=self.thread, work=["D06"])
        initial = select(audit)
        self.rule(2, 3)
        plan = dict(thread=self.thread, work=["D05", "D06"])
        for start, owner in [([2, 3], 3), ([2], 2), ([4], 4), ([5], 5)]:
            names = list(map(label, start))
            summary = select(plan)
            self.assertCountEqual(summary["refresh_first"], names)
            self.assertNotIn("refresh_first", str(summary["handoff"]))
            self.assertEqual(summary["handoff"]["work"], plan["work"])
            self.assertEqual(select(audit), initial)
            for packet in (self.context(5, 6), self.view.portable_selection((5, 6))[0]):
                self.assertCountEqual(
                    [
                        row["id"]
                        for row in packet["choices"]
                        if row.get("refresh_first")
                    ],
                    names,
                )
            self.attach(owner, "Checked " + label(owner))
        self.assertNotIn("refresh_first", select(plan))
        self.assertEqual(select(audit), initial)

    def test_hidden_refresh_hints_fit_the_original_budget_and_old_reports_still_work(
        self,
    ):
        inputs = list(range(7, 39))
        self.add(*(choice("Independent estimate <π> " + str(n), 1) for n in inputs))
        self.add(choice("Combine all estimates", *inputs))
        for n in (*inputs, 39):
            self.attach(n)
        self.rule(1)
        self.view.use([39])
        with patch.object(result_sources, "read", side_effect=sqlite3.OperationalError):
            for window in (8192, 32000, 128000):
                data = self.view.project(str(window), window)["context"]
                self.assertLessEqual(projected_bytes(data), max(1024, window // 12))
                self.assertNotIn("result_changes", data)
                self.assertNotIn("refresh_first", data["choices"][0])
                seen = [row for row in data["choices"] if "decision" in row]
                while cursor := data.get("decision_cursor"):
                    data = self.board.record(
                        dict(decisions=[], decision_cursor=cursor),
                        context_pages=self.view.native_pages,
                    )
                    self.assertLessEqual(tool_bytes(data), 8192)
                    seen.extend(data["choices"])
                self.assertCountEqual(
                    [row["id"] for row in seen if row.get("refresh_first")],
                    list(map(label, inputs)),
                )

    def test_exact_snapshot_survives_fork_clear_undo_and_workspace_switch(self):
        self.attach(5)
        self.rule(2)
        self.board.refresh()
        fork = str(uuid4())
        self.board.copy_to(fork)
        self.attach(5, "Updated")
        child = Composer(Board(self.home, fork, cwd=self.home))
        self.assertEqual(self.context(view=child)["result_changes"], [route(5, 2)])
        self.assertNotIn("result_changes", self.context())
        self.rule(3, quote="Second rule", turn="another")
        self.board.clear(self.board.seq)
        self.assertFalse(self.board.results)
        self.board.undo_clear()
        elsewhere = self.home / "other"
        elsewhere.mkdir()
        other = Composer(Board(self.home, self.thread, cwd=elsewhere))
        self.assertNotIn("result_changes", self.context(view=other))
        self.assertEqual(self.context()["result_changes"], [route(5, 3)])

    def test_fresh_and_unrelated_projections_do_no_lookups_and_reads_are_cached(self):
        self.attach(5)
        with patch.object(result_sources, "read", wraps=result_sources.read) as read:
            self.context()
            self.attach(2, "New mean")
            self.context(6)
            read.assert_not_called()
            before = self.board.db.read_bytes()
            with patch.object(verify_inputs, "verify", side_effect=AssertionError):
                for window in (8192, 32000, 128000):
                    self.assertEqual(
                        self.context(window=window)["result_changes"], [route(5, 2)]
                    )
            self.assertEqual(read.call_count, 1)
            self.assertEqual(before, self.board.db.read_bytes())
            self.rule(1)
            self.assertEqual(
                self.context()["result_changes"], [route(5, 2, 1), route(2, 1)]
            )
            self.assertEqual(read.call_count, 2)

    def test_snapshot_contains_only_local_ids_and_versions_and_rolls_back(self):
        self.rule(3)
        access = {"D05": dict(write_under=["private-target"])}
        self.attach(5, access=access)
        with closing(sqlite3.connect(self.board.db)) as db:

            def snapshots():
                return db.execute("SELECT seq, versions FROM result_inputs").fetchall()

            before = snapshots()
            [(seq, value)] = before
            self.assertEqual(
                seq, db.execute("SELECT seq FROM agent_results").fetchone()[0]
            )
            stored = json.loads(value)
            self.assertEqual(set(stored), {"inputs", "skip", "project"})
            self.assertEqual(stored["skip"], [5])
            self.assertEqual(set(stored["inputs"]), set("12345"))
            for version in [stored["project"], *stored["inputs"].values()]:
                self.assertRegex(version, r"^[0-9a-f]{24}$")
            insert = agent_results.append

            def interrupted(*args):
                insert(*args)
                raise ValueError("Abort after both inserts")

            with patch.object(
                agent_results, "append", interrupted
            ), self.assertRaisesRegex(ValueError, "Abort"):
                self.attach(5, "Another answer")
            self.assertEqual(before, snapshots())
        self.assertEqual(self.context()["agent_results"][0]["text"], "Previous answer")

    def test_older_clients_never_borrow_versions_from_a_different_report(self):
        insert = agent_results.append

        def legacy(*args):
            insert(*args[:5])

        with patch.object(agent_results, "append", legacy):
            self.attach(5, "First")
        self.rule(2)
        for cycle in range(2):
            data = self.context()
            self.assertNotIn("result_changes", data)
            self.assertEqual(data["choices"][0]["result_status"], "inputs_changed")
            if not cycle:
                self.attach(5, "Intermediate")
                with patch.object(agent_results, "append", legacy):
                    self.attach(5, "Last")
                self.rule(3, quote="New rule", turn="last")

    def test_read_is_limited_to_the_current_snapshot_during_replacement(self):
        self.attach(5)
        self.rule(2)
        self.board.refresh()
        self.attach(5, "Current")
        self.rule(3, turn="later", quote="Later rule")
        # The board on disk advanced during projection. Resolve the actual
        # earlier event even though the newer one has the same owner.
        old = Board(self.home, self.thread, cwd=self.home)
        self.attach(5, "Even later")
        data = Composer(old).context((5,), 128000)[1]
        self.assertEqual(data["result_changes"], [route(5, 3)])
        self.assertNotIn("result_changes", self.context())

    def test_damaged_details_or_a_busy_database_do_not_restore_the_result(self):
        self.attach(5)
        self.rule(2)
        with patch.object(
            result_sources, "read", side_effect=sqlite3.OperationalError("busy")
        ):
            data = self.context()
            self.assertNotIn("agent_results", data)
            self.assertNotIn("result_changes", data)
        self.assertEqual(self.context()["result_changes"], [route(5, 2)])
        for bad in ("{", "[]", "null", '{"project": "private"}'):
            with closing(sqlite3.connect(self.board.db)) as db, db:
                db.execute("UPDATE result_inputs SET versions=?", (bad,))
            data = self.context(view=Composer(self.board))
            self.assertNotIn("result_changes", data)
            self.assertEqual(data["choices"][0]["result_status"], "inputs_changed")
            self.assertNotIn("agent_results", data)

    def test_short_window_places_the_changed_target_beside_the_work(self):
        self.add(
            *(
                choice(f"Prepare step {i}", i - 1 if i > 7 else 5, key=i % 3 == 0)
                for i in range(7, 53)
            )
        )
        self.attach(2, "Mean")
        self.attach(3, "First target")
        self.attach(52, "Earlier chart")
        self.attach(3, "Second target")
        self.view.use([52])
        for window in (8192, 32000, 128000):
            data = self.view.project(str(window), window)["context"]
            self.assertLessEqual(projected_bytes(data), max(1024, window // 12))
            self.assertEqual(data["result_changes"], [route(52, 3)])
            self.assertEqual([r["id"] for r in data["choices"][:2]], ["D52", "D03"])
            self.assertEqual(data["agent_results"][0]["text"], "Second target")
            self.assertNotIn("Earlier chart", str(data))

    def test_long_input_lists_fit_one_budget_and_continue_on_the_same_cursor(self):
        inputs = list(range(7, 139))
        self.add(*(choice(f"Sample {n} · <π>") for n in inputs))
        self.add(choice("Combine samples", *inputs))
        self.attach(139)
        for i in range(0, len(inputs), 8):
            self.rule(*inputs[i : i + 8], quote=f"Review sample batch {i}", turn=str(i))
        self.view.use([139])
        for window in (8192, 32000, 128000, 500000):
            data = self.view.project(str(window), window)["context"]
            self.assertLessEqual(
                projected_bytes(data), max(1024, min(16384, window // 12))
            )
            self.assertEqual(data["choices"][0].get("decision"), "Combine samples")
            self.assertEqual(data["result_changes"][0]["total"], len(inputs))
            entries = list(data["result_changes"])
            cursor = data["decision_cursor"]
            while cursor:
                page = self.board.record(
                    dict(decisions=[], decision_cursor=cursor),
                    context_pages=self.view.native_pages,
                )
                self.assertLessEqual(tool_bytes(page), 8192)
                entries.extend(page.get("result_changes", ()))
                cursor = page.get("decision_cursor")
            self.assertEqual(
                [n for item in entries for n in item["by"]], list(map(label, inputs))
            )
            self.assertTrue(all(e["id"] == "D139" for e in entries))


if __name__ == "__main__":
    unittest.main()
