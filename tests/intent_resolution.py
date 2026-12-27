"""Inspect, restore and release independent parts of a retired scope."""

from itertools import permutations
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / p) for p in ("tests", "plugin", "dist/deps")]
from shared_intent import (
    ReportFixture,
    RULE,
    card,
    compare,
    move,
    resolve,
    retire,
    rewrite,
)
from board import Board
from compose import Composer
from impact import Impact


def release(*former, revision=1):
    return dict(id=1, revision=revision, retire=True, nodes=list(former))


def inspect_path(b, review, former, ref=1):
    return b.record(
        dict(
            decisions=[],
            review_id=review[1],
            candidate_page=dict(intent_id=ref, former_id=former),
        ),
        review=review,
    )


class Resolution(ReportFixture):
    def both(self, **options):
        b = self.seed(**options)
        return b, retire(b, 1), retire(b, 4)

    def test_only_the_old_scope_can_be_released_in_its_review(self):
        b, first, last = self.both()
        self.assertEqual(
            inspect_path(b, last, 2)["former"],
            dict(id=2, revision=1, previous_decision="Metric 1"),
        )
        for invalid in (
            [],
            [True],
            [2, 2],
            [3],
            [1, 2],
            [2, 7],
            [0],
            [99],
            ["2"],
            None,
            {},
            [{}],
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                resolve(b, last, dict(release(), nodes=invalid))
        for review in (first, None):
            with self.assertRaises(ValueError):
                b.record(
                    dict(decisions=[], intents=[release(2)]),
                    turn="out-of-scope",
                    texts=("Withdraw the old metric.",),
                    review=review,
                )
        text = "Remove this former scope."
        with self.assertRaisesRegex(ValueError, "live rule"):
            b.record(
                dict(decisions=[], intents=[dict(release(5), release_quote=text)]),
                turn="review",
                texts=(text,),
                review=last,
            )
        result = resolve(b, last, release(5))
        self.assertFalse(b.intent_releases)
        self.assertEqual(
            result["saved_intents"],
            [dict(id=1, revision=2, nodes=[2], pending=True, review_from=1)],
        )
        self.assertNotIn("intent_review", result)
        self.assertFalse(b.intents or b.pending_intents(4))
        self.assertEqual(set(compare(b, first)), {1, 3})
        self.assertEqual(b.pending_intents(1)[1]["quote"], RULE)
        with self.assertRaisesRegex(ValueError, "Stale"):
            resolve(b, first, release(2))
        resolve(b, first, release(2, revision=2), turn="final")
        self.assertFalse(b.intents or b.detached)
        b.revert_turns(["final", "reconnect"])
        self.assertEqual(b.pending_intents(4)[1]["nodes"], [2, 5])
        self.assertFalse(b.intents)

    def test_all_three_outcomes_commit_and_rewind_together_in_every_order(self):
        for order in permutations((1, 4, 7)):
            for keep, drop, defer in permutations(order):
                with self.subTest(order=order, keep=keep, drop=drop):
                    b = self.seed(3)
                    receipts = {j: retire(b, j) for j in order}
                    review = receipts[order[-1]]
                    op = dict(move(keep + 2), retire_nodes=[drop + 1])
                    result = resolve(b, review, op)
                    (saved,) = result["saved_intents"]
                    self.assertEqual(
                        saved,
                        dict(
                            id=2,
                            revision=1,
                            pending=True,
                            retained=dict(
                                id=1, revision=2, nodes=[defer + 1], review_from=defer
                            ),
                        ),
                    )
                    b = Board(b.home, b.thread)
                    self.assertEqual(b.intents[2]["nodes"], [keep + 2])
                    self.assertEqual(list(b.intent_reviews), [defer])
                    self.assertEqual(
                        set(compare(b, receipts[defer])), {defer, defer + 2}
                    )
                    self.assertEqual(b.pending_intents(defer)[1]["nodes"], [defer + 1])
                    c = Composer(b)
                    for plan in order:
                        packet, _ = c.portable_selection([plan + 2])
                        self.assertEqual("recovery_cursor" in packet, plan == defer)
                        self.assertEqual("user_intent" in packet, plan == keep)
                    b.revert_turns(["reconnect"])
                    self.assertFalse(b.intents)
                    self.assertEqual(
                        b.pending_intents(order[-1])[1]["nodes"], [2, 5, 8]
                    )

    def test_resolve_during_last_retirement_and_reject_a_stale_review(self):
        b = self.seed()
        retire(b, 1)
        last = retire(b, 4, release(2))
        self.assertEqual(b.pending_intents(4)[1]["nodes"], [5])
        self.assertEqual(set(compare(b, last)), {4, 6})
        latest = rewrite(b, 4, title="Stratify the test cohorts")
        with self.assertRaisesRegex(ValueError, "review changed"):
            resolve(b, last, release(5, revision=2))
        self.assertEqual(
            inspect_path(b, latest, 5)["former"]["previous_decision"], "Metric 4"
        )
        resolve(b, latest, release(5, revision=2))
        self.assertFalse(b.detached)
        b.revert_turns(["reconnect", "retire-4"])
        self.assertEqual(b.pending_intents(4)[1]["nodes"], [2, 5])

    def test_clipped_local_page_cannot_release_or_inspect_a_former_scope(self):
        b, _, last = self.both()
        c = Composer(b)
        c.use([3])
        packet = c.project("local", 8192)["context"]
        page = b.record(
            dict(decisions=[], recovery_cursor=packet["recovery_cursor"]),
            context_pages=c.native_pages,
        )
        (item,) = page["recoverable"]
        self.assertEqual(
            item, dict(id=1, revision=1, previous_quote=RULE, candidates=[3, 1])
        )
        for op in (
            release(5),
            dict(move(3), retire_nodes=[5]),
            dict(id=1, revision=1, retire=True),
        ):
            with self.assertRaisesRegex(ValueError, "Restore only"):
                b.record(
                    dict(
                        decisions=[],
                        restore_cursor=page["restore_cursor"],
                        intents=[op],
                    ),
                    turn="local",
                    origins=c.focus,
                    context_pages=c.native_pages,
                )
        with self.assertRaises(ValueError):
            b.record(
                dict(
                    decisions=[],
                    review_id=last[1],
                    candidate_page=dict(intent_id=1, former_id=5),
                ),
                turn="local",
                origins=c.focus,
                context_pages=c.native_pages,
            )
        self.assertFalse(b.intents)
        self.assertEqual(b.pending_intents(4)[1]["revision"], 1)

    def test_inspection_is_bound_to_the_quoted_choice_without_candidates(self):
        other = "Exclude empty records."
        b, _, last = self.both(extra=[dict(quote=other, nodes=[5])])
        for n in (1, 3):
            b.change(b.rows[n], needs_review=True)
        page = inspect_path(b, last, 2)
        self.assertEqual(page["candidates"], [])
        self.assertEqual(page["former"]["previous_decision"], "Metric 1")
        self.assertNotIn(other, str(page))
        for former in (2, 1, 3, True, None, [], {}, 4.0, "5"):
            with self.subTest(former=former), self.assertRaises(ValueError):
                inspect_path(b, last, former, ref=2)
        result = resolve(b, last, release(2))
        self.assertEqual(result["intent_review"]["intents"][0]["nodes"], [5])
        self.assertFalse(b.intents)

    def test_hidden_history_cannot_supply_a_release_or_lose_the_pending_review(self):
        b, _, last = self.both()
        b.change(b.rows[1], retired=True)
        with self.assertRaises(ValueError):
            inspect_path(b, last, 2)
        ui = SimpleNamespace(board=b)
        lines = list(Impact(ui, b.review_before(4)).content(ui))
        self.assertIn("Review unavailable", str(lines))
        self.assertNotIn("Metric 1", str(lines))
        for op in (
            release(2),
            release(5),
            dict(id=1, revision=1, retire=True),
            dict(move(6), retire_nodes=[2]),
        ):
            with self.assertRaises(ValueError):
                resolve(b, last, op)
        self.assertEqual(b.pending_intents(4)[1]["revision"], 1)
        b.change(b.rows[1], retired=False)
        resolve(b, last, dict(move(6), retire_nodes=[2]))
        self.assertEqual(b.intents[1]["nodes"], [6])
        self.assertFalse(b.detached)

    def test_receipt_handoff_before_release_uses_the_actual_surviving_source(self):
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
        self.assertEqual([r["id"] for r in inspect_path(b, last, 2)["candidates"]], [3])
        hit = resolve(b, last, release(5))
        self.assertEqual(hit["saved_intents"][0]["review_from"], 7)
        self.assertEqual(set(compare(b, recipient)), {3})

    def test_cannot_release_a_path_covered_by_a_selected_destination(self):
        b = self.seed()
        b.record(dict(decisions=[card("Same split", 1, id=5, revision=1)]))
        owner = rewrite(b, 1)
        b.record(
            dict(
                decisions=[
                    dict(id=n, revision=b.rows[n]["revision"], review="retire")
                    for n in (2, 5)
                ]
                + [
                    dict(
                        id=n,
                        revision=b.rows[n]["revision"],
                        review="keep",
                        depends_on=[1],
                    )
                    for n in (3, 6)
                ]
            ),
            turn="drop",
            review=owner,
        )
        shared = inspect_path(b, owner, 2)["candidates"][0]
        self.assertEqual(shared["replaces"], [2, 5])
        for invalid in ([2], [5], [], [5, 5], [True], [1], [7], None):
            with self.assertRaises(ValueError):
                resolve(b, owner, dict(move(1), retire_nodes=invalid))
        self.assertFalse(b.intents)
        self.assertEqual(b.pending_intents(1)[1]["revision"], 1)
        resolve(b, owner, dict(move(3), retire_nodes=[5]))
        self.assertEqual(b.intents[1]["nodes"], [3])

    def test_mixed_move_checks_the_latest_candidate_and_rolls_back_bad_batches(self):
        b, _, last = self.both()
        read = inspect_path(b, last, 2)
        seen = {r["id"]: r["revision"] for r in read["candidates"]}
        peer = Board(b.home, b.thread)
        peer.record(
            dict(decisions=[card("Changed report", 1, id=3, revision=seen[3])]),
            turn="peer",
        )
        update = dict(move(3), retire_nodes=[5])
        with self.assertRaisesRegex(ValueError, "Candidate D03 changed"):
            b.record(
                dict(decisions=[], intents=[update]),
                turn="stale",
                review=last,
                candidate_revisions=seen,
            )
        with self.assertRaisesRegex(ValueError, "Stale"):
            resolve(b, last, update, dict(id=999, revision=1, retire=True))
        self.assertEqual(b.pending_intents(4)[1]["revision"], 1)
        self.assertFalse(b.intents)
        seen = {r["id"]: r["revision"] for r in inspect_path(b, last, 2)["candidates"]}
        b.record(
            dict(decisions=[], intents=[update]),
            turn="current",
            review=last,
            candidate_revisions=seen,
        )
        self.assertEqual(b.intents[1]["nodes"], [3])

    def test_clear_undo_fork_and_an_existing_reference(self):
        b, _, last = self.both(extra=[dict(quote=RULE, nodes=[5])])
        target = str(uuid4())
        Board.fork(b.home, b.thread, target)
        child = Board(b.home, target)
        result = resolve(child, last, release(2))
        self.assertEqual(result["saved_intents"][0]["id"], 2)
        self.assertEqual(list(child.pending_intents(4)), [2])
        child.clear(child.seq)
        with self.assertRaises(ValueError):
            resolve(child, last, release(5))
        child.undo_clear()
        self.assertEqual(list(child.pending_intents(4)), [2])
        child.revert_turns(["reconnect"])
        self.assertEqual(child.pending_intents(4)[1]["nodes"], [2, 5])
        self.assertEqual(child.pending_intents(4)[2]["nodes"], [5])
        self.assertEqual(b.pending_intents(4)[1]["revision"], 1)

    def test_old_scope_is_specific_to_that_quote_even_during_chat_repair(self):
        other = "Keep the second report anonymous."
        b, _, last = self.both(extra=[dict(quote=other, nodes=[5])])

        def amend(change):
            return b.record(
                dict(decisions=[], review_id=last[1], intents=[change]),
                turn="repair",
                chat_receipts={last[1]: last[0]},
            )

        with self.assertRaises(ValueError):
            amend(dict(release(2), id=2))
        for change in (
            dict(quote=RULE, nodes=[2]),
            dict(id=1, revision=1, quote=RULE, nodes=[2]),
            move(2),
        ):
            with self.assertRaises(ValueError):
                b.record(
                    dict(decisions=[], intents=[change]),
                    turn="new",
                    texts=(RULE,),
                    review=last,
                )
        amend(release(2))
        self.assertEqual(b.pending_intents(4)[2]["quote"], other)

    def test_former_path_pagination_stays_with_one_original_metric(self):
        b = self.seed()
        for start in [8, 32]:
            b.record(
                dict(
                    decisions=[
                        card(f"Extra {n} " + "🚲" * 210, 2)
                        for n in range(start, start + 24)
                    ]
                )
            )
        review = rewrite(b, 1)
        b.record(
            dict(decisions=[dict(id=2, revision=2, review="retire")]),
            turn="retire",
            review=review,
        )
        for i, start in enumerate([8, 32]):
            reports = [*([3] if not i else []), *range(start, start + 24)]
            b.record(
                dict(
                    decisions=[
                        dict(
                            id=n,
                            revision=b.rows[n]["revision"],
                            review="keep",
                            depends_on=[1],
                        )
                        for n in reports
                    ]
                ),
                turn="reports",
                review=review,
            )
        last = retire(b, 4)

        def next_page(token):
            return b.record(
                dict(decisions=[], review_id=last[1], candidate_page=token), review=last
            )

        result = inspect_path(b, last, 2)
        token = result["next_candidate_page"]
        seen = []
        while True:
            self.assertLessEqual(
                len(json.dumps(result, ensure_ascii=False).encode()), 4096
            )
            self.assertEqual(
                result["former"], dict(id=2, revision=1, previous_decision="Metric 1")
            )
            self.assertEqual(result["candidate_count"], 50)
            seen.extend(r["id"] for r in result["candidates"])
            if "next_candidate_page" not in result:
                break
            result = next_page(result["next_candidate_page"])
        self.assertEqual(seen, [1, 3, *range(8, 56)])
        for invalid in (
            dict(token, former_id=5),
            dict(intent_id=1, cursor=token["cursor"]),
        ):
            with self.assertRaises(ValueError):
                next_page(invalid)
        b.change(b.rows[8], processed=True)
        with self.assertRaisesRegex(ValueError, "Candidate list changed"):
            next_page(token)


if __name__ == "__main__":
    unittest.main()
