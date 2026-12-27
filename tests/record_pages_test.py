"""Lossless map and review reads, including a single very large join."""

import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / p) for p in ("plugin", "dist/deps")]
from board import Board
from mcp import TOOL
from record_pages import RecordPages
from reviews import ReviewIndex


def choice(text, **fields):
    return dict(decision=text, reason="Why", impact="Effect", **fields)


class RecordLimits(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.b = Board(Path(tmp.name), str(uuid4()))
        self.b.toggle(True)

    def bounded(self, result):
        raw = json.dumps(result, ensure_ascii=False)
        # Check both a plain MCP text result and an escaped string in Code Mode.
        self.assertLessEqual(len(json.dumps(raw, ensure_ascii=False).encode()), 8192)

    def read(self, **args):
        result = self.b.record(dict(decisions=[], **args))
        self.bounded(result)
        return result

    def walk(self, **kwargs):
        seen = []
        after = 0
        while True:
            page = self.read(after_id=after, **kwargs)
            self.assertLessEqual(len(page["records"]), 12)
            seen.extend(page["records"])
            if "next_after_id" not in page:
                self.assertEqual(page["total"], len(seen))
                return seen
            self.assertGreater(page["next_after_id"], after)
            after = page["next_after_id"]
            self.assertEqual(after, page["records"][-1]["id"])

    def complete(self, head, read):
        result = dict(head)
        cursor = result.pop("record_cursor")
        result.pop("status", None)
        seen = set()
        lengths = {}
        while cursor:
            self.assertNotIn(cursor, seen)
            seen.add(cursor)
            part = read(cursor)
            self.bounded(part)
            self.assertEqual(
                (part["id"], part["revision"]), (head["id"], head["revision"])
            )
            if "offset" in part:
                ((name, values),) = part["fields"].items()
                self.assertTrue(values)
                self.assertEqual(part["offset"], len(result.setdefault(name, [])))
                self.assertEqual(lengths.setdefault(name, part["total"]), part["total"])
                result[name].extend(values)
            else:
                self.assertTrue(part["fields"])
                self.assertTrue(result.keys().isdisjoint(part["fields"]))
                result.update(part["fields"])
            cursor = part.get("record_cursor")
        self.assertEqual({k: len(result[k]) for k in lengths}, lengths)
        return result

    def test_map_and_pending_receipts_follow_the_last_delivered_id(self):
        b = self.b
        b.record(dict(decisions=[choice("Validation"), choice("Test")]))
        for batch in range(2):
            b.record(
                dict(
                    decisions=[
                        dict(
                            decision=f"Report {n} " + "📊" * 218,
                            reason='"\\' * 200,
                            impact="🔎" * 400,
                            depends_on=[1 + n % 2],
                        )
                        for n in range(20 * batch, 20 * batch + 20)
                    ]
                )
            )
        replies = b.record(
            dict(decisions=[choice(f"New {n}", id=n, revision=1) for n in (1, 2)]),
            turn="edit",
        )
        self.assertEqual(len(replies["reviews"]), 2)
        self.assertEqual([r["id"] for r in self.walk()], list(range(1, 43)))
        self.assertEqual(self.read(after_id=42), dict(total=42, records=[]))
        with patch.object(b.reviews, "includes", wraps=b.reviews.includes) as lookup:
            for review in replies["reviews"]:
                owner = review["id"]
                rid = review["review_id"]
                records = self.walk(review_id=rid)
                self.assertEqual(
                    [r["id"] for r in records], list(range(owner + 2, 43, 2))
                )
                self.assertTrue(all(r["depends_on"] == [owner] for r in records))
                self.assertTrue(all(r["needs_review"] for r in records))
                self.assertLess(len(self.read(review_id=rid)["records"]), 12)
            self.assertLessEqual(lookup.call_count, len(b.rows))
        self.assertEqual(self.read(review_id=999), dict(total=0, records=[]))
        last = replies["reviews"][-1]
        b.record(dict(decisions=[dict(id=last["id"] + 2, revision=2, review="keep")]))
        self.assertEqual(len(self.walk(review_id=last["review_id"])), 19)
        self.assertEqual(len(self.walk()), 42)

    def test_long_correction_survives_in_full_with_a_stable_header(self):
        b = self.b
        b.record(
            dict(
                decisions=[
                    choice("Prior"),
                    choice("Metric", group=["🧪" * 64] * 12),
                    choice("Later"),
                ]
            )
        )
        text = "🎯" * 1200
        b.correct(b.rows[2], text)
        self.assertEqual(self.read()["next_after_id"], 1)
        row = self.read(after_id=1)["records"][0]
        self.assertEqual(self.walk()[1], row)
        self.assertEqual(row["decision"], text)
        self.assertEqual(row["status"], "user_edit")
        full = self.complete(row, lambda k: self.read(record_cursor=k))
        self.assertEqual(full["correction"], text)
        self.assertEqual(full["group"], ["🧪" * 64] * 12)
        self.assertEqual(self.read(after_id=1)["next_after_id"], 2)
        self.assertEqual(self.read(after_id=2)["records"][0]["decision"], "Later")

    def test_one_join_preserves_every_edge_and_withdrawn_input_in_order(self):
        # Sparse 64-bit IDs make an item-count budget unsafe even for edges.
        b = self.b
        b.record(dict(decisions=[choice("Split"), choice("Join", depends_on=[1])]))
        b.correct(b.rows[1], "New split")
        owner = b.rows[1]["review_span"][0]
        b.record(dict(decisions=[dict(id=1, revision=2, decision="New split")]))
        ids = list(range(2**62, 2**62 + 2001))
        parents = list(reversed(ids))
        links = ids[::2] + ids[1::2]
        origins = [-n for n in ids]
        rows = dict(b.rows)
        for i, n in enumerate(ids):
            rows[n] = dict(b.rows[1], id=n, correction=None, retired=bool(i % 2))
            rows[n].pop("review_span")
        rows[2] = dict(
            rows[2],
            derived_from=origins,
            key_override=False,
            value=dict(rows[2]["value"], key=True, depends_on=parents, links=links),
        )
        pages = RecordPages(rows)
        review = pages.page(0, review_id=owner, reviews=ReviewIndex(rows))
        self.bounded(review)
        self.assertEqual(review["total"], 1)
        (head,) = review["records"]
        self.assertEqual(head["decision"], "Join")
        self.assertFalse(head["key"])
        self.assertEqual(head["key_source"], "user")
        self.assertTrue(head["needs_review"])
        self.assertNotIn("depends_on", head)
        full = self.complete(head, pages.detail)
        self.assertEqual(full["depends_on"], parents[::2])
        self.assertEqual(full["retired_inputs"], parents[1::2])
        self.assertEqual(full["links"], links)
        self.assertEqual(full["derived_from"], [f"C{-n}" for n in origins])
        page = pages.page(1)
        self.assertEqual(page["next_after_id"], 2)
        raw = self.complete(page["records"][0], pages.detail)
        self.assertEqual(raw["depends_on"], parents)
        self.assertNotIn("retired_inputs", raw)
        self.assertNotEqual(page["records"][0]["record_cursor"], head["record_cursor"])

    def test_cursor_expires_on_graph_change_or_resume_and_never_writes(self):
        b = self.b
        b.record(dict(decisions=[choice("Split"), choice("Metric")]))
        b.correct(b.rows[2], "🎯" * 1200)
        cursor = self.read(after_id=1)["records"][0]["record_cursor"]
        seq = b.seq
        self.assertEqual(
            TOOL["inputSchema"]["properties"]["record_cursor"]["maxLength"], len(cursor)
        )
        for value in (None, False, {}, [], cursor[:-1], "x" * 33):
            with self.assertRaises(ValueError):
                self.read(record_cursor=value)
        for extra in (
            dict(review_id=1),
            dict(after_id=0),
            dict(decision_cursor=cursor),
            dict(work_cursor="current"),
            dict(candidate_page={}),
            dict(intents=[]),
            dict(decisions=[choice("Should not be written")]),
        ):
            with self.assertRaises(ValueError):
                b.record(dict(dict(decisions=[], record_cursor=cursor), **extra))
        with self.assertRaises(ValueError):
            b.record(dict(decisions=[choice("Mixed")], after_id=1))
        self.assertEqual(b.seq, seq)
        other = Board(b.home, b.thread)
        with self.assertRaises(ValueError):
            other.record(dict(decisions=[], record_cursor=cursor))
        other.change(other.rows[2], processed=False)
        with self.assertRaises(ValueError):
            self.read(record_cursor=cursor)
        row = self.read(after_id=1)["records"][0]
        self.assertNotEqual(row["record_cursor"], cursor)
        self.assertEqual(row["revision"], 3)
        self.assertFalse(row["processed"])
        self.complete(row, lambda k: self.read(record_cursor=k))


if __name__ == "__main__":
    unittest.main()
