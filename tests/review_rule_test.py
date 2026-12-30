"""A rewrite in chat has a separate read of its still applicable user quotes."""

import asyncio
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from patch_path_test import FileProject, choice


class ReviewProject(FileProject):
    # The shared fixture has D01 -> D02 -> D04 and D03 -> D04.
    def setUp(self):
        super().setUp()
        self.b.tracking = True

    def seed(self, *items):
        for i in range(0, len(items), 8):
            batch = list(items[i : i + 8])
            self.board.record(
                dict(decisions=[], intents=batch),
                texts=tuple(item["quote"] for item in batch),
                turn=f"seed-{i}",
            )

    def call(self, *changes, **args):
        # Sequential review batches use a new model request after a tool
        # result. Preserve an explicitly supplied packet in race tests.
        if (
            self.b.native
            and self.b.turn
            and self.b.turn == self.c.turn
            and (changes or args.get("intents"))
            and self.c.delivery.scope is None
        ):
            self.request()
        return asyncio.run(
            self.b.record(self.thread, dict(decisions=list(changes), **args))
        )

    def change(self, revision=1, **fields):
        edit = dict(choice("Hold out people"), id=1, revision=revision, **fields)
        (review,) = self.call(edit)["reviews"]
        self.assertNotIn("intent_cursor", review)
        return review["review_id"]


