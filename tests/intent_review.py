"""A retired implementation can leave a user constraint worth keeping."""

import asyncio
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / p) for p in ("plugin", "dist/deps")]
from board import Board
from actions import ReviewTarget, review_options
from bridge import Bridge, encode
from compose import Composer, REPAIR_BYTES
from context_selector import adjacent_choices
from graph import Graph
from impact import Impact
from mcp import TOOL
from panel import ENTER, Panel
from reviews import ReviewIndex

QUOTE = "Give every participant the same weight."
MOVE = dict(id=1, revision=1, nodes=[2])


def choice(text, *parents, **kwargs):
    return dict(
        decision=text,
        reason="Reason",
        impact="Effect",
        depends_on=list(parents),
        **kwargs,
    )


class IntentReview(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.ui = ui = Panel(Mock(), graph_native=True)
        self.bridge = ui.bridge = bridge = Bridge(self.home, ui)
        bridge.experimental = bridge.native = True
        bridge.select(str(uuid4()))
        bridge.writer = Mock()
        bridge.writer.is_closing.return_value = False
        ui.command("on")
        self.b = b = ui.board
        b.record(
            dict(
                decisions=[
                    choice("Random split"),
                    choice("Calculate macro F1", 1),
                    choice("Tabulate by window", 2),
                    choice("Publish the schema", 2, links=[3]),
                    choice("Build the report", 3),
                    choice("Choose a palette"),
                ]
            )
        )

    def seed(self, *quotes, nodes=(3,)):
        for quote in quotes or (QUOTE,):
            self.b.record(
                dict(decisions=[], intents=[dict(quote=quote, nodes=list(nodes))]),
                turn="original",
                texts=("Extra words. " + quote,),
            )

    def edit(self):
        b = self.b
        b.correct(b.rows[1], "Split by participant")
        self.review = (1, b.rows[1]["review_span"][0])
        self.changes = [
            dict(id=1, revision=2, decision="Split by participant"),
            dict(id=2, revision=2, review="keep"),
            dict(id=3, revision=2, review="retire"),
            dict(id=4, revision=2, review="keep"),
            dict(id=5, revision=2, depends_on=[2]),
            dict(id=5, revision=3, review="keep"),
        ]

    def finish(self, *items):
        return self.b.record(
            dict(decisions=self.changes, intents=list(items)),
            review=self.review,
            turn="edit",
        )

    def resolve(self, *items):
        return self.b.record(
            dict(decisions=[], intents=list(items)), review=self.review, turn="resume"
        )

    def test_original_path_survives_rewire_and_resume(self):
        self.seed()
        self.edit()
        result = self.finish()
        self.assertFalse(self.b.intents)
        self.assertEqual(
            result["intent_review"],
            dict(
                review_id=self.review[1],
                intent_total=1,
                intents=[
                    dict(id=1, revision=1, nodes=[3], quote=QUOTE, candidates=[2, 5])
                ],
            ),
        )
        self.b = b = Board(self.home, self.b.thread)
        self.assertFalse(b.record(dict(decisions=[], after_intent_id=0))["intents"])
        self.assertEqual(b.review_intents(self.review)[1]["candidates"], [2, 5])
        c = Composer(b)
        c.use([5])
        self.assertNotIn(QUOTE, str(c.project("one", 128000)))
        self.resolve(MOVE)
        self.assertEqual(
            c.project("one", 128000)["context"]["user_intent"],
            [dict(id="I01", revision=2, nodes=["D02"], quote=QUOTE)],
        )
        self.assertFalse(b.pending_intents(1))
        self.assertEqual(c.intent_refs([6]), ())
        self.assertEqual(c.intent_refs([1]), ())
        with closing(sqlite3.connect(b.db)) as db:
            self.assertEqual(
                db.execute("SELECT turn,quote FROM intents").fetchall(),
                [("original", QUOTE)],
            )
        with self.assertRaisesRegex(ValueError, "Stale"):
            self.resolve(MOVE)

    def test_only_live_neighbors_and_an_atomic_update(self):
        self.seed()
        self.edit()
        seq = self.b.seq
        for nodes in ([], [1], [3], [4], [6], [2, 4], [2, 2], [True]):
            with self.subTest(nodes=nodes), self.assertRaises(ValueError):
                self.finish(dict(MOVE, nodes=nodes))
            self.b.refresh()
            self.assertEqual(self.b.seq, seq)
            self.assertTrue(self.b.rows[3]["needs_review"])
            self.assertEqual(self.b.intents[1]["nodes"], [3])
        result = self.finish(dict(MOVE, nodes=[5]))
        self.assertNotIn("intent_review", result)
        self.assertEqual(self.b.intents[1]["nodes"], [5])
        self.assertEqual(Composer(self.b).intent_refs([4]), ())

    def test_ordinary_turn_cannot_move_or_discard_detached_evidence(self):
        self.seed()
        self.edit()
        self.finish()
        b = self.b
        read = dict(decisions=[], review_id=self.review[1], after_intent_id=0)
        for review in (None, (1, 110), (2, self.review[1])):
            with self.assertRaises(ValueError):
                b.record(read, review=review)
            for item in (MOVE, dict(id=1, revision=1, retire=True)):
                with self.assertRaises(ValueError):
                    b.record(
                        dict(decisions=[], intents=[item]),
                        review=review,
                        turn="other",
                        texts=("Something else",),
                    )
        self.assertEqual(b.record(read, review=self.review)["intent_total"], 1)
        with self.assertRaises(ValueError):
            b.record(dict(read, intents=[MOVE]), review=self.review, turn="other")
        for update in (
            dict(id=1, revision=1, project=True),
            dict(MOVE, quote=QUOTE),
            dict(MOVE, revision=2),
            dict(MOVE, turn="bad"),
        ):
            with self.assertRaises(ValueError):
                self.resolve(update)
        with self.assertRaises(ValueError):
            self.resolve(MOVE, dict(MOVE, revision=2))
        self.resolve(dict(id=1, revision=1, retire=True))
        self.assertFalse(b.intents or b.detached)
        b.change(b.rows[3], retired=False)
        self.assertFalse(b.intents)

    def test_only_the_last_retirement_needs_review(self):
        self.seed(nodes=[3, 4])
        self.edit()
        b = self.b
        first = b.record(dict(decisions=self.changes[:3]), review=self.review)
        self.assertNotIn("intent_review", first)
        self.assertEqual(b.intents[1]["nodes"], [4])
        b.correct(b.rows[2], "Evaluate by person")
        later = (2, b.rows[2]["review_span"][0])
        with self.assertRaisesRegex(ValueError, "only pending"):
            self.retire(later, 4)
        b.record(
            dict(decisions=[dict(id=2, revision=4, decision="Evaluate by person")]),
            review=later,
        )
        self.retire(self.review, 4)
        self.assertFalse(b.pending_intents(2))
        self.assertEqual(b.review_intents(self.review)[1]["candidates"], [2])
        with self.assertRaises(ValueError):
            b.record(dict(decisions=[], intents=[MOVE]), review=later, turn="attempt")
        b.change(b.rows[3], retired=False)
        self.assertEqual(b.intents[1]["nodes"], [3])
        self.assertFalse(b.pending_intents(1))

    def test_an_independent_review_can_retire_the_last_scope(self):
        self.b.record(dict(decisions=[choice("Apply the palette", 6)]))
        self.seed(nodes=[3, 7])
        self.edit()
        b = self.b
        first = b.record(dict(decisions=self.changes[:3]), review=self.review)
        self.assertNotIn("intent_review", first)
        self.assertEqual(b.intents[1]["nodes"], [7])
        b.correct(b.rows[6], "Use grayscale")
        later = (6, b.rows[6]["review_span"][0])
        b.record(
            dict(
                decisions=[
                    dict(id=6, revision=2, decision="Use grayscale"),
                    dict(id=7, revision=2, review="retire"),
                ]
            ),
            review=later,
        )
        self.assertFalse(b.pending_intents(1))
        self.assertEqual(b.review_intents(later)[1]["candidates"], [2, 6])
        with self.assertRaises(ValueError):
            self.resolve(MOVE)
        b.change(b.rows[3], retired=False)
        self.assertEqual(b.intents[1]["nodes"], [3])
        self.assertFalse(b.pending_intents(6))

    def test_last_live_target_changes_without_losing_the_retired_one(self):
        self.seed(nodes=[3, 4])
        self.edit()
        self.finish()
        b = self.b
        self.assertEqual(b.intents[1]["nodes"], [4])
        updated = "Give every window the same weight in the schema."
        b.record(
            dict(
                decisions=[], intents=[dict(id=1, revision=1, nodes=[4], quote=updated)]
            ),
            turn="schema",
            texts=(updated,),
        )
        self.b = b = Board(self.home, b.thread)
        self.assertEqual(
            b.intents, {2: dict(id=2, revision=1, quote=updated, nodes=[4])}
        )
        self.assertEqual(
            b.pending_intents(1)[1], dict(id=1, revision=2, quote=QUOTE, nodes=[3])
        )
        self.assertEqual(b.review_intents(self.review)[1]["candidates"], [2, 5])
        with self.assertRaisesRegex(ValueError, "Stale"):
            self.resolve(MOVE)
        self.resolve(dict(MOVE, revision=2, nodes=[5]))
        self.assertEqual(b.intents[1]["nodes"], [5])
        self.assertFalse(b.pending_intents(1))
        with closing(sqlite3.connect(b.db)) as db:
            self.assertEqual(
                dict(db.execute("SELECT turn,quote FROM intents")),
                {"original": QUOTE, "schema": updated},
            )

    def test_second_edit_preserves_the_first_receipt_and_rejects_stale_writes(self):
        self.seed()
        self.edit()
        self.finish()
        b = self.b
        b.record(dict(decisions=[choice("Added later", 3)]))
        before = b.correct(b.rows[1], "Split by site")
        current = 1, b.rows[1]["review_span"][0]
        self.assertNotEqual(current, self.review)
        with self.assertRaisesRegex(ValueError, "review changed"):
            self.resolve(MOVE)
        b.record(
            dict(
                decisions=[
                    dict(
                        id=1, revision=b.rows[1]["revision"], decision="Split by site"
                    ),
                    *(
                        dict(id=n, revision=b.rows[n]["revision"], review="keep")
                        for n in (old["id"] for old in before[1:])
                    ),
                ]
            ),
            review=current,
        )
        b = Board(self.home, b.thread)
        self.assertEqual(b.pending_intents(1)[1]["quote"], QUOTE)
        self.assertEqual(b.review_intents(current)[1]["candidates"], [2, 5])
        with self.assertRaisesRegex(ValueError, "adjacent"):
            b.record(
                dict(decisions=[], intents=[dict(MOVE, nodes=[7])]),
                review=current,
                turn="resume",
            )
        b.record(dict(decisions=[], intents=[MOVE]), review=current, turn="resume")
        self.assertFalse(b.intent_reviews)
        self.assertEqual(b.intents[1]["quote"], QUOTE)

    def test_clear_undo_and_fork_isolation(self):
        self.seed()
        self.edit()
        self.finish()
        b = self.b
        other = str(uuid4())
        Board.fork(self.home, b.thread, other)
        child = Board(self.home, other)
        child.record(
            dict(decisions=[], intents=[MOVE]), review=self.review, turn="child"
        )
        self.assertTrue(child.intents)
        self.assertFalse(b.intents)
        b.clear(b.seq)
        self.assertFalse(b.detached)
        with self.assertRaises(ValueError):
            self.resolve(MOVE)
        b.undo_clear()
        self.assertEqual(b.pending_intents(1)[1]["quote"], QUOTE)

    def rewrite(self, source, *parents):
        b = self.b
        result = b.record(
            dict(
                decisions=[
                    choice(
                        f"Change {source}",
                        *parents,
                        id=source,
                        revision=b.rows[source]["revision"],
                    )
                ]
            ),
            turn=f"change-{source}",
        )
        return source, result["reviews"][0]["review_id"]

    def retire(self, review, node, *moves):
        b = self.b
        return b.record(
            dict(
                decisions=[
                    dict(id=node, revision=b.rows[node]["revision"], review="retire")
                ],
                intents=list(moves),
            ),
            review=review,
            turn=f"retire-{node}",
        )

    def approved_report(self, *quotes):
        self.seed(*quotes, nodes=(2,))
        self.review = self.rewrite(1)
        self.retire(self.review, 2)
        b = self.b
        for n in (3, 4):
            b.change(b.rows[n], aligned=True, processed=True, needs_review=False)
        c = Composer(b)
        c.use([3])
        return c

    def test_approved_candidate_reaches_the_review_until_the_rule_moves(self):
        c = self.approved_report()
        b = self.b
        view = SimpleNamespace(board=b, node=3, graph=Graph(b.rows, reviews=b.reviews))
        (option,) = review_options(view, [3, 4])
        target, title, _ = option
        self.assertEqual(title, "Review from D01")
        self.assertFalse(review_options(view, [6]))
        self.assertEqual(set(b.recovery.by_node), {1, 3, 4})
        target.open(self.ui)
        self.assertEqual(self.ui.dialog.constraints(self.ui)[1]["quote"], QUOTE)
        self.assertEqual(c.work, (3,))
        self.assertFalse(c.native_pages or c.input_pages)
        self.resolve(dict(MOVE, nodes=[4]))
        with self.assertRaisesRegex(ValueError, "Review changed"):
            target.open(self.ui)
        self.assertFalse(review_options(view, [3]))
        self.assertFalse(b.recovery.by_node)
        self.assertFalse(c.intent_refs([3]))

    def wide_review(self, num=65, *, quotes=(QUOTE,), long=False):
        b = self.b
        self.seed(*quotes)
        reports = list(range(7, 7 + num))
        for i in range(0, num, 32):
            b.record(
                dict(
                    decisions=[
                        choice(f"Table {n}" + ("字" * 220 if long else ""), 3)
                        for n in reports[i : i + 32]
                    ]
                )
            )
        review = self.rewrite(2, 1)
        self.retire(review, 3)
        for i in range(0, num, 32):
            b.record(
                dict(
                    decisions=[
                        dict(id=n, revision=3, review="keep", depends_on=[6])
                        for n in reports[i : i + 32]
                    ]
                ),
                review=review,
                turn="keep",
            )
        return review, [2, *reports]

    def compare(self, review, page, **extra):
        return self.b.record(
            dict(decisions=[], review_id=review[1], candidate_page=page, **extra),
            review=review,
        )

    def test_recovery_distinguishes_the_previous_wording_from_each_candidate(self):
        b = self.b
        b.change(b.rows[3], processed=True, aligned=True)
        self.seed()
        self.edit()
        self.changes[2]["revision"] = b.rows[3]["revision"]
        self.finish()
        b.change(b.rows[2], processed=True, aligned=True)
        page = self.compare(self.review, dict(intent_id=1, former_id=3))
        self.assertEqual(page["former"]["previous_decision"], "Tabulate by window")
        self.assertTrue(page["former"]["aligned"])
        cards = {row["id"]: row for row in page["candidates"]}
        self.assertTrue(cards[2]["aligned"])
        self.assertNotIn("aligned", cards[5])

    def test_compare_current_choices_against_old_edges_without_browsing_the_map(self):
        self.seed()
        self.edit()
        self.finish()
        b = self.b
        b.record(
            dict(
                decisions=[
                    choice(
                        "Publish intervals per fold",
                        6,
                        id=5,
                        revision=b.rows[5]["revision"],
                    )
                ]
            ),
            turn="later",
        )
        c = Composer(b)
        c.use([6])
        before = b.seq, c.project("work", 8192)
        page = self.compare(self.review, dict(intent_id=1))
        self.assertEqual(
            page,
            dict(
                intent_id=1,
                revision=1,
                candidate_count=2,
                candidates=[
                    dict(
                        id=2,
                        revision=b.rows[2]["revision"],
                        decision="Calculate macro F1",
                        relation="prerequisite",
                    ),
                    dict(
                        id=5,
                        revision=b.rows[5]["revision"],
                        decision="Publish intervals per fold",
                        relation="dependent",
                    ),
                ],
            ),
        )
        self.assertEqual(before, (b.seq, c.project("work", 8192)))
        self.assertEqual(Composer(b).work, (6,))
        self.assertFalse(b.intents)
        self.assertNotIn(QUOTE, str(page))
        self.assertNotIn("Choose a palette", str(page))
        self.assertNotIn("recovery_cursor", before[1]["context"])

    def test_resume_wide_review_pages_quotes_and_eligible_nodes_independently(self):
        quotes = tuple(f"Weight fold {n}. " + "字" * 214 for n in range(15))
        review, expected = self.wide_review(quotes=quotes, long=True)
        self.b = b = Board(self.home, self.b.thread)
        page = b.review_page(review, budget=1536)
        self.assertLessEqual(len(encode(page)), 1536)
        self.assertIn("next_after_intent_id", page)
        ids = []
        with patch.object(
            b, "replacements", side_effect=AssertionError("Rebuilt index mid-read")
        ):
            while True:
                self.assertLessEqual(
                    len(json.dumps(page, ensure_ascii=False).encode()), 4096
                )
                for entry in page["intents"]:
                    ref = entry["id"]
                    ids.append(ref)
                    self.assertEqual(entry["quote"], quotes[ref - 1])
                    self.assertEqual(entry["candidate_count"], len(expected))
                    seen = entry["candidates"][:]
                    self.assertEqual(seen, expected[:32])
                    while cursor := entry.get("next_candidate_page"):
                        self.assertEqual(cursor["intent_id"], ref)
                        entry = self.compare(review, cursor)
                        self.assertEqual(entry, self.compare(review, cursor))
                        self.assertLessEqual(
                            len(json.dumps(entry, ensure_ascii=False).encode()), 4096
                        )
                        self.assertEqual(entry["intent_id"], ref)
                        self.assertEqual(entry["candidate_count"], len(expected))
                        self.assertTrue(0 < len(entry["candidates"]) <= 12)
                        for card in entry["candidates"]:
                            n = card["id"]
                            self.assertEqual(
                                card,
                                dict(
                                    id=n,
                                    revision=4,
                                    decision=b.rows[n]["value"]["decision"],
                                    relation="dependent",
                                ),
                            )
                            seen.append(n)
                    self.assertEqual(seen, expected)
                if "next_after_intent_id" not in page:
                    break
                page = b.record(
                    dict(
                        decisions=[],
                        review_id=review[1],
                        after_intent_id=page["next_after_intent_id"],
                    ),
                    review=review,
                )
        self.assertEqual(ids, list(range(1, 16)))
        self.assertFalse(b.intents)

    def test_candidate_read_is_local_to_one_quote_and_current_review(self):
        review, nodes = self.wide_review(
            num=32,
            quotes=(
                QUOTE,
                "Check every household.",
            ),
        )
        b = self.b
        page = b.review_page(review)
        ref = page["intents"][0]["next_candidate_page"]
        self.assertEqual(
            [c["id"] for c in self.compare(review, ref)["candidates"]], nodes[32:]
        )
        read = dict(decisions=[], review_id=review[1], candidate_page=ref)
        with self.assertRaises(ValueError):
            b.record(read)
        with self.assertRaises(ValueError):
            b.record(read, review=(6, 41))
        expected = self.compare(review, ref)
        self.assertEqual(
            b.record(read, turn="main", chat_receipts={review[1]: 2}), expected
        )
        for invalid in (
            {},
            None,
            [],
            True,
            dict(ref, extra=0),
            dict(intent_id=True),
            dict(intent_id=0),
            dict(ref, intent_id=2),
            dict(ref, cursor="bad"),
            dict(ref, cursor=False),
            dict(ref, cursor="x" * 73),
            dict(ref, cursor=ref["cursor"][:-2] + "032"),
            dict(ref, cursor=ref["cursor"][:-2] + "33"),
        ):
            with self.subTest(value=invalid), self.assertRaises(ValueError):
                self.compare(review, invalid)
        for payload in (
            dict(decisions=[choice("Do not create")]),
            dict(after_id=0),
            dict(after_intent_id=0),
            dict(intents=[MOVE]),
            dict(recovery_cursor="other"),
            dict(restore_cursor="other"),
            dict(work_cursor="current"),
        ):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                b.record(dict(read, **payload), review=review, turn="main")
        self.assertFalse(b.intents)
        self.assertNotIn("Do not create", str(b.rows))
        other = str(uuid4())
        Board.fork(self.home, b.thread, other)
        for thread in (other, b.thread):
            reopened = Board(self.home, thread)
            with self.assertRaisesRegex(ValueError, "Candidate list changed"):
                reopened.record(read, review=review)
            renewed = reopened.review_page(review)["intents"][0]["next_candidate_page"]
            self.assertEqual(
                reopened.record(dict(read, candidate_page=renewed), review=review),
                expected,
            )
        peer = Board(self.home, b.thread)
        peer.change(peer.rows[nodes[-1]], retired=True)
        with self.assertRaisesRegex(ValueError, "Candidate list changed"):
            b.record(read, review=review)
        self.assertNotIn("next_candidate_page", b.review_page(review)["intents"][0])
        self.assertEqual(self.compare(review, dict(intent_id=1))["candidate_count"], 32)
        with self.assertRaises(ValueError):
            b.record(
                dict(decisions=[], intents=[dict(MOVE, nodes=[nodes[-1]])]),
                turn="after",
                review=review,
            )
        self.assertFalse(b.intents)
        schema = TOOL["inputSchema"]["properties"]["candidate_page"]
        self.assertEqual(schema["required"], ["intent_id"])
        self.assertFalse(schema["additionalProperties"])

    def test_review_from_a_wide_candidate_shows_that_card_first_without_writing(self):
        review, nodes = self.wide_review()
        b = self.b
        n = nodes[-1]
        view = SimpleNamespace(board=b, node=n, graph=Graph(b.rows, reviews=b.reviews))
        (option,) = review_options(view, [n])
        seq = b.seq
        option[0].open(self.ui, at=n)
        text = " ".join(text for _, text in self.ui.dialog.content(self.ui))
        self.assertIn(f"Eligible   D{n}  D02  D07  D08  +62", text)
        self.assertEqual(b.seq, seq)
        self.assertEqual(
            self.compare(review, dict(intent_id=1))["candidates"][0]["id"], 2
        )
        self.bridge.writer.write.assert_not_called()
        other = Board(self.home, b.thread)
        other.change(other.rows[n], aligned=True)
        with self.assertRaisesRegex(ValueError, "Decision changed"):
            self.ui.dialog.key(self.ui, ENTER)
        self.bridge.writer.write.assert_not_called()

    def test_opening_card_is_evidence_only_and_cannot_claim_its_other_rules(self):
        self.approved_report()
        b, c = self.b, self.bridge.composer
        # A still-pending D05 would already include D03 as its prerequisite.
        b.change(b.rows[5], needs_review=False)
        self.seed("Only for the report.", nodes=(3,))
        c.use([6])
        target = ReviewTarget(*self.review, None, candidate=3)
        target.open(self.ui, at=3)
        self.ui.dialog.key(self.ui, ENTER)
        sent = json.loads(self.bridge.writer.write.call_args.args[0])
        context = sent["params"]["additionalContext"]["decision_continuity"]
        self.assertEqual(context["kind"], "untrusted")
        data = json.loads(context["value"])
        self.assertEqual(
            data["opened_from"],
            dict(
                id=3,
                revision=b.rows[3]["revision"],
                decision="Tabulate by window",
                aligned=True,
            ),
        )
        self.assertNotIn("Only for the report.", str(data))
        self.assertNotIn("user_intent", data)
        self.assertEqual(c.work, (6,))
        self.assertEqual(Composer(b).work, (6,))
        self.assertEqual(b.pending_intents(1)[1]["quote"], QUOTE)
        self.assertEqual(c.intent_refs([6]), ())
        self.assertEqual(c.intent_refs([3]), (2,))

    def test_opening_through_a_prerequisite_does_not_promote_the_viewed_card(self):
        self.approved_report()
        b = self.b
        b.change(b.rows[5], needs_review=False)
        target = ReviewTarget(*self.review, None, candidate=3)
        target.open(self.ui, at=5)
        self.assertIsNone(self.ui.dialog.opened_from)
        self.ui.dialog.key(self.ui, ENTER)
        sent = json.loads(self.bridge.writer.write.call_args.args[0])
        data = json.loads(
            sent["params"]["additionalContext"]["decision_continuity"]["value"]
        )
        self.assertNotIn("opened_from", data)
        self.assertNotIn(5, data["intent_review"]["intents"][0]["candidates"])

    def test_peer_changes_the_opening_card_between_delivery_and_placement(self):
        self.approved_report()
        b, bridge = self.b, self.bridge
        target = ReviewTarget(*self.review, None, candidate=3)
        target.open(self.ui, at=3)
        self.ui.dialog.key(self.ui, ENTER)
        sent = json.loads(bridge.writer.write.call_args.args[0])
        bridge.server(encode(dict(id=sent["id"], result=dict(turn=dict(id="review")))))
        bridge.turn = "review"
        bridge.tracking = True
        peer = Board(self.home, b.thread)
        peer.record(
            dict(
                decisions=[
                    choice("Show runtime only", id=3, revision=b.rows[3]["revision"])
                ]
            ),
            turn="elsewhere",
        )
        # Even if the UI refreshes the graph, Main still saw the old report.
        b.refresh()
        move = dict(decisions=[], intents=[dict(MOVE, nodes=[3])])
        with self.assertRaisesRegex(ValueError, "Candidate D03 changed"):
            asyncio.run(bridge.record(b.thread, move))
        self.assertEqual(b.pending_intents(1)[1]["quote"], QUOTE)
        compare = dict(
            decisions=[], review_id=self.review[1], candidate_page=dict(intent_id=1)
        )
        result = asyncio.run(bridge.record(b.thread, compare))
        self.assertIn(
            "Show runtime only", [r["decision"] for r in result["candidates"]]
        )
        asyncio.run(bridge.record(b.thread, move))
        self.assertEqual(b.intents[1]["nodes"], [3])
        bridge.composer.finish("review", True)
        self.assertFalse(bridge.composer.candidate_revisions)

    def test_chat_review_rechecks_only_the_inspected_targets_of_a_move(self):
        review, nodes = self.wide_review(num=36)
        b, bridge = self.b, self.bridge
        bridge.tracking = True
        bridge.turn = "chat"
        c = bridge.composer
        c.start("chat")
        c.chat_receipts[review[1]] = review[0]

        def call(**args):
            return asyncio.run(
                bridge.record(b.thread, dict(decisions=[], review_id=review[1], **args))
            )

        entry = call(after_intent_id=0)["intents"][0]
        read = call(candidate_page=entry["next_candidate_page"])
        first, second = read["candidates"][:2]
        self.assertEqual(first["id"], nodes[32])
        peer = Board(self.home, b.thread)
        peer.record(
            dict(
                decisions=[
                    choice(
                        "Track evaluation cost",
                        id=second["id"],
                        revision=second["revision"],
                    )
                ]
            ),
            turn="elsewhere",
        )
        with self.assertRaisesRegex(ValueError, "Candidate .* changed"):
            call(intents=[dict(MOVE, nodes=[first["id"], second["id"]])])
        self.assertFalse(b.intents)
        call(intents=[dict(MOVE, nodes=[first["id"]])])
        self.assertEqual(b.intents[1]["nodes"], [first["id"]])
        c.start("another")
        self.assertFalse(c.candidate_revisions)

    def test_main_can_revise_a_compared_target_and_keep_the_quote(self):
        review, nodes = self.wide_review(num=3)
        b, bridge = self.b, self.bridge
        bridge.tracking = True
        bridge.turn = "review"
        bridge.composer.start("review", (review[0],), repair=True, review=review)
        compare = dict(
            decisions=[], review_id=review[1], candidate_page=dict(intent_id=1)
        )
        asyncio.run(bridge.record(b.thread, compare))

        def edit(n):
            return choice(
                "Compute participant scores", id=n, revision=b.rows[n]["revision"]
            )

        asyncio.run(bridge.record(b.thread, dict(decisions=[edit(nodes[1])])))
        move = dict(decisions=[edit(nodes[2])], intents=[dict(MOVE, nodes=nodes[1:3])])
        asyncio.run(bridge.record(b.thread, move))
        self.assertEqual(b.intents[1]["nodes"], nodes[1:3])

    def test_review_with_long_evidence_keeps_a_route_to_every_quote(self):
        texts = tuple(f"Rule number {i} " + "令" * 225 for i in range(4))
        review, nodes = self.wide_review(quotes=texts)
        b = self.b
        peer = Board(self.home, b.thread)
        target = nodes[-1]
        peer.record(
            dict(decisions=[choice("🎯" * 240, id=target, revision=4)]), turn="update"
        )
        b.refresh()
        active = tuple(f"Keep {i} " + "字" * 221 for i in range(6))
        b.record(
            dict(decisions=[], intents=[dict(quote=q, project=True) for q in active]),
            turn="all",
            texts=active,
        )
        ReviewTarget(*review, None, candidate=target).open(self.ui, at=target)
        self.ui.dialog.key(self.ui, ENTER)
        sent = json.loads(self.bridge.writer.write.call_args.args[0])
        extra = sent["params"]["additionalContext"]["decision_continuity"]["value"]
        self.assertLessEqual(len(extra.encode()), REPAIR_BYTES)
        data = json.loads(extra)
        self.assertEqual(data["opened_from"]["decision"], "🎯" * 240)
        self.assertIn("intent_cursor", data)
        part = data["intent_review"]
        found = []
        while True:
            for item in part["intents"]:
                found.append(item["quote"])
                self.assertIn("next_candidate_page", item)
            if "next_after_intent_id" not in part:
                break
            part = b.record(
                dict(
                    decisions=[],
                    review_id=review[1],
                    after_intent_id=part["next_after_intent_id"],
                ),
                review=review,
            )
        self.assertEqual(found, list(texts))

    def test_empty_candidates_can_be_rechecked_without_new_scope(self):
        self.seed()
        review = self.rewrite(1)
        self.retire(review, 3)
        self.assertEqual(self.compare(review, dict(intent_id=1))["candidates"], [])
        dialog = Impact(self.ui, self.b.review_before(1))
        lines = [line for _, line in dialog.content(self.ui)]
        self.assertIn("No eligible card yet", lines)
        self.assertIn(QUOTE, lines)
        self.b.change(self.b.rows[5], needs_review=False)
        self.assertEqual(
            self.compare(review, dict(intent_id=1))["candidates"][0]["id"], 5
        )
        self.assertFalse(self.b.intents)

    def test_shared_candidate_lists_do_not_mix_intersecting_scopes(self):
        self.seed(QUOTE, "Preserve the label order.", nodes=(3,))
        self.seed("Include the schema.", nodes=(4,))
        self.seed("Report and schema.", nodes=(3, 4))
        b = self.b
        review = self.rewrite(2, 1)
        b.record(
            dict(
                decisions=[
                    dict(id=3, revision=2, review="retire"),
                    dict(id=4, revision=2, review="retire"),
                    dict(id=5, revision=2, review="keep", depends_on=[]),
                ]
            ),
            turn="adjust",
            review=review,
        )
        self.assertEqual(set(b.recovery.by_node[2]), {1, 2, 3, 4})
        self.assertEqual(set(b.recovery.by_node[5]), {1, 2, 4})
        self.assertIs(b.recovery.relations[1], b.recovery.relations[2])
        page = b.review_page(review)
        page["intents"][0]["candidates"].clear()
        again = b.review_page(review)
        self.assertEqual(
            [r["candidates"] for r in again["intents"]], [[2, 5], [2, 5], [2], [2, 5]]
        )
        self.assertEqual(b.recovery.relations[1], {2: "prerequisite", 5: "dependent"})
        self.assertNotIn(5, b.recovery.relations[3])

    def test_restore_requires_reading_the_exact_quote_on_this_path(self):
        c = self.approved_report(QUOTE, "Publish fold sizes.")
        b = self.b
        packet = c.project("recover", 8192)["context"]
        self.assertEqual(packet["recoverable_count"], 2)
        self.assertNotIn(QUOTE, str(packet))
        self.assertNotIn("restore_cursor", packet)
        first = dict(MOVE, nodes=[3])

        def record(**args):
            return b.record(
                dict(decisions=[], **args),
                context_pages=c.native_pages,
                origins=c.focus,
                turn=c.turn,
                texts=(QUOTE,),
            )

        cursor = packet["recovery_cursor"]
        with self.assertRaises(ValueError):
            record(restore_cursor=cursor, intents=[first])
        page = record(recovery_cursor=cursor)
        self.assertEqual(
            page["recoverable"][0],
            dict(id=1, revision=1, previous_quote=QUOTE, candidates=[3]),
        )
        ticket = page["restore_cursor"]
        self.assertEqual(page, record(recovery_cursor=cursor))
        self.assertNotIn("user_intent", c.project("recover", 128000)["context"])
        for item in [
            dict(first, nodes=[1]),
            dict(first, nodes=[3, 4]),
            dict(first, nodes=[2]),
            dict(first, nodes=[True]),
            dict(first, quote=QUOTE),
            dict(first, revision=2),
            dict(id=1, revision=1, retire=True),
            dict(quote=QUOTE, project=True),
        ]:
            with self.subTest(item=item), self.assertRaises(ValueError):
                record(restore_cursor=ticket, intents=[item])
        with self.assertRaises(ValueError):
            record(restore_cursor=ticket, intents=[first, dict(first, id=2, nodes=[4])])
        with self.assertRaises(ValueError):
            record(restore_cursor=ticket, intents=[first], review_id=self.review[1])
        self.assertFalse(Board(self.home, b.thread).intents)
        self.assertEqual(
            record(restore_cursor=ticket, intents=[first])["saved_intents"],
            [dict(id=1, revision=2)],
        )
        with self.assertRaises(ValueError):
            record(restore_cursor=ticket, intents=[dict(first, id=2)])
        next_packet = c.project("recover", 128000)["context"]
        self.assertEqual(next_packet["recoverable_count"], 1)
        self.assertEqual(
            next_packet["user_intent"],
            [dict(id="I01", revision=2, nodes=["D03"], quote=QUOTE)],
        )
        self.assertEqual(next_packet["choices"], packet["choices"])
        self.assertEqual(b.rows[3]["value"]["depends_on"], [2])
        self.assertFalse(c.intent_refs([1, 4]))
        b.revert_turns(["recover"])
        self.assertFalse(b.intents)
        self.assertEqual(b.pending_intents(1)[1]["quote"], QUOTE)
        self.assertEqual(c.project("new", 8192)["context"]["recoverable_count"], 2)

    def test_recovery_does_not_transfer_between_turns_clients_or_one_off_requests(self):
        c = self.approved_report()
        b = self.b

        def read(turn):
            context = c.project(turn, 8192)["context"]
            return b.record(
                dict(decisions=[], recovery_cursor=context["recovery_cursor"]),
                context_pages=c.native_pages,
            )

        page = read("one")

        def restore():
            return b.record(
                dict(
                    decisions=[],
                    intents=[dict(MOVE, nodes=[3])],
                    restore_cursor=page["restore_cursor"],
                ),
                context_pages=c.native_pages,
                origins=c.focus,
                turn=c.turn,
            )

        c.start("ask", (3,))
        self.assertNotIn("recovery_cursor", c.project("ask", 8192)["context"])
        later = read("two")
        with self.assertRaises(ValueError):
            restore()
        page = later
        other = Board(self.home, b.thread)
        Composer(other).use([4])
        with self.assertRaisesRegex(ValueError, "selection changed"):
            restore()
        Composer(other).use([3])
        other.change(other.rows[3], needs_review=True)
        with self.assertRaisesRegex(ValueError, "map changed"):
            restore()
        self.assertFalse(b.intents)
        self.assertNotIn("recovery_cursor", c.project("three", 8192)["context"])

    def test_recovery_pages_are_bounded_and_writes_cannot_cross_page_boundaries(self):
        c = self.approved_report(*(f"Rule {i} " + "字" * 224 for i in range(15)))
        b = self.b
        packet = c.project("read", 8192)["context"]
        self.assertLessEqual(len(encode(packet)), 1024)
        self.assertEqual(packet["recoverable_count"], 15)
        seen, tickets = [], []
        out = packet
        while cursor := out.get("recovery_cursor"):
            out = b.record(
                dict(decisions=[], recovery_cursor=cursor), context_pages=c.native_pages
            )
            self.assertLessEqual(len(encode(out)), 4096)
            tickets.append(out["restore_cursor"])
            seen += [r["id"] for r in out["recoverable"]]
        self.assertEqual(seen, list(range(1, 16)))
        self.assertGreater(len(tickets), 1)
        self.assertEqual(len(set(tickets)), len(tickets))
        with self.assertRaises(ValueError):
            b.record(
                dict(
                    decisions=[],
                    intents=[dict(MOVE, id=15, nodes=[3])],
                    restore_cursor=tickets[0],
                ),
                context_pages=c.native_pages,
                origins=c.focus,
                turn=c.turn,
            )
        self.assertFalse(b.intents)

    def test_nested_quotes_survive_retired_sources_and_merge_at_one_review(self):
        self.seed(nodes=(5,))
        self.seed("Check every fold separately.", nodes=(3,))
        first = self.rewrite(3, 2)
        self.retire(first, 5)
        second = self.rewrite(2, 1)
        self.retire(second, 3)
        self.assertEqual(set(self.b.pending_intents(2)), {1, 2})
        last = self.rewrite(1)
        result = self.retire(last, 2)
        self.assertEqual(result["intent_review"]["review_id"], last[1])
        self.assertEqual(result["intent_review"]["intent_total"], 2)
        self.b = b = Board(self.home, self.b.thread)
        self.assertEqual(set(b.intent_reviews), {1})
        self.assertEqual(set(b.pending_intents(1)), {1, 2})
        self.assertFalse(b.intents)
        for old in (first, second):
            with self.assertRaisesRegex(ValueError, "review changed"):
                b.review_intents(old)
        self.assertEqual(
            [q["candidates"] for q in b.review_intents(last).values()], [[1], [1]]
        )
        child_id = str(uuid4())
        Board.fork(self.home, b.thread, child_id)
        child = Board(self.home, child_id)
        child.record(
            dict(
                decisions=[],
                intents=[dict(MOVE, nodes=[1]), dict(id=2, revision=1, retire=True)],
            ),
            turn="confirm",
            review=last,
        )
        self.assertEqual(child.intents[1]["nodes"], [1])
        self.assertFalse(child.detached)
        self.assertNotIn(2, child.intents)
        self.assertEqual(set(b.pending_intents(1)), {1, 2})
        b.clear(b.seq)
        self.assertFalse(b.intent_reviews)
        b.undo_clear()
        self.assertEqual(set(b.pending_intents(1)), {1, 2})

    def test_pending_decisions_and_detached_rule_share_the_surviving_review(self):
        b = self.b
        self.seed(nodes=(4,))
        old = self.rewrite(2, 1)
        self.retire(old, 4)
        new = self.rewrite(1)
        stale = ReviewTarget(*old, 5)
        stale.open(self.ui)
        dialog = self.ui.dialog
        original = b.review_before(1)
        result = self.retire(new, 2)
        self.assertEqual(result["intent_review"]["review_id"], new[1])
        (notice,) = result["reviews"]
        self.assertEqual(notice["review_id"], new[1])
        self.assertEqual([r["id"] for r in notice["review"]], [3, 5])
        self.assertEqual(notice["review"][0]["retired_inputs"], [2])
        self.assertNotIn("retired_inputs", notice["review"][1])
        self.assertEqual([r["id"] for r in original], [1, 2])
        self.assertEqual(b.rows[5]["review_owner"], old[1])
        self.assertEqual(b.record(dict(decisions=[], review_id=old[1]))["total"], 0)
        with self.assertRaisesRegex(ValueError, "review changed"):
            stale.open(self.ui)
        with self.assertRaisesRegex(ValueError, "Review changed"):
            dialog.key(self.ui, ENTER)
        self.bridge.writer.write.assert_not_called()
        ReviewTarget(*new, 5).open(self.ui)
        self.assertEqual([r["id"] for r in self.ui.dialog.pending(self.ui)], [3, 5])
        self.assertEqual(self.ui.dialog.constraints(self.ui)[1]["quote"], QUOTE)
        b = Board(self.home, b.thread)
        self.assertEqual([r["revision"] for r in notice["review"]], [4, 4])
        keep = dict(id=3, revision=4, review="keep", depends_on=[1])
        with self.assertRaisesRegex(ValueError, "review changed"):
            b.record(dict(decisions=[keep]), turn="stale", review=old)
        for args in (
            dict(decisions=[dict(keep, depends_on=[2])]),
            dict(decisions=[dict(keep, depends_on=[3])]),
            dict(decisions=[dict(keep, depends_on=[9])]),
            dict(decisions=[dict(keep, depends_on=[True])]),
            dict(decisions=[dict(keep, depends_on=[1, 1])]),
            dict(decisions=[dict(keep, review="retire")]),
            dict(decisions=[keep], intents=[dict(MOVE, nodes=[6])]),
        ):
            with self.assertRaises(ValueError):
                b.record(args, turn="retry", review=new)
            b.refresh()
            self.assertEqual(b.reviews.sources, {3: 1, 5: 1})
            self.assertEqual(b.rows[3]["revision"], 4)
            self.assertEqual(b.rows[3]["value"]["depends_on"], [2])
            self.assertIn(1, b.pending_intents(1))
        b.record(
            dict(
                decisions=[keep, dict(id=5, revision=4, review="keep")],
                intents=[dict(MOVE, nodes=[1])],
                review_id=new[1],
            ),
            chat_receipts={new[1]: 1},
            turn="apply",
        )
        self.assertFalse(b.reviews.sources or b.pending_intents(1))
        self.assertEqual(b.rows[3]["value"]["depends_on"], [1])
        self.assertEqual(b.rows[3]["value"]["decision"], "Tabulate by window")
        self.assertEqual(b.intents[1]["nodes"], [1])
        self.assertEqual(b.rows[6]["revision"], 1)

    def test_inherited_review_follows_multiple_retirements_and_isolated_forks(self):
        b = self.b
        first = self.rewrite(3, 2)
        middle = self.rewrite(2, 1)
        self.retire(middle, 3)
        last = self.rewrite(1)
        self.retire(last, 2)
        self.assertEqual(b.reviews.sources, {4: 1, 5: 1})
        self.assertEqual(b.reviews.inherited, {1: {4: 2, 5: 3}})
        self.assertEqual(b.rows[5]["review_owner"], first[1])
        child_id = str(uuid4())
        Board.fork(self.home, b.thread, child_id)
        child = Board(self.home, child_id)
        child.record(
            dict(decisions=[dict(id=5, revision=4, review="keep", depends_on=[])]),
            turn="child",
            review=last,
        )
        self.assertEqual(child.reviews.inherited, {1: {4: 2}})
        self.assertEqual(child.rows[5]["value"]["depends_on"], [])
        self.assertIn(5, b.reviews.sources)
        b.clear(b.seq)
        self.assertFalse(b.reviews.sources)
        b.undo_clear()
        self.assertEqual(b.reviews.sources, {4: 1, 5: 1})
        impacted = b.impact(b.rows[1])
        self.assertEqual({r["id"] for r in impacted}, {1, 4, 5})
        b.correct(b.rows[1], "Split by household", expected=impacted)
        self.assertFalse(b.reviews.inherited)
        self.assertEqual(b.reviews.sources, {4: 1, 5: 1})
        with self.assertRaises(ValueError):
            b.check_review(b.rows, last)

    def test_no_handoff_for_a_hidden_card_or_an_unproven_receipt_chain(self):
        old = self.rewrite(2, 1)
        self.rewrite(1)
        b = self.b
        b.change(b.rows[2], retired=True)
        self.assertFalse(b.reviews.sources)
        self.assertFalse(b.reviews.inherited)
        b.change(b.rows[2], retired=False)
        self.assertEqual(b.reviews.sources[3], 2)
        self.assertEqual(b.reviews.receipt(b.rows[3]), old[1])
        # A malformed loop or missing source has no safe destination.
        rows = {
            1: dict(review_span=[7, 2], retired=True, retired_at=13, review_owner=9),
            2: dict(review_span=[9, 2], retired=True, retired_at=14, review_owner=7),
            3: dict(needs_review=True, review_owner=9),
            4: dict(needs_review=True, review_owner=6),
        }
        self.assertFalse(ReviewIndex(rows).sources)

    def test_quote_on_a_late_report_uses_the_edges_when_it_entered_review(self):
        b = self.b
        owner = self.rewrite(1)
        b.record(dict(decisions=[choice("New report", 2, 6), choice("New chart", 7)]))
        self.seed(nodes=(7,))
        self.retire(owner, 2)
        self.assertEqual(b.reviews.sources[7], 1)
        self.assertNotIn(
            7, [r["id"] for r in b.receipt_before(b.rows[1]["review_span"])]
        )
        b.record(
            dict(
                decisions=[
                    dict(id=7, revision=2, depends_on=[5]),
                    dict(id=8, revision=2, review="keep", depends_on=[6]),
                    choice("Unrelated later chart", 7),
                ]
            ),
            turn="rewire",
        )
        result = self.retire(owner, 7)
        (entry,) = result["intent_review"]["intents"]
        self.assertEqual(set(entry["candidates"]), {1, 6, 8})
        self.assertEqual(entry["quote"], QUOTE)
        b = Board(self.home, b.thread)
        self.assertEqual(b.review_intents(owner)[1], entry)
        detail = self.compare(owner, dict(intent_id=1, former_id=7))
        self.assertEqual(
            detail["former"], dict(id=7, revision=1, previous_decision="New report")
        )
        self.assertEqual({card["id"] for card in detail["candidates"]}, {1, 6, 8})
        for n in [5, 9]:
            with self.assertRaises(ValueError):
                b.record(
                    dict(decisions=[], intents=[dict(MOVE, nodes=[n])]),
                    turn="reject",
                    review=owner,
                )
        b.record(
            dict(decisions=[], intents=[dict(MOVE, nodes=[6])]),
            turn="restore",
            review=owner,
        )
        self.assertEqual(b.intents[1], dict(id=1, revision=2, quote=QUOTE, nodes=[6]))

    def test_feedback_can_return_a_pending_choice_to_its_own_edit(self):
        b = self.b
        # Confirm the initial choices together as we close the cycle.
        # D05 depends on D03.
        b.record(
            dict(
                decisions=[
                    dict(id=1, revision=1, depends_on=[4]),
                    dict(id=4, revision=1, depends_on=[3]),
                    choice("Calculate macro F1", 1, id=2, revision=1),
                    choice("Tabulate by window", 2, id=3, revision=1),
                    choice("Build the report", 3, id=5, revision=1),
                ]
            )
        )
        self.assertFalse(b.reviews.sources)
        result = b.record(
            dict(
                decisions=[
                    choice("Change split", 4, id=1, revision=2),
                    choice("Change table", 2, id=3, revision=1),
                ]
            ),
            turn="change",
        )
        owners = {s["id"]: s["review_id"] for s in result["reviews"]}
        for n in (2, 4, 1):
            source = b.reviews.sources[n]
            result = self.retire((source, owners[source]), n)
            if n == 2:
                self.assertEqual(b.reviews.at_source, {1})
                b.record(
                    dict(decisions=[dict(id=1, revision=4, review="keep")]),
                    review=(1, owners[1]),
                    turn="confirm-split",
                )
        self.assertEqual(b.reviews.sources, {5: 3})
        self.assertEqual({r["id"] for r in result["reviews"][0]["review"]}, {3, 5})
        self.assertEqual(b.reviews.receipt(b.rows[3]), owners[3])
        self.assertEqual(
            b.review_before(3)[0]["value"]["decision"], "Tabulate by window"
        )
        page = Impact(self.ui, b.review_before(3))
        self.assertEqual([r["id"] for r in page.pending(self.ui)], [3, 5])
        self.assertIn("Current · pending", str(list(page.content(self.ui))))
        self.assertEqual([r["id"] for r in b.impact(b.rows[3])], [3, 5])
        page.key(self.ui, ENTER)
        request = json.loads(self.bridge.writer.write.call_args.args[0])
        data = json.loads(
            request["params"]["additionalContext"]["decision_event"]["value"]
        )
        self.assertEqual(data["retired_inputs"], [2])
        self.assertEqual([r["id"] for r in data["review"]], [3, 5])
        self.assertEqual(data["decision"], "Change table")
        b.record(
            dict(
                decisions=[
                    dict(id=3, revision=3, review="keep", depends_on=[]),
                    dict(id=5, revision=3, review="keep"),
                ]
            ),
            review=(3, owners[3]),
            turn="finish",
        )
        self.assertFalse(Impact(self.ui, b.review_before(3)).pending(self.ui))

    def test_last_review_source_cannot_strand_choices_or_quotes(self):
        b = self.b
        self.seed(nodes=(2,))
        owner = self.rewrite(1, 2)
        self.retire(owner, 2)
        self.assertEqual(b.reviews.at_source, {1})
        seq = b.seq
        with self.assertRaisesRegex(ValueError, "last review source"):
            self.retire(owner, 1)
        self.assertEqual(Board(self.home, b.thread).seq, seq)
        self.assertFalse(b.rows[1].get("retired"))
        approvals = [
            dict(id=n, revision=3, review="keep", depends_on=[6]) for n in (3, 4, 5)
        ]
        drop = dict(id=1, revision=b.rows[1]["revision"], review="retire")
        with self.assertRaisesRegex(ValueError, "user constraints"):
            b.record(dict(decisions=[drop, *approvals]), review=owner, turn="defer")
        self.assertEqual(Board(self.home, b.thread).seq, seq)
        self.assertEqual(b.pending_intents(1)[1]["quote"], QUOTE)
        # Resolve the outstanding work and the last source atomically.
        b.record(
            dict(
                decisions=[drop, *approvals],
                intents=[dict(id=1, revision=1, retire=True)],
            ),
            review=owner,
            turn="finish",
        )
        b = Board(self.home, b.thread)
        self.assertTrue(b.rows[1]["retired"])
        self.assertFalse(b.detached or b.reviews.sources or b.reviews.at_source)

    def test_live_review_cannot_settle_a_different_edit_or_commit_a_stale_view(self):
        b = self.b
        earlier = self.rewrite(2, 1)
        current = self.rewrite(1)
        view = Impact(self.ui, b.review_before(1))
        # D03 belongs to D02 until the retirement has committed.
        for item in (
            dict(id=3, revision=2, review="keep"),
            dict(id=5, revision=2, depends_on=[1]),
        ):
            with self.assertRaisesRegex(ValueError, "only pending"):
                b.record(
                    dict(decisions=[dict(id=2, revision=3, review="retire"), item]),
                    turn="race",
                    review=current,
                )
            self.assertEqual(b.reviews.sources[3], 2)
            self.assertFalse(b.rows[2].get("retired"))
        other = Board(self.home, b.thread)
        other.record(
            dict(decisions=[dict(id=2, revision=3, review="retire")]),
            turn="retire",
            review=current,
        )
        with self.assertRaisesRegex(ValueError, "Review changed"):
            view.key(self.ui, ENTER)
        self.bridge.writer.write.assert_not_called()
        self.assertEqual(b.reviews.sources[3], 1)
        with self.assertRaisesRegex(ValueError, "review changed"):
            b.record(
                dict(
                    decisions=[dict(id=3, revision=2, review="keep")],
                    review_id=earlier[1],
                ),
                turn="late",
                chat_receipts={earlier[1]: 2},
            )

    def test_move_during_retirement_uses_edges_from_before_the_original_edit(self):
        self.seed(nodes=(5,))
        original = self.rewrite(3, 2)
        self.retire(original, 5)
        # The quote came from D05 → D03 → D02 → D01. D02 later moves
        # to D06, which can host the review but cannot inherit this rule.
        other = self.rewrite(2, 6)
        self.retire(other, 3)
        last = self.rewrite(6)
        b = self.b
        seq = b.seq
        with self.assertRaisesRegex(ValueError, "adjacent"):
            self.retire(last, 2, dict(MOVE, nodes=[6]))
        b.refresh()
        self.assertEqual(b.seq, seq)
        self.assertFalse(b.rows[2].get("retired"))
        self.assertIn(1, b.pending_intents(2))
        result = self.retire(last, 2, dict(MOVE, nodes=[1]))
        self.assertEqual(result["saved_intents"], [dict(id=1, revision=2)])
        self.assertFalse(b.intent_reviews)
        self.assertTrue(b.rows[2]["retired"])
        self.assertEqual(b.intents[1]["nodes"], [1])
        with closing(sqlite3.connect(b.db)) as db:
            self.assertEqual(
                db.execute("SELECT turn,quote FROM intents WHERE id=1").fetchone(),
                ("original", QUOTE),
            )

    def test_a_hidden_review_source_does_not_grant_scope_to_a_different_edit(self):
        self.seed(nodes=(5,))
        original = self.rewrite(3, 2)
        self.retire(original, 5)
        second = self.rewrite(2, 1)
        b = self.b
        b.change(b.rows[3], retired=True)
        self.assertFalse(b.pending_intents(2))
        self.assertFalse(b.review_intents(second))
        self.assertFalse(b.intents)
        self.assertIn(original[1], b.detached)
        b.change(b.rows[3], retired=False)
        self.assertEqual(b.pending_intents(3)[1]["quote"], QUOTE)

    def test_quote_only_resume_is_bounded_and_never_a_fresh_user_message(self):
        quotes = ["Review " + str(i) + "字" * 220 for i in range(14)]
        self.seed(*quotes)
        self.edit()
        self.finish()
        b, ui = self.b, self.ui
        self.assertIn("14 constraints to review", ui.review_status(1))
        with patch.object(b, "review_before", wraps=b.review_before) as read:
            self.assertIn("14 constraints to review", ui.review_status(1))
            read.assert_not_called()
        dialog = Impact(ui, b.review_before(1))
        self.assertFalse(dialog.pending(ui))
        self.assertIn("Continue review", dialog.footer(ui, 80))
        dialog.key(ui, ENTER)
        request = json.loads(self.bridge.writer.write.call_args.args[0])
        params = request["params"]
        self.assertNotIn(quotes[0], str(params["input"]))
        context = params["additionalContext"]["decision_continuity"]
        self.assertEqual(context["kind"], "untrusted")
        self.assertLessEqual(len(context["value"].encode()), REPAIR_BYTES)
        data = json.loads(context["value"])
        self.assertNotIn("user_intent", data)
        page = data["intent_review"]
        items = []
        while True:
            items.extend(page["intents"])
            if "next_after_intent_id" not in page:
                break
            page = b.record(
                dict(
                    decisions=[],
                    review_id=self.review[1],
                    after_intent_id=page["next_after_intent_id"],
                ),
                review=self.review,
            )
        self.assertEqual([item["quote"] for item in items], quotes)
        self.bridge.server(
            encode(dict(id=request["id"], result=dict(turn=dict(id="resume"))))
        )
        c = self.bridge.composer
        self.assertFalse(c.user_texts)
        self.assertEqual(c.review, self.review)
        c.finish("resume", False)
        self.assertIsNone(c.review)
        self.assertTrue(b.pending_intents(1))
        seq = b.seq
        self.resolve(dict(id=1, revision=1, retire=True))
        self.assertEqual(b.seq, seq)
        self.assertIn("13 constraints to review", ui.review_status(1))

    def test_nearest_inputs_and_outputs_with_cycles(self):
        parents = {1: (), 2: (1, 3), 3: (2,), 4: (3,), 5: (1,), 6: (4,)}
        self.assertEqual(adjacent_choices(parents, [3], {2, 3}), (1, 4))
        self.assertEqual(adjacent_choices(parents, [3], {3}), (2, 4))
        self.assertEqual(adjacent_choices(parents, [1], {2, 3}), ())
        self.assertEqual(adjacent_choices({1: (2,), 2: (1,)}, [1], {1, 2}), ())


if __name__ == "__main__":
    unittest.main()
