"""Recover one verified requirement on independent dependency paths."""

from contextlib import closing
from itertools import permutations
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / p) for p in ("plugin", "dist/deps")]
from actions import review_options
from board import Board
from compose import Composer
from graph import Graph


RULE = "Count each participant once in each independent report."


def card(text, *nodes, **fields):
    return dict(
        decision=text,
        reason="Validation",
        impact="Reporting",
        depends_on=list(nodes),
        **fields,
    )


def move(*reports, revision=1):
    return dict(id=1, revision=revision, nodes=list(reports))


def rewrite(b, plan, *inputs, title=None):
    hit = b.record(
        dict(
            decisions=[
                card(
                    title or f"Revised plan {plan}",
                    *inputs,
                    id=plan,
                    revision=b.rows[plan]["revision"],
                )
            ]
        ),
        turn=f"edit-{plan}",
    )
    return plan, hit["reviews"][0]["review_id"]


def retire(b, plan, *intents, inputs=()):
    review = rewrite(b, plan, *inputs)
    b.record(
        dict(
            decisions=[
                dict(id=plan + 1, revision=2, review="retire"),
                dict(id=plan + 2, revision=2, review="keep", depends_on=[plan]),
            ],
            intents=list(intents),
        ),
        review=review,
        turn=f"retire-{plan}",
    )
    return review


def compare(b, review):
    result = b.record(
        dict(decisions=[], review_id=review[1], candidate_page=dict(intent_id=1)),
        review=review,
    )
    return {r["id"]: (r["relation"], r.get("replaces")) for r in result["candidates"]}


def resolve(b, review, *changes, turn="reconnect"):
    return b.record(dict(decisions=[], intents=list(changes)), review=review, turn=turn)


class ReportFixture(unittest.TestCase):
    def seed(self, size=2, extra=()):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        b = Board(Path(folder.name), str(uuid4()))
        b.toggle(True)
        plans = range(1, size * 3, 3)
        unrelated = size * 3 + 1
        choices = []
        for n in plans:
            choices.extend(
                [
                    card(f"Plan {n}"),
                    card(f"Metric {n}", n, links=[unrelated]),
                    card(f"Report {n}", n + 1),
                ]
            )
        b.record(
            dict(
                decisions=[*choices, card("Separate work")],
                intents=[dict(quote=RULE, nodes=[n + 1 for n in plans]), *extra],
            ),
            turn="source",
            texts=(RULE, *(item["quote"] for item in extra)),
        )
        return b


