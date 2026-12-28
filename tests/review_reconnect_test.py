"""An unchanged choice can lead to different work after its inputs change."""

from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "plugin"), str(ROOT / "dist/deps"), str(ROOT / "tests")]
from board import Board
from compose import Composer
from context_pages import tool_bytes
from continuity import choice
from impact import Impact
from reviews import StaleReview


def write(board, *edits, **kwargs):
    return board.record(dict(decisions=list(edits)), turn="review", **kwargs)


def keep(n, rev=2, **fields):
    return dict(id=n, revision=rev, review="keep", **fields)


def new_board(test, *choices):
    tmp = TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    b = Board(Path(tmp.name), str(uuid4()))
    b.toggle(True)
    for start in range(0, len(choices), 32):
        b.record(dict(decisions=list(choices[start : start + 32])))
    return b


def resume(b):
    return Board(b.home, b.thread)


def start(test, *extra):
    b = new_board(
        test,
        choice("Split"),
        choice("Use the threshold", 1, 5),
        choice("Format"),
        choice("One line", 2, 3),
        choice("90%"),
        choice("95%"),
        choice("Send a summary", 4),
        choice("Later work", links=[2]),
        *extra,
    )
    result = write(
        b, choice("By person", id=1, revision=1), choice("Markdown", id=3, revision=1)
    )
    first, second = result["reviews"]
    assert (first["id"], second["id"]) == (1, 3)
    return b, (1, first["review_id"]), (3, second["review_id"])


