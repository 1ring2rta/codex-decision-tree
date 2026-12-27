"""A review can span several turns and more than one local client."""

import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from review_reconnect_test import choice, keep, resume, start, write
from review_rule_test import ReviewProject
from context_pages import REPAIR_BYTES, tool_bytes
from impact import Impact
from reviews import StaleReview


class PendingInputs(unittest.TestCase):
    def test_delayed_writes_fail_then_the_original_review_can_finish(self):
        for operation in ("rewrite", "swap", "retire", "local"):
            with self.subTest(operation=operation):
                b, a, c = start(self)
                writer = resume(b)
                original = b.rows.copy()
                if operation == "rewrite":
                    write(writer, choice("New threshold", id=5, revision=1))
                elif operation == "swap":
                    write(writer, keep(2, depends_on=[1, 6]), review=a)
                elif operation == "retire":
                    write(writer, dict(id=2, revision=2, review="retire"), review=a)
                else:
                    write(writer, dict(id=2, revision=2, depends_on=[1, 6]), review=a)
                    writer.change(writer.rows[2], aligned=True, needs_review=False)
                for n in (4, 7):
                    self.assertEqual(writer.rows[n], dict(original[n], revision=3))
                for delayed in (
                    keep(4),
                    choice("Use a table", 2, 3, id=4, revision=2),
                    dict(id=4, revision=2, review="retire"),
                    dict(id=4, revision=2, depends_on=[3]),
                ):
                    with self.assertRaises(StaleReview) as caught:
                        write(b, keep(7, 3), delayed, review=c)
                    self.assertEqual(
                        caught.exception.retry_read,
                        dict(decisions=[], review_id=c[1], after_id=3),
                    )
                    self.assertEqual(resume(b).seq, writer.seq)
                    self.assertEqual(b.rows, writer.rows)
                with self.assertRaisesRegex(ValueError, "Decision changed"):
                    b.change(original[4], aligned=True, needs_review=False)
                with self.assertRaisesRegex(ValueError, "Decision changed"):
                    b.correct(original[4], "Use the old policy")
                report, note = b.record(caught.exception.retry_read)["records"]
                self.assertEqual((report["id"], note["id"]), (4, 7))
                self.assertEqual(b.reviews.receipt(b.rows[4]), c[1])
                if operation == "retire":
                    self.assertEqual(report["retired_inputs"], [2])
                write(
                    b, keep(4, report["revision"]), keep(7, note["revision"]), review=c
                )
                self.assertEqual(resume(b).reviews.pending(3), [])

    def test_unrelated_changes_do_not_expire_earlier_reads(self):
        b, a, c = start(self)
        old = b.rows.copy()
        peer = resume(b)
        write(peer, choice("Other work", id=8, revision=1, links=[4]))
        write(peer, dict(id=5, revision=1, title="Threshold", key=True, links=[4]))
        write(peer, keep(2, depends_on=[5, 1]), review=a)
        for n in (4, 7):
            self.assertEqual(peer.rows[n], old[n])
        write(b, keep(4), keep(7), review=c)
        self.assertFalse(b.reviews.sources)

    def test_parallel_causes_advance_an_open_choice_only_once(self):
        b, a, c = start(self)
        # D04 is reachable from a rewrite and a retirement. D07 already
        # has a revision for its metadata edit in this same transaction.
        write(
            b,
            dict(id=2, revision=2, review="retire"),
            choice("New threshold", id=5, revision=1),
            dict(id=7, revision=2, key=True),
        )
        self.assertEqual(b.reviews.sources, {4: 3, 7: 3})
        self.assertEqual([b.rows[n]["revision"] for n in (4, 7)], [3, 3])
        self.assertEqual(b.reviews.receipt(b.rows[7]), c[1])
        self.assertTrue(b.rows[7]["value"]["key"])
        self.assertEqual(b.record(dict(decisions=[], review_id=a[1]))["total"], 0)

    def test_same_batch_resolution_and_detached_paths_stay_settled(self):
        b, _, _ = start(self)
        write(
            b,
            keep(2, depends_on=[1, 6]),
            keep(4),
            dict(id=7, revision=2, depends_on=[8]),
        )
        self.assertFalse(b.rows[4]["needs_review"])
        self.assertEqual(b.rows[4]["revision"], 3)
        self.assertEqual(b.rows[7]["revision"], 3)
        self.assertEqual(b.reviews.sources, {7: 3})
        write(b, choice("Revised policy", id=6, revision=1))
        self.assertEqual(b.rows[7]["revision"], 3)
        self.assertEqual(b.reviews.sources, {2: 6, 4: 6, 7: 3})

    def test_a_closer_rewrite_does_not_steal_the_prior_list(self):
        for reverse in (False, True):
            b, a, c = start(self)
            changes = [
                choice("Use 95%", 1, 6, id=2, revision=2),
                choice("Publish as HTML", id=3, revision=2),
            ]
            result = write(b, *(reversed(changes) if reverse else changes))
            (summary,) = result["reviews"]
            self.assertEqual(summary["id"], 3)
            self.assertEqual(b.reviews.sources, {4: 3, 7: 3})
            self.assertNotEqual(summary["review_id"], c[1])
            self.assertEqual(b.record(dict(decisions=[], review_id=a[1]))["total"], 0)

    def test_preview_and_rollback_retain_both_original_reviews(self):
        b, a, c = start(self)
        original = b.rows.copy()
        before = b.impact(b.rows[5])
        ui = SimpleNamespace(board=b, message="")
        preview = "".join(Impact(ui, before, "98%").render(ui, 30, 90))
        self.assertIn("Downstream review · 0", preview)
        self.assertIn("D02   Review from D01", preview)
        self.assertIn("D04   Review from D03", preview)
        self.assertIn("D07   Review from D03", preview)
        undo = b.correct(b.rows[5], "98%", expected=before)
        self.assertEqual(b.reviews.sources, {2: 1, 4: 3, 7: 3})
        self.assertEqual([r["id"] for r in b.review_before(5)], [5])
        b.rollback(undo)
        b = resume(b)
        self.assertEqual(b.reviews.sources, {2: 1, 4: 3, 7: 3})
        self.assertEqual(b.reviews.receipt(b.rows[2]), a[1])
        self.assertEqual(b.reviews.receipt(b.rows[4]), c[1])
        for n in (2, 4, 5, 7):
            self.assertEqual(
                b.rows[n], dict(original[n], revision=original[n]["revision"] + 2)
            )
        for n in (1, 3, 6, 8):
            self.assertEqual(b.rows[n], original[n])


