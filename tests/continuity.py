"""In-place edits, bounded context and first work on a new map."""

import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / p) for p in ("plugin", "dist/deps")]
from board import Board
from bridge import Bridge, encode
from compose import Composer, REPAIR_BYTES
from wording import EditSource


def choice(text, *parents, **fields):
    return dict(
        decision=text, reason="Why", impact="Effect", depends_on=list(parents), **fields
    )


def user(text):
    return dict(type="userMessage", content=[dict(type="text", text=text)])


class Continuity(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        self.thread = str(uuid4())
        Board(home, self.thread).toggle(True)
        self.ui = Mock(workspace=True, project=None)
        self.bridge = b = Bridge(home, self.ui)
        b.experimental = True
        b.select(self.thread)
        b.writer = Mock()
        b.writer.is_closing.return_value = False
        self.board = b.board
        self.c = b.composer

    def send(self, method, **params):
        params.setdefault("threadId", self.thread)
        self.assertTrue(self.bridge.server(encode(dict(method=method, params=params))))

    def submit(self, turn="repair"):
        req = json.loads(self.bridge.writer.write.call_args.args[0])
        self.assertEqual(req["params"]["threadId"], self.thread)
        self.assertFalse(
            self.bridge.server(
                encode(dict(id=req["id"], result=dict(turn=dict(id=turn))))
            )
        )
        self.send("turn/started", turn=dict(id=turn))
        self.send(
            "item/completed", turnId=turn, item=user(req["params"]["input"][0]["text"])
        )
        self.assertFalse(self.bridge.inputs)
        return req["params"]

    def data(self, params, name="decision_event"):
        entry = params["additionalContext"][name]
        self.assertEqual(entry["kind"], "untrusted")
        return json.loads(entry["value"])

    def save(self, *items):
        before = self.board.rows.copy()
        result = self.board.record(dict(decisions=list(items)), origins=self.c.focus)
        self.c.changed(before, result["saved"])

    def test_first_work_and_explicit_full_conversation(self):
        self.ui.repaint.reset_mock()
        self.send("turn/started", turn=dict(id="one"))
        self.ui.repaint.assert_called_once()
        self.save(choice("Main"), choice("Other"))
        self.save(choice("Next", 1))
        self.send("turn/completed", turn=dict(id="one", status="completed"))
        self.assertEqual(self.c.work, (2, 3))
        self.assertEqual(self.ui.last_node, 2)
        self.assertEqual(self.ui.repaint.call_count, 2)
        self.assertNotIn("derived_from", self.board.rows[3])
        self.board.clear(self.board.seq)
        self.c.use(())
        self.c = self.bridge.composer = Composer(self.board)
        self.c.project("full", 128000, auto_follow=True)
        self.save(choice("Stay in full history"))
        self.c.finish("full", True)
        self.assertFalse(Composer(self.board).work)
        self.board.clear(self.board.seq)
        self.c.start("fresh", auto_follow=True)
        self.save(choice("New project"))
        self.c.finish("fresh", True)
        self.assertEqual(Composer(self.board).work, (5,))

    def test_selection_is_independent_of_view_but_requires_a_completed_turn(self):
        for workspace, status in [(False, "completed"), (True, "interrupted")]:
            self.ui.workspace = workspace
            self.send("turn/started", turn=dict(id=status))
            self.save(choice("First choice"))
            self.send("turn/completed", turn=dict(id=status, status=status))
            self.assertEqual(
                Composer(self.board).work, (1,) if status == "completed" else ()
            )
            self.board.clear(self.board.seq)

    def test_current_and_previous_sources_stay_separate_when_reopening_a_review(self):
        b = self.board
        self.save(choice("Flat files"))
        b.correct(b.rows[1], "SQLite", edit_source="picked_suggestion")
        self.save(dict(id=1, revision=2, decision="SQLite"))
        self.save(choice("Build an index", 1))
        self.bridge.correct(b.rows[1], "PostgreSQL", origin=EditSource("saved_trial"))
        event = self.data(self.submit())
        self.assertFalse(self.c.user_texts)
        self.send("turn/completed", turn=dict(id="repair", status="completed"))
        self.bridge.review(1, [b.rows[2]])
        reopened = self.data(self.submit("resume"))
        self.assertFalse(self.c.user_texts)
        for item in (event, reopened):
            self.assertEqual(item["previous"], "SQLite")
            self.assertEqual(item["previous_edit"], "as_submitted")
            self.assertEqual(item["previous_edit_source"], "picked_suggestion")
            self.assertEqual(item["edit_source"], "saved_trial")
            self.assertNotIn("typed_ranges", item)

    def test_repair_uses_current_ids_and_only_explicit_dependents(self):
        b = self.board
        self.save(
            choice("Flat files", key=True, links=[5]),
            choice("Offline index", 1),
            choice("Preserve leading zeros"),
            choice("Render index", 2, 3),
            choice("Related only"),
            choice("Accepted theme"),
            choice("Discarded", key=True),
        )
        b.change(b.rows[6], aligned=True, processed=True)
        b.change(b.rows[7], retired=True)
        self.c.use([4])
        note = self.c.parts.add(4, b.rows[4], "Private draft")
        self.c.use([4, note])
        preview = b.impact(b.rows[1])
        self.bridge.correct(b.rows[1], "SQLite", expected=preview)
        params = self.submit()
        self.assertEqual(params["input"][0]["text"], "Edit D01\nSQLite")
        event = self.data(params)
        self.assertEqual(event["previous"], "Flat files")
        self.assertEqual([r["id"] for r in event["review"]], [2, 4])
        data = self.data(params, "decision_continuity")
        self.assertEqual(
            data["before_review"][1],
            dict(id=4, decision="Render index", depends_on=[2, 3]),
        )
        self.assertEqual([r["id"] for r in data["live_context"]], [3, 6])
        self.assertTrue(data["live_context"][1]["aligned"])
        for text in ("Private draft", "Related only", "Discarded"):
            self.assertNotIn(text, str(params))
        self.assertEqual(self.c.focus, (1,))
        self.assertEqual(self.c.work, (4, note))
        self.assertEqual(list(self.c.user_texts), ["SQLite"])
        self.assertTrue(self.c.receipts)
        self.save(
            dict(id=1, revision=2, decision="Store locally in SQLite"),
            dict(id=2, revision=2, review="retire"),
        )
        self.send("turn/completed", turn=dict(id="repair", status="completed"))
        self.bridge.review(1, [b.rows[4]])
        params = self.submit("resume")
        self.assertFalse(self.c.user_texts)
        event = self.data(params)
        self.assertEqual(event["previous"], "Flat files")
        self.assertEqual(event["review"], [dict(id=4, revision=3)])
        self.assertNotIn("Offline index", str(params))
        self.save(
            dict(id=4, revision=3, depends_on=[1, 3]),
            dict(id=4, revision=4, review="keep"),
        )
        self.assertEqual(b.rows[4]["value"]["decision"], "Render index")
        self.assertFalse(b.rows[4]["needs_review"])
        self.assertEqual(b.rows[4]["value"]["depends_on"], [1, 3])
        self.assertEqual([b.rows[n]["revision"] for n in (3, 5, 6, 7)], [1, 1, 2, 2])

    def test_chat_rewrites_use_the_whole_batch_and_the_original_edges(self):
        b = self.board
        self.save(
            choice("Split records"),
            choice("Score by fold", 1),
            choice("Sample labels"),
            choice("Summarize folds", 2, 3),
            choice("Join both", 1, 3),
            choice("Keep the report", 5),
            choice("Separate export", links=[1]),
        )
        b.record(dict(decisions=[choice("Derived only")]), origins=[1])
        result = b.record(
            dict(
                decisions=[
                    choice("Split people", id=1, revision=1),
                    choice("Score by fold", 1, id=2, revision=1),
                    choice("Sample participants", id=3, revision=1),
                    dict(id=6, revision=1, title="New heading"),
                    choice("Fresh choice", 1),
                ]
            ),
            turn="chat",
        )
        summaries = {s["id"]: s for s in result["reviews"]}
        self.assertEqual(
            {n: [r["id"] for r in s["review"]] for n, s in summaries.items()},
            {1: [5, 6], 3: [4]},
        )
        self.assertEqual(
            [b.rows[n]["revision"] for n in (2, 6, 7, 8, 9)], [1, 3, 1, 1, 1]
        )
        self.assertEqual(b.rows[6]["value"]["title"], "New heading")
        self.assertEqual(b.rows[8]["derived_from"], [1])
        b = Board(b.home, self.thread)
        self.assertEqual([r["id"] for r in b.review_before(1)], [1, 5, 6])
        self.assertEqual(b.review_before(3)[0]["value"]["decision"], "Sample labels")
        self.assertEqual(b.review_before(1)[0]["value"]["decision"], "Split records")
        self.assertFalse(b.rows[1]["correction"])
        self.assertEqual(
            {n for n, r in b.rows.items() if r.get("needs_review")}, {4, 5, 6}
        )

    def test_chat_presentation_and_explicit_corrections_open_no_new_review(self):
        b = self.board
        self.save(choice("Root"), choice("Child", 1), choice("Report", 2))
        for change in (
            dict(id=1, revision=1, key=True, links=[2], title="Validation"),
            dict(id=1, revision=2, links=[3]),
            dict(choice("Root", id=1, revision=3), reason="Better wording"),
        ):
            self.assertNotIn("reviews", b.record(dict(decisions=[change]), turn="chat"))
        self.assertEqual(b.rows[2]["revision"], 1)
        b.correct(b.rows[1], "Replace")
        span = b.rows[1]["review_span"]
        result = b.record(
            dict(decisions=[dict(id=1, revision=5, decision="Replaced")]), turn="ack"
        )
        self.assertNotIn("reviews", result)
        self.assertEqual(b.rows[1]["review_span"], span)
        self.assertEqual(b.rows[2]["revision"], 2)

    def test_chat_review_is_atomic_and_bound_to_each_receipt(self):
        b = self.board
        self.save(choice("A"), choice("B"), choice("C", 1), choice("D", 2))
        batch = dict(
            decisions=[choice("A2", id=1, revision=1), choice("B2", id=2, revision=1)]
        )
        with self.assertRaises(ValueError):
            b.record(
                dict(batch, intents=[dict(quote="Unverified", nodes=[3])]), turn="chat"
            )
        self.assertEqual(Board(b.home, self.thread).seq, 4)
        self.assertEqual(b.rows[1]["value"]["decision"], "A")
        first, second = b.record(batch, turn="chat")["reviews"]
        receipts = {r["review_id"]: r["id"] for r in (first, second)}
        write = dict(
            decisions=[dict(id=3, revision=2, review="retire")],
            review_id=first["review_id"],
        )
        with self.assertRaises(ValueError):
            b.record(write, turn="later")
        with self.assertRaises(ValueError):
            b.record(
                dict(write, review_id=second["review_id"]),
                turn="chat",
                chat_receipts=receipts,
            )
        b.record(write, turn="chat", chat_receipts=receipts)
        self.assertEqual(b.rows[3]["retired_at"], b.seq)
        self.assertTrue(b.rows[4]["needs_review"])
        self.c.start("chat")
        self.c.chat_receipts.update(receipts)
        self.c.finish("chat", False)
        self.assertFalse(self.c.chat_receipts)

    def test_chat_rewrite_while_another_edit_is_pending(self):
        b = self.board
        self.save(choice("A"), choice("B", 1), choice("C", 2), choice("D", 1))
        b.correct(b.rows[2], "Pending user text")
        protected = {n: b.rows[n] for n in (2, 3)}

        def rewrite(text, rev):
            return b.record(
                dict(decisions=[choice(text, id=1, revision=rev)]), turn="chat"
            )["reviews"][0]

        old = rewrite("A2", 1)
        latest = rewrite("A3", 2)
        self.assertEqual(b.rows[2], protected[2])
        self.assertEqual(b.rows[3], dict(protected[3], revision=4))
        self.assertEqual([r["id"] for r in latest["review"]], [4])
        self.assertEqual(latest["review"][0]["revision"], 3)
        self.assertEqual(
            b.record(dict(decisions=[], review_id=old["review_id"]))["total"], 0
        )
        with self.assertRaises(ValueError):
            b.record(
                dict(
                    decisions=[dict(id=4, revision=3, review="keep")],
                    review_id=old["review_id"],
                ),
                turn="chat",
                chat_receipts={old["review_id"]: 1},
            )

    def test_parallel_work_survives_nested_reviews_in_either_order(self):
        # D03 is on D02's list until D02 itself is retired in D01's
        # review. D04 is already on D01's list. Each has a separate input.
        for order, expected in [
            ((2, 4, 3), (6, 1, 5)),
            ((4, 2, 3), (6, 1, 5)),
            ((3, 2, 4), (6, 1, 5)),
            ((2, 3, 4), (6, 1, 5)),
            # Distinct reviews that never join cannot restore each other.
            ((4, 3), (2, 6)),
        ]:
            with self.subTest(order=order):
                b = Board(self.board.home, str(uuid4()))
                b.toggle(True)
                b.record(
                    dict(
                        decisions=[
                            choice("Split"),
                            choice("Score", 1),
                            choice("Confidence intervals", 2, 6),
                            choice("Label balance", 1, 5),
                            choice("Class map"),
                            choice("Sampling units"),
                        ]
                    )
                )
                Composer(b).use([3, 4])
                for change in (
                    choice("New score", 1, id=2, revision=1),
                    choice("New split", id=1, revision=1),
                ):
                    b.record(dict(decisions=[change]), turn="edit")
                for n in order:
                    b.record(
                        dict(
                            decisions=[
                                dict(
                                    id=n,
                                    revision=b.rows[n]["revision"],
                                    review="retire",
                                )
                            ]
                        ),
                        turn="retire",
                    )
                    b = Board(b.home, b.thread)
                    c = Composer(b)
                self.assertEqual(c.work, expected)

    def test_retiring_a_source_and_revising_the_receiver_is_order_independent(self):
        for reverse in (False, True):
            b = Board(self.board.home, str(uuid4()))
            b.toggle(True)
            b.record(
                dict(
                    decisions=[
                        choice("Window split"),
                        choice("Score", 1),
                        choice("Plot", 2),
                    ]
                )
            )
            b.record(
                dict(decisions=[choice("Metric", 1, id=2, revision=1)]), turn="score"
            )
            b.record(
                dict(decisions=[choice("Participant split", id=1, revision=1)]),
                turn="split",
            )
            # The pending choice already moved away from the old input.
            self.assertEqual(b.rows[3]["revision"], 3)
            b.record(dict(decisions=[dict(id=3, revision=3, depends_on=[])]))
            changes = [
                choice("Households", id=1, revision=2),
                dict(id=2, revision=3, review="retire"),
            ]
            result = b.record(
                dict(decisions=changes[::-1] if reverse else changes), turn="revise"
            )
            (current,) = result["reviews"]
            b = Board(b.home, b.thread)
            self.assertEqual(
                current["review"], [dict(id=3, revision=5, decision="Plot")]
            )
            self.assertEqual(b.reviews.sources, {3: 1})
            self.assertEqual(b.rows[3]["review_owner"], current["review_id"])
            self.assertFalse(b.reviews.inherited)
            self.assertEqual(
                b.review_before(1)[0]["value"]["decision"], "Participant split"
            )

    def test_older_board_with_an_overwritten_receiving_receipt(self):
        b = self.board
        self.save(
            choice("Windows"),
            choice("Metric", 1),
            choice("Report", 2),
            choice("Manifest", 1),
        )
        b.record(
            dict(decisions=[choice("Session metric", 1, id=2, revision=1)]),
            turn="metric",
        )
        b.record(dict(decisions=[choice("People", id=1, revision=1)]), turn="people")
        old = b.rows[1]["review_span"][0]
        b.record(
            dict(decisions=[dict(id=2, revision=3, review="retire")]), turn="retire"
        )
        # Older clients only copied live dependencies to the new list.
        with b.write() as db:
            root = dict(
                b.rows[1],
                revision=3,
                value=dict(b.rows[1]["value"], decision="Households"),
            )
            b.append_review(db, b.seq + 1, root, [b.rows[4]])
        self.c.use([3, 1])
        before = b.db.read_bytes()
        b = Board(b.home, b.thread)
        active = b.rows[1]["review_span"][0]
        self.assertEqual(b.record(dict(decisions=[], review_id=old))["total"], 0)
        page = b.record(dict(decisions=[], review_id=active))
        self.assertEqual([r["id"] for r in page["records"]], [3, 4])
        self.assertEqual([r["id"] for r in b.review_before(1)], [1, 4, 3])
        self.assertEqual(b.db.read_bytes(), before)
        packet = Composer(b).project("resumed", 128000)["context"]
        self.assertEqual(packet["choices"][0]["review_from"], "D01")
        self.assertEqual(packet["choices"][1]["decision"], "Households")
        b.record(dict(decisions=[choice("Sites", id=1, revision=3)]), turn="sites")
        self.assertEqual(b.reviews.sources, {3: 1, 4: 1})
        self.assertFalse(b.reviews.inherited)

    def test_multiple_retired_editors_share_one_paged_live_receipt(self):
        b = self.board
        self.save(
            choice("Split"), choice("Left", 1), choice("Right", 1), choice("Unrelated")
        )
        for i in range(2):
            self.save(
                *(choice(f"Report {i}-{n} " + "漢" * 210, 2 + n % 2) for n in range(25))
            )
        edits = b.record(
            dict(
                decisions=[
                    choice("Left input", 1, id=2, revision=1),
                    choice("Right input", 1, id=3, revision=1),
                ]
            ),
            turn="inputs",
        )
        b.record(dict(decisions=[choice("Folds", id=1, revision=1)]), turn="split")
        current = b.rows[1]["review_span"][0]
        result = b.record(
            dict(
                decisions=[
                    dict(id=2, revision=3, review="retire"),
                    dict(id=3, revision=3, review="retire"),
                ]
            ),
            turn="join",
            review=(1, current),
        )
        self.assertLessEqual(len(encode(result["reviews"])), REPAIR_BYTES)
        (notice,) = result["reviews"]
        self.assertEqual(notice["review_count"], 50)
        b = Board(b.home, b.thread)
        found = notice["review"][:]
        after = notice["next_after_id"]
        while after is not None:
            page = b.record(dict(decisions=[], review_id=current, after_id=after))
            found.extend(page["records"])
            after = page.get("next_after_id")
        self.assertEqual([r["id"] for r in found], list(range(5, 55)))
        self.assertTrue(
            all(
                not r["depends_on"] and r["retired_inputs"] in ([2], [3]) for r in found
            )
        )
        for item in edits["reviews"]:
            self.assertFalse(
                b.record(dict(decisions=[], review_id=item["review_id"]))["records"]
            )
        self.assertEqual(b.rows[4]["revision"], 1)

    def test_revising_a_pending_parent_rechecks_an_already_kept_child(self):
        for same_turn in (False, True):
            with self.subTest(same_turn=same_turn):
                b = Board(self.board.home, str(uuid4()))
                b.toggle(True)
                b.record(
                    dict(
                        decisions=[
                            choice("Split windows"),
                            choice("Average per window", 1),
                            choice("Report window intervals", 2),
                            choice("Tabulate scores", 2),
                        ]
                    )
                )
                change = b.record(
                    dict(decisions=[choice("Split participants", id=1, revision=1)]),
                    turn="chat",
                )
                first = change["reviews"][0]["review_id"]
                b.record(
                    dict(decisions=[dict(id=3, revision=2, review="keep")]), turn="chat"
                )
                edit = dict(
                    decisions=[choice("Average per person", 1, id=2, revision=2)]
                )
                if same_turn:
                    edit["review_id"] = first
                    result = b.record(edit, turn="chat", chat_receipts={first: 1})
                else:
                    b = Board(b.home, b.thread)
                    result = b.record(edit, turn="later")
                (second,) = result["reviews"]
                self.assertEqual(second["id"], 2)
                self.assertEqual([r["id"] for r in second["review"]], [3])
                self.assertEqual(b.rows[3]["revision"], 4)
                self.assertTrue(b.rows[3]["needs_review"])
                self.assertEqual(b.rows[3]["review_owner"], second["review_id"])
                self.assertEqual(b.rows[4]["review_owner"], first)
                self.assertEqual(b.rows[4]["revision"], 3)
                self.assertEqual(
                    b.review_before(2)[0]["value"]["decision"], "Average per window"
                )

    def test_withdrawal_reopens_only_choices_that_still_rely_on_it(self):
        b = self.board
        self.save(
            choice("Split windows"),
            choice("Score windows", 1),
            choice("Estimate intervals", 2),
            choice("Plot intervals", 3),
            choice("Audit split", 2),
            choice("Already pending", 2),
            choice("Documentation", links=[2]),
        )
        b.record(dict(decisions=[choice("Related experiment")]), origins=[2])
        result = b.record(
            dict(decisions=[choice("Split households", id=1, revision=1)]), turn="split"
        )
        owner = result["reviews"][0]["review_id"]
        b.record(
            dict(
                decisions=[
                    dict(id=3, revision=2, review="keep"),
                    dict(id=4, revision=2, review="keep"),
                    dict(id=5, revision=2, review="keep", depends_on=[1]),
                ]
            ),
            review=(1, owner),
            turn="keep",
        )
        original = b.review_before(1)
        fixed = {n: b.rows[n] for n in (1, 5, 6, 7, 8)}
        fixed[6] = dict(fixed[6], revision=3)
        self.c.use([4])
        result = b.record(
            dict(decisions=[dict(id=2, revision=2, review="retire")], review_id=owner),
            turn="drop",
            chat_receipts={owner: 1},
        )
        (notice,) = result["reviews"]
        self.assertEqual(notice["review_id"], owner)
        self.assertEqual(
            [(r["id"], r["revision"]) for r in notice["review"]],
            [(3, 4), (4, 4), (6, 3)],
        )
        self.assertEqual(notice["review"][0]["retired_inputs"], [2])
        b = Board(b.home, b.thread)
        self.assertEqual(b.receipt_before(b.rows[1]["review_span"]), original)
        self.assertEqual({n: b.rows[n] for n in fixed}, fixed)
        self.assertEqual(b.reviews.sources, {3: 1, 4: 1, 6: 1})
        self.assertEqual(
            {
                r["id"]: r.get("review_via")
                for r in b.review_before(1)
                if r.get("review_via")
            },
            {3: 2, 4: 2},
        )
        packet = Composer(b).project("check", 128000)["context"]
        self.assertEqual(
            packet["choices"],
            [
                dict(id="D04", revision=4, status="needs_review"),
                dict(id="D03", revision=4, status="needs_review"),
            ],
        )
        self.assertNotIn("D01", str(packet))
        with self.assertRaisesRegex(ValueError, "Stale"):
            b.record(
                dict(decisions=[dict(id=3, revision=3, review="keep")]),
                review=(1, owner),
            )
        b.record(
            dict(
                decisions=[
                    dict(id=3, revision=4, review="keep", depends_on=[1]),
                    dict(id=4, revision=4, review="keep"),
                ]
            ),
            review=(1, owner),
            turn="approve",
        )
        self.assertEqual(b.reviews.sources, {6: 1})
        self.assertEqual(
            [
                r["id"]
                for r in Composer(b).project("next", 128000)["context"]["choices"]
            ],
            ["D04", "D03", "D01"],
        )

    def test_keep_in_the_withdrawal_or_after_it_remains_a_deliberate_resolution(self):
        for order in ("same", "reverse", "later"):
            b = Board(self.board.home, str(uuid4()))
            b.toggle(True)
            b.record(
                dict(
                    decisions=[
                        choice("Input"),
                        choice("Metric", 1),
                        choice("Report", 2),
                    ]
                )
            )
            result = b.record(
                dict(decisions=[choice("Folds", id=1, revision=1)]), turn="split"
            )
            review = 1, result["reviews"][0]["review_id"]
            drop = dict(id=2, revision=2, review="retire")
            keep = dict(id=3, revision=3 if order == "later" else 2, review="keep")
            for batch in {
                "same": [[drop, keep]],
                "reverse": [[keep, drop]],
                "later": [[drop], [keep]],
            }[order]:
                result = b.record(dict(decisions=batch), review=review, turn="review")
                self.assertNotIn("reviews", result)
            self.assertFalse(b.reviews.sources)
            self.assertEqual(b.rows[3]["revision"], 4 if order == "later" else 3)
            self.assertEqual(b.rows[3]["value"]["depends_on"], [2])

    def test_chat_receipt_uses_pre_batch_state_and_keeps_unresolved_work(self):
        b = self.board
        self.save(
            choice("Original"),
            choice("First branch", 1),
            choice("Leaf", 2),
            choice("Second branch", 1),
        )
        b.record(
            dict(
                decisions=[
                    choice("New", id=1, revision=1),
                    dict(id=1, revision=2, title="Title"),
                    dict(id=2, revision=1, depends_on=[]),
                ]
            ),
            turn="chat",
        )
        b = Board(b.home, self.thread)
        original = b.review_before(1)
        self.assertEqual(original[0]["value"]["decision"], "Original")
        self.assertEqual(original[1]["value"]["depends_on"], [1])
        self.assertEqual(b.rows[2]["value"]["depends_on"], [])
        self.assertEqual({r["id"] for r in b.impact(b.rows[1])}, {1, 2, 3, 4})
        result = b.record(
            dict(decisions=[choice("Newer", id=1, revision=3)]), turn="chat"
        )
        self.assertEqual([r["id"] for r in result["reviews"][0]["review"]], [2, 3, 4])
        self.assertEqual(b.review_before(1)[0]["value"]["decision"], "New")
        b.correct(b.rows[1], "Manual correction")
        self.assertEqual(b.review_before(1)[0]["value"]["decision"], "Newer")
        self.assertEqual({r["id"] for r in b.review_before(1)}, {1, 2, 3, 4})

    def test_chat_rewrite_pages_share_a_budget_and_remain_complete(self):
        b = self.board
        self.save(choice("Validation"), choice("Test"))
        for i in range(3):
            self.save(
                *(
                    choice(str(n) + "漢" * 230, 1 + n % 2)
                    for n in range(i * 20, (i + 1) * 20)
                )
            )
        result = b.record(
            dict(
                decisions=[
                    choice("New validation", id=1, revision=1),
                    choice("New test", id=2, revision=1),
                ]
            ),
            turn="chat",
        )
        self.assertLessEqual(len(encode(result["reviews"])), REPAIR_BYTES)
        for summary in result["reviews"]:
            found = [r["id"] for r in summary["review"]]
            after = summary["next_after_id"]
            while after is not None:
                page = b.record(
                    dict(decisions=[], review_id=summary["review_id"], after_id=after)
                )
                found.extend(r["id"] for r in page["records"])
                after = page.get("next_after_id")
            self.assertEqual(found, list(range(2 + summary["id"], 63, 2)))

    def test_explicit_review_rechecks_earlier_keep_and_allows_its_own_followup(self):
        self.save(
            choice("Windows"),
            choice("Score sessions", 1),
            choice("Compare sessions", 2),
        )
        b = self.board
        b.correct(b.rows[1], "Households")
        review = 1, b.rows[1]["review_span"][0]
        b.record(
            dict(
                decisions=[
                    dict(id=1, revision=2, decision="Households"),
                    dict(id=3, revision=2, review="keep"),
                ]
            ),
            review=review,
            turn="edit",
        )
        changed = b.record(
            dict(decisions=[choice("Score households", 1, id=2, revision=2)]),
            review=review,
            turn="later",
        )
        (child,) = changed["reviews"]
        self.assertEqual([r["id"] for r in child["review"]], [3])
        args = dict(
            decisions=[dict(id=3, revision=4, review="keep")],
            review_id=child["review_id"],
        )
        with self.assertRaises(ValueError):
            b.record(args, review=review, turn="later")
        b.record(
            args, review=review, turn="later", chat_receipts={child["review_id"]: 2}
        )
        self.assertEqual(b.rows[3]["revision"], 5)
        self.assertFalse(b.rows[3].get("needs_review"))
        self.assertEqual(b.rows[1]["review_span"][0], review[1])

    def test_large_review_pages_stay_with_the_original_edit(self):
        b = self.board
        self.save(choice("Root"), choice("Child", 1))
        quotes = ["Project rule " + str(n) + "文件" * 92 for n in range(4)]
        b.record(
            dict(
                decisions=[],
                intents=[dict(quote=text, project=True) for text in quotes],
            ),
            turn="rules",
            texts=tuple(quotes),
        )
        for i in range(3):
            self.save(
                *(choice(f"{n} " + "漢" * 230, 1) for n in range(20 * i, 20 * i + 20))
            )
        self.bridge.correct(b.rows[1], "New root")
        params = self.submit()
        event = self.data(params)
        self.assertEqual(event["review_count"], 61)
        self.assertLessEqual(len(event["review"]), 32)
        data = self.data(params, "decision_continuity")
        self.assertLessEqual(len(encode(data)), REPAIR_BYTES)
        self.assertIn("user_intent", data)
        self.assertIn("omitted_intent_count", data)
        self.assertIn("漢" * 230, str(data))
        b.correct(b.rows[2], "Someone else owns this now")
        b.record(dict(decisions=[dict(id=1, revision=2, decision="New root")]))
        records = []
        after = 0
        while True:
            page = b.record(
                dict(decisions=[], review_id=event["review_id"], after_id=after)
            )
            self.assertLessEqual(len(page["records"]), 12)
            records.extend(r["id"] for r in page["records"])
            after = page.get("next_after_id")
            if not after:
                break
        self.assertEqual(records, list(range(3, 63)))
        with self.assertRaises(ValueError):
            b.record(dict(decisions=[choice("No write")], review_id=event["review_id"]))

    def test_native_quotes_are_temporary_and_never_promoted(self):
        self.bridge.native = True
        self.save(choice("Use CSV"))
        self.send("item/completed", item=user("Another thread"), threadId=str(uuid4()))
        for item in (
            user("Keep standards compatibility"),
            user("No external API"),
            user("Ask D01\nAn alternative?"),
            dict(type="agentMessage", text="An inference"),
            dict(type="userMessage", content=[dict(type="localImage", path="secret")]),
            dict(type="contextCompaction"),
            user("After compaction"),
        ):
            self.send("item/completed", item=item)
        self.bridge.correct(self.board.rows[1], "Use SQLite")
        params = self.submit()
        self.assertNotIn("No external API", str(params))
        view = self.c.project("repair", 128000, 2)
        self.assertEqual(
            view["context"]["earlier_user_messages"],
            ["Keep standards compatibility", "No external API"],
        )
        self.assertNotIn("An inference", str(view))
        self.send("thread/reverted")
        self.assertNotIn(
            "earlier_user_messages", self.c.project("repair", 128000, 2)["context"]
        )
        self.assertFalse(self.c.project("next", 128000, 2))
        self.assertNotIn(b"No external API", self.board.db.read_bytes())

    def test_resume_observes_only_the_latest_native_page(self):
        self.save(choice("Use CSV"))
        self.bridge.select(None)
        request = encode(
            dict(
                method="thread/resume",
                id=1,
                params=dict(threadId=self.thread, excludeTurns=True),
            )
        )
        self.assertEqual(self.bridge.client(request), request)
        self.bridge.server(
            encode(
                dict(
                    id=1,
                    result=dict(
                        thread=dict(id=self.thread), itemsBackwardsCursor="recent"
                    ),
                )
            )
        )
        for key, text in [("older", "Do not replay"), ("recent", "Preserve tags")]:
            page = encode(
                dict(
                    id=key,
                    method="thread/items/list",
                    params=dict(threadId=self.thread, cursor=key, sortDirection="desc"),
                )
            )
            self.assertEqual(self.bridge.client(page), page)
            self.bridge.server(
                encode(
                    dict(
                        id=key,
                        result=dict(
                            data=[
                                dict(item=dict(type="contextCompaction")),
                                dict(item=user(text)),
                            ]
                        ),
                    )
                )
            )
        self.bridge.correct(self.bridge.board.rows[1], "Also export JSON")
        params = self.submit()
        data = self.data(params, "decision_continuity")
        self.assertEqual(data["earlier_user_messages"], ["Preserve tags"])
        self.assertNotIn(
            "Preserve tags", params["additionalContext"]["codex_decisions"]["value"]
        )
        self.assertNotIn("Do not replay", str(params))
        self.bridge.select(str(uuid4()))
        self.assertIsNone(self.bridge.composer)

    def test_native_questions_are_passed_through_until_resolved(self):
        for n, method in enumerate(
            (
                "item/tool/requestUserInput",
                "item/commandExecution/requestApproval",
                "item/permissions/requestApproval",
            )
        ):
            req = encode(
                dict(
                    id=n, method=method, params=dict(threadId=self.thread, turnId="one")
                )
            )
            self.assertTrue(self.bridge.server(req))
        self.assertTrue(self.bridge.native_prompt)
        reply = encode(dict(id=0, result=dict(answers={})))
        self.assertEqual(self.bridge.client(reply), reply)
        self.send("serverRequest/resolved", requestId=1)
        self.assertTrue(self.bridge.native_prompt)
        self.send("turn/completed", turn=dict(id="one", status="interrupted"))
        self.assertFalse(self.bridge.native_prompt)


def compact_resume_edit(resume_with=None):
    """Inspect the real requests to the scripted local provider."""
    tui.start()
    tui.send("/decisions on")
    tui.wait_for("No active decisions")
    constraint = "Keep every export readable without network access."
    for prompt, number in [("create-item", 2), ("graph-fixture", 4), (constraint, 5)]:
        tui.send(prompt)
        tui.wait_for(f"Local response {number}")
    tui.send("/compact")
    tui.wait_for("Context compacted", 20)
    (thread,) = (tui.home / "decisions").iterdir()
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")
    tui.start("resume", thread.name)
    tui.wait_for("D06 + D07")
    tui.send("/decision")
    tui.wait_for("↑↓←→ Move")
    tui.choose("Explore project", "Next key decision")
    tui.wait_for("┏★ D03")
    tui.choose("Accept locally")
    tui.wait_for("D03 accepted locally")
    # D03 is the only key. Accepting it leaves it available for an edit.
    tui.choose("Explore project")
    tui.wait_for("‹ Explore project")
    assert "Next key decision" not in tui.screen()
    tui.key("Escape", "Escape")
    tui.wait_for("┏★ D03")
    tui.choose("Edit decision")
    tui.send("Preserve tag case")
    tui.wait_for("Downstream review · 3")
    assert len(tui.requests) == 5
    tui.key("Enter")
    assert tui.review_ready.wait(10)
    request = tui.requests[-1]
    assert request["input"][-1]["content"][0]["text"] == "Edit D03\nPreserve tag case"
    events = {
        item["name"]: json.loads(item["output"])
        for item in request["input"]
        if item.get("name") in ("decision_event", "decision_continuity")
    }
    assert events["decision_event"]["previous"] == "Lowercase tags"
    context = events["decision_continuity"]
    assert [r["id"] for r in context["before_review"]] == [4, 5, 6]
    assert [r["id"] for r in context["live_context"]] == [7, 1, 2]
    history = context if tui.portable else tui.projection(request)
    assert history["earlier_user_messages"][-1] == constraint
    tui.review_hold.set()
    tui.wait_for("Local response 7")
    board = Board(tui.home, thread.name)
    assert board.rows[4]["value"]["decision"] == "Prefix duplicate tags"
    assert board.rows[5]["retired"]
    assert board.rows[6]["value"]["depends_on"] == [4]
    assert all(board.rows[n]["revision"] == 1 for n in [1, 2, 7])
    assert Composer(board).work == (6, 7)
    assert list((tui.home / "decisions").iterdir()) == [thread]
    check_review_scope(thread, resume_with)
    print("PASS  compact, resume, edit a key decision in place and retain later work")


def check_review_scope(thread, resume_with):
    from harness import messages, turn
    from workspace import back_to_chat, focus_graph, graph

    names = {"decision_event", "decision_continuity"}
    # Even the second model request within the review still needs both entries.
    current = tui.requests[-1]["input"]
    assert names.issubset(item.get("name") for item in current)
    call = next(item["call_id"] for item in current if item.get("call_id"))

    def check(prompt):
        request = turn(prompt, "D07")
        items = request["input"]
        assert "Edit D03\nPreserve tag case" in messages(request, "user")
        assert sum(item.get("call_id") == call for item in items) == 2
        historical = {item.get("name") for item in items} & names
        if tui.portable:
            assert historical == names
        else:
            assert not historical
            assert "Lowercase tags" not in json.dumps(items)
            assert tui.projection(request)["work"] == ["D07"]

    focus_graph("End")
    back_to_chat()
    tui.wait_for("Next input · D07")
    check("Inspect the independent report.")
    if resume_with:
        tui.check_exit()
        tui.tmux("kill-session", "-t", "test")
        tui.switch_installation(resume_with)
        tui.start("resume", thread.name)
        graph()
        tui.wait_for("Working · D07")
        check("Finish the independent report.")
    tui.check_exit()


if __name__ == "__main__":
    if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        sys.path.insert(0, str(ROOT / "tests"))
        import terminal as tui

        resume_with = tui.resume_executable()
        tui.run(lambda: compact_resume_edit(resume_with))
    else:
        unittest.main()