class Reconnect(unittest.TestCase):
    def test_changing_a_settled_rule_reopens_a_report_and_refreshes_a_waiting_choice(
        self,
    ):
        for form in ("edges", "word for word", "batched"):
            with self.subTest(form=form):
                b, a, c = start(self)
                write(b, keep(2), review=a)
                write(b, keep(4), review=c)
                other = {n: b.rows[n] for n in (1, 3, 5, 6, 8)}
                b = resume(b)
                edits = [dict(id=2, revision=3, depends_on=[1, 6])]
                if form == "word for word":
                    edits = [choice("Use the threshold", 1, 6, id=2, revision=3)]
                if form == "batched":
                    edits = [
                        dict(id=2, revision=3, depends_on=[1]),
                        dict(id=2, revision=4, depends_on=[1, 6]),
                    ]
                (opened,) = write(b, *edits)["reviews"]
                self.assertEqual(opened["id"], 2)
                self.assertEqual(opened["input_change"], dict(added=[6], removed=[5]))
                self.assertEqual([r["id"] for r in opened["review"]], [4])
                b = resume(b)
                self.assertEqual(b.reviews.sources, {4: 2, 7: 3})
                self.assertEqual(b.reviews.receipt(b.rows[7]), c[1])
                self.assertEqual({n: b.rows[n] for n in other}, other)
                with self.assertRaises(StaleReview):
                    write(b, keep(7), review=c)
                write(b, keep(4, 4), review=(2, opened["review_id"]))
                write(b, keep(7, 3), review=c)
                self.assertFalse(resume(b).reviews.sources)

    def test_final_order_and_links_leave_confirmations_and_their_revisions_alone(self):
        b, a, c = start(self)
        write(b, keep(2), review=a)
        write(b, keep(4), review=c)
        before = b.rows.copy()
        for edit in (
            [dict(id=2, revision=3, depends_on=[5, 1])],
            [dict(id=2, revision=4, links=[6])],
            [
                dict(id=2, revision=5, depends_on=[1, 6]),
                dict(id=2, revision=6, depends_on=[1, 5]),
            ],
        ):
            self.assertNotIn("reviews", write(b, *edit))
        self.assertEqual(
            {n: r for n, r in b.rows.items() if n != 2},
            {n: r for n, r in before.items() if n != 2},
        )
        write(resume(b), keep(7), review=c)

    def test_all_confirmation_routes_invalidate_the_same_settled_dependents(self):
        for mode in ("keep", "same text", "local", "metadata first", "explicit ID"):
            with self.subTest(mode=mode):
                b, a, c = start(self)
                write(b, keep(4), keep(7), review=c)
                original = {i: b.rows[i] for i in (1, 3, 5, 6, 8)}
                if mode in ("local", "metadata first"):
                    staged = write(
                        b, dict(id=2, revision=2, depends_on=[6, 1]), review=a
                    )
                    self.assertNotIn("reviews", staged)
                    self.assertFalse(b.rows[4]["needs_review"])
                    b = resume(b)
                if mode == "local":
                    b.change(
                        b.rows[2], aligned=True, processed=True, needs_review=False
                    )
                else:
                    edit = keep(2, depends_on=[1, 6])
                    if mode == "same text":
                        edit = choice("Use the threshold", 1, 6, id=2, revision=2)
                    if mode == "metadata first":
                        edit = keep(2, 3)
                    if mode == "explicit ID":
                        response = b.record(
                            dict(decisions=[edit], review_id=a[1]),
                            turn="review",
                            chat_receipts={a[1]: 1},
                        )
                    else:
                        response = write(b, edit, review=a)
                    (summary,) = response["reviews"]
                    self.assertEqual(
                        summary["input_change"], dict(added=[6], removed=[5])
                    )
                    self.assertEqual([r["id"] for r in summary["review"]], [4, 7])
                b = resume(b)
                self.assertEqual(b.reviews.sources, {4: 2, 7: 2})
                self.assertEqual({i: b.rows[i] for i in original}, original)
                self.assertEqual(b.rows[2]["value"]["decision"], "Use the threshold")
                self.assertEqual(b.rows[2]["aligned"], mode == "local")
                receipt = b.rows[2]["review_span"][0]
                view = b.record(dict(decisions=[], review_id=receipt))
                self.assertEqual(view["input_change"], dict(added=[6], removed=[5]))
                # D05 only gets a name when explicitly included in the work.
                for selected in ((4,), (4, 5)):
                    _, pages = Composer(b).portable_selection(selected)
                    review = next(p for p in pages if p.field == "review_cursor")
                    (change,) = review.page(b, 0)["review_changes"]
                    self.assertEqual(change["id"], "D02")
                    self.assertNotIn("previous_decision", change)
                    removed = (
                        dict(removed=["D05"]) if 5 in selected else dict(more_removed=1)
                    )
                    self.assertEqual(
                        change["input_change"], dict(added=["D06"], **removed)
                    )
                self.assertNotIn("input_change", b.record(dict(decisions=[])))
                self.assertEqual(
                    b.record(dict(decisions=[], review_id=a[1]))["total"], 0
                )
                self.assertEqual(
                    b.record(dict(decisions=[], review_id=c[1]))["total"], 0
                )
                self.assertEqual({r["revision"] for r in view["records"]}, {4})
                self.assertEqual([r["id"] for r in b.review_before(2)], [2, 4, 7])
                with self.assertRaisesRegex(ValueError, "only pending"):
                    write(b, keep(4, 4), review=c)
                write(b, keep(4, 4), keep(7, 4), review=(2, receipt))
                self.assertFalse(b.reviews.sources)
                self.assertNotIn(
                    "input_change", b.record(dict(decisions=[], review_id=receipt))
                )
                b.correct(b.rows[2], "Use the current target")
                self.assertNotIn("review_input_change", b.rows[2])

    def test_check_only_the_set_of_live_inputs_on_confirmation(self):
        for kind in (
            "unchanged",
            "reordered",
            "restored",
            "one batch",
            "unrelated",
            "reason only",
        ):
            with self.subTest(kind=kind):
                b, a, c = start(self)
                write(b, keep(4), keep(7), review=c)
                if kind == "restored":
                    write(b, dict(id=2, revision=2, depends_on=[6, 1]), review=a)
                    b = resume(b)
                edits = {
                    "unchanged": [keep(2)],
                    "reordered": [keep(2, depends_on=[5, 1])],
                    "restored": [keep(2, 3, depends_on=[1, 5])],
                    "one batch": [
                        dict(id=2, revision=2, depends_on=[6, 1]),
                        keep(2, 3, depends_on=[1, 5]),
                    ],
                    "unrelated": [
                        dict(id=2, revision=2, links=[6], key=True),
                        keep(2, 3),
                    ],
                    "reason only": [
                        dict(
                            choice("Use the threshold", 5, 1, id=2, revision=2),
                            reason="Shorter wording",
                        )
                    ],
                }[kind]
                self.assertNotIn("reviews", write(b, *edits, review=a))
                self.assertFalse(resume(b).reviews.sources)
                self.assertEqual([b.rows[i]["revision"] for i in (4, 7)], [3, 3])

    def test_already_pending_foreign_work_stays_with_its_original_review(self):
        b, a, c = start(self)
        write(b, keep(7), review=c)
        original = b.rows[4]
        (result,) = write(b, keep(2, depends_on=[1, 6]), review=a)["reviews"]
        self.assertEqual([r["id"] for r in result["review"]], [7])
        self.assertEqual(b.rows[4], dict(original, revision=3))
        self.assertEqual(b.reviews.sources, {4: 3, 7: 2})
        self.assertEqual(b.reviews.receipt(b.rows[4]), c[1])
        self.assertEqual(
            next(r for r in result["live_context"] if r["id"] == 4),
            dict(id=4, revision=3, status="needs_review"),
        )

    def test_current_edges_control_recheck_and_same_batch_decisions_stand(self):
        for reverse in (False, True):
            b, a, c = start(
                self, choice("Old branch", 2), choice("No longer uses the threshold", 9)
            )
            write(b, keep(9), keep(10), review=a)
            write(b, keep(7), review=c)
            edits = [
                keep(2, depends_on=[1, 6]),
                keep(4),
                dict(id=9, revision=3, depends_on=[1]),
            ]
            result = write(b, *(reversed(edits) if reverse else edits))["reviews"]
            reviews = {r["id"]: r for r in result}
            self.assertEqual([r["id"] for r in reviews[2]["review"]], [7])
            # D10 left the threshold's path. It still depends on D09, whose
            # own inputs were changed separately in the same call.
            self.assertEqual(reviews[9]["input_change"], dict(added=[1], removed=[2]))
            self.assertEqual(b.reviews.sources, {7: 2, 10: 9})
            self.assertFalse(b.rows[4]["needs_review"])
            self.assertEqual(b.rows[10]["revision"], 4)

    def test_cycle_does_not_reopen_its_own_input_or_revive_a_user_correction(self):
        b, a, c = start(self)
        write(b, keep(4), keep(7), review=c)
        b.correct(b.rows[7], "Use the editor's wording")
        original = b.rows[7]
        (notice,) = write(b, keep(2, depends_on=[1, 6, 7]), review=a)["reviews"]
        self.assertEqual(notice["input_change"], dict(added=[6, 7], removed=[5]))
        self.assertEqual(b.rows[7], original)
        self.assertEqual(b.reviews.sources, {4: 2})
        self.assertFalse(b.rows[2]["needs_review"])

    def test_crossed_edits_can_each_reach_work_through_the_other_edit(self):
        # Before the call the only path is 8 -> 2 -> 4 -> 7.
        # After the call the only path is 2 -> 8 -> 9 -> 10.
        for reverse in (False, True):
            b, a, c = start(self, choice("Package"), choice("Notify", 9))
            write(b, keep(4), keep(7), review=c)
            write(b, dict(id=2, revision=2, depends_on=[1, 5, 8]), review=a)
            edits = [
                keep(2, 3, depends_on=[1, 6]),
                choice("Mark release", 2, links=[], id=8, revision=1),
                dict(id=4, revision=3, depends_on=[3]),
                dict(id=9, revision=1, depends_on=[8]),
            ]
            result = write(b, *(reversed(edits) if reverse else edits))
            reviews = {r["id"]: r for r in result["reviews"]}
            self.assertEqual(reviews[2]["input_change"], dict(added=[6], removed=[5]))
            self.assertNotIn("input_change", reviews[8])
            self.assertEqual(resume(b).reviews.sources, {4: 8, 7: 8, 9: 2, 10: 2})

    def test_review_shows_current_choices_and_withholds_pending_wording(self):
        b, a, c = start(self)
        write(b, keep(4), keep(7), review=c)
        write(b, keep(2, depends_on=[1, 6]), review=a)
        ui = SimpleNamespace(board=resume(b), message="")
        dialog = Impact(ui, ui.board.review_before(2))
        text = "".join(dialog.render(ui, 24, 80))
        self.assertIn("Removed   D05   90%", text)
        self.assertIn("Added   D06   95%", text)
        ui.board.correct(ui.board.rows[5], "Unconfirmed replacement")
        ui.board.correct(ui.board.rows[6], "Another unconfirmed replacement")
        text = "".join(dialog.render(ui, 24, 80))
        self.assertIn("Removed   D05   pending", text)
        self.assertIn("Added   D06   pending", text)
        self.assertNotIn("replacement", text)

    def test_a_late_withdrawal_flag_uses_its_own_starting_point(self):
        b, a, c = start(self)
        write(b, keep(4), keep(7), review=c)
        write(b, dict(id=2, revision=2, review="retire"), review=a)
        self.assertEqual(b.reviews.sources, {4: 1, 7: 1})
        self.assertIn("review_loss", b.rows[4])
        write(b, keep(7, 4), review=a)
        write(b, dict(id=4, revision=4, depends_on=[3, 6]), review=a)
        b = resume(b)
        (summary,) = write(b, keep(4, 5), review=a)["reviews"]
        self.assertEqual(summary["input_change"], dict(added=[6]))
        self.assertEqual(b.reviews.sources, {7: 4})

    def test_dropping_a_retired_input_alone_does_not_trigger_a_second_review(self):
        b, a, c = start(self)
        write(b, keep(4), keep(7), review=c)
        write(b, dict(id=2, revision=2, review="retire"), review=a)
        write(b, keep(7, 4), review=a)
        self.assertNotIn("reviews", write(b, keep(4, 4, depends_on=[3]), review=a))
        self.assertFalse(b.reviews.sources)

    def test_aligned_choice_is_evidence_and_ordinary_work_stays_put(self):
        b, a, c = start(self)
        b.change(b.rows[4], aligned=True, processed=True, needs_review=False)
        write(b, keep(7), review=c)
        composer = Composer(b)
        composer.use((7,))
        (summary,) = write(b, keep(2, depends_on=[]), review=a)["reviews"]
        self.assertEqual(summary["input_change"], dict(removed=[1, 5]))
        self.assertTrue(summary["review"][0]["aligned"])
        composer = Composer(resume(b))
        packet = composer.project("after", 128000)["context"]
        self.assertEqual(packet["work"], ["D07"])
        self.assertEqual(
            {r["id"] for r in packet["choices"]}, {"D02", "D03", "D04", "D07"}
        )
        self.assertFalse(
            any("decision" in r for r in packet["choices"] if r["id"] in ("D04", "D07"))
        )
        evidence = composer.board.record(
            dict(decisions=[], review_cursor=packet["review_cursor"]),
            context_pages=composer.native_pages,
        )
        self.assertTrue(
            next(r for r in evidence["pending"] if r["id"] == "D04")["aligned"]
        )

    def test_invalid_confirmation_rolls_back_the_original_revision_and_flags(self):
        b, a, c = start(self)
        write(b, keep(4), keep(7), review=c)
        before = resume(b)
        with self.assertRaises(ValueError):
            b.record(
                dict(
                    decisions=[keep(2, depends_on=[1, 6])],
                    intents=[dict(quote="Not from user", nodes=[4])],
                ),
                turn="check",
                review=a,
            )
        self.assertEqual(resume(b).rows, before.rows)
        self.assertEqual(resume(b).seq, before.seq)
        with self.assertRaisesRegex(ValueError, "Stale"):
            write(b, keep(2, 3, depends_on=[1, 6]), review=a)
        self.assertEqual(b.rows, before.rows)

    def test_wide_swaps_have_bounded_markers_and_lossless_records(self):
        old = list(range(5, 45))
        new = list(range(45, 85))
        b = new_board(
            self,
            choice("Split"),
            choice("Method", 1),
            choice("Article", 2),
            choice("Caption", 3),
            *(choice("Rule " + str(n)) for n in [*old, *new]),
        )
        write(b, dict(id=2, revision=1, depends_on=[1, *old]))
        self.assertEqual(b.reviews.sources, {3: 2, 4: 2})
        write(b, keep(3), keep(4))
        with b.write() as db:
            links = list(range(10**18, 10**18 + 450))
            for n in links:
                b.append(db, dict(b.rows[1], id=n))
            b.append(db, dict(b.rows[3], value=dict(b.rows[3]["value"], links=links)))
        write(b, choice("By person", id=1, revision=1))
        write(b, keep(3, 4), keep(4, 4))
        result = write(b, keep(2, 3, depends_on=[1, *new]))
        (summary,) = result["reviews"]
        change = dict(added=new[:4], removed=old[:4], more_added=36, more_removed=36)
        self.assertEqual(summary["input_change"], change)
        self.assertLessEqual(tool_bytes(result["reviews"]) + 2, 4096)
        packet = b.record(dict(decisions=[], review_id=summary["review_id"]))
        self.assertEqual(packet["input_change"], change)
        _, pages = Composer(b).portable_selection((4,))
        review = next(p for p in pages if p.field == "review_cursor")
        (item,) = review.page(b, 0)["review_changes"]
        self.assertEqual(
            item["input_change"],
            dict(added=["D45", "D46", "D47", "D48"], more_added=36, more_removed=40),
        )
        self.assertEqual(packet["next_after_id"], 3)
        self.assertLessEqual(tool_bytes(packet) + 2, 8192)
        restored = []
        token = packet["records"][0]["record_cursor"]
        while token:
            part = b.record(dict(decisions=[], record_cursor=token))
            self.assertLessEqual(tool_bytes(part) + 2, 8192)
            if "links" in part["fields"]:
                self.assertEqual(part["offset"], len(restored))
                restored.extend(part["fields"]["links"])
            token = part.get("record_cursor")
        self.assertEqual(restored, links)


if __name__ == "__main__":
    unittest.main()
