"""A shared graph must remain editable from the directories that own its reports."""

from contextlib import chdir
from copy import deepcopy
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / p) for p in ("tests", "dist/deps")]
from result_test import Board, Composer, agent_results, change_result, choice, select
from branch_pages import describe
from bridge import Bridge
from context_pages import projected_bytes, review_reference, tool_bytes
from handoff import check
from handoff_test import PAUSED, WAITING
from panel import Panel, ENTER, ESC, END
from record_pages import OpenReviews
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

    def test_dropping_a_local_citation_does_not_export_its_historical_choice(self):
        a = self.open(self.first)
        a.correct(a.rows[5], "Use common limits")
        self.assertNotIn("result_refs", a.rows[5])
        for root in (self.first, self.second, self.third):
            with self.subTest(root=root):
                b = self.open(root)
                packet, pages = Composer(b).portable_selection([6])
                history = b.record(
                    dict(decisions=[], review_cursor=packet["review_cursor"]),
                    context_pages=pages,
                )
                (change,) = history["review_changes"]
                self.assertNotIn("First checkout score", str(history))
                if root == self.first:
                    self.assertEqual(change["previous_decision"], "Scale")
                    self.assertEqual(
                        change["input_change"], dict(removed_results=["D03"])
                    )
                else:
                    self.assertEqual(
                        change, dict(id="D05", revision=2, status="history_unavailable")
                    )
                    self.assertNotIn("Scale", str(history))

    def test_unconfirmed_edit_needs_its_original_inputs_after_resume(self):
        edit = "Keep the previous score in the caption."
        a = self.open(self.first)
        a.correct(a.rows[6], edit)
        receipt = a.rows[6]["review_span"][0]
        original = deepcopy(a.rows)
        for path in (self.second, self.third):
            with self.subTest(path=path.name), chdir(path):
                b = self.open(path)
                c = Composer(b)
                visible = b.record(dict(decisions=[], after_id=5))["records"][0]
                expected = dict(
                    revision=2, status="unavailable", reason="other_workspace"
                )
                self.assertEqual(visible, dict(id=6, **expected))
                review = b.record(dict(decisions=[], review_id=receipt))
                self.assertEqual(review["records"][0], visible)
                self.assertEqual(review["total"], 2)
                self.assertNotIn(edit, str(review))
                c.use((6, 7))
                for packet in (
                    c.project("resume", 128000)["context"],
                    c.portable_selection((6, 7))[0],
                ):
                    self.assertEqual(packet["choices"][0], dict(id="D06", **expected))
                    self.assertEqual(packet["choices"][1]["decision"], "Independent")
                    self.assertNotIn(edit, str(packet))
                    self.assertNotIn("review_cursor", packet)
                split = select(dict(thread=b.thread, work=["D06", "D07"]))
                self.assertEqual(split["handoff"]["work"], ["D07"])
                self.assertIn("another working directory", str(split["blocked"]))
                self.assertNotIn("Open decision review", str(split["blocked"]))
                self.assertNotIn(edit, str(split))
                with self.assertRaisesRegex(ValueError, "original working directory"):
                    self.write(
                        b, choice("Extra"), dict(id=6, revision=2, decision=edit)
                    )
                self.assertEqual(b.rows, original)
                self.assertEqual(b.seq, a.seq)
        a = self.open(self.first)
        self.assertEqual(a.rows, original)
        item = Composer(a).context((6,), 128000)[1]["choices"][0]
        self.assertEqual((item["status"], item["decision"]), ("user_edit", edit))
        self.write(
            a,
            dict(id=6, revision=2, decision=edit),
            dict(id=8, revision=2, review="keep"),
        )
        self.assertIsNone(a.rows[6]["correction"])
        self.assertEqual(a.rows[6]["revision"], 3)
        self.assertEqual(a.rows[5], original[5])
        self.assertEqual(a.rows[8]["revision"], 3)

    def test_mixed_review_only_reopens_where_work_remains(self):
        a = self.open(self.first)
        self.write(a, choice("Local legend", 7))
        a.correct(a.rows[7], "Put units in the title")
        owner = (7, a.rows[7]["review_span"][0])
        receipt = owner[1]

        def inspect(b):
            page = b.record(dict(decisions=[], review_id=receipt))
            c = Composer(b)
            c.start("inspect", (7,), repair=True, review=owner)
            c.review_list(page, receipt)
            current = OpenReviews(b, None, {}, owner).page(b, "current")
            return page, current["open_reviews"]

        b = self.open(self.second)
        page, opened = inspect(b)
        self.assertEqual([r["id"] for r in page["records"]], [7, 8, 9])
        self.assertEqual(page["records"][1]["reason"], "other_workspace")
        self.assertEqual([r["id"] for r in page["live_context"]], [1, 2, 3, 4])
        self.assertEqual(opened[0]["review_count"], 3)
        self.assertEqual(opened[0]["unavailable_count"], 1)
        b.record(
            dict(
                decisions=[
                    dict(id=7, revision=2, decision="Put units in the title"),
                    dict(id=9, revision=2, review="keep"),
                ]
            ),
            review=owner,
            turn="resolve",
        )
        self.assertEqual(b.rows[8], a.rows[8])
        page, opened = inspect(self.open(self.second))
        self.assertEqual(page["total"], 1)
        self.assertEqual(page["records"][0]["reason"], "other_workspace")
        self.assertNotIn("live_context", page)
        self.assertEqual(opened, [])
        a = self.open(self.first)
        page, opened = inspect(a)
        self.assertEqual([r["id"] for r in page["records"]], [8])
        self.assertEqual(opened[0]["review_count"], 1)
        self.assertEqual(page["agent_results"][0]["text"], "First checkout score")
        a.record(
            dict(decisions=[dict(id=8, revision=2, review="keep")]),
            review=owner,
            turn="finish",
        )
        for path in (self.second, self.third, self.first):
            b = self.open(path)
            page, opened = inspect(b)
            self.assertEqual(page["total"], 0)
            self.assertFalse(page["records"])
            self.assertEqual(opened, [])
            self.assertFalse(b.reviews.pending(7))
            self.assertEqual(b.rows, a.rows)

    def test_long_receipt_reserves_every_slot_for_local_work(self):
        a = self.open(self.first)
        self.write(a, *(choice(f"Figure {i}", 6, 7) for i in range(23)))
        self.write(a, *(choice(f"Release note {i}", 7) for i in range(13)))
        b = self.open(self.second)
        result = self.write(b, choice("Independent title", 4, id=7, revision=1))
        (summary,) = result["reviews"]
        receipt = summary["review_id"]
        first = b.record(dict(decisions=[], after_id=7))["records"]
        self.assertEqual([r["id"] for r in first], list(range(8, 20)))
        self.assertEqual(summary["unavailable_example"], first[0])
        self.assertEqual(summary["unavailable_count"], 24)
        self.assertEqual(summary["review_count"], 37)
        self.assertEqual(summary["review"][0]["id"], 32)
        self.assertLessEqual(tool_bytes(result["reviews"]), 4096)

        def pages(board):
            c = Composer(board)
            c.start("review", (7,))
            c.chat_receipts[receipt] = 7
            after = 0
            while True:
                page = board.record(
                    dict(decisions=[], review_id=receipt, after_id=after)
                )
                c.review_list(page, receipt, after=after)
                self.assertLessEqual(tool_bytes(page) + 64, 8192)
                yield page
                if "next_after_id" not in page:
                    return
                self.assertGreater(page["next_after_id"], after)
                after = page["next_after_id"]

        head, tail = pages(b)
        self.assertEqual(head["next_after_id"], 43)
        for page in (head, tail):
            self.assertEqual(page["total"], 37)
            self.assertEqual(page["unavailable_example"], first[0])
            self.assertEqual(page["unavailable_count"], 24)
            self.assertNotIn("Figure", str(page))
        local = [r["id"] for r in head["records"] + tail["records"]]
        self.assertEqual(local, list(range(32, 45)))
        b.record(
            dict(decisions=[dict(id=n, revision=2, review="keep") for n in local]),
            review=(7, receipt),
        )
        (held,) = pages(b)
        self.assertEqual(held["total"], 24)
        self.assertFalse(held["records"])
        self.assertNotIn("live_context", held)
        self.assertNotIn("decision_cursor", held)
        original = list(pages(self.open(self.first)))
        self.assertTrue(all("unavailable_count" not in p for p in original))
        self.assertEqual(
            [r["id"] for p in original for r in p["records"]], list(range(8, 32))
        )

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

    def test_preview_is_scoped_to_one_join_and_has_no_effect_on_work(self):
        n = self.legacy(2, 6, cited=True)
        b = self.b
        c = Composer(b)
        c.use((7,))
        original = deepcopy(b.rows)
        seq = b.seq
        ref = dict(id=n, revision=2)
        query = dict(decisions=[], workspace_repair=ref)
        row = b.selection_rows[n]
        for item in (
            c.context((n,), 128000)[1]["choices"][0],
            c.portable_selection((n,))[0]["choices"][0],
            review_reference(row, b.selection_rows),
            describe(n, row),
        ):
            self.assertEqual(item["workspace_repair"], ref)
            self.assertEqual(item["status"], "unavailable")
            self.assertNotIn("decision", item)
        with chdir(self.second):
            hand = select(dict(thread=b.thread, work=["D09", "D07"]))
            self.assertEqual(hand["handoff"]["work"], ["D07"])
            self.assertIn("Repair dependencies", str(hand["blocked"]))
            self.assertNotIn("Use second score", str(hand))
        with patch.object(
            Board, "record_pages", property(lambda _: self.fail("Unexpected map read"))
        ):
            self.assertEqual(
                b.record(query),
                dict(**ref, status="preview", keep=[2], connect=[3], disconnect=[6]),
            )
        self.assertEqual(b.workspace_paths.repairable, {n})
        for other in (5, 6, 7, n + 1):
            self.assertNotIn("workspace_repair", b.selection_rows[other])
        for root in (self.first, self.third):
            with self.assertRaisesRegex(ValueError, "No workspace repair"):
                self.open(root).record(query)
        for invalid in (
            dict(query, decisions=[choice("Hidden write")]),
            dict(query, after_id=0),
            dict(query, workspace_repair=dict(ref, keep=[7])),
            dict(query, workspace_repair=dict(ref, revision=True)),
            dict(query, workspace_repair=dict(ref, id=0)),
            dict(query, workspace_repair=None),
        ):
            with self.assertRaisesRegex(ValueError, "workspace_repair"):
                b.record(invalid)
        after = self.open(self.second)
        self.assertEqual(Composer(after).work, (7,))
        self.assertEqual((after.seq, after.rows), (seq, original))

    def test_preview_rereads_the_join_after_another_checkout_repairs_it(self):
        n = self.legacy(6, 9, cited=False)
        query = dict(decisions=[], workspace_repair=dict(id=n, revision=2))
        a = self.open(self.first)
        self.assertEqual(a.record(query)["keep"], [6])
        self.assertEqual(self.b.record(query)["keep"], [9])
        self.write(a, dict(id=n, revision=2, depends_on=[6]))
        with self.assertRaisesRegex(ValueError, "Decision changed"):
            self.b.record(query)
        self.assertFalse(self.b.workspace_paths.repairable)

    def open_map(self):
        ui = Panel(Mock())
        ui.bridge = bridge = Bridge(self.home, ui)
        bridge.native = bridge.experimental = True
        bridge.cwd = self.second
        bridge.select(self.thread)
        ui.composer.use([7])
        ui.command("")
        return ui

    def long_paths(self, length):
        join = self.legacy(6, 9, cited=False)
        b = self.b
        base = b.rows[7]
        first = b.high_id + 1
        with b.write() as db:
            for start, parent in ((first, join + 1), (first + length, 7)):
                for n in range(start, start + length):
                    value = dict(
                        base["value"], decision=f"Dependent {n}", depends_on=[parent]
                    )
                    b.append(db, dict(base, id=n, value=value))
                    parent = n
        return first + length - 1, first + 2 * length - 1

    def test_blockers_and_changed_inputs_share_the_same_decision_cursor(self):
        with chdir(self.second):
            plan = dict(thread=self.thread, work=["D07"])
            change_result(plan, select(plan)["handoff"], "Superseded interpretation")
        self.attach(self.second, "Replacement score")
        c = Composer(self.b)
        c.use([8, 7])
        for window in (8192, 32000, 128000):
            data = c.project(str(window), window)["context"]
            self.assertLessEqual(projected_bytes(data), max(1024, window // 12))
            entries = [data]
            while cursor := entries[-1].get("decision_cursor"):
                entries.append(
                    self.b.record(
                        dict(decisions=[], decision_cursor=cursor),
                        context_pages=c.native_pages,
                    )
                )
            self.assertEqual(
                [r for p in entries for r in p.get("work_blockers", ())],
                [dict(id="D08", by=["D05"])],
            )
            self.assertEqual(
                [r for p in entries for r in p.get("result_changes", ())],
                [dict(id="D07", by=["D03"])],
            )
            self.assertNotIn("First checkout score", str(entries))
            self.assertNotIn("Superseded interpretation", str(entries))
            self.assertNotIn("review_cursor", data)

    def test_each_blocked_endpoint_lists_real_causes_and_keeps_explicit_holds(self):
        tip, ready = self.long_paths(120)
        labels = [f"D{tip}", f"D{ready}"]
        plan = dict(thread=self.thread, work=labels)
        with chdir(self.second):
            result = select(plan)
            (block,) = result["blocked"]
            self.assertEqual(block["id"], labels[0])
            self.assertEqual([i["id"] for i in block["by"]], ["D10", "D05"])
            self.assertIn("Repair dependencies", block["by"][0]["reason"])
            self.assertLess(tool_bytes(block), 512)
            self.assertEqual(result["handoff"], select(plan, labels[1])["handoff"])
            self.assertNotIn("First checkout score", str(result))
            self.assertNotIn("Combined", str(result))
            self.assertIsNone(select(plan, labels[0])["handoff"])
            hold = {f"D{tip-1}": PAUSED, "D11": WAITING}
            paused = select(dict(plan, holds=hold))
            self.assertEqual(paused["handoff"], result["handoff"])
            items = paused["blocked"][0]["by"]
            self.assertEqual(items[:2], [dict(id=k, **v) for k, v in hold.items()])
            self.assertEqual(items[2:], block["by"])
            self.assertEqual(check(plan, result["handoff"])["status"], "current")
            self.assertEqual(
                check(dict(plan, holds={labels[1]: PAUSED}), result["handoff"])[
                    "status"
                ],
                "blocked",
            )
        before = self.b.rows[10]
        self.write(self.b, dict(id=10, revision=2, depends_on=[9]))
        self.assertEqual(self.b.rows[10]["revision"], before["revision"] + 1)
        with chdir(self.second):
            after = select(plan)
            self.assertEqual(after["handoff"], result["handoff"])
            # Repairing the join opens real reviews. These are independent
            # pending decisions, even when one review owns all of them.
            self.assertEqual(len(after["blocked"][0]["by"]), 121)
            self.assertNotIn("Repair dependencies", str(after["blocked"]))

    def test_review_path_skips_a_temporary_hold_and_keeps_the_original_receipt(self):
        a = self.open(self.first)
        self.write(a, choice("A second chart", 4))
        a.correct(a.rows[4], "Try a new layout")
        self.assertEqual(set(a.path_review(4, 6).nodes), {4, 5, 6})
        b = self.open(self.second)
        self.assertIsNone(b.path_review(4, 6))
        path = b.path_review(4, 7)
        self.assertEqual(path.nodes, (7, 4))
        self.assertEqual(path.outside, 1)
        args = dict(turn="here", review=(4, path.receipt), review_path=path)
        records = b.record(dict(decisions=[], review_id=path.receipt), **args)
        self.assertEqual([r["id"] for r in records["records"]], [4, 7])
        with self.assertRaisesRegex(ValueError, "review path"):
            b.record(dict(decisions=[dict(id=6, revision=2, review="keep")]), **args)
        self.assertEqual(self.open(self.first).rows, a.rows)

    def test_confirmed_report_only_offers_the_path_in_its_own_checkout(self):
        a = self.open(self.first)
        a.correct(a.rows[4], "Use a new layout")
        self.write(a, *(dict(id=n, revision=2, review="keep") for n in (6, 7)))
        path = a.path_review(4, 6)
        self.assertTrue(path.read_only_tip)
        self.assertEqual(path.nodes, (5, 4))
        b = self.open(self.second)
        self.assertEqual(list(b.path_reviews(6)), [])
        self.assertEqual(b.path_review(4, 7).nodes, (4,))
        self.assertEqual(b.path_review(4, 7).outside, 0)
        self.assertEqual(self.open(self.first).path_review(4, 6), path)

    def test_distinct_review_and_correction_survive_inherited_directory_holds(self):
        a = self.open(self.first)
        a.correct(a.rows[6], "Use a new legend")
        plan = dict(thread=self.thread, work=["D08", "D07"])
        with chdir(self.second):
            result = select(plan)
            self.assertEqual(result["handoff"]["work"], ["D07"])
            (block,) = result["blocked"]
            self.assertEqual([x["id"] for x in block["by"]], ["D08", "D06", "D05"])
            self.assertNotIn("Use a new legend", str(result))
            self.assertNotIn("First checkout score", str(result))

    def test_blocker_stays_near_the_tip_in_both_modes_and_preserves_every_page(self):
        tip, ready = self.long_paths(140)
        b = self.b
        c = Composer(b)
        c.use([tip, ready])
        original = deepcopy(b.rows)
        selected = set(b.rows) - {8}
        for window in (8192, 128000, None):
            with self.subTest(window=window):
                c = Composer(self.open(self.second))
                if window:
                    packet = c.project("inspect", window)["context"]
                    pages = c.native_pages
                else:
                    packet, pages = c.portable_selection([tip, ready])
                self.assertLessEqual(
                    projected_bytes(packet), max(1024, (window or 32000) // 12)
                )
                self.assertEqual(packet["work"], [f"D{tip}", f"D{ready}"])
                self.assertNotIn("review_cursor", packet)
                cursor = packet.get("decision_cursor")
                records = [
                    r for r in packet["choices"] if r.get("status") != "read_details"
                ]
                pages_read = 0
                while cursor:
                    if pages_read or window != 8192:
                        self.assertIn("workspace_repair", str(records))
                    page = c.board.record(
                        dict(decisions=[], decision_cursor=cursor), context_pages=pages
                    )
                    self.assertLessEqual(tool_bytes(page), 8192)
                    records.extend(page["choices"])
                    cursor = page.get("decision_cursor")
                    pages_read += 1
                self.assertGreater(pages_read, 10)
                self.assertCountEqual([int(r["id"][1:]) for r in records], selected)
                self.assertEqual(
                    [r["workspace_repair"] for r in records if "workspace_repair" in r],
                    [dict(id=10, revision=2)],
                )
                self.assertEqual(
                    [r["id"] for r in records if r.get("workspace_source")], ["D05"]
                )
                self.assertNotIn("Combined", str(records))
                self.assertNotIn("Labels", str(records))
                self.assertEqual(c.board.rows, original)
                self.assertEqual(c.work, (tip, ready))

    def test_blocker_jump_restores_preview_and_rechecks_a_stale_target(self):
        tip, ready = self.long_paths(40)
        ui = self.open_map()
        v = ui.project
        v.select(tip)
        v.picks = {ready: None}
        before = ui.board.seq

        def target():
            ui.key(ENTER)
            picker = v.menu.picker
            picker.index = next(
                i for i, row in enumerate(picker.rows) if row[1] == "Go to D10"
            )

        target()
        ui.key(ENTER)
        self.assertEqual(v.number, 10)
        self.assertFalse(v.picks)
        v.act("return")
        self.assertEqual(v.prompt_selection(), (tip, ready))
        self.assertEqual(ui.composer.work, (7,))
        self.assertEqual(ui.board.seq, before)
        target()
        self.write(self.b, dict(id=10, revision=2, depends_on=[9]))
        ui.key(ENTER)
        self.assertIn("Inputs changed", ui.message)
        self.assertEqual(v.number, tip)
        self.assertEqual(v.prompt_selection(), (tip, ready))
        self.assertEqual(ui.board.seq, self.b.seq)

    def test_overlapping_exports_show_which_inputs_each_one_needs(self):
        first = self.open(self.first)
        self.write(first, choice("Second scale", 3, uses_results=[3]))
        self.write(first, choice("Left figure", 5), choice("Right figure", 9))
        self.write(first, choice("Print version", 10, 9, links=[7]))
        note = Composer(first).parts.add(12, first.rows[12], "Private note")
        b = self.open(self.third)
        c = Composer(b)
        c.use([10, 11, 12, note, 7])
        expected = [
            dict(id="D10", by=["D05"]),
            dict(id="D11", by=["D09"]),
            dict(id="D12", by=["D09", "D05"]),
            dict(id="C01", by=["D09", "D05"]),
        ]
        for packet in (
            c.project("start", 128000)["context"],
            c.portable_selection(c.work)[0],
        ):
            self.assertEqual(packet["work_blockers"], expected)
            self.assertNotIn("decision_cursor", packet)
            self.assertNotIn("review_cursor", packet)
            self.assertNotIn("Private note", str(packet))
            self.assertNotIn("First checkout score", str(packet))
            self.assertNotIn("Second scale", str(packet))
        c.start("portable")
        self.assertEqual(c.read_work()["decision_context"]["work_blockers"], expected)
        for root in (self.second, self.third):
            other = Composer(self.open(root))
            self.assertEqual(other.work, c.work)
            self.assertEqual(
                other.project("resume", 128000)["context"]["work_blockers"], expected
            )
            restored = other.portable_selection([7])[0]
            self.assertNotIn("work_blockers", restored)
        home = Composer(self.open(self.first)).project("original", 128000)["context"]
        self.assertNotIn("work_blockers", home)
        self.assertIn("Private note", str(home))
        self.assertIn("First checkout score", str(home))

    def test_preview_and_jump_can_follow_the_other_blocking_path(self):
        a = self.open(self.first)
        self.write(
            a,
            choice("Adjust axes", 3, uses_results=[3]),
            choice("Set units", 3, uses_results=[3]),
        )
        self.write(a, choice("Chart legend", 5, 10, 9))
        ui = self.open_map()
        view = ui.project
        view.select(11)
        view.picks = {7: None}
        previous = ui.board.seq
        display = "\n".join(view.render(46, 180))
        self.assertIn("Blocked by D05 D09 D10", display)
        self.assertNotIn("Chart legend", display)
        ui.key(ENTER)

        def choose(text):
            picker = view.menu.picker
            picker.index = next(
                i for i, row in enumerate(picker.rows) if row[1] == text
            )
            ui.key(ENTER)

        choose("Other blockers")
        choose("Go to D10")
        self.assertEqual(view.number, 10)
        view.act("return")
        self.assertEqual(view.prompt_selection(), (11, 7))
        self.assertEqual(ui.composer.work, (7,))
        self.assertEqual(ui.board.seq, previous)

    def test_small_windows_keep_cited_work_and_review_pages_separate(self):
        self.write(self.b, choice("Local report", 3, uses_results=[3]))
        first = self.open(self.first)
        self.write(first, *(choice(f"Unavailable figure {i}", 5) for i in range(5)))
        self.write(first, choice("Local scale review", 7))
        first.correct(first.rows[7], "Use a new label")
        b = self.open(self.second)
        c = Composer(b)
        c.use([10, 11, 12, 13, 14, 9, 15])
        for size in (8192, 18000, 32000, 128000):
            packet = Composer(b)
            data = packet.project(f"window-{size}", size)["context"]
            self.assertLessEqual(projected_bytes(data), max(1024, size // 12))
            review = b.record(
                dict(decisions=[], review_cursor=data["review_cursor"]),
                context_pages=packet.native_pages,
            )
            self.assertEqual([r["id"] for r in review["pending"]], ["D15"])
            self.assertNotIn("work_blockers", review)
            routes = list(data.get("work_blockers", ()))
            results = list(data.get("agent_results", ()))
            cursor = data.get("decision_cursor")
            while cursor:
                page = b.record(
                    dict(decisions=[], decision_cursor=cursor),
                    context_pages=packet.native_pages,
                )
                self.assertNotIn("pending", page)
                self.assertNotIn("Unavailable figure", str(page))
                routes.extend(page.get("work_blockers", ()))
                results.extend(page.get("agent_results", ()))
                cursor = page.get("decision_cursor")
            self.assertEqual([z["text"] for z in results], ["Second checkout score"])
            self.assertEqual(
                routes, [dict(id=f"D{n}", by=["D05"]) for n in range(10, 15)]
            )
            if size >= 18000:
                self.assertEqual(data.get("agent_results"), results)

    def test_wide_blocker_routes_page_without_granting_evidence_or_a_review(self):
        a = self.open(self.first)
        # One export with enough distinct citations to span several complete pages.
        refs = range(9, 1351)
        tip = refs.stop
        with a.write() as db:
            original = a.rows[5]
            for n in refs:
                a.append(
                    db,
                    dict(
                        original,
                        id=n,
                        value=dict(original["value"], decision=f"Hidden label {n}"),
                    ),
                )
            template = a.rows[6]
            a.append(
                db,
                dict(
                    template,
                    id=tip,
                    value=dict(template["value"], depends_on=list(refs)),
                ),
            )
        b = self.open(self.second)
        c = Composer(b)
        c.use([tip, 7])
        for mode in ("native", "portable"):
            if mode == "native":
                data = c.project("read", 8192)["context"]
                pages = c.native_pages
            else:
                data, pages = c.portable_selection(c.work)
            self.assertLessEqual(
                projected_bytes(data), 1024 if mode == "native" else 32000 // 12
            )
            self.assertNotIn("review_cursor", data)
            shown = list(data.get("work_blockers", ()))
            cursor = data["decision_cursor"]
            queries = 0
            received = {}
            while cursor and sum(len(row["by"]) for row in shown) < len(refs):
                page = b.record(
                    dict(decisions=[], decision_cursor=cursor), context_pages=pages
                )
                self.assertLessEqual(tool_bytes(page), 8192)
                self.assertNotIn("First checkout score", str(page))
                self.assertNotIn("Hidden label", str(page))
                received.update(agent_results.received(page))
                shown.extend(page["work_blockers"])
                cursor = page.get("decision_cursor")
                queries += 1
            self.assertGreater(queries, 1)
            self.assertTrue(
                all(r["id"] == f"D{tip}" and r["total"] == len(refs) for r in shown)
            )
            self.assertEqual(
                [s for row in shown for s in row["by"]], [f"D{n:02}" for n in refs]
            )
            # A page may also include D07's own local report. Blocker
            # IDs alone must not authorize citations to any other result.
            (receipt,) = (p for p in pages if p.field == "decision_cursor")
            self.assertEqual(receipt.read_results, received)
            self.assertLessEqual(set(received), {3})
        origin = data["decision_cursor"]
        self.write(a, choice("Another figure", 7))
        with self.assertRaisesRegex(ValueError, "changed"):
            b.record(dict(decisions=[], decision_cursor=origin), context_pages=pages)
        self.assertEqual(c.work, (tip, 7))

    def preview(self, ui, n):
        ui.project.select(n)
        ui.key(ENTER)
        picker = ui.project.menu.picker
        picker.index = next(
            i for i, row in enumerate(picker.rows) if row[0] == "repair"
        )
        ui.key(ENTER)
        self.assertIsNotNone(ui.dialog, ui.message)
        return "\n".join(ui.dialog.render(ui, 30, 86))

    def test_connections_explain_the_hold_without_showing_other_checkouts(self):
        from keys import LEFT

        ui = self.open_map()
        v = ui.project
        v.select(6)
        ui.key(ENTER)
        initial = "\n".join(v.render(19, 121))
        self.assertIn("original working directory", initial)
        self.assertNotIn("Edit decision", initial)
        ui.key(LEFT)
        hovered = "\n".join(v.render(19, 121))
        self.assertIn("Unavailable here", hovered)
        for hidden in ("Scale", "Labels", "First checkout score"):
            self.assertNotIn(hidden, initial + hovered)
        ui.key(ESC)
        self.assertEqual(ui.composer.work, (7,))

    def test_map_previews_local_inputs_before_an_explicit_repair(self):
        n = self.legacy(2, 6, cited=True)
        ui = self.open_map()
        b = ui.board
        before = deepcopy(b.rows)
        seq = b.seq
        for other in (6, n + 1):
            ui.project.select(other)
            ui.key(ENTER)
            self.assertNotIn("repair", [r[0] for r in ui.project.menu.picker.rows])
            ui.key(ESC)
        display = self.preview(ui, n)
        for text in ("Keep", "D02", "Connect directly", "D03", "Disconnect", "D06"):
            self.assertIn(text, display)
        for text in ("Labels", "Use second score", "First checkout score"):
            self.assertNotIn(text, display)
        ui.dialog.render(ui, 9, 34)
        ui.key(END)
        with patch.object(
            ui.dialog, "content", side_effect=AssertionError("Rewrapped on scroll")
        ):
            self.assertIn("Esc", ui.dialog.render(ui, 9, 34)[-1])
        ui.key(ESC)
        self.assertIsNone(ui.dialog)
        self.assertEqual((b.seq, b.rows), (seq, before))
        self.preview(ui, n)
        self.write(self.b, choice("Unrelated"))
        ui.key(ENTER)
        self.assertIsNone(ui.dialog, ui.message)
        self.assertIn("dependencies repaired", ui.message)
        self.assertEqual(
            b.rows[n]["value"], dict(before[n]["value"], depends_on=[2, 3])
        )
        self.assertEqual(b.rows[n]["result_refs"], before[n]["result_refs"])
        self.assertEqual(b.reviews.sources, {n + 1: n})
        self.assertEqual(b.rows[6], before[6])
        self.assertEqual(Composer(self.open(self.second)).work, (7,))

    def test_repair_refuses_a_changed_input_even_at_the_same_join_revision(self):
        n = self.legacy(6, 9, cited=False)
        ui = self.open_map()
        self.preview(ui, n)
        self.write(self.b, dict(id=9, revision=1, title="New axis"))
        self.assertEqual(self.b.rows[n]["revision"], 2)
        ui.key(ENTER)
        self.assertIn("Inputs changed", ui.message)
        self.assertEqual(ui.board.seq, self.b.seq)
        self.assertEqual(ui.board.rows[n]["value"]["depends_on"], [6, 9])
        ui.key(ESC)
        self.assertIn("New axis", self.preview(ui, n))
        self.write(self.b, dict(id=9, revision=2, links=[7]))
        ui.key(ENTER)
        self.assertIsNone(ui.dialog, ui.message)
        self.assertEqual(ui.board.rows[n]["value"]["depends_on"], [9])

    def test_sidebar_confirmation_checks_the_user_rule_behind_the_preview(self):
        n = self.legacy(6, 9, cited=False)
        ui = self.open_map()
        ui.project = None
        ui.tree()
        ui.go_to(n)
        ui.focus = True
        ui.key(ENTER)
        self.assertIn("Repair dependencies", ui.dialog.title)
        seq = ui.board.seq
        quote = "Give each participant one vote."
        self.b.record(
            dict(decisions=[], intents=[dict(quote=quote, nodes=[9])]),
            texts=(quote,),
            turn="user-rule",
        )
        self.assertEqual(self.b.seq, seq)
        ui.key(ENTER)
        self.assertIn("Inputs changed", ui.message)
        self.assertEqual(ui.board.seq, seq)
        ui.key(ESC)
        ui.key(ENTER)
        ui.key(ENTER)
        self.assertIsNone(ui.dialog, ui.message)
        self.assertEqual(ui.board.rows[n]["value"]["depends_on"], [9])

    def test_repair_preserves_an_existing_review_of_a_withdrawn_result(self):
        n = self.legacy(2, 6, cited=True)
        self.attach(self.second, None)
        b = self.open(self.second)
        before = b.rows[n]
        self.assertTrue(before["needs_review"])
        receipt = b.reviews.receipt(before)
        ref = dict(id=n, revision=before["revision"])
        plan = b.record(dict(decisions=[], workspace_repair=ref))
        self.assertEqual(plan["connect"], [3])
        b.record(dict(decisions=[dict(**ref, depends_on=[2, 3])]))
        self.assertEqual(b.reviews.receipt(b.rows[n]), receipt)
        self.assertTrue(b.rows[n]["needs_review"])
        self.assertEqual(b.rows[n]["result_refs"], before["result_refs"])
        self.assertEqual(b.review_losses[n], [3])
        self.assertFalse(b.workspace_paths.repairable)

    def test_wide_preview_and_map_have_separate_bounded_cursors(self):
        from record_pages_test import RecordLimits

        n = self.legacy(6, 9, cited=False)
        b = self.b
        kept = list(range(2**61, 2**61 + 900))
        other = [p + 1000 for p in kept]
        with b.write() as db:
            for parent, nodes in ((7, kept), (5, other)):
                for node in nodes:
                    row = b.rows[7]
                    b.append(
                        db,
                        dict(
                            row, id=node, value=dict(row["value"], depends_on=[parent])
                        ),
                    )
            row = b.rows[n]
            b.append(
                db,
                dict(
                    row,
                    revision=3,
                    value=dict(row["value"], depends_on=[9, *other, *kept]),
                ),
            )
        seq = b.seq
        ref = dict(id=n, revision=3)
        query = dict(decisions=[], workspace_repair=ref)
        head = b.record(query)
        record = b.record(dict(decisions=[], after_id=n - 1))["records"][0]
        self.assertNotEqual(head["record_cursor"], record["record_cursor"])
        self.assertEqual(head, b.record(query))
        self.assertEqual(head["status"], "preview")
        limits = RecordLimits()
        limits.b = b
        limits.bounded(head)

        def read(cursor):
            return limits.read(record_cursor=cursor)

        self.assertEqual(
            limits.complete(head, read),
            dict(**ref, keep=[9, *kept], connect=[], disconnect=other),
        )
        self.assertEqual(limits.complete(record, read)["repair_depends_on"], [9, *kept])
        self.assertEqual(b.seq, seq)
        self.write(b, dict(id=n, revision=3, depends_on=[9, *kept]))
        with self.assertRaisesRegex(ValueError, "Record changed"):
            read(head["record_cursor"])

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
