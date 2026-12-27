"""Working paths before and after a nested review joins another review."""

from itertools import permutations
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / p) for p in ("plugin", "dist/deps", "tests")]
from board import Board
from compose import Composer
from shared_intent import card


RULE = "Weight every participant equally."
TIPS = (3, 4, 7)
INPUTS = (6, 1, 5, 8)


def retire(b, *ids):
    b.record(
        dict(
            decisions=[
                dict(id=n, revision=b.rows[n]["revision"], review="retire") for n in ids
            ]
        ),
        turn="review",
    )


def resume(b):
    return Composer(Board(b.home, b.thread))


class WorkingPaths(unittest.TestCase):
    def seed(self, *, note=False, history=False):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        b = Board(Path(tmp.name), str(uuid4()))
        b.toggle(True)
        b.record(
            dict(
                decisions=[
                    card("Split by window"),
                    card("Score accuracy", 1),
                    card("Intervals", 2, 6),
                    card("Label balance", 1, 5),
                    card("Class map"),
                    card("Sampling units"),
                    card("Validation report", 1, 8),
                    card("Fold sizes"),
                ],
                intents=[dict(quote=RULE, nodes=[6])],
            ),
            turn="seed",
            texts=(RULE,),
        )
        c = Composer(b)
        if history:
            for n, turn in [(6, "sampling"), (3, "old intervals")]:
                c.use([n])
                c.project(turn, 128000)
                c.reply = f"Answer on {turn}"
                c.finish(turn, True)
        if note:
            c.use([c.parts.add(3, b.rows[3], "Draft on intervals"), 4, 7])
        else:
            c.use(TIPS)
        for edit in (
            card("Score macro F1", 1, id=2, revision=1),
            card("Split by participant", id=1, revision=1),
        ):
            b.record(dict(decisions=[edit]), turn="edit")
        return c

    def test_all_orders_with_restart_after_every_write(self):
        for order in permutations((2, *TIPS)):
            with self.subTest(order=order):
                c = self.seed()
                for n in order:
                    retire(c.board, n)
                    c = resume(c.board)
                    live = tuple(i for i in TIPS if not c.board.rows[i].get("retired"))
                    if live:
                        self.assertEqual(c.work, live)
                self.assertEqual(c.work, INPUTS)

    def test_unjoined_reviews_respect_the_last_write_with_or_without_reads(self):
        for groups, expected in (
            ([(3,), (4,), (7,)], (1, 5, 8)),
            ([(3, 4), (7,)], (1, 5, 8)),
            ([(4,), (3, 7)], (2, 6, 1, 5, 8)),
            ([(4, 7), (3,)], (2, 6)),
        ):
            for inspect in (False, True):
                with self.subTest(groups=groups, inspect=inspect):
                    c = self.seed()
                    c.start("goal")
                    for group in groups:
                        retire(c.board, *group)
                        if inspect:
                            c.read_work()
                    c.finish("goal", False)
                    self.assertEqual(c.work, expected)
                    self.assertEqual(resume(c.board).work, expected)

    def test_late_transfer_retrieves_valid_history_and_never_the_retired_note(self):
        c = self.seed(note=True, history=True)
        retire(c.board, 3, 4)
        c = resume(c.board)
        retire(c.board, 7)
        c = resume(c.board)
        self.assertEqual(c.work, (1, 5, 8))
        first = c.project("goal", 128000, 1)
        self.assertNotIn(RULE, str(first))
        self.assertIn("sampling", first["omit"])
        with patch.object(c.board, "write", side_effect=AssertionError):
            self.assertIs(c.project("goal", 128000, 1), first)
        retire(c.board, 2)
        plan = c.project("goal", 128000, 1)
        self.assertEqual(c.work, INPUTS)
        self.assertEqual(plan["context"]["user_intent"][0]["quote"], RULE)
        self.assertIn(["sampling", "Answer on sampling"], plan["recalled"])
        self.assertIn("old intervals", plan["omit"])
        self.assertNotIn("Draft on intervals", str(plan))
        c.finish("goal", False)
        self.assertEqual(resume(c.board).work, INPUTS)

    def test_a_transfer_can_arrive_during_a_temporary_question(self):
        c = self.seed()
        retire(c.board, 3)
        retire(c.board, 4, 7)
        c = resume(c.board)
        c.start("ask", (5,))
        retire(c.board, 2)
        self.assertEqual(c.project("ask", 128000)["context"]["work"], ["D05"])
        c.finish("ask", True)
        self.assertEqual(c.work, INPUTS)

    def test_portable_cursor_tracks_a_transfer_with_unchanged_work(self):
        c = self.seed()
        retire(c.board, 3)
        c = resume(c.board)
        c.start("goal")
        old = c.match_work(c.read_work()["work_cursor"])
        retire(c.board, 2)
        read = c.read_work()
        current = c.match_work(read["work_cursor"])
        self.assertEqual(old.nodes, current.nodes)
        self.assertNotEqual(old.key, current.key)
        self.assertEqual(read, c.read_work())
        update = dict(decisions=[card("New comparison", 4)])
        with self.assertRaisesRegex(ValueError, "Working selection changed"):
            c.board.record(update, expected_work=old)
        result = c.board.record(update, origins=c.focus, expected_work=current)
        self.assertEqual(result["saved"], [dict(id=9, revision=1)])
        self.assertEqual(c.board.rows[9]["derived_from"], [4, 7])

    def test_an_explicit_move_in_another_client_ends_the_saved_review(self):
        for move in ((1, 5, 8), (8,), ()):
            c = self.seed()
            retire(c.board, 3)
            retire(c.board, 4, 7)
            c = resume(c.board)
            c.start("goal")
            resume(c.board).use(move)
            retire(c.board, 2)
            self.assertNotIn(RULE, str(c.project("goal", 128000)))
            c.finish("goal", True)
            self.assertEqual(resume(c.board).work, move)

    def test_advancing_ends_tracking_even_when_a_source_is_still_pending(self):
        c = self.seed()
        retire(c.board, 3)
        retire(c.board, 4, 7)
        c = resume(c.board)
        c.start("advance")
        before = c.board.rows.copy()
        saved = c.board.record(
            dict(decisions=[card("New balance plot", 5)]), origins=c.focus
        )
        c.changed(before, saved["saved"])
        c.finish("advance", True)
        self.assertEqual(c.work, (9, 1, 8))
        retire(c.board, 2)
        self.assertEqual(resume(c.board).work, (9, 1, 8))

    def test_clear_and_fork_do_not_share_the_pending_merge(self):
        c = self.seed()
        retire(c.board, 3)
        retire(c.board, 4, 7)
        c = resume(c.board)
        b = c.board
        child = str(uuid4())
        Board.fork(b.home, b.thread, child)
        fork = Board(b.home, child)
        retire(fork, 2)
        self.assertEqual(resume(fork).work, INPUTS)
        self.assertEqual(resume(b).work, (1, 5, 8))
        b.clear(b.seq)
        b.undo_clear()
        retire(b, 2)
        self.assertFalse(resume(b).work)

    def test_restoring_a_retired_tip_does_not_select_it_again(self):
        c = self.seed()
        retire(c.board, 3)
        c = resume(c.board)
        b = c.board
        b.change(b.rows[3], retired=False, processed=False)
        self.assertNotIn("retired_in", b.rows[3])
        self.assertEqual(resume(b).work, (4, 7))
        retire(b, 4, 7)
        self.assertEqual(resume(b).work, (1, 5, 8))

    def test_a_local_hide_cannot_recover_a_different_retired_tip(self):
        c = self.seed()
        retire(c.board, 3)
        c = resume(c.board)
        retire(c.board, 4)
        c = resume(c.board)
        b = c.board
        b.change(b.rows[7], retired=True)
        self.assertEqual(resume(b).work, (1, 8))

    def test_older_saved_work_continues_without_batch_metadata(self):
        c = self.seed()
        retire(c.board, 3)
        c = resume(c.board)
        b = c.board
        with b.write() as db:
            old = b.rows[3].copy()
            old.pop("retired_in")
            b.append(db, old)
        c = resume(b)
        self.assertEqual(c.work, (4, 7))
        retire(c.board, 2, 4, 7)
        self.assertEqual(resume(c.board).work, INPUTS)


if __name__ == "__main__":
    unittest.main()