class ReviewRules(ReviewProject):
    def read(self, receipt):
        token = self.call(review_id=receipt)["intent_cursor"]
        result = self.call(intent_cursor=token)
        self.assertEqual(result["review_id"], receipt)
        self.assertEqual(result["intent_total"], len(result["intents"]))
        return result["intents"]

    def test_only_the_rewrite_pending_choices_and_real_inputs_supply_quotes(self):
        other = self.add_choice("Independent work")
        prior = self.add_choice("Define test units")
        self.seed(
            dict(quote="Keep the data local.", project=True),
            dict(quote="Include every participant.", nodes=[1]),
            dict(quote="Report the mean score.", nodes=[2]),
            dict(quote="Use a separate table.", nodes=[3]),
            dict(quote="Check the mean against the median.", nodes=[4]),
            dict(quote="Keep one row per file.", nodes=[other]),
            dict(quote="Join samples by person.", nodes=[prior]),
        )
        self.save("inputs.py", "initial", (prior, 3))
        self.begin("chat", (other,))
        receipt = self.change(depends_on=[prior], links=[other])
        self.assertNotIn("intent_cursor", self.call(after_id=0))
        self.assertNotIn("intent_cursor", self.call(review_id=receipt + 1))
        self.assertNotIn("patch_cursor", self.call(review_id=receipt))
        items = self.read(receipt)
        self.assertEqual([item["id"] for item in items], [1, 2, 3, 5, 7, 4])
        self.assertTrue(items[0]["project"])
        self.assertEqual(self.c.focus, (other,))
        for context in (
            self.c.project("chat", 128000)["context"],
            self.c.read_work()["decision_context"],
        ):
            self.assertEqual(context["work"], [f"D{other:02}"])
            self.assertEqual([i["id"] for i in context["user_intent"]], ["I01", "I06"])
        # Kept D02 still supplies an input to D04 until D04 is reconnected.
        self.call(dict(id=2, revision=2, review="keep"), review_id=receipt)
        self.assertEqual([i["id"] for i in self.read(receipt)], [1, 2, 5, 7, 3, 4])
        self.call(dict(id=4, revision=2, review="keep"), review_id=receipt)
        self.assertEqual([i["id"] for i in self.read(receipt)], [1, 2, 7])

    def test_two_receipts_can_be_read_in_either_order_and_expire_together(self):
        self.board.record(dict(decisions=[dict(id=4, revision=1, depends_on=[3])]))
        self.seed(
            dict(quote="Use a row per person.", nodes=[2, 4]),
            dict(quote="Export as text.", nodes=[4]),
        )
        self.begin("chat")
        edits = self.call(
            dict(choice("Split by person"), id=1, revision=1),
            dict(choice("Export a summary"), id=3, revision=1),
        )["reviews"]
        a, b = (r["review_id"] for r in edits)
        x = self.call(review_id=a)["intent_cursor"]
        y = self.call(review_id=b)["intent_cursor"]
        self.assertNotEqual(x, y)
        self.assertEqual(x, self.call(review_id=a, after_id=2)["intent_cursor"])
        self.assertEqual(len(self.read(b)), 2)
        for token, receipt, owner in ((y, b, 4), (x, a, 2)):
            page = self.call(intent_cursor=token)
            self.assertEqual(page["review_id"], receipt)
            shared = page["intents"][0]
            self.assertEqual(shared["nodes"], [owner])
            self.assertEqual(shared["other_node_count"], 1)
        with self.assertRaises(ValueError):
            self.call(intent_cursor=x, review_id=b)
        with self.assertRaises(ValueError):
            self.call(patch_cursor=x)
        self.steer(3)
        for token, receipt in ((x, a), (y, b)):
            with self.assertRaises(ValueError):
                self.call(intent_cursor=token)
            self.assertNotIn("intent_cursor", self.call(review_id=receipt))
        self.finish()
        self.begin("later")
        self.assertEqual(self.call(review_id=a)["total"], 1)
        self.assertNotIn("intent_cursor", self.call(review_id=a))

    def test_partial_update_keeps_distinct_write_versions_and_external_scopes(self):
        a = self.add_choice("Other report")
        b = self.add_choice("Monitor")
        same = "Use the original labels."
        self.seed(dict(quote=same, nodes=[2, a]), dict(quote=same, nodes=[2, a, b]))
        self.begin("chat")
        receipt = self.change()
        old = self.call(review_id=receipt)["intent_cursor"]
        first, second = self.read(receipt)
        self.assertEqual([first["id"], second["id"]], [1, 2])
        self.assertEqual([first["nodes"], second["nodes"]], [[2], [2]])
        self.assertEqual(
            [first["other_node_count"], second["other_node_count"]], [1, 2]
        )
        text = "Use the corrected labels."
        self.c.user_texts.append(text)
        update = {k: first[k] for k in ("id", "revision", "nodes")}
        self.call(intents=[dict(update, quote=text)], review_id=receipt)
        with self.assertRaises(ValueError):
            self.call(intent_cursor=old)
        self.assertEqual(
            self.read(receipt), [second, dict(id=3, revision=1, nodes=[2], quote=text)]
        )
        retained, shared, new = self.call(after_intent_id=0)["intents"]
        self.assertEqual(retained, dict(id=1, revision=2, nodes=[a], quote=same))
        self.assertEqual(shared["nodes"], [2, a, b])
        self.assertEqual(new["quote"], text)
        # An ID can outlive the text version originally associated with it.
        with self.assertRaisesRegex(ValueError, "Stale intent"):
            self.call(intents=[dict(update, retire=True)], review_id=receipt)

    def test_withdrawal_and_rewrite_keep_detached_quotes_separate(self):
        self.seed(
            dict(quote="Count each sample once.", nodes=[2]),
            dict(quote="Keep blank cells.", nodes=[4]),
        )
        self.begin("chat")
        receipt = self.change()
        old = self.call(review_id=receipt)["intent_cursor"]
        self.assertEqual(self.call(review_id=receipt, after_intent_id=0)["intents"], [])
        self.call(dict(id=2, revision=2, review="retire"), review_id=receipt)
        with self.assertRaises(ValueError):
            self.call(intent_cursor=old)
        self.assertEqual([i["id"] for i in self.read(receipt)], [2])
        detached = self.call(review_id=receipt, after_intent_id=0)
        self.assertEqual([i["id"] for i in detached["intents"]], [1])
        self.assertNotIn("intent_cursor", detached)
        self.assertNotIn("candidates", self.read(receipt)[0])
        edit = dict(choice("Hold out sites"), id=1, revision=2)
        latest = self.call(edit)["reviews"][0]["review_id"]
        self.assertNotEqual(receipt, latest)
        self.assertNotIn("intent_cursor", self.call(review_id=receipt))
        self.assertEqual([i["id"] for i in self.read(latest)], [2])

    def test_cycle_and_long_quotes_page_once_without_mixing_work_and_review(self):
        other = self.add_choice("Independent work")
        shared = [
            dict(quote=f"Rule {n} " + '🔍"\\' * 76, nodes=[2, 4, other])
            for n in range(36)
        ]
        private = dict(quote="Benchmark labels only.", nodes=[other])
        self.seed(*shared, private)
        self.begin("chat", (other,))
        receipt = self.change(depends_on=[4])
        work = self.c.project("chat", 8192)["context"]
        token = initial = self.call(review_id=receipt)["intent_cursor"]
        self.assertNotEqual(token, work["intent_cursor"])
        read = []
        while token:
            page = self.call(intent_cursor=token)
            self.assertEqual(page, self.call(intent_cursor=token))
            raw = json.dumps(page, ensure_ascii=False)
            self.assertLessEqual(
                len(json.dumps(raw, ensure_ascii=False).encode()), 4096
            )
            self.assertEqual(page["intent_total"], len(shared))
            self.assertEqual(page["review_id"], receipt)
            self.assertEqual(page["intent_page"], token)
            self.assertTrue(page["intents"])
            read.extend(page["intents"])
            self.assertLessEqual(len(read), len(shared))
            token = page.get("intent_cursor")
        self.assertEqual([i["quote"] for i in read], [i["quote"] for i in shared])
        self.assertTrue(
            all(i["nodes"] == [2, 4] and i["other_node_count"] == 1 for i in read)
        )
        self.assertEqual(self.call(review_id=receipt)["intent_cursor"], initial)
        regular = self.call(intent_cursor=work["intent_cursor"])
        self.assertNotIn("review_id", regular)
        self.assertEqual(regular["intents"][0]["nodes"], [2, 4, other])
        self.b.forget_inputs()
        with self.assertRaises(ValueError):
            self.call(intent_cursor=initial)

    def test_repeated_empty_reads_do_not_walk_the_graph_again(self):
        other = self.add_choice("Other report")
        self.seed(dict(quote="Keep an appendix.", nodes=[other]))
        self.begin("chat")
        receipt = self.change()
        with patch.object(
            self.board.reviews, "pending", wraps=self.board.reviews.pending
        ) as pending:
            for after in (0, 2, 4):
                self.assertNotIn(
                    "intent_cursor", self.call(review_id=receipt, after_id=after)
                )
            pending.assert_called_once_with(1)


if __name__ == "__main__":
    unittest.main()
