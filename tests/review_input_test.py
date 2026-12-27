"""Read unchanged inputs of pending choices without changing the working set."""

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from review_rule_test import ReviewProject, choice
from context_pages import REPAIR_BYTES, preview_inputs, review_summaries, tool_bytes
from graph import label


class ReviewInputs(ReviewProject):
    def connect(self, node, parents):
        revision = self.board.rows[node]["revision"]
        self.board.record(
            dict(decisions=[dict(id=node, revision=revision, depends_on=parents)])
        )
        # These tests begin with the reporting chain already checked.
        for n in self.board.reviews.pending(node):
            self.board.change(self.board.rows[n], needs_review=False)
        self.assertFalse(self.board.reviews.sources)

    def parents(self, total):
        first = max(self.board.rows) + 1
        ids = list(range(first, first + total))
        for start in range(0, total, 32):
            self.board.record(
                dict(
                    decisions=[
                        choice(f"Input {i} " + '漢"\\' * 72)
                        for i in ids[start : start + 32]
                    ]
                )
            )
        return ids

    def pages(self, receipt, token):
        seen = set()
        while token:
            self.assertNotIn(token, seen)
            seen.add(token)
            data = self.call(decision_cursor=token)
            self.assertEqual(data, self.call(decision_cursor=token))
            self.assertEqual(data["review_id"], receipt)
            self.assertTrue(data["review_only"])
            self.assertFalse(
                {"pending", "user_intent", "past_patches", "patch_cursor"} & data.keys()
            )
            self.assertLessEqual(tool_bytes(data) + 2, 8192)
            yield data
            token = data.get("decision_cursor")

    def test_short_list_keeps_both_inputs_and_no_navigation_or_patch_history(self):
        other = self.add_choice("Unrelated note")
        prior = self.add_choice("Reporting policy")
        self.connect(3, [prior])
        self.board.change(self.board.rows[3], aligned=True, derived_from=[other])
        self.save("policy.py", "setup", (prior,))
        self.begin("chat", (other,))
        (summary,) = self.call(
            dict(choice("By person"), id=1, revision=1, links=[other])
        )["reviews"]
        receipt = summary["review_id"]
        listing = self.call(review_id=receipt)
        for packet in (summary, listing):
            refs = {r["id"]: r for r in packet["live_context"]}
            self.assertEqual(set(refs), {3, prior})
            self.assertEqual(refs[prior]["decision"], "Reporting policy")
            self.assertEqual(refs[3]["depends_on"], [prior])
            self.assertTrue(refs[3]["aligned"])
            self.assertNotIn("decision_cursor", packet)
            self.assertNotIn("patch_cursor", packet)
        self.assertNotIn("live_context", self.call(after_id=0))
        with self.assertRaisesRegex(ValueError, "only pending"):
            self.call(
                dict(choice("Overwritten"), id=prior, revision=1), review_id=receipt
            )
        self.assertEqual(self.c.focus, (other,))
        self.assertEqual(self.c.read_work()["decision_context"]["work"], [label(other)])
        self.call(dict(id=2, revision=2, review="keep"), review_id=receipt)
        current = self.call(review_id=receipt)
        self.assertEqual({r["id"] for r in current["live_context"]}, {2, 3, prior})
        self.call(
            dict(id=4, revision=4, review="keep", depends_on=[2]), review_id=receipt
        )
        self.assertEqual(self.call(review_id=receipt), dict(total=0, records=[]))
        self.assertEqual(self.board.rows[prior]["revision"], 1)

    def test_graph_edit_cannot_rewrite_a_reference_even_in_a_mixed_batch(self):
        prior = self.add_choice("Reporting policy")
        self.connect(3, [prior])
        board = self.board
        board.correct(board.rows[1], "Split by person")
        review = 1, board.rows[1]["review_span"][0]
        acknowledge = dict(id=1, revision=2, decision="Split by person")
        keep = dict(id=2, revision=2, review="keep")
        for stray in (
            dict(id=3, revision=2, key=True),
            dict(choice("Overwrite the reporting policy"), id=prior, revision=1),
        ):
            with self.assertRaisesRegex(ValueError, "read-only"):
                board.record(
                    dict(decisions=[acknowledge, keep, stray]),
                    review=review,
                    turn="edit",
                )
            self.assertTrue(board.rows[1]["correction"])
            self.assertTrue(board.rows[2]["needs_review"])
        board.record(
            dict(decisions=[acknowledge, keep, choice("New work", 1)]),
            review=review,
            turn="edit",
        )
        self.assertFalse(board.rows[1]["correction"])
        self.assertFalse(board.rows[2]["needs_review"])
        self.assertEqual(board.rows[prior]["revision"], 1)
        self.assertEqual(board.rows[prior + 1]["value"]["decision"], "New work")

    def test_other_pending_choice_is_status_only_until_its_own_review_settles(self):
        self.begin("chat")
        first, second = self.call(
            dict(choice("Split by person"), id=1, revision=1),
            dict(choice("Publish the report"), id=3, revision=1),
        )["reviews"]
        a, b = first["review_id"], second["review_id"]
        for packet in (second, self.call(review_id=b)):
            refs = {r["id"]: r for r in packet["live_context"]}
            self.assertEqual(refs[2], dict(id=2, revision=2, status="needs_review"))
            self.assertEqual(refs[1]["decision"], "Split by person")
        with self.assertRaisesRegex(ValueError, "only pending"):
            self.call(dict(id=2, revision=2, review="keep"), review_id=b)
        self.call(dict(id=2, revision=2, review="keep"), review_id=a)
        refs = {r["id"]: r for r in self.call(review_id=b)["live_context"]}
        self.assertEqual(refs[2]["decision"], "Score")
        self.assertEqual(refs[2]["revision"], 3)

    def test_hidden_correction_and_pending_text_stay_hidden_on_later_pages(self):
        self.board.correct(self.board.rows[3], "Private pending correction")
        extra = self.parents(14)
        self.add_choice("New downstream choice", 1, 3, 4, *extra)
        self.begin("chat")
        receipt = self.change()
        token = self.call(review_id=receipt)["decision_cursor"]
        data = list(self.pages(receipt, token))
        refs = {r["id"]: r for page in data for r in page["choices"]}
        self.assertNotIn("Private pending correction", json.dumps(data))
        self.assertNotIn("Compare", json.dumps(data))
        self.assertEqual(refs["D03"], dict(id="D03", revision=2, status="user_edit"))
        self.assertEqual(refs["D04"], dict(id="D04", revision=3, status="needs_review"))

    def test_large_merge_pages_all_inputs_once_and_keeps_cycles_and_edges(self):
        ids = self.parents(210)
        self.connect(3, ids)
        self.connect(ids[0], [ids[1]])
        self.connect(ids[1], [ids[0]])
        self.board.change(self.board.rows[3], aligned=True)
        self.begin("chat")
        receipt = self.change(depends_on=[ids[-1]])
        token = self.call(review_id=receipt)["decision_cursor"]
        pages = list(self.pages(receipt, token))
        self.assertTrue(all(p["decision_total"] == len(ids) + 1 for p in pages))
        refs = [r for page in pages for r in page["choices"]]
        self.assertCountEqual([r["id"] for r in refs], list(map(label, [3, *ids])))
        self.assertEqual(refs[-1]["id"], "D03")
        self.assertTrue(refs[-1]["aligned"])
        self.assertEqual(refs[-1]["dependency_count"], len(ids))
        edges = refs[-1]["depends_on"] + [
            parent
            for page in pages
            for block in page.get("more_dependencies", ())
            for parent in block["depends_on"]
        ]
        self.assertEqual(edges, list(map(label, ids)))
        self.assertEqual([r["cycle"] for r in refs if "cycle" in r], ["D05", "D05"])
        self.call(
            dict(id=4, revision=self.board.rows[4]["revision"], review="keep"),
            review_id=receipt,
        )
        with self.assertRaises(ValueError):
            self.call(decision_cursor=token)
        fresh = self.call(review_id=receipt)
        self.assertEqual([r["id"] for r in fresh["live_context"]], [ids[-1]])

    def test_interleaved_review_reads_do_not_contaminate_or_extend_the_turn(self):
        a_inputs, b_inputs = self.parents(10), self.parents(10)
        self.connect(2, [1, *a_inputs])
        self.connect(4, [3, *b_inputs])
        self.begin("chat")
        first, second = self.call(
            dict(choice("Split by person"), id=1, revision=1),
            dict(choice("Write a table"), id=3, revision=1),
        )["reviews"]
        a, b = first["review_id"], second["review_id"]
        x = self.call(review_id=a)["decision_cursor"]
        y = self.call(review_id=b)["decision_cursor"]
        self.assertNotEqual(x, y)
        self.assertEqual(x, self.call(review_id=a)["decision_cursor"])
        for receipt, token, expected in ((b, y, b_inputs), (a, x, a_inputs)):
            ids = [
                r["id"] for page in self.pages(receipt, token) for r in page["choices"]
            ]
            self.assertCountEqual(ids, list(map(label, expected)))
            with self.assertRaises(ValueError):
                self.call(review_id=receipt, decision_cursor=token)
        self.steer(3)
        for token, receipt in ((x, a), (y, b)):
            with self.assertRaises(ValueError):
                self.call(decision_cursor=token)
            self.assertNotIn("decision_cursor", self.call(review_id=receipt))
        self.finish()
        self.begin("later")
        self.assertNotIn("decision_cursor", self.call(review_id=a))

    def test_preview_only_visits_affected_paths_and_stops_at_the_bound(self):
        class Partial(dict):
            def __getitem__(self, n):
                if n > 8:
                    raise AssertionError("Read past the preview")
                return super().__getitem__(n)

            def items(self):
                raise AssertionError("Scanned unrelated rows")

        rows = Partial({i: dict(value=choice(str(i), i + 1)) for i in range(1, 100)})
        self.assertEqual(preview_inputs(rows, [1]), tuple(range(2, 9)))
        with patch(
            "compose.graph_index",
            side_effect=AssertionError("Rebuilt the entire index"),
        ):
            self.begin("chat", project=False)
            receipt = self.change()
            self.assertIn("live_context", self.call(review_id=receipt))

    def test_all_edit_previews_share_the_same_budget(self):
        for start in (1, 10**18):
            rows, groups = {}, {}
            for n in range(start, start + 32):
                root, child, prior = n, n + 32, n + 64
                rows[root] = dict(
                    id=root, review_span=[root], value=choice("New split")
                )
                rows[child] = dict(
                    id=child,
                    value=choice("Compare", root, prior),
                    revision=2,
                    needs_review=True,
                )
                rows[prior] = dict(id=prior, value=choice('漢"\\' * 78), revision=1)
                groups[root] = [child]
            packet = review_summaries(rows, groups)
            self.assertEqual(len(packet), 32)
            self.assertLessEqual(tool_bytes(packet) + 2, REPAIR_BYTES)
            for summary in packet:
                self.assertTrue(summary["review"] or summary["next_after_id"] == 0)


if __name__ == "__main__":
    unittest.main()
