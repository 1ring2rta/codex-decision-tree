"""Exercise the complete accept, select, replace and withdraw cycle offline."""

from copy import deepcopy
from contextlib import chdir
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "plugin"), str(ROOT / "tests")]

from board import Board
import agent_results
from compose import Composer
from context_pages import REPAIR_BYTES, projected_bytes, tool_bytes
from handoff import change_result, check, project, select
from handoff_test import PAUSED, TOOL, choice

SUMMARY = "21 participants, 93.79%."


class Results(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        env = patch.dict(os.environ, CODEX_HOME=str(self.home))
        env.start()
        self.addCleanup(env.stop)
        self.thread = str(uuid4())
        self.board = b = Board(self.home, self.thread, cwd=Path.cwd())
        b.toggle(True)
        b.record(
            dict(
                decisions=[
                    choice("Keep the recorded predictions"),
                    choice("Split by person", 1),
                    choice("Average by participant", 2),
                    choice("Inspect the labels", 2, links=[3]),
                    choice("Summarize the score", 3),
                    choice("Prepare a report", 4, 5),
                ]
            )
        )
        b.record(dict(decisions=[choice("Change the cover")]), origins=[3])
        self.c = Composer(b)
        self.c.use([5])
        self.plan = dict(thread=self.thread, work=["D03", "D04", "D05", "D06"])
        self.example = json.loads((ROOT / "docs/validation/handoff.json").read_text())

    def send(self, node="D03"):
        return select(self.plan, node)["handoff"]

    def summary(self, node="D03", text=SUMMARY):
        return change_result(self.plan, self.send(node), text)

    def cite(self, *choices, work=6, **fields):
        self.c.use([work])
        self.c.project(str(uuid4()), 128000)
        return self.board.record(
            dict(decisions=list(choices), **fields),
            turn="chart",
            texts=("Use a different split.",),
            received_results=self.c.cache.basis.results,
        )

    def test_only_cited_choices_and_their_dependents_reopen(self):
        b = self.board
        self.summary()
        self.cite(
            choice("Center at 93.79%", 5, uses_results=[3]),
            choice("Use vector graphics", 5),
            choice("Use the centered chart for print", 8),
            choice("Cross-reference the plot", 4, links=[8]),
        )
        old = deepcopy(b.rows)
        report = dict(self.plan, work=["D08", "D09", "D10", "D11"])
        packet = select(report, "D08")["handoff"]
        self.assertEqual(packet["choices"][0]["uses_results"], ["D03"])
        self.assertNotIn("result_refs", str(packet))
        self.summary(text=None)
        reopened = Board(self.home, self.thread, cwd=Path.cwd())
        self.assertEqual({n for n in old if reopened.rows[n] != old[n]}, {8, 10})
        self.assertEqual(reopened.reviews.pending(8), [8, 10])
        self.assertEqual(reopened.review_before(8)[0]["value"], old[8]["value"])
        self.assertEqual(check(report, packet)["status"], "blocked")
        self.assertEqual(select(report)["handoff"]["work"], ["D09", "D11"])
        c = Composer(reopened)
        c.use([10, 9])
        data = c.project("after", 128000)["context"]
        self.assertNotIn("93.79%", str(data))
        self.assertIn("Use vector graphics", str(data))
        self.assertEqual(data["choices"][0]["review_from"], "D08")
        evidence = reopened.record(
            dict(decisions=[], review_cursor=data["review_cursor"]),
            context_pages=c.native_pages,
        )
        self.assertIn("Center at 93.79%", str(evidence["pending"]))
        owner = reopened.rows[8]["review_owner"]
        page = reopened.record(dict(decisions=[], review_id=owner))
        self.assertEqual(page["input_change"], dict(changed_results=[3]))
        self.assertEqual([x["id"] for x in page["records"]], [8, 10])
        self.assertNotIn("result_refs", str(page))
        reopened.record(
            dict(
                decisions=[
                    choice("Show the full axis", 5, id=8, revision=2),
                    dict(id=10, revision=2, review="keep"),
                ]
            ),
            turn="fix",
            review=(8, owner),
        )
        self.assertFalse(reopened.reviews.pending(8))
        self.assertNotIn("result_refs", reopened.rows[8])
        self.assertEqual(select(report)["handoff"]["work"], report["work"])

    def test_citations_require_delivered_causal_results_and_roll_back_a_batch(self):
        self.summary()
        self.summary("D04", "Label audit")
        b = self.board
        for item, work in (
            (choice("Related only", 4, links=[3], uses_results=[3]), 6),
            (choice("Different branch", 5, uses_results=[3]), 4),
            (choice("Missing result", 5, uses_results=[2]), 6),
            (choice("Bad field", 5, uses_results=[True]), 6),
            (choice("Same result twice", 5, uses_results=[3, 3]), 6),
            (choice("Self", 2, id=3, revision=1, uses_results=[3]), 6),
            (choice("Cycle", 5, id=2, revision=1, uses_results=[3]), 6),
        ):
            with self.subTest(item=item), self.assertRaises(ValueError):
                self.cite(choice("Cover"), item, work=work)
            self.assertEqual(b.seq, 7)
        with self.assertRaisesRegex(ValueError, "received"):
            b.record(dict(decisions=[choice("Guess", 5, uses_results=[3])]))
        with self.assertRaisesRegex(ValueError, "current"):
            self.cite(
                choice("Cover"),
                choice("Plot", 5, uses_results=[3]),
                intents=[dict(quote="Use a different split.", nodes=[1])],
            )
        b.refresh()
        self.assertEqual(b.seq, 7)
        self.assertFalse(b.intents)
        self.assertIn(SUMMARY, str(self.send()))

    def test_reissue_does_not_clear_pending_review_and_rebinding_tracks_new_version(
        self,
    ):
        b = self.board
        self.summary()
        original = choice("Use a narrow axis", 5, uses_results=[3])
        self.cite(original)
        self.summary(text=None)
        b.refresh()
        first = b.rows[8]
        self.summary()
        b.refresh()
        self.assertEqual(b.rows[8]["review_owner"], first["review_owner"])
        self.assertGreater(b.rows[8]["revision"], first["revision"])
        with self.assertRaisesRegex(ValueError, "Stale"):
            b.record(
                dict(decisions=[dict(id=8, revision=first["revision"], review="keep")])
            )
        self.cite(dict(original, id=8, revision=b.rows[8]["revision"]))
        self.assertFalse(b.reviews.pending(8))
        self.summary(text="A different score")
        b.refresh()
        self.assertEqual(b.reviews.pending(8), [8])

    def test_replaced_upstream_result_reopens_indirect_consumers(self):
        self.summary()
        self.summary("D05", "A report based on the participant average.")
        self.summary("D04", "Label audit")
        self.cite(
            choice("Plot from report", 6, uses_results=[5]),
            choice("Caption from audit", 6, uses_results=[4]),
        )
        self.summary(text="Recalculated.")
        self.board.refresh()
        self.assertEqual(self.board.reviews.pending(8), [8])
        self.assertFalse(self.board.rows[9].get("needs_review"))

    def test_keep_drops_only_missing_citations(self):
        self.summary()
        self.summary("D04", "Label audit")
        self.cite(choice("Use a common color", 6, uses_results=[3, 4]))
        self.summary(text=None)
        b = self.board
        b.refresh()
        b.record(dict(decisions=[dict(id=8, revision=2, review="keep")]))
        self.assertEqual(
            b.record(dict(decisions=[], after_id=7))["records"][0]["uses_results"], [4]
        )
        self.summary("D04", None)
        b.refresh()
        self.assertEqual(b.reviews.pending(8), [8])
        b.change(b.rows[8], needs_review=False)
        self.assertNotIn("result_refs", b.rows[8])
        self.summary()
        b.refresh()
        self.assertFalse(b.reviews.pending(8))

    def test_many_consumers_keep_all_reviews_but_bound_the_write_receipt(self):
        self.summary()
        for batch in range(3):
            self.cite(
                *(
                    choice(f"Axis {index + 32 * batch}", 5, uses_results=[3])
                    for index in range(32)
                )
            )
        rule = "Compare only independent participants."
        data = self.board.record(
            dict(decisions=[], intents=[dict(quote=rule, nodes=[1])]),
            turn="user",
            texts=(rule,),
        )
        self.assertEqual(len(data["reviews"]) + data["omitted_review_count"], 96)
        self.assertLessEqual(tool_bytes(data["reviews"]), REPAIR_BYTES)
        for n in range(8, 104):
            self.assertEqual(self.board.reviews.pending(n), [n])

    def test_changed_user_rule_reopens_citations_in_the_original_workspace(self):
        self.summary()
        self.cite(choice("Scale", 5, uses_results=[3]), choice("Font", 5))
        other = Board(self.home, self.thread, cwd=self.home)
        other.record(
            dict(
                decisions=[
                    dict(id=8, revision=1, title="Scale choice", key=True, links=[4])
                ]
            )
        )
        self.assertFalse(other.reviews.pending(8))
        self.assertNotIn(SUMMARY, str(Composer(other).context([8], 128000)))
        quote = "Use a different split."
        call = other.record(
            dict(decisions=[], intents=[dict(quote=quote, nodes=[2])]),
            turn="rule",
            texts=(quote,),
        )
        self.assertNotIn("reviews", call)
        self.assertFalse(other.rows[9].get("needs_review"))
        self.assertEqual(other.rows[8]["value"]["links"], [4])
        self.assertFalse(other.reviews.pending(8))
        self.c.project("back", 128000)
        self.assertEqual(self.board.reviews.pending(8), [8])
        self.assertFalse(self.board.rows[9].get("needs_review"))

    def test_rewiring_cannot_make_a_citation_follow_a_navigation_link(self):
        self.summary()
        self.cite(choice("Plot", 5, uses_results=[3]))
        b = self.board
        b.record(dict(decisions=[dict(id=5, revision=1, depends_on=[4], links=[3])]))
        # The changed dependency already owns the review. The lost
        # citation stays visible on the consumer without a second receipt.
        self.assertEqual(b.reviews.sources, {6: 5, 8: 5})
        self.assertEqual(b.review_losses, {8: [3]})
        self.assertNotIn(SUMMARY, str(self.c.context([8], 128000)))
        self.assertFalse(b.rows[5].get("needs_review"))

    def test_withdrawal_during_another_review_reopens_settled_children_in_place(self):
        self.summary()
        self.cite(choice("Scale", 6, uses_results=[3]), choice("Report", 8))
        b = self.board
        b.record(
            dict(decisions=[choice("Audit by person", 2, id=4, revision=1)]),
            turn="audit",
        )
        owner = b.rows[4]["review_span"][0]
        b.record(dict(decisions=[dict(id=9, revision=2, review="keep")]))
        self.assertEqual(b.reviews.pending(4), [6, 8])
        self.summary(text=None)
        b.refresh()
        self.assertEqual(b.reviews.pending(4), [6, 8, 9])
        self.assertEqual(b.rows[9]["review_owner"], owner)
        self.assertEqual(b.rows[9]["revision"], 4)
        self.assertEqual(b.rows[6]["revision"], 2)
        self.assertEqual(b.rows[8]["revision"], 3)
        b.record(dict(decisions=[dict(id=9, revision=4, review="keep")]))
        self.assertEqual(b.reviews.pending(4), [6, 8])

    def test_cycle_join_and_uncited_matching_text(self):
        self.summary()
        self.cite(
            choice("Axis for 93.79%", 3, 9, uses_results=[3]),
            choice("Tick marks", 8),
            choice("Legend for 93.79%", 5, uses_results=[3]),
            choice("Unrelated 93.79% threshold", 5, links=[8]),
            choice("Compose", 8, 10),
        )
        self.summary(text=None)
        b = self.board
        b.refresh()
        self.assertEqual(b.reviews.at_source, {8, 10})
        self.assertEqual(b.reviews.sources, {9: 8, 12: 8})
        self.assertEqual([b.rows[n]["revision"] for n in range(8, 13)], [2, 2, 2, 1, 2])
        self.assertEqual(b.rows[11]["value"]["links"], [8])

    def test_clearing_or_rewriting_a_citation_does_not_bind_a_future_result(self):
        self.summary()
        original = choice("Scale", 5, uses_results=[3])
        self.cite(
            original,
            choice("Legend", 5, uses_results=[3]),
            choice("Plot", 5, uses_results=[3]),
        )
        b = self.board
        before = self.c.decision_index().path_versions
        self.cite(
            dict(original, uses_results=[], id=8, revision=1),
            choice("Independent legend", 5, id=9, revision=1),
        )
        self.assertEqual(b.citing, {10})
        self.assertNotEqual(self.c.decision_index().path_versions[8], before[8])
        self.assertEqual(self.c.decision_index().path_versions[10], before[10])
        b.correct(b.rows[10], "Fixed axis")
        self.assertFalse(b.citing)
        self.summary(text="Updated")
        b.refresh()
        self.assertFalse(b.reviews.at_source)
        self.assertEqual(b.rows[10]["correction"], "Fixed axis")

    def test_fork_clear_and_undo_isolate_citations(self):
        self.summary()
        self.cite(choice("Plot", 5, uses_results=[3]))
        b = self.board
        child = str(uuid4())
        b.copy_to(child)
        b.clear(b.seq)
        self.assertFalse(b.citing)
        b.undo_clear()
        self.assertEqual(b.citing, {8})
        self.summary(text=None)
        b.refresh()
        self.assertEqual(b.reviews.pending(8), [8])
        fork = Board(self.home, child, cwd=Path.cwd())
        self.assertEqual(fork.citing, {8})
        self.assertIn(SUMMARY, str(Composer(fork).context([8], 128000)[1]))

    def test_failed_edit_cannot_restore_a_result_withdrawn_during_delivery(self):
        self.summary()
        self.cite(choice("Scale", 5, uses_results=[3]), choice("Report", 8))
        b = self.board
        before = b.correct(b.rows[8], "Use a fixed axis")
        self.summary(text=None)
        b.rollback(before)
        self.assertEqual(b.reviews.pending(8), [8, 9])
        self.assertEqual(b.rows[8]["value"]["decision"], "Scale")
        self.assertNotIn("Scale", str(Composer(b).context([9], 128000)[1]))

    def test_another_checkout_suspends_only_consumers_and_keeps_original_receipts(self):
        self.summary()
        self.cite(
            choice("Measured 93.79%", 5, uses_results=[3]),
            choice("Independent caption", 5, links=[8]),
            choice("Publish measured figure", 8),
        )
        b = self.board
        self.save_reply(10, "measured")
        baseline = deepcopy(b.rows)
        selected = self.c.context([10, 9], 128000)[1]
        plan = dict(self.plan, work=["D08", "D09", "D10"])
        other = self.home / "second"
        other.mkdir()
        with chdir(other):
            temp = Board(self.home, self.thread, cwd=other)
            c = Composer(temp)
            c.use([10, 9])
            self.assertIsNone(select(plan, "D08")["handoff"])
            self.assertEqual(select(plan)["handoff"]["work"], ["D09"])
            self.summary(text="A new number for another population.")
            projection = c.project("other", 128000, 1)
            data = projection["context"]
            self.assertEqual(projection["omit"], ["measured"])
            self.assertEqual(data["work"], ["D10", "D09"])
            self.assertEqual(
                data["choices"][0],
                dict(
                    id="D10", revision=1, status="unavailable", reason="other_workspace"
                ),
            )
            self.assertEqual(data["choices"][1]["decision"], "Independent caption")
            self.assertIn("another population", str(data))
            self.assertNotIn("93.79%", str(data))
            self.assertNotIn("review_cursor", data)
            self.assertEqual(temp.rows, baseline)
            self.assertFalse(temp.reviews.pending(8))
            self.assertNotIn("93.79%", str(temp.record(dict(decisions=[], after_id=7))))
            self.assertNotIn(10, c.reply_scope([10, 9])[0])
            self.assertIn(9, c.reply_scope([10, 9])[0])
            with self.assertRaises(ValueError):
                temp.record(dict(decisions=[dict(id=8, revision=1, review="keep")]))
        original = Board(self.home, self.thread, cwd=Path.cwd())
        self.assertEqual(original.rows, baseline)
        self.assertEqual(original.selection_rows, baseline)
        self.assertEqual(Composer(original).context([10, 9], 128000)[1], selected)
        self.assertEqual(select(plan)["handoff"]["work"], plan["work"])

    def test_held_work_cannot_be_overwritten_from_a_different_directory(self):
        self.summary()
        self.cite(
            choice("Scale", 5, uses_results=[3]),
            choice("Caption", 8),
            choice("Layout", 9),
        )
        here = self.board
        other = self.home / "checkout"
        other.mkdir()
        with chdir(other):
            self.summary(text="Another population")
            b = Board(self.home, self.thread, cwd=other)
            received = agent_results.received(Composer(b).portable_selection([3])[0])
            self.assertIn(3, received)
            seq = b.seq
            for edit in (
                choice("Scale", 5, id=8, revision=1, uses_results=[3]),
                choice("Scale", 5, id=8, revision=1, uses_results=[]),
                choice("New caption", 8, id=9, revision=1),
                dict(id=10, revision=1, depends_on=[4]),
            ):
                with self.subTest(edit=edit), self.assertRaisesRegex(
                    ValueError, "original working directory"
                ):
                    b.record(
                        dict(decisions=[choice("Another decision"), edit]),
                        turn="wrong-checkout",
                        received_results=received,
                    )
            for n in (8, 9, 10):
                with self.assertRaisesRegex(ValueError, "working directory"):
                    b.correct(b.rows[n], "Another value")
                with self.assertRaisesRegex(ValueError, "working directory"):
                    b.change(
                        b.rows[n], aligned=True, processed=True, needs_review=False
                    )
            self.assertEqual(Board(self.home, self.thread, cwd=other).seq, seq)
            b.record(dict(decisions=[dict(id=9, revision=1, links=[4])]))
            b.change(b.rows[8], key_override=True)
            b.record(dict(decisions=[choice("Unrelated work", 4)]))
            self.assertEqual(b.selection_rows[10]["result_hold"], "other_workspace")
            self.assertFalse(b.selection_rows[11].get("result_hold"))
        here.refresh()
        self.assertEqual(here.rows[9]["value"]["links"], [4])
        self.assertEqual(
            here.rows[8]["result_refs"]["sources"]["3"],
            agent_results.identity(here.results[3]),
        )
        self.assertFalse(here.reviews.pending(8))
        self.assertEqual(here.selection_rows, here.rows)
        here.correct(here.rows[8], "A local correction")
        self.assertEqual(here.reviews.pending(8), [9, 10])
        b.refresh()
        self.assertFalse(b.selection_rows[9].get("result_hold"))

    def test_lost_result_from_old_client_hidden_on_read_and_repaired_once(self):
        self.summary()
        self.cite(choice("Scale at 93.79%", 5, uses_results=[3]), choice("Chart", 8))
        b = self.board
        self.c.use([9])
        before = b.seq
        with b.write() as db:
            # A pre-citation client withdraws the result without review events.
            agent_results.append(db, b.cutoff, b.files.workspace, 3, None)
        self.assertEqual(b.seq, before)
        readonly = Board(self.home, self.thread, cwd=Path.cwd(), read_only="Preview")
        for candidate in (readonly, b, Board(self.home, self.thread, cwd=self.home)):
            data = Composer(candidate).context([9], 128000)[1]
            self.assertNotIn("93.79%", str(data))
            self.assertEqual(data["choices"][0]["status"], "unavailable")
        readonly.prepare_results()
        self.assertEqual(readonly.seq, before)
        self.assertIsNone(select(dict(self.plan, work=["D09"]))["handoff"])
        moved = Board(self.home, self.thread, cwd=self.home)
        Composer(moved).project("other", 128000)
        self.assertEqual(moved.seq, before)
        self.assertNotIn("93.79%", str(self.c.project("resume", 128000)))
        self.assertEqual(b.seq, before + 2)
        self.assertEqual(b.reviews.pending(8), [8, 9])
        self.c.project("repeat", 128000)
        self.assertEqual(b.seq, before + 2)
        self.assertNotIn("result_hold", str(b.rows))

    def test_contended_legacy_repair_keeps_stale_content_out_until_retry(self):
        self.summary()
        self.cite(choice("Stale detail", 5, uses_results=[3]))
        b = self.board
        with b.write() as db:
            agent_results.append(db, b.cutoff, b.files.workspace, 3, None)
        self.c.use([8])
        with sqlite3.connect(b.db) as other:
            other.execute("BEGIN IMMEDIATE")
            data = self.c.project("busy", 128000)["context"]
            self.assertEqual(data["choices"][0]["status"], "unavailable")
            self.assertNotIn("Stale detail", str(data))
        data = self.c.project("retry", 128000)["context"]
        self.assertEqual(data["choices"][0]["status"], "needs_review")
        self.assertIn("review_cursor", data)

    def test_directory_hold_keeps_omitted_cards_and_material_off_later_pages(self):
        self.summary()
        self.cite(choice("Value from measurement", 5, uses_results=[3]))
        b = self.board
        ref = self.c.parts.add(8, b.rows[8], "Kept local to the plot")
        for i in range(28):
            n = 9 + i
            b.record(
                dict(decisions=[choice(f"{n} Downstream detail " + "x" * 160, n - 1)])
            )
        other = Board(self.home, self.thread, cwd=self.home)
        c = Composer(other)
        c.use([36, ref])
        data = c.project("page", 8192)["context"]
        self.assertNotIn("review_cursor", data)
        self.assertNotIn("Kept local", str(data))
        cursor = data["decision_cursor"]
        choices = data["choices"][:]
        while cursor:
            page = other.record(
                dict(decisions=[], decision_cursor=cursor), context_pages=c.native_pages
            )
            choices.extend(page["choices"])
            cursor = page.get("decision_cursor")
        self.assertEqual(
            len([r for r in choices if r.get("reason") == "other_workspace"]), 29
        )
        self.assertNotIn("Downstream detail", str(choices))
        self.assertNotIn("Value from measurement", str(choices))

    def save_reply(self, node, turn):
        c = self.c
        c.use([node])
        c.project(turn, 128000)
        c.reply = "Answer on " + turn
        c.finish(turn, True)

    def test_conclusion_follows_dependency_only_and_updates_cached_projection(self):
        c, b = self.c, self.board
        c.parts.add(3, b.rows[3], "Personal note")
        before = c.project("next", 128000)
        self.assertNotIn("agent_results", before["context"])
        old = c.decision_index().path_versions
        seq, old_intents = b.seq, b.intent_version
        self.assertEqual(self.summary(), {"status": "attached", "work": ["D03"]})
        after = c.project("next", 128000)["context"]
        self.assertEqual((seq, old_intents), (b.seq, b.intent_version))
        self.assertEqual(c.work, (5,))
        self.assertEqual(after["choices"], before["context"]["choices"])
        self.assertNotIn("user_intent", after)
        self.assertNotIn("Personal note", str(after))
        (item,) = after["agent_results"]
        self.assertEqual((item["node"], item["text"]), ("D03", SUMMARY))
        self.assertEqual(self.send("D06")["agent_results"], [item])
        new = c.decision_index().path_versions
        self.assertEqual({n for n in old if old[n] != new[n]}, {3, 5, 6})
        for n in (1, 2, 4, 7):
            self.assertNotIn(SUMMARY, str(c.context([n], 128000)[1]))
        self.assertEqual(c.context([3, 5, 6], 128000)[1]["agent_results"], [item])
        self.assertNotIn("agent_results", self.send("D04"))

    def test_replace_invalidates_prior_replies_and_only_dependent_results(self):
        c = self.c
        self.summary()
        self.summary("D05", "Comparison using the first score.")
        self.summary("D04", "Checked activity IDs.")
        self.save_reply(4, "labels")
        self.save_reply(5, "analysis")
        before = self.send("D06")
        self.assertEqual(len(before["agent_results"]), 3)
        self.summary(text="Corrected score.")
        self.assertEqual(check(self.plan, before)["status"], "changed")
        c.use([6])
        result = c.project("changed", 128000, 1)
        self.assertEqual(result["omit"], ["analysis"])
        self.assertIn("Answer on labels", str(result["recalled"]))
        self.assertNotIn(SUMMARY, str(result))
        self.assertEqual(
            {r["text"] for r in result["context"]["agent_results"]},
            {"Checked activity IDs.", "Corrected score."},
        )

    def test_late_acceptance_never_relabels_an_inflight_reply(self):
        c = self.c
        c.project("earlier", 128000)
        self.summary()
        c.reply = "I have not seen the answer."
        c.finish("earlier", True)
        after = c.project("later", 128000, 1)
        self.assertEqual(after["omit"], ["earlier"])
        self.assertIn(SUMMARY, str(after["context"]))

    def test_withdrawal_is_local_and_does_not_reopen_older_assignments(self):
        self.save_reply(5, "before")
        early, child, sibling = self.send(), self.send("D05"), self.send("D04")
        self.summary()
        self.save_reply(5, "accepted")
        accepted = self.send()
        self.summary("D05", "Interpret the old score.")
        self.summary(text=None)
        for packet in (early, child, accepted):
            self.assertEqual(check(self.plan, packet)["status"], "changed")
            with self.assertRaisesRegex(ValueError, "changed"):
                change_result(self.plan, packet, "Late return.")
        self.assertEqual(check(self.plan, sibling)["status"], "current")
        self.assertEqual(sibling, self.send("D04"))
        fresh = Composer(Board(self.home, self.thread, cwd=Path.cwd()))
        fresh.use([5])
        projected = fresh.project("again", 128000, 3)
        self.assertCountEqual(projected["omit"], ["before", "accepted"])
        self.assertFalse(projected["recalled"])
        context = projected["context"]
        self.assertEqual(
            {
                row["id"]: row["result_status"]
                for row in context["choices"]
                if "result_status" in row
            },
            {"D03": "withdrawn", "D05": "inputs_changed"},
        )
        self.assertNotIn("agent_results", context)
        self.assertNotIn(SUMMARY, str(context))
        self.assertNotIn("Interpret the old score.", str(self.send("D05")))
        reissued = self.send()
        change_result(self.plan, reissued, SUMMARY)
        self.assertNotEqual(self.send(), accepted)
        self.assertEqual(
            [r["text"] for r in self.send("D05")["agent_results"]], [SUMMARY]
        )
        self.summary(text=None)
        self.assertEqual(check(self.plan, reissued)["status"], "changed")
        self.assertEqual(self.send("D04"), sibling)

    def test_joint_reply_kept_on_branch_switch_but_not_after_source_change(self):
        c = self.c
        self.summary()
        c.use((5, 4))
        c.project("joint", 128000)
        c.reply = "Combined report with " + SUMMARY
        c.finish("joint", True)
        c.use([4])
        before = c.project("side", 128000, 1)
        self.assertFalse(before["omit"] or before["recalled"])
        self.summary(text="Revised score.")
        for selection in ((4,), (5, 4), (6,)):
            c.use(selection)
            after = c.project("after", 128000, 1, assistant_turns=["joint"])
            self.assertEqual(after["omit"], ["joint"])
            self.assertNotIn(SUMMARY, str(after))
        self.summary(text=None)
        c.use([4])
        self.assertEqual(c.project("last", 128000, 2)["omit"], ["joint"])

    def test_standalone_withdrawals_follow_only_dependencies_and_repeat(self):
        plan = self.example
        plan["nodes"]["explain"] = dict(text="Review", depends_on=["score"])
        plan["work"].append("explain")
        side = select(plan, "inspect")["handoff"]
        original = select(plan, "explain")["handoff"]
        for _ in range(3):
            old = select(plan, "score")["handoff"]
            plan = change_result(plan, old, SUMMARY)
            accepted = select(plan, "score")["handoff"]
            plan = change_result(plan, accepted, None)
            self.assertNotIn(SUMMARY, str(plan))
            self.assertEqual(select(plan, "inspect")["handoff"], side)
            for stale in (old, accepted, original):
                with self.assertRaisesRegex(ValueError, "changed"):
                    change_result(plan, stale, "Late return.")
            current = select(plan, "explain")["handoff"]
            self.assertEqual(current["nodes"]["score"]["result_status"], "withdrawn")
            self.assertNotIn("agent_results", current)
            with self.assertRaisesRegex(ValueError, "No result"):
                change_result(plan, select(plan, "score")["handoff"], None)

    def test_withdrawal_in_cycle_keeps_earlier_peer_and_allows_new_result(self):
        self.board.record(dict(decisions=[choice("Score", 9), choice("Fit", 8)]))
        self.plan["work"] = ["D08", "D09"]
        self.summary("D08", "First.")
        old = self.send("D09")
        self.summary("D09", "Second.")
        self.summary("D09", None)
        self.assertEqual(check(self.plan, old)["status"], "changed")
        self.assertEqual(
            [r["text"] for r in self.send("D09")["agent_results"]], ["First."]
        )
        self.summary("D09", "Fresh second.")
        self.assertEqual(len(self.send("D08")["agent_results"]), 2)
        self.summary("D08", None)
        self.assertNotIn("agent_results", self.send("D09"))
        self.summary("D08", "First.")
        self.assertEqual(
            [r["text"] for r in self.send("D09")["agent_results"]], ["First."]
        )

    def test_two_inactive_results_stay_distinct_when_a_temporary_rule_is_rewound(self):
        def rule(turn):
            quote = "Scoped rule " + turn
            self.board.record(
                dict(decisions=[], intents=[dict(nodes=[3], quote=quote)]),
                texts=(quote,),
                turn=turn,
            )

        self.summary()
        rule("baseline")
        inactive = self.send()
        self.save_reply(5, "before-withdrawal")
        self.summary(text=None)
        rule("temporary")
        self.summary(text="Result under the temporary rule.")
        self.board.revert_turns({"temporary"})
        current = self.send()
        self.assertNotIn("agent_results", current)
        self.assertNotIn("temporary rule", str(current))
        self.assertEqual(current["choices"], inactive["choices"])
        self.assertEqual(check(self.plan, inactive)["status"], "changed")
        self.assertFalse(self.c.project("again", 128000, 3)["recalled"])
        with self.assertRaisesRegex(ValueError, "changed"):
            change_result(self.plan, inactive, "Late answer.")
        self.summary(text="Reissued")
        self.assertEqual(self.send()["agent_results"][0]["text"], "Reissued")

    def test_inactive_standalone_withdrawals_survive_repeated_rule_changes(self):
        plan = dict(work=["m"], nodes={"m": dict(text="Rule A")})
        previous = []
        for _ in range(3):
            plan["nodes"]["m"]["text"] = "Rule A"
            plan = change_result(plan, project(plan)["handoff"], "Same answer.")
            plan["nodes"]["m"]["text"] = "Rule B"
            inactive = project(plan)["handoff"]
            self.assertNotIn("Same answer.", str(inactive))
            self.assertEqual(inactive["nodes"]["m"]["result_status"], "inputs_changed")
            for obsolete in previous:
                self.assertEqual(check(plan, obsolete)["status"], "changed")
            plan = change_result(plan, inactive, None)
            for obsolete in previous:
                with self.assertRaisesRegex(ValueError, "changed"):
                    change_result(plan, obsolete, "Late reply.")
            previous.extend([inactive, project(plan)["handoff"]])

    def test_stale_write_is_rejected_under_the_write_lock(self):
        first = self.send()
        self.summary()
        with self.assertRaisesRegex(ValueError, "changed"):
            change_result(self.plan, first, "Competing result")
        current = self.send()
        self.assertEqual(current["agent_results"][0]["text"], SUMMARY)
        self.summary()
        with sqlite3.connect(self.board.db) as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM agent_results").fetchone()[0], 1
            )
        self.assertEqual(change_result(self.plan, current, None)["status"], "detached")
        self.assertNotIn("agent_results", self.send())
        with self.assertRaisesRegex(ValueError, "No result"):
            self.summary(text=None)

    def test_scope_edits_retire_results_links_and_keys_do_not(self):
        b = self.board
        first = self.send()
        b.record(dict(decisions=[dict(id=3, revision=1, links=[7], key=True)]))
        change_result(self.plan, first, SUMMARY)
        quote = "Use the complete label set."
        b.record(
            dict(decisions=[], intents=[dict(quote=quote, nodes=[4])]),
            turn="side",
            texts=(quote,),
        )
        self.assertIn(SUMMARY, str(self.send("D05")))
        other = "Use the latest recording."
        b.record(
            dict(decisions=[], intents=[dict(quote=other, nodes=[1])]),
            turn="scope",
            texts=(other,),
        )
        self.assertNotIn("agent_results", self.send("D05"))
        b.revert_turns({"scope"})
        self.assertIn(SUMMARY, str(self.send("D05")))
        b.correct(b.rows[1], "Recalculate predictions")
        self.assertIsNone(select(self.plan, "D05")["handoff"])
        self.assertNotIn(SUMMARY, str(self.c.project("edit", 128000)))
        with self.assertRaisesRegex(ValueError, "blocked"):
            change_result(self.plan, first, "Old result")

    def test_hold_unavailable_note_disabled_other_thread_and_workspace(self):
        first = self.send()
        with self.assertRaisesRegex(ValueError, "blocked"):
            change_result(dict(self.plan, holds={"D01": PAUSED}), first, SUMMARY)
        with self.assertRaisesRegex(ValueError, "unavailable"):
            change_result(dict(self.plan, work=["D04"]), first, SUMMARY)
        self.c.parts.add(3, self.board.rows[3], "Only when I select it")
        note = dict(self.plan, work=["C01"])
        with self.assertRaisesRegex(ValueError, "decision assignment"):
            change_result(note, select(note)["handoff"], SUMMARY)
        other = str(uuid4())
        self.board.copy_to(other)
        with self.assertRaisesRegex(ValueError, "changed"):
            change_result(dict(self.plan, thread=other), first, SUMMARY)
        self.summary()
        moved = Board(self.home, self.thread, cwd=self.home)
        self.assertNotIn(SUMMARY, str(Composer(moved).context((5,), 128000)[1]))
        current = self.send()
        self.board.toggle(False)
        with self.assertRaisesRegex(ValueError, "enabled graph"):
            change_result(self.plan, current, "Ignored")
        self.assertFalse(self.board.enabled)

    def test_clear_undo_and_fork_keep_their_own_evidence(self):
        self.summary()
        b = self.board
        b.refresh()
        child = str(uuid4())
        b.copy_to(child)
        self.summary(text="Replacement")
        self.assertIn(SUMMARY, str(select(dict(self.plan, thread=child), "D05")))
        with self.assertRaisesRegex(ValueError, "changed"):
            b.clear(b.seq, result_version=b.result_version)
        b.clear(b.seq)
        self.assertFalse(b.results)
        b.undo_clear()
        self.assertEqual(self.send()["agent_results"][0]["text"], "Replacement")

    def test_paginated_results_fit_utf8_budget_and_invalidate_old_cursor(self):
        b, c = self.board, self.c
        for owner in ("D03", "D04", "D05", "D06"):
            self.summary(owner, owner + "<漢字🙂>" * 119)
        c.use([6])
        data = c.project("budget", 8192)["context"]
        self.assertLessEqual(projected_bytes(data), 1024)
        self.assertEqual(data["omitted_result_count"], 4)
        cursor = data["decision_cursor"]
        pages = c.native_pages
        results = []
        while cursor:
            batch = b.record(
                dict(decisions=[], decision_cursor=cursor), context_pages=pages
            )
            self.assertLessEqual(tool_bytes(batch), 8192)
            results.extend(batch.get("agent_results", ()))
            cursor = batch.get("decision_cursor")
        self.assertEqual({r["node"] for r in results}, {"D03", "D04", "D05", "D06"})
        self.summary()
        with self.assertRaisesRegex(ValueError, "changed"):
            b.record(
                dict(decisions=[], decision_cursor=data["decision_cursor"]),
                context_pages=pages,
            )

    def comparison(self, text, count=16):
        self.summary()
        self.summary("D05", text)
        controls = range(8, 8 + count)
        for start in controls[::32]:
            self.board.record(
                dict(
                    decisions=[
                        choice(f"Control {n}", 2)
                        for n in range(start, min(start + 32, controls.stop))
                    ]
                )
            )
        self.cite(
            choice("Keep the threshold", *controls, 5, uses_results=[5]),
            choice("Use vector graphics", 5),
            work=5,
        )
        for n in controls:
            node = f"D{n:02}"
            plan = dict(self.plan, work=[node])
            change_result(plan, select(plan)["handoff"], node + " " + "c" * 480)
        self.board.refresh()
        return 8 + count

    def test_cited_report_scoring_rule_and_score_outrank_sibling_reports(self):
        axis = self.comparison("The mean is below the target.")
        self.plan["work"] = [f"D{axis:02}"]
        full = self.send(self.plan["work"][0])
        self.assertEqual(full["agent_results"][0]["node"], "D08")
        c = Composer(self.board)
        c.use([axis, axis + 1])
        for window in (8192, 32000, 128000):
            packet = c.project(str(window), window)["context"]
            self.assertEqual(packet["work"], ["D24", "D25"])
            self.assertEqual(packet["choices"][0]["uses_results"], ["D05"])
            self.assertEqual(packet["choices"][1]["decision"], "Use vector graphics")
            self.assertLessEqual(projected_bytes(packet), max(1024, window // 12))
            if window > 8192:
                self.assertEqual(
                    [r["id"] for r in packet["choices"][:5]],
                    ["D24", "D25", "D05", "D03", "D02"],
                )
                self.assertEqual(
                    [r["node"] for r in packet["agent_results"][:2]], ["D05", "D03"]
                )
            choices = [r for r in packet["choices"] if "decision" in r]
            results = list(packet.get("agent_results", ()))
            self.assertEqual(len(results) + packet["omitted_result_count"], 18)
            cursor = packet["decision_cursor"]
            pages = c.native_pages
            while cursor:
                page = self.board.record(
                    dict(decisions=[], decision_cursor=cursor), context_pages=pages
                )
                self.assertLessEqual(tool_bytes(page), 8192)
                choices.extend(page["choices"])
                results.extend(page.get("agent_results", ()))
                cursor = page.get("decision_cursor")
            self.assertCountEqual(results, full["agent_results"])
            self.assertCountEqual(
                [r for r in choices if r["id"] != "D25"], full["choices"]
            )
            self.assertEqual(len(choices), 22)
        self.assertEqual(self.send("D24"), full)
        self.assertEqual(check(self.plan, full)["status"], "current")

    def test_wide_work_keeps_its_wording_and_every_input_on_the_same_cursor(self):
        axis = self.comparison("Below the target.", count=128)
        self.plan["work"] = [f"D{axis}"]
        expected = self.send(f"D{axis}")
        c = Composer(self.board)
        c.use([axis])
        for window in (8192, 32000, 128000, 500000):
            packet = c.project(str(window), window)["context"]
            self.assertLessEqual(
                projected_bytes(packet), max(1024, min(16384, window // 12))
            )
            work = dict(packet["choices"][0])
            self.assertEqual(work["decision"], "Keep the threshold")
            self.assertEqual(work["uses_results"], ["D05"])
            if window == 8192:
                self.assertEqual(work.pop("dependency_count"), 129)
            results = list(packet["agent_results"])
            self.assertEqual([r["node"] for r in results[:2]], ["D05", "D03"])
            choices = [work] + [r for r in packet["choices"][1:] if "decision" in r]
            cursor = packet["decision_cursor"]
            while cursor:
                page = self.board.record(
                    dict(decisions=[], decision_cursor=cursor),
                    context_pages=c.native_pages,
                )
                self.assertLessEqual(tool_bytes(page), 8192)
                choices.extend(page["choices"])
                results.extend(page.get("agent_results", ()))
                for part in page.get("more_dependencies", ()):
                    self.assertEqual(part["id"], work["id"])
                    work.setdefault("depends_on", []).extend(part["depends_on"])
                cursor = page.get("decision_cursor")
            self.assertCountEqual(choices, expected["choices"])
            self.assertCountEqual(results, expected["agent_results"])

    def test_multibyte_citation_can_use_more_than_the_background_reservation(self):
        text = "Measured " + "±" * 550
        axis = self.comparison(text)
        c = Composer(self.board)
        c.use([axis])
        for window in (32000, 128000):
            packet = c.project(str(window), window)["context"]
            self.assertLessEqual(projected_bytes(packet), window // 12)
            self.assertEqual(packet["choices"][0]["uses_results"], ["D05"])
            self.assertEqual(packet["agent_results"][0]["node"], "D05")
            self.assertEqual(packet["agent_results"][0]["text"], text)

    def test_overlong_result_is_first_to_read_and_only_delivered_pages_count(self):
        axis = self.comparison("<🙂>" * 199)
        c = Composer(self.board)
        c.use([axis])
        first = c.project("start", 8192)["context"]
        self.assertEqual(first["choices"][0]["uses_results"], ["D05"])
        self.assertNotIn(5, c.cache.basis.results)
        self.assertNotIn("🙂", str(first))
        page = self.board.record(
            dict(decisions=[], decision_cursor=first["decision_cursor"]),
            context_pages=c.native_pages,
        )
        self.assertLessEqual(tool_bytes(page), 8192)
        self.assertEqual(page["agent_results"][0]["node"], "D05")
        self.assertIn(5, c.cache.basis.results)
        self.assertNotIn(23, c.cache.basis.results)
        self.assertEqual(c.work, (axis,))
        self.plan["work"] = ["D05"]
        self.summary("D05", None)
        with self.assertRaisesRegex(ValueError, "changed"):
            self.board.record(
                dict(decisions=[], decision_cursor=page["decision_cursor"]),
                context_pages=c.native_pages,
            )
        fresh = c.project("start", 8192)["context"]
        self.assertNotIn("🙂", str(fresh))
        self.assertEqual(fresh["choices"][0]["review_reason"], "result_changed")

    def test_note_and_work_keep_their_place_ahead_of_cited_evidence(self):
        axis = self.comparison("Below target.")
        c = Composer(self.board)
        note = c.parts.add(axis, self.board.rows[axis], "Keep the blue reference line.")
        data, pages = c.portable_selection([note, axis + 1])
        self.assertEqual(data["work"], ["C01", "D25"])
        self.assertEqual(data["material"][0]["id"], "C01")
        self.assertEqual([row["id"] for row in data["choices"][:2]], ["D24", "D25"])
        self.assertEqual([r["node"] for r in data["agent_results"][:2]], ["D05", "D03"])
        self.assertLessEqual(projected_bytes(data), 32000 // 12)
        self.assertIn("decision_cursor", data)
        self.assertTrue(pages)
        self.assertIsNone(c.basis)

    def test_hidden_prerequisite_carries_withdrawal_on_its_page(self):
        b, c = self.board, self.c
        for start in range(8, 24, 4):
            b.record(
                dict(
                    decisions=[
                        choice(
                            "Interpret the previous finding " + str(n),
                            n - 1 if n > 8 else 5,
                        )
                        for n in range(start, start + 4)
                    ]
                )
            )
        self.summary()
        self.summary("D05", "Old inference.")
        self.summary(text=None)
        c.use([23])
        data = c.project("short", 8192)["context"]
        self.assertLessEqual(projected_bytes(data), 1024)
        self.assertNotIn("D03", {x["id"] for x in data["choices"]})
        # Only D05 can be refreshed. D03 stays withdrawn on its original page.
        refresh = [x for x in data["choices"] if x.get("refresh_first")]
        self.assertEqual(
            [(x["id"], x["result_status"]) for x in refresh],
            [("D05", "inputs_changed")],
        )
        self.assertNotIn("Old inference.", str(data))
        cursor = data["decision_cursor"]
        found = {}
        while cursor:
            batch = b.record(
                dict(decisions=[], decision_cursor=cursor), context_pages=c.native_pages
            )
            self.assertLessEqual(tool_bytes(batch), 8192)
            self.assertNotIn("agent_results", batch)
            found.update(
                {
                    item["id"]: item["result_status"]
                    for item in batch["choices"]
                    if "result_status" in item
                }
            )
            cursor = batch.get("decision_cursor")
        self.assertEqual(found, {"D03": "withdrawn"})

    def test_withdrawal_receipts_cannot_claim_live_or_unknown_nodes(self):
        plan = self.example
        for items in ([], {"other": "1" * 64}, {"score": SUMMARY}, {"score": None}):
            with self.assertRaises(ValueError):
                project(dict(plan, withdrawn_results=items))
        plan = change_result(plan, select(plan, "score")["handoff"], SUMMARY)
        with self.assertRaises(ValueError):
            project(dict(plan, withdrawn_results={"score": "1" * 64}))

    def test_offline_results_carry_no_grants_and_track_exact_scope(self):
        plan = self.example
        packet = select(plan, "score")["handoff"]
        updated = change_result(plan, packet, SUMMARY)
        self.assertNotIn("results", plan)
        self.assertNotIn(SUMMARY, str(select(updated, "inspect")))
        self.assertFalse(select(updated, "publish")["handoff"])
        updated["nodes"]["interpret"] = dict(
            text="Explain the score", depends_on=["score"]
        )
        updated["work"] = ["interpret"]

        def view():
            return project(updated)["handoff"]

        self.assertIn(SUMMARY, str(view()))
        self.assertNotIn("reports/scores", str(view()))
        updated["nodes"]["score"]["links"].append("inspect")
        updated["access"]["publish"]["write_under"] = ["elsewhere"]
        self.assertIn(SUMMARY, str(view()))
        updated["access"]["score"]["write_under"] = ["other"]
        self.assertNotIn(SUMMARY, str(view()))
        updated["access"]["score"]["write_under"] = ["reports/scores"]
        updated["nodes"]["split"]["text"] = "Split by window"
        self.assertNotIn(SUMMARY, str(view()))

    def test_standalone_refresh_keeps_holds_withdrawals_and_write_scopes(self):
        plan = dict(
            work=["score", "calibrate", "chart", "audit"],
            nodes={
                "score": dict(text="Measure", depends_on=["calibrate"]),
                "calibrate": dict(text="Calibrate", depends_on=["score"]),
                "chart": dict(text="Chart", depends_on=["score"], links=["audit"]),
                "audit": dict(text="Inspect"),
            },
            access={"calibrate": dict(write_under=["metrics"])},
        )
        for n in plan["work"]:
            plan = change_result(plan, select(plan, n)["handoff"], "Initial " + n)
        plan["nodes"]["score"]["text"] = "Revised"
        plan["nodes"]["audit"]["text"] = "Updated"
        self.assertCountEqual(select(plan)["refresh_first"], ["calibrate", "audit"])
        limited = dict(plan, work=["chart"])
        view = select(limited)
        self.assertEqual(view["refresh_first"], ["calibrate"])
        self.assertNotIn("refresh_first", str(view["handoff"]))
        self.assertNotIn("metrics", str(view["handoff"]))
        self.assertEqual(view["handoff"]["work"], ["chart"])
        held = select(dict(plan, holds={"score": PAUSED}))
        self.assertEqual(held["refresh_first"], ["audit"])
        self.assertEqual(held["handoff"]["work"], ["audit"])
        for n, expected in [("calibrate", "score"), ("score", "chart")]:
            plan = change_result(plan, select(plan, n)["handoff"], "New " + n)
            self.assertEqual(
                select(dict(plan, work=["chart"]))["refresh_first"], [expected]
            )
        plan = change_result(plan, select(plan, "chart")["handoff"], "New chart")
        plan = change_result(plan, select(plan, "score")["handoff"], None)
        self.assertEqual(select(dict(plan, work=["chart"]))["refresh_first"], ["chart"])

    def test_cycles_owner_only_output_scope_and_downstream_replacement(self):
        plan = dict(
            work=["a", "c"],
            nodes={
                "a": dict(text="Compare", depends_on=["b"]),
                "b": dict(text="Calibrate", depends_on=["a"]),
                "c": dict(text="Report", depends_on=["a"]),
            },
        )
        for name, summary in [("a", "One"), ("c", "Two"), ("a", "Three")]:
            plan = change_result(plan, select(plan, name)["handoff"], summary)
        self.assertEqual(
            [r["text"] for r in project(plan)["handoff"]["agent_results"]], ["Three"]
        )
        plan["nodes"]["b"]["text"] = "Metric updated"
        self.assertNotIn("agent_results", project(plan)["handoff"])

    def test_replace_inside_a_cycle_retires_later_peer_results(self):
        plan = dict(
            work=["a", "b", "c", "d"],
            nodes={
                "a": dict(text="Choose weights", depends_on=["c"]),
                "b": dict(text="Fit thresholds", depends_on=["a"]),
                "c": dict(text="Score", depends_on=["b"]),
                "d": dict(text="Interpret", depends_on=["b"]),
            },
        )

        def accept(node, text):
            nonlocal plan
            plan = change_result(plan, select(plan, node)["handoff"], text)

        def active():
            return {
                r["text"] for r in select(plan, "d")["handoff"].get("agent_results", ())
            }

        for n in "abcd":
            accept(n, n.upper())
        self.assertEqual(active(), set("ABCD"))
        accept("b", "B2")
        self.assertEqual(active(), {"A", "B2"})
        accept("c", "C")
        self.assertEqual(active(), {"A", "B2", "C"})
        accept("a", "A2")
        self.assertEqual(active(), {"A2"})
        accept("b", "B3")
        accept("a", None)
        self.assertEqual(active(), set())

    def test_reorder_two_joins_including_a_cycle_while_a_result_is_in_flight(self):
        b = self.board
        b.record(
            dict(
                decisions=[
                    choice("Compare fits", 9, 10),
                    choice("Estimate weights", 8),
                    choice("Check residuals", 8),
                    choice("Plot on the cover", 8, 7),
                ]
            )
        )
        self.plan["work"] = ["D08", "D09", "D10", "D11"]
        self.summary("D09", "Initial weights")
        self.summary("D10", "Residuals")
        fit, cover = self.send("D08"), self.send("D11")
        original = deepcopy(fit)
        b.record(
            dict(
                decisions=[
                    dict(id=8, revision=1, depends_on=[10, 9]),
                    dict(id=11, revision=1, depends_on=[7, 8]),
                ]
            )
        )
        live = self.send("D08")
        self.assertEqual(live["agent_results"], fit["agent_results"][::-1])
        self.assertEqual(check(self.plan, cover)["status"], "current")
        self.assertEqual(check(self.plan, fit)["status"], "current")
        self.assertEqual(self.send("D08"), live)
        self.assertEqual(original, fit)
        for field in ("agent_results", "choices", "dependency_groups"):
            invalid = deepcopy(fit)
            invalid[field].append(invalid[field][0])
            with self.assertRaisesRegex(ValueError, "changed"):
                change_result(self.plan, invalid, "Duplicate")
        for parents in ([{}, "D10"], ["D10", "D10"], ["D09", "D11"], "D09"):
            invalid = deepcopy(fit)
            invalid["choices"][0]["depends_on"] = parents
            with self.assertRaisesRegex(ValueError, "changed"):
                change_result(self.plan, invalid, "Changed graph")
        invalid = deepcopy(fit)
        invalid["agent_results"].reverse()
        with self.assertRaisesRegex(ValueError, "changed"):
            change_result(self.plan, invalid, "Reordered evidence only")
        change_result(self.plan, fit, "Compared")
        self.assertEqual(check(self.plan, cover)["status"], "changed")
        self.summary("D10", "Updated residuals")
        self.assertEqual(
            [r["text"] for r in self.send("D08")["agent_results"]],
            ["Updated residuals", "Initial weights"],
        )

    def test_saved_cycle_replacement_and_paged_reads(self):
        b = self.board
        b.record(dict(decisions=[choice("Score", 9), choice("Fit weights", 8)]))
        self.plan["work"] = ["D08", "D09"]
        self.summary("D08", "Initial score")
        self.summary("D09", "Old weights")
        self.assertEqual(len(self.send("D09")["agent_results"]), 2)
        self.summary("D08", "Revised score")
        b.refresh()
        packet = self.c.context((9,), 128000)[1]
        self.assertEqual(
            [r["text"] for r in packet["agent_results"]], ["Revised score"]
        )
        self.assertEqual(self.send("D09")["agent_results"], packet["agent_results"])

    def test_cli_uses_the_original_packet_bytes_and_never_modifies_plan(self):
        path = self.home / "plan.json"
        path.write_text(json.dumps(self.example))
        packet = self.home / "packet.json"
        args = [TOOL, "--handoff", path]
        first = subprocess.check_output([*args, "--for", "score"])
        packet.write_bytes(first.replace(b"\n", b"\r\n"))
        updated = json.loads(
            subprocess.check_output([*args, "--attach", packet], input=SUMMARY.encode())
        )
        self.assertEqual(json.loads(path.read_text()), self.example)
        (result,) = select(updated, "score")["handoff"]["agent_results"]
        self.assertEqual(
            result["packet_sha256"], hashlib.sha256(packet.read_bytes()).hexdigest()
        )
        source = self.home / "summary.txt"
        source.write_text(SUMMARY + "\n")
        self.assertEqual(
            json.loads(
                subprocess.check_output([*args, "--attach", packet, "--result", source])
            ),
            updated,
        )
        path.write_text(json.dumps(updated))
        packet.write_bytes(subprocess.check_output([*args, "--for", "score"]))
        detached = json.loads(subprocess.check_output([*args, "--detach", packet]))
        self.assertEqual(set(detached.pop("withdrawn_results")), {"score"})
        self.assertEqual(detached, self.example)

    def test_result_text_and_envelopes_fail_closed(self):
        packet = self.send()
        for text in ("", "\x1b[31m", "two\nlines", "a" * 601, "\u202eprivate"):
            with self.assertRaises(ValueError):
                change_result(self.plan, packet, text)
        corrupt = deepcopy(packet)
        corrupt["choices"][0]["decision"] = "Other task"
        with self.assertRaisesRegex(ValueError, "changed"):
            change_result(self.plan, corrupt, "Different")
        self.assertNotIn("agent_results", self.send())
        offline = change_result(
            self.example, select(self.example, "score")["handoff"], SUMMARY
        )
        offline["results"]["score"]["write_under"] = ["output"]
        with self.assertRaisesRegex(ValueError, "Invalid agent result"):
            project(offline)


if __name__ == "__main__":
    unittest.main()