class SharedIntent(ReportFixture):
    def test_retirement_order_changes_the_owner_only(self):
        for order in permutations((1, 4, 7)):
            with self.subTest(order=order):
                b = self.seed(3)
                for i, n in enumerate(order):
                    review = retire(b, n)
                    b = Board(b.home, b.thread)
                    if i < 2:
                        self.assertFalse(b.detached)
                        self.assertEqual(
                            b.intents[1]["nodes"], sorted(k + 1 for k in order[i + 1 :])
                        )
                self.assertEqual(list(b.intent_reviews), [order[-1]])
                self.assertEqual(b.review_page(review)["intent_total"], 1)
                self.assertEqual(
                    compare(b, review),
                    {
                        n + offset: (relation, [n + 1])
                        for n in order
                        for offset, relation in ((0, "prerequisite"), (2, "dependent"))
                    },
                )
                self.assertNotIn(10, b.recovery.by_node)
                resolve(b, review, move(3, 6, 9))
                self.assertFalse(b.detached)
                self.assertEqual(b.intents[1]["nodes"], [3, 6, 9])

    def test_atomic_move_can_use_the_first_receipt_as_the_last_scope_retires(self):
        b = self.seed()
        first = retire(b, 1)
        retire(b, 4, move(3, 6))
        self.assertFalse(b.pending_intents(first[0]))
        self.assertEqual(b.intents[1], dict(id=1, revision=2, quote=RULE, nodes=[3, 6]))
        b.revert_turns(["retire-4"])
        self.assertFalse(b.intents)
        self.assertEqual(b.pending_intents(4)[1]["nodes"], [2, 5])

    def test_partial_move_reopens_only_the_uncovered_path_and_rewinds(self):
        b = self.seed()
        first = retire(b, 1)
        last = retire(b, 4)
        result = resolve(b, last, move(6), turn="test")
        self.assertEqual(
            result["saved_intents"], [dict(id=2, revision=1, pending=True)]
        )
        b = Board(b.home, b.thread)
        self.assertFalse(b.review_intents(last))
        self.assertEqual(
            compare(b, first), {1: ("prerequisite", None), 3: ("dependent", None)}
        )
        self.assertEqual(b.intents[2]["nodes"], [6])
        with self.assertRaisesRegex(ValueError, "Stale"):
            resolve(b, first, move(3))
        resolve(b, first, move(3, revision=2), turn="validation")
        with closing(sqlite3.connect(b.db)) as db:
            self.assertEqual(
                db.execute("SELECT turn,quote FROM intents ORDER BY id").fetchall(),
                [("source", RULE)] * 2,
            )
        b.revert_turns(["validation"])
        self.assertEqual(list(b.intents), [2])
        self.assertEqual(b.pending_intents(1)[1]["nodes"], [2])
        b.revert_turns(["test"])
        self.assertFalse(b.intents)
        self.assertEqual(b.pending_intents(4)[1]["nodes"], [2, 5])
        self.assertEqual(set(compare(b, last)), {1, 3, 4, 6})

    def test_local_read_clips_candidates_and_a_peer_change_revokes_the_grant(self):
        b = self.seed()
        retire(b, 1)
        last = retire(b, 4)
        c = Composer(b)
        c.use([3])
        packet = c.project("check", 8192)["context"]
        self.assertNotIn(RULE, str(packet))
        page = b.record(
            dict(decisions=[], recovery_cursor=packet["recovery_cursor"]),
            context_pages=c.native_pages,
        )
        self.assertEqual(
            page["recoverable"],
            [
                dict(
                    id=1,
                    revision=1,
                    previous_quote=RULE,
                    candidates=[3, 1],
                )
            ],
        )

        def apply(item):
            return b.record(
                dict(
                    decisions=[], restore_cursor=page["restore_cursor"], intents=[item]
                ),
                origins=c.focus,
                turn="check",
                context_pages=c.native_pages,
            )

        with self.assertRaisesRegex(ValueError, "adjacent"):
            apply(move(3, 6))
        self.assertFalse(b.intents)
        peer = Board(b.home, b.thread)
        resolve(peer, last, move(6))
        with self.assertRaisesRegex(ValueError, "changed"):
            apply(move(3))
        self.assertEqual(b.intents, peer.intents)
        self.assertEqual(c.work, (3,))

    def test_hidden_source_cannot_grant_candidates_or_strand_a_remainder(self):
        b = self.seed()
        retire(b, 1)
        last = retire(b, 4)
        b.change(b.rows[1], retired=True)
        self.assertEqual(set(compare(b, last)), {4, 6})
        with self.assertRaisesRegex(ValueError, "adjacent"):
            resolve(b, last, move(3))
        with self.assertRaisesRegex(ValueError, "remaining review"):
            resolve(b, last, move(6))
        self.assertFalse(b.intents)
        self.assertEqual(b.pending_intents(4)[1]["revision"], 1)
        b.change(b.rows[1], retired=False)
        self.assertEqual(set(compare(b, last)), {1, 3, 4, 6})
        resolve(b, last, move(6))
        self.assertEqual(b.pending_intents(1)[1]["nodes"], [2])

    def test_source_handoff_uses_only_edges_before_the_first_edit(self):
        b = self.seed()
        retire(b, 1, inputs=(7,))
        last = retire(b, 4)
        recipient = rewrite(b, 7)
        b.record(
            dict(
                decisions=[
                    dict(id=1, revision=b.rows[1]["revision"], review="retire"),
                    dict(
                        id=3,
                        revision=b.rows[3]["revision"],
                        review="keep",
                        depends_on=[7],
                    ),
                ]
            ),
            turn="transfer",
            review=recipient,
        )
        self.assertEqual(set(compare(b, last)), {3, 4, 6})
        resolve(b, last, move(6))
        self.assertEqual(set(compare(b, recipient)), {3})
        with self.assertRaisesRegex(ValueError, "adjacent"):
            resolve(b, recipient, move(7, revision=2))
        resolve(b, recipient, move(3, revision=2))
        self.assertFalse(b.detached)

    def test_clearing_a_fork_and_undoing_its_placement_preserve_the_parent(self):
        b = self.seed()
        retire(b, 1)
        last = retire(b, 4)
        resolve(b, last, move(3))
        target = str(uuid4())
        Board.fork(b.home, b.thread, target)
        child = Board(b.home, target)
        child.clear(child.seq)
        self.assertFalse(child.intents or child.detached)
        child.undo_clear()
        self.assertEqual(child.detached, b.detached)
        child.revert_turns(["reconnect"])
        self.assertFalse(child.intents)
        self.assertEqual(child.pending_intents(4)[1]["nodes"], [2, 5])
        self.assertEqual(b.intents[2]["nodes"], [3])
        self.assertEqual(b.pending_intents(4)[1]["nodes"], [5])
        b.revert_turns(["source"])
        self.assertFalse(b.intents or b.detached)

    def test_rollback_and_reuse_of_an_existing_reference(self):
        b = self.seed(extra=[dict(quote=RULE, nodes=[3])])
        retire(b, 1)
        last = retire(b, 4)
        with self.assertRaisesRegex(ValueError, "Stale"):
            resolve(b, last, move(3), dict(id=99, revision=1, retire=True))
        self.assertEqual(b.pending_intents(4)[1]["nodes"], [2, 5])
        self.assertEqual(
            resolve(b, last, move(3))["saved_intents"],
            [dict(id=2, revision=1, pending=True)],
        )
        b.revert_turns(["reconnect"])
        self.assertEqual(b.intents[2]["nodes"], [3])
        self.assertEqual(b.pending_intents(4)[1]["nodes"], [2, 5])

    def test_last_placement_can_reuse_an_independently_verified_quote(self):
        b = self.seed()
        b.record(
            dict(decisions=[], intents=[dict(quote=RULE, nodes=[6])]),
            turn="confirmation",
            texts=(RULE,),
        )
        retire(b, 1)
        last = retire(b, 4)
        resolve(b, last, move(3), turn="first")
        result = resolve(b, last, move(6, revision=2), turn="second")
        self.assertEqual(result["saved_intents"], [dict(id=2, revision=1)])
        self.assertFalse(b.detached)
        self.assertEqual(
            {n: q["nodes"] for n, q in b.intents.items()}, {2: [6], 3: [3]}
        )
        b.revert_turns(["second"])
        self.assertEqual(b.pending_intents(4)[1]["nodes"], [5])
        b.revert_turns(["first"])
        self.assertEqual(b.pending_intents(4)[1]["nodes"], [2, 5])
        self.assertEqual(list(b.intents), [2])
        with closing(sqlite3.connect(b.db)) as db:
            self.assertEqual(
                db.execute("SELECT turn FROM intents WHERE id=2").fetchone(),
                ("confirmation",),
            )

    def test_one_prerequisite_can_cover_two_origins_from_the_same_review(self):
        b = self.seed()
        b.record(dict(decisions=[card("Shared inputs", 1, id=5, revision=1)]))
        review = rewrite(b, 1)
        b.record(
            dict(
                decisions=[
                    dict(id=n, revision=b.rows[n]["revision"], review="retire")
                    for n in [2, 5]
                ]
                + [
                    dict(
                        id=n,
                        revision=b.rows[n]["revision"],
                        review="keep",
                        depends_on=[1],
                    )
                    for n in [3, 6]
                ]
            ),
            review=review,
            turn="drop",
        )
        self.assertEqual(compare(b, review)[1], ("prerequisite", [2, 5]))
        resolve(b, review, move(1))
        self.assertFalse(b.detached)
        self.assertEqual(b.intents[1]["nodes"], [1])

    def test_open_the_single_review_from_either_report_without_moving_work(self):
        b = self.seed()
        retire(b, 1)
        last = retire(b, 4)
        c = Composer(b)
        c.use([7])
        ui = SimpleNamespace(board=b, graph=Graph(b.rows, reviews=b.reviews))
        for n in [3, 6]:
            ui.node = n
            ((target, title, _),) = review_options(ui, [n])
            self.assertEqual(title, "Review from D04")
            target.open(ui, at=n)
            text = [s for _, s in ui.dialog.content(ui)]
            self.assertEqual(text.count(RULE), 1)
            lines = [" ".join(s.split()) for s in text]
            self.assertIn(
                "Metric 1 D02 → D03 D01" if n == 3 else "Metric 1 D02 → D01 D03", lines
            )
            self.assertIn(
                "Metric 4 D05 → D06 D04" if n == 6 else "Metric 4 D05 → D04 D06", lines
            )
            self.assertEqual(c.work, (7,))
        resolve(b, last, move(3, 6))
        with self.assertRaisesRegex(ValueError, "Review changed"):
            target.open(ui, at=6)


if __name__ == "__main__":
    unittest.main()