class ScopedRetry(ReviewProject):
    def test_graph_submission_includes_only_the_new_edits_own_list(self):
        b = self.board
        write(b, choice("Other format", id=3, revision=1))
        before = b.impact(b.rows[1])
        self.b.correct(b.rows[1], "By person", expected=before)
        req = json.loads(self.b.writer.write.call_args.args[0])
        fields = req["params"]["additionalContext"]
        event = json.loads(fields["decision_event"]["value"])
        self.assertEqual(event["review"], [dict(id=2, revision=2)])
        self.assertEqual(b.reviews.sources, {2: 1, 4: 3})
        self.assertEqual(b.rows[4]["revision"], 3)
        self.b.reject(req["id"])
        self.assertEqual(b.reviews.sources, {4: 3})
        self.assertEqual(b.rows[4]["revision"], 4)

    def test_small_conflict_reloads_only_current_rules_and_files(self):
        prior = self.add_choice("90%")
        current = self.add_choice("95%")
        other = self.add_choice("Independent")
        self.seed(
            dict(quote="Previous rule.", nodes=[prior]),
            dict(quote="Current rule.", nodes=[current]),
            dict(quote="Other branch.", nodes=[other]),
        )
        self.save("report.py", "stored", (4,))
        self.save("other.py", "independent", (other,))
        write(self.board, dict(id=2, revision=1, depends_on=[1, prior]))
        self.assertEqual(self.board.reviews.sources, {4: 2})
        write(self.board, keep(4))
        self.begin("chat", (other,))
        result = self.call(
            choice("Hold out people", id=1, revision=1),
            choice("Markdown", id=3, revision=1),
        )
        a, c = (r["review_id"] for r in result["reviews"])
        stale = self.call(review_id=c)
        self.assertEqual(stale["records"][0]["revision"], 4)
        self.call(keep(2, 3, depends_on=[1, current]), review_id=a)
        with self.assertRaises(StaleReview) as conflict:
            self.call(keep(4, 4), review_id=c)
        response = self.b.stale_review(conflict.exception)
        self.assertLessEqual(tool_bytes(response) + 2, REPAIR_BYTES)
        fresh = response["current_review"]
        self.assertEqual(fresh, self.call(review_id=c, after_id=3))
        self.assertEqual({i["id"] for i in fresh["live_context"]}, {1, 2, current})
        quotes = self.call(intent_cursor=fresh["intent_cursor"])["intents"]
        self.assertEqual([r["quote"] for r in quotes], ["Current rule."])
        paths = self.call(patch_cursor=fresh["patch_cursor"])["past_patches"]
        self.assertEqual([x["path"] for x in paths], ["report.py"])
        with self.assertRaises(ValueError):
            self.call(intent_cursor=stale["intent_cursor"])
        self.assertEqual(self.c.focus, (other,))
        self.assertEqual(self.c.work, (other,))

    def test_an_oversized_conflict_can_be_read_without_clipping_the_card(self):
        b = self.board
        links = list(range(10**18, 10**18 + 225))
        with b.write() as db:
            for n in links:
                b.append(db, dict(b.rows[1], id=n))
            b.append(db, dict(b.rows[4], value=dict(b.rows[4]["value"], links=links)))
        self.begin("long", (1,))
        (r,) = self.call(choice("Markdown", id=3, revision=1))["reviews"]
        owner = r["review_id"]
        self.call(choice("Score by person", 1, id=2, revision=1))
        with self.assertRaises(StaleReview) as conflict:
            self.call(keep(4), review_id=owner)
        result = self.b.stale_review(conflict.exception)
        self.assertEqual(set(result), {"error", "retry_read"})
        query = result["retry_read"]
        self.assertEqual(query, dict(decisions=[], review_id=owner, after_id=3))
        page = self.call(review_id=query["review_id"], after_id=query["after_id"])
        self.assertGreater(tool_bytes(page), REPAIR_BYTES)
        self.assertLessEqual(tool_bytes(page) + 2, 8192)
        (row,) = page["records"]
        self.assertEqual(row["links"], links)
        self.assertEqual(row["revision"], 3)
        self.call(keep(4, row["revision"]), review_id=owner)

    def test_late_record_in_a_wide_review_gets_a_targeted_lookup(self):
        for n in range(30):
            self.add_choice("Table " + str(n), 2, 3)
        self.begin("wide", (1,))
        (r,) = self.call(choice("Markdown", id=3, revision=1))["reviews"]
        owner = r["review_id"]
        target = max(self.board.rows)
        self.call(choice("Score by person", 1, id=2, revision=1))
        with self.assertRaises(StaleReview) as conflict:
            self.call(keep(target), review_id=owner)
        result = self.b.stale_review(conflict.exception)
        self.assertEqual(set(result), {"error", "retry_read"})
        self.assertEqual(
            result["retry_read"],
            dict(decisions=[], review_id=owner, after_id=target - 1),
        )
        last = self.call(review_id=owner, after_id=target - 1)
        (row,) = last["records"]
        self.assertEqual((row["id"], row["revision"]), (target, 3))
        self.call(keep(target, row["revision"]), review_id=owner)
        self.assertEqual(self.call(review_id=owner)["total"], 30)


if __name__ == "__main__":
    unittest.main()
