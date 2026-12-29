"""Model requests follow the graph with no terminal, running Codex or model."""

from contextlib import closing
from itertools import combinations
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "plugin"), str(ROOT / "dist/deps")]
import intent
import reviews
from board import Board
from compose import (
    Composer,
    choice_bytes,
    graph_index,
    intent_packet,
    packed,
    packet,
    projected_bytes,
)
from context_pages import ReleaseRef, Remainder, choice as render_choice, tool_bytes
from context_selector import DecisionIndex, select_context
from patch_paths import PathIndex, TurnPatches


def choice(text, *parents):
    return dict(
        decision=text, depends_on=list(parents), reason="Reason", impact="Effect"
    )


class Requests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home, self.thread = Path(tmp.name), str(uuid4())
        self.b = b = Board(self.home, self.thread)
        b.toggle(True)
        b.record(
            dict(
                decisions=[
                    choice("Split by window"),
                    choice("Assign folds", 1),
                    choice("Score each window", 2),
                    choice("Retain features"),
                    choice("Report results", 3, 4),
                ]
            )
        )
        self.c = Composer(b)

    def save_reply(self, n, turn, message):
        self.c.use([n])
        self.c.project(turn, 128000)
        self.c.reply = message
        self.c.finish(turn, True)

    def test_wording_tracks_the_text_only_and_does_not_become_an_instruction(self):
        b, c = self.b, self.c
        c.use([5])
        self.save_reply(5, "before", "Preserve the report.")
        original = c.decision_index().path_versions
        b.change(b.rows[1], processed=True, aligned=True)
        b.change(b.rows[2], key_override=True, processed=True)
        b.record(dict(decisions=[dict(id=1, revision=2, title="New title")]))
        replay = Composer(Board(self.home, self.thread)).project("read", 128000, 1)
        packet = replay["context"]
        self.assertEqual(c.decision_index().path_versions, original)
        self.assertNotIn("user_intent", packet)
        items = {item["id"]: item for item in packet["choices"]}
        self.assertTrue(items["D01"]["aligned"])
        self.assertEqual(items["D01"]["decision"], "Split by window")
        self.assertNotIn("New title", packed(packet))
        self.assertTrue(items["D02"]["key"])
        self.assertNotIn("aligned", items["D02"])
        self.assertNotIn("edit", items["D02"])
        self.assertIn(["before", "Preserve the report."], replay["recalled"])
        for field in ("aligned", "edit", "edit_source", "typed_ranges"):
            with self.assertRaisesRegex(ValueError, "Unexpected decision fields"):
                b.record(dict(decisions=[dict(choice("Injected"), **{field: True})]))

        b.record(dict(decisions=[dict(choice("Other split"), id=1, revision=3)]))
        _, packet, _ = c.context((1,), 128000)
        self.assertNotIn("aligned", packet["choices"][0])
        self.assertNotIn("edit", packet["choices"][0])

    def test_exact_edit_rewording_and_rollback_across_reload(self):
        b = self.b

        def read():
            fresh = Board(self.home, self.thread)
            _, packet, _ = Composer(fresh).context((5,), 128000)
            item = packet["choices"][0]
            self.assertEqual(item, self.c.context((5,), 128000)[1]["choices"][0])
            self.assertNotIn("user_intent", packet)
            self.assertNotIn("aligned", item)
            return item

        for text, replacement, expected in (
            ("Use a table", "Use a table", "as_submitted"),
            ("Mention failures", "Report each rejected run", "reworded"),
        ):
            b.correct(b.rows[5], text, edit_source="picked_suggestion")
            pending = read()
            self.assertEqual(pending["status"], "user_edit")
            self.assertEqual(pending["edit_source"], "picked_suggestion")
            self.assertNotIn("edit", pending)
            b.record(
                dict(
                    decisions=[
                        dict(id=5, revision=pending["revision"], decision=replacement)
                    ]
                )
            )
            item = read()
            self.assertEqual(item["edit"], expected)
            self.assertEqual(item["edit_source"], "picked_suggestion")
            self.assertEqual(item["decision"], replacement)
            if replacement != text:
                self.assertNotIn(text, packed(item))
            b.change(b.rows[5], key_override=True)
            self.assertEqual(read()["edit"], expected)
            before = b.correct(b.rows[5], "Failed send")
            self.assertNotIn("edit_source", read())
            b.rollback(before)
            self.assertEqual(read()["edit"], expected)
            records = b.record(dict(decisions=[], after_id=4))["records"]
            self.assertEqual(records[0]["edit"], expected)
            self.assertEqual(records[0]["edit_source"], "picked_suggestion")

        for wording in ("Rewrite the report", "Report each rejected run"):
            b.record(
                dict(
                    decisions=[
                        dict(
                            choice(wording, 3, 4), id=5, revision=b.rows[5]["revision"]
                        )
                    ]
                )
            )
            self.assertNotIn("edit", read())
            self.assertNotIn("edit_source", read())

    def test_repeating_the_replaced_choice_leaves_the_entire_batch_pending(self):
        self.save_reply(5, "old", "Window split accuracy")
        b = self.b
        submitted = "Hold out each person as a group"
        b.correct(b.rows[1], submitted, edit_source="picked_suggestion")
        b.change(b.rows[1], key_override=True)
        b.rollback(b.correct(b.rows[1], "Undelivered edit"))
        before = Board(self.home, self.thread)
        source = dict(id=1, revision=b.rows[1]["revision"])
        keep = [
            dict(id=n, revision=b.rows[n]["revision"], review="keep") for n in (2, 3, 5)
        ]
        quote = "Keep fold counts in the report."
        for copy in ("Split by window", "「“Split by window.”」。"):
            with self.assertRaisesRegex(ValueError, "D01 repeats the choice"):
                b.record(
                    dict(
                        decisions=[
                            *keep,
                            choice("New plot"),
                            dict(**source, decision=copy),
                        ],
                        intents=[dict(quote=quote, nodes=[5])],
                    ),
                    turn="edit",
                    texts=(quote,),
                )
            b = Board(self.home, self.thread)
            self.assertEqual((b.seq, b.rows), (before.seq, before.rows))
            self.assertFalse(b.intents)
            self.assertEqual(b.rows[1]["correction"], submitted)
            self.assertTrue(all(b.rows[n]["needs_review"] for n in (2, 3, 5)))

        b.record(dict(decisions=[dict(**source, decision="Split by person"), *keep]))
        replay = Composer(Board(self.home, self.thread)).project("read", 128000, 1)
        self.assertEqual(replay["omit"], ["old"])
        self.assertFalse(replay["recalled"])
        item = next(d for d in replay["context"]["choices"] if d["id"] == "D01")
        self.assertEqual(item["decision"], "Split by person")
        self.assertEqual(item["edit"], "reworded")
        self.assertEqual(item["edit_source"], "picked_suggestion")

    def test_a_replaced_choice_stays_replaced_after_the_review(self):
        b = self.b
        b.correct(b.rows[1], "Split by person")
        review = (1, b.rows[1]["review_span"][0])
        ack = dict(id=1, revision=2, decision="Split by person")
        old = dict(choice("Split by window"), id=1, revision=3)
        with self.assertRaisesRegex(ValueError, "D01 repeats"):
            b.record(dict(decisions=[ack, old]), review=review, turn="edit")
        b.record(dict(decisions=[ack]), review=review, turn="edit")
        b = Board(self.home, self.thread)
        with self.assertRaisesRegex(ValueError, "D01 repeats"):
            b.record(dict(decisions=[old]), review=review, turn="edit")
        self.assertEqual(b.rows[1]["edit"], "as_submitted")
        with self.assertRaisesRegex(ValueError, "restore_quote"):
            b.record(dict(decisions=[old]), turn="later")
        text = "For D01, go back to the window split."
        b.record(
            dict(decisions=[dict(old, restore_quote=text)]),
            turn="later",
            restore_texts=(text,),
        )
        self.assertEqual(b.rows[1]["value"]["decision"], "Split by window")
        self.assertNotIn("edit", b.rows[1])
        self.assertNotIn("restore_quote", packed(b.rows))
        self.assertNotIn(text, packed(b.rows))
        self.assertFalse(b.intents)

    def test_closed_review_protects_the_entire_batch_on_a_later_goal(self):
        b = self.b
        b.correct(b.rows[1], "Hold out each person")
        b.record(
            dict(
                decisions=[
                    dict(id=1, revision=2, decision="Use one fold per person"),
                    *(dict(id=n, revision=2, review="keep") for n in (2, 3, 5)),
                ]
            )
        )
        self.assertFalse(b.reviews.pending(1))
        b.change(b.rows[1], key_override=True)
        b = Board(self.home, self.thread)
        original = b.seq, b.rows
        stale = dict(choice("「Split by window。」"), id=1, revision=4)
        rule = "Always include the sample count."
        for extra in ({}, dict(restore_quote="Use the original policy.")):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                b.record(
                    dict(
                        decisions=[choice("New report", 1), dict(stale, **extra)],
                        intents=[dict(quote=rule, nodes=[5])],
                    ),
                    turn="goal",
                    texts=(rule,),
                )
            b = Board(self.home, self.thread)
            self.assertEqual((b.seq, b.rows), original)
            self.assertFalse(b.intents)
        # Another card with its own inputs is free to choose that text.
        b.record(dict(decisions=[dict(choice("Split by window"), id=4, revision=1)]))
        self.assertEqual(b.rows[4]["value"]["decision"], "Split by window")

    def test_restore_quote_is_local_to_one_revision_and_needs_new_words(self):
        b = self.b
        old = "Report results"
        new = "Report only paired results"
        b.correct(b.rows[5], new)
        b.record(dict(decisions=[dict(id=5, revision=2, decision=new)]))
        update = dict(choice(old, 3, 4), id=5, revision=3)
        prompt = f"Please restore {old}."
        for quote, delivered in (
            (old, prompt),
            ("results", prompt),
            (new, new),
            (f"“{old}。” / {new}", f"“{old}。” / {new}"),
            ("...", "..."),
            (prompt, "Go ahead."),
            ("x" * 241, "x" * 241),
            (None, prompt),
        ):
            with self.subTest(quote=quote), self.assertRaises(ValueError):
                b.record(
                    dict(decisions=[dict(update, restore_quote=quote)]),
                    turn="chat",
                    restore_texts=(delivered,),
                )
        for invalid in (
            choice(old),
            dict(id=5, revision=3, title="Restore"),
            dict(id=5, revision=3, decision=old),
            dict(update, decision="New wording"),
        ):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(
                ValueError, "restore_quote"
            ):
                b.record(
                    dict(decisions=[dict(invalid, restore_quote=prompt)]),
                    turn="chat",
                    restore_texts=(prompt,),
                )
        self.assertEqual(b.rows[5]["revision"], 3)
        result = b.record(
            dict(decisions=[dict(update, restore_quote=prompt)]),
            turn="chat",
            restore_texts=(prompt,),
        )
        self.assertNotIn("reviews", result)
        self.assertEqual(b.rows[5]["value"]["decision"], old)
        # Restoring the original even on a leaf displaces the intermediate
        # wording. A future goal must respect the new direction too.
        b = Board(self.home, self.thread)
        replay = dict(decisions=[dict(update, revision=4, decision=new)])
        with self.assertRaisesRegex(ValueError, "D05 repeats"):
            b.record(replay, turn="goal")
        b.clear(b.seq)
        b.undo_clear()
        with self.assertRaisesRegex(ValueError, "D05 repeats"):
            b.record(replay, turn="goal")
        self.assertEqual(b.rows[5]["revision"], 4)
        b.record(
            dict(decisions=[dict(update, revision=4, decision="Report by task")]),
            turn="chat",
        )
        b.record(dict(decisions=[dict(update, revision=5)]), turn="chat")
        self.assertEqual(b.rows[5]["value"]["decision"], old)

    def test_only_changed_receipts_are_read_on_competing_writes(self):
        b = self.b
        b.correct(b.rows[5], "Report paired results")
        stale = dict(id=5, revision=2, decision="Report results")
        with patch("reviews._opening_rows", wraps=reviews._opening_rows) as read:
            for _ in range(2):
                with self.assertRaisesRegex(ValueError, "D05 repeats"):
                    b.record(dict(decisions=[stale]))
            self.assertEqual(read.call_count, 1)
            b.record(dict(decisions=[dict(stale, decision="Report paired results")]))
            self.assertEqual(read.call_count, 1)
            before = b.correct(b.rows[5], "Another draft")
            with self.assertRaisesRegex(ValueError, "D05 repeats"):
                b.record(dict(decisions=[dict(stale, revision=4)]))
            self.assertEqual(read.call_count, 2)
            b.rollback(before)
            # The draft no longer counts. Its preceding choice is allowed.
            b.record(dict(decisions=[dict(choice("Other report"), id=5, revision=5)]))
            b.record(
                dict(
                    decisions=[dict(choice("Report paired results"), id=5, revision=6)]
                )
            )
            self.assertEqual(b.rows[5]["value"]["decision"], "Report paired results")
            with self.assertRaisesRegex(ValueError, "D05 repeats"):
                b.record(
                    dict(decisions=[dict(choice("Report results"), id=5, revision=7)])
                )

    def test_only_committed_graph_edits_change_the_record_of_replaced_choices(self):
        b = self.b

        def edit(text):
            b.correct(b.rows[1], text)
            b.record(
                dict(
                    decisions=[
                        dict(id=1, revision=b.rows[1]["revision"], decision=text)
                    ]
                )
            )

        def write(text):
            b.record(
                dict(
                    decisions=[dict(choice(text), id=1, revision=b.rows[1]["revision"])]
                ),
                turn="later",
            )

        edit("Split by person")
        b.rollback(b.correct(b.rows[1], "Unsent draft"))
        edit("Split by cohort")
        write("Split by site")
        b = Board(self.home, self.thread)
        for earlier in ("Split by window", "Split by person"):
            with self.assertRaisesRegex(ValueError, "D01 repeats"):
                write(earlier)
        # The user can choose the original text directly. A later chat-only
        # rewrite does not count as another user edit of that text.
        edit("Split by window")
        with self.assertRaisesRegex(ValueError, "D01 repeats"):
            write("Split by site")
        write("Split by recording session")
        write("Split by window")
        self.assertEqual(b.rows[1]["value"]["decision"], "Split by window")

    def test_user_can_choose_the_old_text_and_technical_changes_still_count(self):
        b = self.b
        for original, submission, answer in (
            ("Split by window", "「Split by window。」", "Split by window"),
            ("Use CPU", "Use lowercase", "Use cpu"),
            ("Run in ./", "Use this directory", "Run in ./."),
            ("Keep both files", "Keep one file", "Keep  both files"),
        ):
            if b.rows[1]["value"]["decision"] != original:
                update = dict(choice(original), id=1, revision=b.rows[1]["revision"])
                b.record(dict(decisions=[update]))
            b.correct(b.rows[1], submission)
            ack = dict(id=1, revision=b.rows[1]["revision"], decision=answer)
            b.record(dict(decisions=[ack]))
            self.assertEqual(b.rows[1]["value"]["decision"], answer)
        b.correct(b.rows[1], "Group by person")
        b.correct(b.rows[1], "Keep  both files")
        ack = dict(id=1, revision=b.rows[1]["revision"], decision="Keep  both files")
        with patch("reviews.receipt_root", side_effect=AssertionError("unexpected read")):
            b.record(dict(decisions=[ack]))
        self.assertEqual(b.rows[1]["edit"], "as_submitted")

    def test_earlier_adapters_need_a_verified_pair_not_a_processed_flag(self):
        b = self.b
        # Old maps have no edit annotation. Read just the adjacent revisions
        # of each decision, including revisions interleaved with other cards.
        b.correct(b.rows[5], "By cohort")
        b.record(dict(decisions=[dict(id=5, revision=2, decision="Group by cohort")]))
        b.record(dict(decisions=[dict(id=5, revision=3, title="Cohorts")]))
        with b.write() as db:
            for seq, payload in db.execute(
                "SELECT seq,payload FROM events WHERE id=5"
            ).fetchall():
                row = json.loads(payload)
                row.pop("edit", None)
                db.execute(
                    "UPDATE events SET payload=? WHERE seq=?", (packed(row), seq)
                )
        legacy = Board(self.home, self.thread)
        self.assertEqual(legacy.rows[5]["edit"], "reworded")
        self.assertEqual(legacy.rows[5]["revision"], 4)
        self.assertEqual(legacy.seq, b.seq)
        with closing(sqlite3.connect(b.db)) as db:
            self.assertFalse(
                any(
                    "edit" in json.loads(p)
                    for (p,) in db.execute("SELECT payload FROM events")
                )
            )
        # A revision gap breaks the chain. Do not infer agreement or an edit.
        with b.write() as db:
            db.execute(
                "DELETE FROM events WHERE id=5 AND seq=(SELECT MIN(seq) FROM events WHERE id=5)"
            )
        self.assertNotIn("edit", Board(self.home, self.thread).rows[5])

    def test_earlier_wording_is_labeled_only_on_the_history_page(self):
        b = self.b
        b.correct(b.rows[1], "Use participants")
        b.record(dict(decisions=[dict(id=1, revision=2, decision="Split by person")]))
        b.correct(b.rows[1], "Split by site")
        fresh = Board(self.home, self.thread)
        self.assertEqual(fresh.review_before(1)[0]["edit"], "reworded")
        self.assertEqual(fresh.review_change(1)["edit"], "reworded")
        self.assertEqual(fresh.review_change(1)["previous_decision"], "Split by person")
        self.assertNotIn("edit", fresh.rows[1])

    def test_page_annotations_follow_bodies_and_never_disclose_pending_text(self):
        b, c = self.b, self.c
        b.correct(b.rows[5], "Use totals")
        b.record(dict(decisions=[dict(id=5, revision=2, decision="Use totals")]))
        b.change(b.rows[3], processed=True, aligned=True)
        b.correct(b.rows[1], "Replace split")
        c.use([5])
        packet = c.project("recheck", 8192)["context"]
        for item in packet["choices"]:
            self.assertNotIn("aligned", item)
            self.assertNotIn("edit", item)
        self.assertNotIn("Use totals", packed(packet))
        evidence = {
            row["id"]: row
            for page in self.pages(packet, "review_cursor")
            for row in page.get("pending", ())
        }
        self.assertEqual(evidence["D05"]["previous_decision"], "Use totals")
        self.assertEqual(evidence["D05"]["edit"], "as_submitted")
        self.assertTrue(evidence["D03"]["aligned"])
        c.finish("recheck", True)

        for n in (2, 3, 5):
            b.record(
                dict(
                    decisions=[
                        dict(id=n, revision=b.rows[n]["revision"], review="keep")
                    ]
                )
            )
        b.record(dict(decisions=[dict(id=1, revision=2, decision="Replace split")]))
        b.record(
            dict(
                decisions=[
                    choice("Appendix " + str(i) + "…" * 220, 5 if i == 0 else 5 + i)
                    for i in range(12)
                ]
            )
        )
        c.use([17])
        packet = c.project("small", 8192)["context"]
        self.assertLessEqual(projected_bytes(packet), 1024)
        self.assertNotIn("Use totals", packed(packet))
        loaded = {
            row["id"]: row
            for page in self.pages(packet)
            for row in page.get("choices", ())
        }
        self.assertEqual(loaded["D05"]["edit"], "as_submitted")
        self.assertTrue(loaded["D03"]["aligned"])
        self.assertEqual(loaded["D01"]["edit"], "as_submitted")

    def test_preview_and_request_share_sizes_but_never_choices(self):
        c, b = self.c, self.b
        _, first, _ = c.context((3,), 128000)
        first["choices"][0]["depends_on"].clear()
        with patch("compose.projected_bytes", wraps=projected_bytes) as price:
            c.use([5])
            packet = c.project("both", 128000)["context"]
        measured = [
            value["id"]
            for call in price.call_args_list
            if isinstance(value := call.args[0], dict) and "decision" in value
        ]
        self.assertCountEqual(measured, ["D04", "D05"])
        self.assertEqual(packet["choices"][1]["depends_on"], ["D02"])
        for item in packet["choices"]:
            self.assertEqual(c.choice_sizes[int(item["id"][1:])], projected_bytes(item))
        c.finish("both", True)

        # Key marks change the rendered size without changing reply attribution.
        b.change(b.rows[2], key_override=True)
        for window in (8192, 128000):
            self.assertEqual(c.context((5,), window), Composer(b).context((5,), window))
        b.correct(b.rows[1], "Use the <person> key. 校验分组。")
        for work in ((1,), (3,), (3, 4), (5,)):
            self.assertEqual(c.context(work, 8192), Composer(b).context(work, 8192))
        self.assertFalse(c.choice_sizes.keys() & {1, 2, 3, 5})
        with patch("compose.projected_bytes", wraps=projected_bytes) as price:
            _, current, _ = c.context((5,), 8192)
        self.assertFalse(
            any(
                isinstance(item := call.args[0], dict)
                and item.get("status") == "needs_review"
                for call in price.call_args_list
            )
        )
        marker = next(x for x in current["choices"] if x.get("review_from") == "D01")
        n = int(marker["id"][1:])
        without = dict(marker)
        del without["review_from"]
        for item in (without, dict(marker, previous_decision="Old text"), marker):
            self.assertEqual(
                choice_bytes(n, item, c.choice_sizes), projected_bytes(item)
            )
        b.change(b.rows[n], key_override=True)
        self.assertEqual(c.context((5,), 8192), Composer(b).context((5,), 8192))

    def test_promoting_a_distant_key_reuses_the_cost_of_visible_choices(self):
        parents = {n: (n - 1,) if n > 1 else () for n in range(1, 21)}
        index = DecisionIndex(parents, {})
        plan = select_context(index, (20,))
        rows = {
            n: dict(
                id=n,
                revision=1,
                value=dict(
                    choice("Hold out people" if n == 2 else "x" * 160, *parents[n]),
                    key=n == 2,
                ),
            )
            for n in plan.order
        }
        with patch("compose.projected_bytes", wraps=projected_bytes) as price:
            data, _ = packet(rows, (20,), {}, 8192, plan, index=index)
        visible = data["choices"]
        self.assertGreater(data["omitted_count"], 0)
        self.assertEqual(visible[0]["id"], "D20")
        self.assertEqual(visible[-1]["decision"], "Hold out people")
        for item in visible:
            self.assertEqual(
                sum(call.args[0] is item for call in price.call_args_list), 1
            )

    def test_distant_keys_only_build_fresh_payloads_when_they_fit(self):
        parents = {n: (n - 1,) if n > 1 else () for n in range(1, 81)}
        index = DecisionIndex(parents, {})
        plan = select_context(index, (80,))
        rows = {
            n: dict(
                id=n,
                revision=1,
                value=dict(choice("x" * 160, *parents[n]), key=n <= 40),
            )
            for n in plan.order
        }
        sizes = {}
        expected = packet(rows, (80,), {}, 8192, plan, index=index, sizes=sizes)
        with patch("compose.choice", wraps=render_choice) as build:
            actual = packet(rows, (80,), {}, 8192, plan, index=index, sizes=sizes)
        self.assertEqual(actual, expected)
        self.assertIsNot(actual[0]["choices"][0], expected[0]["choices"][0])
        promoted = {
            int(item["id"][1:]) for item in actual[0]["choices"] if item.get("key")
        }
        self.assertTrue(promoted)
        self.assertGreater(len(sizes), len(actual[0]["choices"]))
        self.assertCountEqual(
            [call.args[0] for call in build.call_args_list if call.args[0] <= 40],
            promoted,
        )

    def test_losing_a_settled_reports_input_invalidates_only_its_old_reply(self):
        b = self.b
        change = b.record(
            dict(decisions=[dict(choice("Hold out people"), id=1, revision=1)]),
            turn="edit",
        )
        review = 1, change["reviews"][0]["review_id"]
        b.record(
            dict(decisions=[dict(id=5, revision=2, review="keep")]),
            turn="keep",
            review=review,
        )
        self.save_reply(4, "features", "All 561 features")
        self.save_reply(5, "report", "Report the results per window")
        initial = Composer(Board(self.home, self.thread)).project("read", 128000, 1)
        self.assertIn(["report", "Report the results per window"], initial["recalled"])
        b.record(
            dict(decisions=[dict(id=3, revision=2, review="retire")]),
            turn="retire",
            review=review,
        )
        current = Composer(Board(self.home, self.thread)).project("read", 128000, 1)
        self.assertEqual(current["context"]["work"], ["D05"])
        self.assertEqual(
            current["context"]["choices"][0],
            dict(id="D05", revision=4, status="needs_review"),
        )
        self.assertEqual(current["omit"], ["report"])
        self.assertEqual(current["recalled"], [["features", "All 561 features"]])
        self.assertNotIn("Report the results", packed(current))
        b.record(
            dict(decisions=[dict(id=5, revision=4, review="keep", depends_on=[1, 4])]),
            review=review,
            turn="repair",
        )
        final = Composer(Board(self.home, self.thread)).project("read", 128000, 1)
        self.assertEqual(final["omit"], ["report"])
        self.assertEqual(final["recalled"], current["recalled"])
        self.assertEqual(final["context"]["choices"][0]["decision"], "Report results")

    def test_keep_a_choice_without_resurrecting_its_prior_explanation(self):
        self.save_reply(3, "old", "Window-level random folds")
        self.save_reply(4, "features", "All 561 features")
        self.c.use([5])
        self.b.correct(self.b.rows[1], "Split by person")
        self.b.record(
            dict(
                decisions=[
                    dict(id=1, revision=2, decision="Split by person"),
                    *(dict(id=n, revision=2, review="keep") for n in (2, 3, 5)),
                ]
            )
        )
        c = Composer(Board(self.home, self.thread))
        data = c.project("next", 128000, 1)
        self.assertEqual(data["context"]["work"], ["D05"])
        self.assertEqual(data["omit"], ["old"])
        self.assertEqual(data["recalled"], [["features", "All 561 features"]])
        self.assertNotIn("Window-level", packed(data))
        self.assertIn("Score each window", packed(data))
        self.assertIn("Split by person", packed(data))
        self.assertEqual(self.b.rows[3]["value"]["decision"], "Score each window")
        order = data["context"]["dependency_groups"]
        for n, row in self.b.rows.items():
            for parent in row["value"]["depends_on"]:
                self.assertLess(
                    order.index([f"D{parent:02}"]), order.index([f"D{n:02}"])
                )

    def test_feedback_group_and_join_share_each_scope_once(self):
        index = DecisionIndex(
            parents={"A": ("B",), "B": ("A", "C"), "C": (), "R": ("A", "C")},
            versions={},
            intents={"A": (3,), "C": (3, 4)},
            project_intents=(2,),
        )
        plan = select_context(index, ("R", "B"))
        self.assertEqual([set(g) for g in plan.groups], [{"C"}, {"A", "B"}, {"R"}])
        self.assertEqual(plan.intents, (2, 3, 4))
        self.assertEqual(plan.order[:2], ("R", "B"))

    def test_replacing_scoped_intent_rebuilds_only_affected_paths(self):
        b, c = self.b, self.c

        def update(quote, **fields):
            b.record(
                dict(decisions=[], intents=[dict(quote=quote, nodes=[1], **fields)]),
                texts=(quote,),
                turn="capture",
            )

        update("Never split a recording.")
        self.save_reply(3, "old", "Prior scoring response")
        self.save_reply(4, "stable", "Independent features")
        c.use([5])
        old = c.project("same", 128000, 1)
        self.assertEqual(len(old["recalled"]), 2)
        seq = b.seq
        update("Never split a person.", id=1, revision=1)
        self.assertEqual(seq, b.seq)
        current = c.project("same", 128000, 1)
        self.assertNotIn("recording", packed(current))
        self.assertEqual(current["context"]["user_intent"][0]["revision"], 2)
        self.assertEqual(current["omit"], ["old"])
        self.assertIn("Independent features", packed(current))
        c.use([4])
        self.assertNotIn("user_intent", c.project("other", 128000)["context"])

    def test_split_preserves_other_branch_recall_and_invalidates_the_join(self):
        b = self.b

        def save(quote, nodes, **ref):
            b.record(
                dict(decisions=[], intents=[dict(quote=quote, nodes=nodes, **ref)]),
                texts=(quote,),
                turn="source",
            )

        save("Compare all recordings.", [1, 4])
        self.save_reply(3, "old", "Combined scoring")
        self.save_reply(4, "steady", "Feature diagnostics")
        self.save_reply(5, "merged", "Previous report")
        self.c.use([5])
        self.c.project("same", 128000, 1)
        save("Compare only held-out participants.", [1], id=1, revision=1)
        for c in (self.c, Composer(Board(self.home, self.thread))):
            plan = c.project("same", 128000, 1)
            self.assertEqual(set(plan["omit"]), {"old", "merged"})
            self.assertEqual(plan["recalled"], [["steady", "Feature diagnostics"]])
            records = plan["context"]["user_intent"]
            self.assertEqual(
                {r["quote"]: r["nodes"] for r in records},
                {
                    "Compare all recordings.": ["D04"],
                    "Compare only held-out participants.": ["D01"],
                },
            )
            self.assertEqual(c.intent_refs([4]), (1,))
            self.assertEqual(c.intent_refs([3]), (2,))

    def test_releasing_a_rule_cannot_recall_answers_from_before_it_existed(self):
        b, c = self.b, self.c
        self.save_reply(3, "early", "341 windows excluded")
        self.save_reply(5, "summary", "Old combined report")
        quote = "Exclude windows shorter than five seconds."
        b.record(
            dict(decisions=[], intents=[dict(quote=quote, nodes=[1, 4])]),
            turn="require",
            texts=(quote,),
        )
        self.save_reply(3, "short", "Validation under the cutoff")
        self.save_reply(4, "stable", "Feature audit under the cutoff")
        c.use([5])
        under_rule = c.decision_index().path_versions
        b.record(
            dict(
                decisions=[],
                intents=[
                    dict(
                        id=1,
                        revision=1,
                        retire=True,
                        release_quote="Drop the validation cutoff.",
                        nodes=[1],
                    )
                ],
            ),
            turn="release",
            texts=("Drop the validation cutoff.",),
        )
        self.assertEqual(c.decision_index().path_versions[4], under_rule[4])
        self.save_reply(3, "fresh", "New validation counts")
        c.use([5])
        for instance in (c, Composer(Board(self.home, self.thread))):
            plan = instance.project("combined", 128000, 1)
            self.assertEqual(set(plan["omit"]), {"early", "summary", "short"})
            self.assertEqual({t for t, _ in plan["recalled"]}, {"fresh", "stable"})
            self.assertEqual(plan["context"]["user_intent"][0]["nodes"], ["D04"])
            self.assertNotIn("341", packed(plan))

        child_id = str(uuid4())
        b.copy_to(child_id, excluded=("release", "fresh"))
        child = Composer(Board(self.home, child_id))
        self.assertEqual(child.decision_index().path_versions, under_rule)
        recalled = child.project("combined", 128000, 1)["recalled"]
        self.assertEqual({t for t, _ in recalled}, {"short", "stable"})
        self.assertNotEqual(c.decision_index().path_versions, under_rule)

    def test_project_releases_have_distinct_versions_and_rewind_in_order(self):
        b, c = self.b, self.c
        original = c.decision_index().path_versions
        quote = "Use a three-day window."
        stages = [original]
        for number in (1, 2):
            b.record(
                dict(decisions=[], intents=[dict(quote=quote, project=True)]),
                turn=f"require-{number}",
                texts=(quote,),
            )
            stages.append(c.decision_index().path_versions)
            b.record(
                dict(
                    decisions=[],
                    intents=[
                        dict(
                            id=number,
                            revision=1,
                            retire=True,
                            release_quote="Drop that window.",
                        )
                    ],
                ),
                turn=f"release-{number}",
                texts=("Drop that window.",),
            )
            stages.append(c.decision_index().path_versions)
        for n in b.rows:
            self.assertEqual(len({versions[n] for versions in stages}), 5)
        b.clear(b.seq)
        self.assertFalse(c.decision_index().path_versions)
        b.undo_clear()
        self.assertEqual(c.decision_index().path_versions, stages[-1])
        for turn in ("release-2", "require-2", "release-1", "require-1"):
            b.revert_turns({turn})
            stages.pop()
            self.assertEqual(c.decision_index().path_versions, stages[-1])

    def test_every_subset_of_a_shared_quote_including_a_cycle(self):
        # D01..D05 form the fork and join above. D06 and D07 feed back
        # into each other and D08 joins their result to D05.
        rows = dict(self.b.rows)
        for n, parents in [(6, [7]), (7, [6]), (8, [5, 7])]:
            rows[n] = dict(id=n, value=choice(f"Step {n}", *parents))
        inputs = {
            1: {1},
            2: {1, 2},
            3: {1, 2, 3},
            4: {4},
            5: {1, 2, 3, 4, 5},
            6: {6, 7},
            7: {6, 7},
            8: set(rows),
        }
        with closing(sqlite3.connect(":memory:")) as db:

            def save(item):
                intent.save(
                    db,
                    0,
                    rows,
                    [item],
                    turn="test",
                    texts=("Original", "Updated", "Withdraw."),
                )
                rules, _, versions = intent.read(db, 0, rows)
                return graph_index(
                    rows, rules, versions, releases=intent.ReleaseIndex().read(db, 0)
                ).path_versions

            initial = graph_index(rows, {}).path_versions
            before = save(dict(quote="Original", nodes=sorted(rows)))
            for size in range(1, 9):
                for targets in combinations(sorted(rows), size):
                    expected = {
                        n for n, deps in inputs.items() if not deps.isdisjoint(targets)
                    }
                    for action in (
                        dict(quote="Updated"),
                        dict(retire=True, release_quote="Withdraw."),
                    ):
                        with self.subTest(targets=targets, action=action):
                            db.execute("SAVEPOINT original")
                            after = save(
                                dict(id=1, revision=1, nodes=list(targets), **action)
                            )
                            db.execute("ROLLBACK TO original")
                            db.execute("RELEASE original")
                            self.assertEqual(
                                {n for n in rows if before[n] != after[n]}, expected
                            )
                            for n in expected:
                                self.assertNotEqual(after[n], initial[n])

    def test_late_change_does_not_relabel_an_inflight_response(self):
        b, c = self.b, self.c
        c.use([3])
        c.project("inflight", 128000)
        quote = "Split by person."
        b.record(
            dict(decisions=[], intents=[dict(quote=quote, nodes=[1])]),
            turn="edit",
            texts=(quote,),
        )
        c.reply = "Still splitting by window."
        c.finish("inflight", True)
        current = c.project("after", 128000, 1)
        self.assertEqual(current["omit"], ["inflight"])
        self.assertFalse(current["recalled"])
        self.assertIn(quote, packed(current))

    def test_browsing_metadata_cannot_change_projection_versions(self):
        rows = self.b.rows
        first = graph_index(rows, {}).path_versions
        self.b.change(rows[1], key_override=True, aligned=True)
        self.b.record(dict(decisions=[dict(id=2, revision=1, links=[4])]))
        self.assertEqual(graph_index(self.b.rows, {}).path_versions, first)

    def retire_path(self, *work):
        b, c = self.b, self.c
        c.use(work)
        b.correct(b.rows[1], "Use participant folds")
        c.start("repair", (1,), repair=True)
        c.project("repair", 128000)
        b.record(
            dict(
                decisions=[
                    dict(id=1, revision=2, decision="Use participant folds"),
                    dict(id=2, revision=2, review="retire"),
                    dict(id=3, revision=2, review="retire"),
                    dict(id=5, revision=2, depends_on=[1, 4]),
                    dict(id=5, revision=3, review="keep"),
                ]
            )
        )

    def test_a_retired_tip_returns_to_the_first_live_prerequisite(self):
        self.retire_path(3)
        c = self.c
        c.finish("repair", True)
        self.assertEqual(c.work, (1,))
        restored = Composer(Board(self.home, self.thread))
        self.assertEqual(restored.work, (1,))
        self.assertEqual(restored.project("resume", 128000)["context"]["work"], ["D01"])
        restored.use([5])
        self.assertEqual(
            {
                row["id"]
                for row in restored.project("new", 128000)["context"]["choices"]
            },
            {"D01", "D04", "D05"},
        )

    def follow_from(self, c, node):
        self.assertEqual(c.work, (node,))
        self.assertEqual(c.project("next", 128000)["context"]["work"], [f"D{node:02}"])
        before = c.board.rows.copy()
        result = c.board.record(
            dict(decisions=[choice("Next evaluation", node)]), origins=c.focus
        )
        c.changed(before, result["saved"])
        c.finish("next", True)
        self.assertEqual(c.work, (6,))
        self.assertEqual(Composer(Board(self.home, self.thread)).work, (6,))

    def test_interrupted_review_reconnects_without_indexing_the_reply(self):
        self.retire_path(3)
        self.c.reply = "Unfinished review"
        self.c.finish("repair", False)
        self.assertFalse(self.c.history(1).replies)
        self.follow_from(self.c, 1)

    def test_restart_between_review_write_and_finish_can_still_follow(self):
        self.retire_path(3)
        self.follow_from(Composer(Board(self.home, self.thread)), 1)

    def test_interrupted_review_preserves_parallel_work(self):
        self.retire_path(3, 4)
        self.c.finish("repair", False)
        self.follow_from(self.c, 4)

    def test_reconnect_respects_a_concurrent_selection(self):
        self.retire_path(3)
        Composer(Board(self.home, self.thread)).use([4])
        self.c.finish("repair", False)
        self.follow_from(self.c, 4)

    def split_review(self, *work):
        b, c = self.b, self.c
        b.record(
            dict(
                decisions=[
                    choice("Keep group labels", 1),
                    choice("Publish scores", 6),
                ]
            )
        )
        c.use(work)
        b.correct(b.rows[1], "Use participant folds")
        c.start("edit", (1,), repair=True)
        b.record(
            dict(
                decisions=[
                    dict(id=1, revision=2, decision="Use participant folds"),
                    dict(id=2, revision=2, review="keep"),
                    dict(id=3, revision=2, review="retire"),
                    dict(id=5, revision=2, review="retire"),
                ]
            )
        )

    def continue_review(self, c, *, keep=True):
        c.start("review", (1,), repair=True)
        c.board.record(
            dict(
                decisions=[
                    dict(id=6, revision=2, review="keep" if keep else "retire"),
                    dict(id=7, revision=2, review="retire"),
                ]
            )
        )
        c.finish("review", True)
        self.assertEqual(c.work, Composer(Board(self.home, self.thread)).work)

    def test_partial_review_restart_preserves_each_original_branch(self):
        self.split_review(3, 7)
        self.c.finish("edit", False)
        self.assertEqual(self.c.work, (7,))
        c = Composer(Board(self.home, self.thread))
        self.continue_review(c)
        self.assertEqual(c.work, (2, 6))
        result = c.project("ordinary", 128000)["context"]
        self.assertEqual(result["work"], ["D02", "D06"])
        self.assertEqual(
            {choice["id"] for choice in result["choices"]}, {"D01", "D02", "D06"}
        )

    def test_next_request_reconnects_both_tips_before_an_interruption(self):
        self.split_review(3, 7)
        self.c.finish("edit", True)
        c = Composer(Board(self.home, self.thread))
        first = c.project("goal", 128000)["context"]
        self.assertEqual(first["work"], ["D07"])
        self.assertIn("review_cursor", first)
        c.board.record(
            dict(
                decisions=[
                    dict(id=6, revision=2, review="keep"),
                    dict(id=7, revision=2, review="retire"),
                ]
            )
        )
        next_request = c.project("goal", 128000)
        self.assertEqual(next_request["context"]["work"], ["D02", "D06"])
        self.assertNotIn("review_cursor", next_request["context"])
        self.assertEqual(c.focus, c.work)
        self.assertEqual(c.work, Composer(Board(self.home, self.thread)).work)
        self.assertFalse(c.native_pages)
        with patch.object(c.board, "write", side_effect=AssertionError):
            self.assertIs(c.project("goal", 128000), next_request)
        before = c.board.rows.copy()
        saved = c.board.record(
            dict(decisions=[choice("Summarize", 2)]), origins=c.focus
        )
        c.changed(before, saved["saved"])
        self.assertEqual(c.board.rows[8]["derived_from"], [2, 6])
        c.finish("goal", False)
        reopened = Composer(Board(self.home, self.thread))
        self.assertEqual(reopened.work, (2, 6))
        self.assertFalse(reopened.history(0).replies)

    def test_each_request_uses_only_the_surviving_tips(self):
        c, b = self.c, self.b
        c.use([3, 4])
        c.project("goal", 128000)
        b.correct(b.rows[1], "Split by person")
        b.record(
            dict(
                decisions=[
                    dict(id=1, revision=2, decision="Split by person"),
                    dict(id=3, revision=2, review="retire"),
                    dict(id=5, revision=2, review="retire"),
                ]
            )
        )
        self.assertEqual(c.project("goal", 128000)["context"]["work"], ["D04"])
        before = b.rows.copy()
        created = b.record(
            dict(decisions=[choice("Feature diagnostics", 4)]), origins=c.focus
        )
        c.changed(before, created["saved"])
        self.assertEqual(b.rows[6]["derived_from"], [4])
        self.assertEqual(Composer(b).work, (4,))
        c.finish("goal", True)
        self.assertEqual(Composer(b).work, (6,))

    def test_reconnect_does_not_import_another_clients_selection_mid_turn(self):
        self.split_review(3, 7)
        self.c.finish("edit", True)
        c, b = self.c, self.b
        c.project("goal", 128000)
        Composer(Board(self.home, self.thread)).use([4])
        b.record(dict(decisions=[dict(id=7, revision=2, review="retire")]))
        self.assertEqual(c.project("goal", 128000), {})
        self.assertIsNone(c.created)
        c.finish("goal", True)
        self.assertEqual(c.project("next", 128000)["context"]["work"], ["D04"])

    def test_temporary_focus_cannot_adopt_reconnected_work(self):
        self.split_review(3, 7)
        self.c.finish("edit", True)
        c, b = self.c, self.b
        c.start("question", (7,))
        c.project("question", 128000)
        b.record(dict(decisions=[dict(id=7, revision=2, review="retire")]))
        self.assertEqual(c.project("question", 128000), {})
        c.finish("question", True)
        self.assertEqual(c.project("next", 128000)["context"]["work"], ["D02", "D06"])

    def test_abrupt_exit_and_second_interruption_keep_original_tips(self):
        self.split_review(3, 7)
        c = Composer(Board(self.home, self.thread))
        self.assertEqual(c.work, (7,))
        c.start("middle", (1,), repair=True)
        c.board.record(dict(decisions=[dict(id=7, revision=2, review="retire")]))
        c.finish("middle", False)
        self.assertEqual(c.work, (2, 6))
        b = Board(self.home, self.thread)
        b.record(dict(decisions=[dict(id=6, revision=2, review="retire")]))
        self.assertEqual(Composer(Board(self.home, self.thread)).work, (2, 1))

    def test_reselecting_the_same_remaining_tip_ends_the_partial_review(self):
        self.split_review(3, 7)
        self.c.finish("edit", True)
        Composer(Board(self.home, self.thread)).use([7])
        self.continue_review(self.c)
        self.assertEqual(self.c.work, (6,))

    def test_a_new_review_cannot_recover_a_previous_branch(self):
        self.split_review(3, 7)
        self.c.finish("edit", True)
        b = self.b
        b.correct(b.rows[1], "Use household folds")
        b.record(
            dict(
                decisions=[
                    dict(id=1, revision=4, decision="Use household folds"),
                    dict(id=7, revision=3, review="retire"),
                ]
            )
        )
        self.assertEqual(Composer(Board(self.home, self.thread)).work, (6,))

    def test_a_second_input_edit_does_not_discard_the_original_parallel_tip(self):
        self.split_review(3, 7)
        c = self.c
        c.finish("edit", True)
        b = self.b
        b.correct(b.rows[6], "Keep labels in memory")
        b.record(
            dict(
                decisions=[
                    dict(id=6, revision=3, decision="Keep labels in memory"),
                    dict(id=7, revision=3, review="retire"),
                ]
            )
        )
        self.assertEqual(Composer(Board(self.home, self.thread)).work, (2, 6))

    def test_partial_review_keeps_an_unaffected_parallel_tip(self):
        self.split_review(3, 7, 4)
        self.c.finish("edit", False)
        self.assertEqual(self.c.work, (7, 4))
        self.continue_review(self.c)
        self.assertEqual(self.c.work, (4,))

    def test_following_new_work_ends_the_original_review_selection(self):
        self.split_review(3, 7)
        c = self.c
        c.finish("edit", False)
        before = self.b.rows.copy()
        c.project("advance", 128000)
        added = self.b.record(
            dict(decisions=[choice("Check labels", 6)]), origins=c.focus
        )
        c.changed(before, added["saved"])
        c.finish("advance", True)
        self.continue_review(c)
        self.assertEqual(c.work, (8,))

    def test_clear_and_fork_isolate_partial_reviews(self):
        self.split_review(3, 7)
        self.c.finish("edit", False)
        thread = str(uuid4())
        Board.fork(self.home, self.thread, thread)
        self.b.clear(self.b.seq)
        self.b.undo_clear()
        self.assertEqual(Composer(Board(self.home, self.thread)).work, ())
        fork = Composer(Board(self.home, thread))
        fork.board.record(dict(decisions=[dict(id=7, revision=2, review="retire")]))
        self.assertEqual(Composer(Board(self.home, thread)).work, (2, 6))
        self.assertTrue(self.b.rows[7]["needs_review"])

    def test_retired_note_owner_survives_restart_as_a_dependency_only(self):
        c = self.c
        note = c.parts.add(3, self.b.rows[3], "Old window example")
        self.split_review(note, 7)
        self.c.finish("edit", False)
        c = Composer(Board(self.home, self.thread))
        self.continue_review(c)
        self.assertEqual(c.work, (2, 6))
        self.assertNotIn("Old window example", packed(c.project("read", 128000)))

    def test_wide_reconnect_preserves_each_input_and_can_still_advance(self):
        b = self.b
        b.clear(b.seq)
        tips = tuple(range(7, 17))
        b.record(
            dict(
                decisions=[
                    choice("Validation split"),
                    *(choice(f"Subject {n}", 6) for n in tips),
                    choice("Pooled evaluation", *tips),
                ]
            )
        )
        self.c.use([17])
        b.correct(b.rows[6], "Use individual splits")
        b.record(
            dict(
                decisions=[
                    dict(id=6, revision=2, decision="Use individual splits"),
                    *(dict(id=n, revision=2, review="keep") for n in tips),
                    dict(id=17, revision=2, review="retire"),
                ]
            )
        )
        c = Composer(Board(self.home, self.thread))
        self.assertEqual(c.work, tips)
        self.assertFalse(c.full)
        data = c.project("next", 128000)["context"]
        self.assertEqual(data["work"], [f"D{n:02}" for n in tips])
        old = c.board.rows.copy()
        added = c.board.record(
            dict(decisions=[choice("Score the first participant", tips[0])]),
            origins=c.focus,
        )
        c.changed(old, added["saved"])
        c.finish("next", True)
        self.assertEqual(c.work, (18, *tips[1:]))
        self.assertEqual(c.work, Composer(Board(self.home, self.thread)).work)

    def test_project_intent_precedes_first_choice_and_respects_clear_and_full(self):
        b = Board(self.home, str(uuid4()))
        b.toggle(True)
        text = "Keep all files local."
        b.record(
            dict(decisions=[], intents=[dict(quote=text, project=True)]),
            turn="first",
            texts=(text,),
        )
        c = Composer(b)
        self.assertEqual(
            c.project("first", 128000)["context"]["user_intent"][0]["quote"], text
        )
        b.clear(b.seq)
        self.assertFalse(c.project("second", 128000))
        b.undo_clear()
        self.assertIn(text, packed(c.project("second", 128000)))
        c.use([])
        self.assertFalse(c.project("no", 128000))
        self.assertFalse(Composer(b).project("resume", 128000))

    def test_historical_sources_are_not_promoted_to_project_intent(self):
        b, c = self.b, self.c
        b.record(
            dict(decisions=[], intents=[dict(quote="Use UK units", nodes=[4])]),
            turn="one",
            texts=("Use UK units",),
        )
        c.compacted = ("Use UK units",)
        c.start("edit", (3,), repair=True)
        self.assertNotIn("UK units", packed(c.project("edit", 128000)))
        b.record(
            dict(
                decisions=[],
                intents=[
                    dict(
                        id=1,
                        revision=1,
                        retire=True,
                        release_quote="Remove that constraint.",
                    )
                ],
            ),
            turn="two",
            texts=("Remove that constraint.",),
        )
        # Older boards have a scoped withdrawal without any saved wording.
        # The old turn must never be used to reconstruct the missing quote.
        with closing(sqlite3.connect(b.db)) as db, db:
            db.execute("UPDATE intent_releases SET quote=NULL")
        c = Composer(Board(self.home, self.thread))
        c.compacted = ("Use UK units",)
        c.start("edit-again", (4,), repair=True)
        plan = c.project("edit-again", 128000)
        self.assertNotIn("UK units", packed(plan))
        self.assertNotIn("Remove that constraint.", packed(plan))
        self.assertEqual(
            plan["context"]["released_intent"], dict(id="I01", nodes=["D04"])
        )
        self.assertNotIn("user_intent", plan["context"])

    def test_last_release_follows_actual_dependencies_in_each_request(self):
        b, c = self.b, self.c
        project = "Drop the global average."
        first = "Drop the cutoff for these two reports."
        second = "Drop the feature filter."
        for ref, (scope, change) in enumerate(
            (
                (dict(project=True), project),
                (dict(nodes=[1, 4]), first),
                (dict(nodes=[4]), second),
            ),
            1,
        ):
            quote = f"Old requirement {ref}."
            b.record(
                dict(decisions=[], intents=[dict(quote=quote, **scope)]),
                turn=f"rule-{ref}",
                texts=(quote,),
            )
            b.record(
                dict(
                    decisions=[],
                    intents=[
                        dict(id=ref, revision=1, retire=True, release_quote=change)
                    ],
                ),
                turn=f"release-{ref}",
                texts=("Private. " + change,),
            )
        self.assertFalse(b.intents)
        self.assertEqual(
            c.project_only(128000),
            dict(released_intent=dict(id="I01", project=True, release_quote=project)),
        )
        b.record(dict(decisions=[dict(id=3, revision=1, links=[4])]))
        for n, expected in (
            (3, dict(id="I02", nodes=["D01"], release_quote=first)),
            (4, dict(id="I03", nodes=["D04"], release_quote=second)),
            (5, dict(id="I03", nodes=["D04"], release_quote=second)),
        ):
            c.use([n])
            for data in (
                c.project(f"request-{n}", 128000)["context"],
                c.portable_selection((n,))[0],
            ):
                self.assertEqual(data["released_intent"], expected)
                self.assertNotIn("user_intent", data)
                self.assertNotIn("Old requirement", packed(data))
                self.assertNotIn("Private", packed(data))
        b.revert_turns({"release-3"})
        restored = c.project("request", 128000)["context"]
        self.assertEqual(
            restored["released_intent"],
            dict(id="I02", nodes=["D01", "D04"], release_quote=first),
        )
        self.assertEqual(restored["user_intent"][0]["quote"], "Old requirement 3.")
        self.assertNotIn(second, packed(restored))
        c.use([])
        self.assertFalse(c.project("full", 128000))

    def test_shared_withdrawals_and_exact_reactivation_survive_rewind(self):
        b, c = self.b, self.c
        rule = "Keep test dates local."
        change = "Lift the date rule for these reports."
        local = "Lift the export rule."

        def save(turn, *edits):
            b.record(
                dict(decisions=[], intents=list(edits)),
                turn=turn,
                texts=tuple(
                    "Private. " + (e.get("quote") or e["release_quote"]) for e in edits
                ),
            )

        save(
            "start", dict(quote=rule, nodes=[1, 4]), dict(quote="No export.", nodes=[1])
        )
        save(
            "off",
            dict(id=1, revision=1, retire=True, release_quote=change),
            dict(id=2, revision=1, retire=True, release_quote=local),
        )
        c.use((5,))
        before = c.project("both", 128000)["context"]
        self.assertEqual(
            before["released_intent"],
            dict(id="I02", nodes=["D01"], release_quote=local),
        )
        self.assertEqual(
            before["earlier_releases"],
            [dict(id="I01", nodes=["D01", "D04"], release_quote=change)],
        )
        save(
            "restore", dict(quote=rule, nodes=[1]), dict(quote=rule.lower(), nodes=[4])
        )
        restored = c.context((5,), 128000)[1]
        self.assertEqual(
            restored["earlier_releases"],
            [dict(id="I01", nodes=["D04"], release_quote=change)],
        )
        self.assertNotIn("Private.", packed(restored))
        self.assertNotIn(change, packed(c.portable_selection((3,))[0]))
        self.assertNotIn(local, packed(c.portable_selection((4,))[0]))
        fresh = Composer(Board(self.home, self.thread))
        self.assertEqual(fresh.context((5,), 128000)[1], restored)
        save(
            "again",
            dict(id=3, revision=1, retire=True, release_quote="Now drop dates."),
        )
        after = fresh.project("again", 128000)["context"]
        self.assertEqual(after["released_intent"]["id"], "I03")
        self.assertEqual([x["id"] for x in after["earlier_releases"]], ["I02", "I01"])
        self.assertEqual(after["earlier_releases"][-1]["nodes"], ["D04"])
        b.revert_turns({"again"})
        self.assertEqual(
            fresh.project("undo", 128000)["context"]["earlier_releases"],
            restored["earlier_releases"],
        )
        b.revert_turns({"restore"})
        self.assertEqual(
            fresh.project("undo-restoration", 128000)["context"]["earlier_releases"],
            before["earlier_releases"],
        )

    def test_exact_project_rule_masks_only_the_project_withdrawal(self):
        b, c = self.b, self.c
        rule = "Keep the test set fixed."
        for ref, owner in enumerate((dict(project=True), dict(nodes=[1])), 1):
            b.record(
                dict(decisions=[], intents=[dict(quote=rule, **owner)]),
                turn=f"rule-{ref}",
                texts=(rule,),
            )
            b.record(
                dict(
                    decisions=[],
                    intents=[
                        dict(id=ref, revision=1, retire=True, release_quote="Withdraw.")
                    ],
                ),
                turn=f"release-{ref}",
                texts=("Withdraw.",),
            )
        c.use((3,))
        initial = c.project("read", 128000)["context"]
        self.assertEqual(
            initial["earlier_releases"],
            [dict(project=True, id="I01", release_quote="Withdraw.")],
        )
        self.assertEqual(
            initial["released_intent"],
            dict(nodes=["D01"], id="I02", release_quote="Withdraw."),
        )
        b.record(
            dict(decisions=[], intents=[dict(quote=rule, project=True)]),
            turn="enable",
            texts=(rule,),
        )
        self.assertNotIn("released_intent", c.project_only(128000))
        data = c.project("again", 128000)["context"]
        self.assertNotIn("earlier_releases", data)
        self.assertEqual(data["released_intent"], initial["released_intent"])
        self.assertEqual(data["user_intent"][0]["quote"], rule)
        b.revert_turns({"enable"})
        self.assertEqual(
            c.project_only(128000)["released_intent"],
            dict(project=True, id="I01", release_quote="Withdraw."),
        )

    def test_small_packet_never_evicts_active_quotes_for_older_releases(self):
        b, c = self.b, self.c
        rules = [f"Use metric {n}." for n in range(24)]
        for i in range(0, len(rules), 8):
            batch = rules[i : i + 8]
            b.record(
                dict(decisions=[], intents=[dict(quote=q, nodes=[1]) for q in batch]),
                turn=f"add-{i}",
                texts=tuple(batch),
            )
            drops = [f"Withdraw {n}. " + "<撤>" * 18 for n in range(i + 1, i + 9)]
            b.record(
                dict(
                    decisions=[],
                    intents=[
                        dict(id=n, revision=1, retire=True, release_quote=q)
                        for n, q in enumerate(drops, i + 1)
                    ],
                ),
                turn=f"remove-{i}",
                texts=tuple(drops),
            )
        live = ["a" * 115, "b" * 102]
        b.record(
            dict(decisions=[], intents=[dict(quote=q, nodes=[1]) for q in live]),
            turn="new",
            texts=tuple(live),
        )
        c.use([3])
        for size in (8192, 16000, 32000, 128000):
            data = c.project("scores", size)["context"]
            self.assertEqual([r["quote"] for r in data["user_intent"]], live)
            self.assertLessEqual(projected_bytes(data), max(1024, size // 12))
            shown = (
                [data["released_intent"]] if "released_intent" in data else []
            ) + data.get("earlier_releases", [])
            self.assertEqual(
                [r["id"] for r in shown], [f"I{24-i:02}" for i in range(len(shown))]
            )
            self.assertNotIn("Use metric", packed(data))
            self.assertTrue(data["more_releases"])
            self.assertNotIn("omitted_intent_count", data)
            complete = [row for row in shown if "release_quote" in row]
            missing = [f"I{i:02}" for i in range(24, 0, -1)]
            for row in complete:
                missing.remove(row["id"])
            loaded = []
            for page in self.pages(data, "intent_cursor"):
                self.assertLessEqual(tool_bytes(page) + 2, 4096)
                self.assertEqual(page["intents"], [])
                self.assertEqual(page["intent_total"], 0)
                self.assertEqual(page["withdrawal_total"], len(missing))
                loaded.extend(page["withdrawals"])
            self.assertEqual([r["id"] for r in loaded], missing)
            for row in complete + loaded:
                self.assertEqual(row["nodes"], ["D01"])
                self.assertEqual(
                    row["release_quote"],
                    f"Withdraw {int(row['id'][1:])}. " + "<撤>" * 18,
                )
        self.assertGreater(len(shown), 1)
        self.assertLess(len(shown), len(rules))

    def test_release_quote_never_splits_or_displaces_a_live_rule(self):
        b, c = self.b, self.c
        quote = "保" * 45
        change = "<撤销>" * 60
        b.record(
            dict(
                decisions=[],
                intents=[dict(quote=quote, project=True), dict(quote="Old", nodes=[1])],
            ),
            turn="require",
            texts=(quote, "Old"),
        )
        b.record(
            dict(
                decisions=[],
                intents=[dict(id=2, revision=1, retire=True, release_quote=change)],
            ),
            turn="release",
            texts=(change,),
        )
        c.use([3])
        small = c.project("trial", 8192)["context"]
        self.assertEqual(small["user_intent"][0]["quote"], quote)
        self.assertEqual(small["released_intent"], dict(id="I02", nodes=["D01"]))
        self.assertNotIn("撤销", packed(small))
        self.assertLessEqual(projected_bytes(small), 1024)
        (page,) = self.pages(small, "intent_cursor")
        self.assertEqual(
            page["withdrawals"],
            [dict(id="I02", nodes=["D01"], release_quote=change)],
        )
        large = c.project("trial", 128000)["context"]
        self.assertEqual(large["released_intent"]["release_quote"], change)
        self.assertNotIn("more_releases", large)
        self.assertNotIn("intent_cursor", large)

    def test_each_withdrawal_keeps_its_own_scope_through_reactivation_and_undo(self):
        b, c = self.b, self.c
        shared = "Exclude short windows."
        active = [f"Sample {i} " + "🔎" * 200 for i in range(16)]
        for start in (0, 8):
            batch = active[start : start + 8]
            b.record(
                dict(
                    decisions=[], intents=[dict(quote=q, project=True) for q in batch]
                ),
                texts=tuple(batch),
                turn=f"seed-{start}",
            )
        b.record(
            dict(
                decisions=[],
                intents=[
                    dict(quote=shared, nodes=[1, 4]),
                    dict(quote="X", project=True),
                ],
            ),
            texts=(shared, "X"),
            turn="require",
        )
        expected = []
        for n, scope in enumerate(([1], [4]), 1):
            text = f"Include short windows on report {n}." + '"\\🔎' * 60
            b.record(
                dict(
                    decisions=[],
                    intents=[
                        dict(
                            id=17,
                            revision=n,
                            retire=True,
                            nodes=scope,
                            release_quote=text,
                        )
                    ],
                ),
                turn=f"drop-{n}",
                texts=("Private prefix. " + text,),
            )
            expected.insert(
                0, dict(id="I17", nodes=[f"D{scope[0]:02}"], release_quote=text)
            )
        b.record(
            dict(
                decisions=[],
                intents=[
                    dict(
                        id=18,
                        revision=1,
                        retire=True,
                        release_quote="Remove the project rule.",
                    )
                ],
            ),
            texts=("Remove the project rule.",),
            turn="drop-project",
        )
        project = dict(id="I18", project=True, release_quote="Remove the project rule.")

        def check(nodes, want):
            if nodes:
                c.use(nodes)
            native = c.project(str(uuid4()), 8192)["context"]
            for data, receipts in (
                (native, c.native_pages),
                c.portable_selection(nodes),
            ):
                cursor = data["intent_cursor"]
                quotes = [v["quote"] for v in data.get("user_intent", ())]
                loaded = []
                if "released_intent" in data:
                    inline = [
                        data["released_intent"],
                        *data.get("earlier_releases", ()),
                    ]
                    self.assertEqual(inline[0], project)
                    # The two local notices can start with just ID and scope.
                    loaded.extend(
                        r for r in inline if r == project or "release_quote" in r
                    )
                while cursor:
                    page = Remainder.read(
                        b, receipts, dict(decisions=[], intent_cursor=cursor)
                    )
                    self.assertEqual(page["intent_page"], cursor)
                    self.assertLessEqual(tool_bytes(page) + 64, 4096)
                    self.assertNotIn("Private prefix", packed(page))
                    quotes.extend(v["quote"] for v in page["intents"])
                    if page.get("withdrawals"):
                        self.assertTrue(set(active) <= set(quotes))
                        loaded.extend(page["withdrawals"])
                    cursor = page.get("intent_cursor")
                self.assertEqual(loaded, want)
                self.assertTrue(set(active) <= set(quotes))
            return native

        check((), [project])
        check((3,), [project, expected[1]])
        check((4,), [project, expected[0]])
        before = check((5,), [project, *expected])
        receipts = c.native_pages
        b.record(
            dict(decisions=[], intents=[dict(quote=shared, nodes=[1])]),
            texts=(shared,),
            turn="restore",
        )
        with self.assertRaisesRegex(ValueError, "changed"):
            Remainder.read(
                b, receipts, dict(decisions=[], intent_cursor=before["intent_cursor"])
            )
        check((5,), [project, expected[0]])
        b.revert_turns({"restore"})
        check((5,), [project, *expected])
        b.revert_turns({"drop-2"})
        check((5,), [project, expected[1]])

    def test_bounded_context_on_deep_and_wide_graphs(self):
        quotes = ["保留" + str(i) + "线" * 45 for i in range(8)]
        self.b.record(
            dict(
                decisions=[],
                intents=[dict(quote=text, project=True) for text in quotes],
            ),
            turn="t",
            texts=tuple(quotes),
        )
        for n in range(10):
            self.b.record(
                dict(
                    decisions=[
                        choice(f"Layer {n*20+i} " + "x" * 200, n * 20 + i + 5)
                        for i in range(20)
                    ]
                )
            )
        self.c.use([205])
        data = self.c.project("test", 8192)["context"]
        self.assertLessEqual(len(packed(data).encode()), 1024)
        self.assertEqual(data["work"], ["D205"])
        self.assertIn("omitted_count", data)
        self.assertIn("omitted_intent_count", data)
        self.assertTrue(all(row["quote"] in quotes for row in data["user_intent"]))
        self.assertEqual(
            {i for group in data["dependency_groups"] for i in group},
            {row["id"] for row in data["choices"]},
        )

    def pages(self, packet, field="decision_cursor"):
        cursor = packet.get(field)
        seen = set()
        while cursor:
            self.assertNotIn(cursor, seen)
            seen.add(cursor)
            args = {"decisions": [], field: cursor}
            page = self.b.record(args, context_pages=self.c.native_pages)
            self.assertEqual(
                page, self.b.record(args, context_pages=self.c.native_pages)
            )
            if field == "intent_cursor":
                self.assertEqual(next(reversed(page)), "intent_page")
                self.assertEqual(page["intent_page"], cursor)
                self.assertLessEqual(tool_bytes(page) + 64, 4096)
            self.assertLessEqual(
                len(json.dumps(page, ensure_ascii=False).encode()), 8192
            )
            yield page
            cursor = page.get(field)

    def test_recovery_on_a_wide_join_shares_the_request_budget_with_other_pages(self):
        b, c = self.b, self.c
        children = list(range(6, 71))
        for i in range(0, len(children), 32):
            b.record(
                dict(decisions=[choice(f"Report {n}", 2) for n in children[i : i + 32]])
            )
        rule = "Weight participants equally."
        b.record(
            dict(
                decisions=[choice("Combine reports", *children)],
                intents=[dict(quote=rule, nodes=[2])],
            ),
            turn="metric",
            texts=(rule,),
        )
        change = "Drop the previous project limit."
        b.record(
            dict(decisions=[], intents=[dict(quote="Limit exports.", project=True)]),
            turn="limit",
            texts=("Limit exports.",),
        )
        b.record(
            dict(
                decisions=[],
                intents=[dict(id=2, revision=1, retire=True, release_quote=change)],
            ),
            turn="lift",
            texts=(change,),
        )
        active = tuple(f"Rule {i} " + "x" * 110 for i in range(8))
        b.record(
            dict(decisions=[], intents=[dict(quote=q, project=True) for q in active]),
            turn="active",
            texts=active,
        )
        b.record(
            dict(decisions=[dict(choice("Hold out households"), id=1, revision=1)]),
            turn="change",
        )
        b.record(
            dict(decisions=[dict(id=2, revision=2, review="retire")]), turn="withdraw"
        )
        for i in range(0, len(children), 32):
            b.record(
                dict(
                    decisions=[
                        dict(id=n, revision=3, review="keep")
                        for n in children[i : i + 32]
                    ]
                ),
                turn="keep",
            )
        note = c.parts.add(6, b.rows[6], "Check each subgroup. " * 35)
        b.files = PathIndex(self.home)
        changes = TurnPatches()
        changes.begin(dict(id="summary", status="inProgress"), (6,))
        changes.complete(
            self.home,
            dict(
                id="summary",
                status="completed",
                changes=[dict(path="subgroups.py", kind=dict(type="update"))],
            ),
        )
        with b.write() as db:
            changes.store(db, "location", b.files.workspace)
        # A restored join can have more tips than a manual selection.
        full = (71, note, *children[1:])
        plan, wide, _ = c.context(full, 8192)
        Remainder.attach(b, wide, plan.intents, selection=plan, parts=c.parts)
        self.assertIn("omitted_work_count", wide)
        self.assertIn("patch_cursor", wide)
        self.assertLessEqual(projected_bytes(wide), 1024)
        c.use([6])
        c.project("large-reply", 8192, 1)
        c.reply = "Δ<" * 195
        c.finish("large-reply", True)
        c.use([71, note])
        packet = c.project("work", 8192, 2)["context"]
        self.assertLessEqual(projected_bytes(packet), 1024)
        self.assertEqual(packet["omitted_reply_count"], 1)
        receipt = c.read_replies(
            dict(decisions=[], reply_cursor=packet["reply_cursor"])
        )
        self.assertEqual(receipt, dict(loaded_reply_count=1, reply_total=1))
        loaded = c.project("work", 8192, 2)
        self.assertEqual(loaded["recalled"], [["large-reply", "Δ<" * 195]])
        self.assertEqual(loaded["reply_nodes"], {"large-reply": ["D06"]})
        for field in (
            "decision_cursor",
            "material_cursor",
            "intent_cursor",
            "review_cursor",
            "patch_cursor",
        ):
            self.assertIn(field, packet)
            self.assertEqual(loaded["context"][field], packet[field])
            self.assertNotIn(rule, str(list(self.pages(packet, field))))
        self.assertNotIn(rule, str(packet))
        self.assertEqual(
            [
                r
                for p in self.pages(packet, "intent_cursor")
                for r in p.get("withdrawals", ())
            ],
            [dict(id="I02", project=True, release_quote=change)],
        )
        (files,) = self.pages(packet, "patch_cursor")
        self.assertEqual(
            files["past_patches"], [dict(path="subgroups.py", nodes=["D06"])]
        )
        self.assertEqual(
            {r["quote"] for r in packet.get("user_intent", ())}.union(
                r["quote"]
                for p in self.pages(packet, "intent_cursor")
                for r in p["intents"]
            ),
            set(active),
        )
        self.assertEqual(packet["recoverable_count"], 1)
        pages = list(self.pages(packet, "recovery_cursor"))
        self.assertEqual(len(pages), 3)
        neighbors = []
        for page in pages:
            self.assertLessEqual(len(packed(page).encode()), 4096)
            (row,) = page["recoverable"]
            self.assertEqual(row["candidate_count"], len(children))
            self.assertEqual(row["previous_quote"], rule)
            neighbors.extend(row["candidates"])
        self.assertEqual(neighbors, children)

        def move(ticket):
            return b.record(
                dict(
                    decisions=[],
                    restore_cursor=ticket,
                    intents=[dict(id=1, revision=1, nodes=[70])],
                ),
                origins=c.focus,
                turn=c.turn,
                context_pages=c.native_pages,
            )

        with self.assertRaises(ValueError):
            move(pages[0]["restore_cursor"])
        self.assertEqual(
            move(pages[-1]["restore_cursor"])["saved_intents"], [dict(id=1, revision=2)]
        )
        self.assertEqual(b.intents[1]["nodes"], [70])
        self.assertNotIn("recovery_cursor", c.project("work", 8192)["context"])

    def test_reply_cursor_keeps_the_decision_boundary_stable_across_compaction(self):
        b, c = self.b, self.c
        b.record(
            dict(
                decisions=[
                    choice(f"Validation {n} " + "x" * 149, n - 1) for n in range(6, 32)
                ]
            )
        )
        quote = "Keep the same folds."
        b.record(
            dict(decisions=[], intents=[dict(quote=quote, nodes=[31])]),
            turn="rule",
            texts=(quote,),
        )
        self.save_reply(31, "report", "Δ<result>" * 40)
        for budget in range(1024, 2700, 11):
            before = c.project("compare", budget * 12, 0, assistant_turns=["report"])[
                "context"
            ]
            after = c.project("compare", budget * 12, 1)["context"]
            self.assertIn("reply_cursor", after)
            self.assertNotIn("reply_cursor", before)
            self.assertLessEqual(projected_bytes(after), budget)
            for key in (
                "work",
                "choices",
                "omitted_count",
                "dependency_groups",
                "user_intent",
            ):
                self.assertEqual(before[key], after[key], (key, budget))

    def test_star_changes_first_request_without_changing_scope_or_losing_a_page(self):
        b, c = self.b, self.c
        rule = "Count every held-out window once."
        b.record(
            dict(
                decisions=[
                    choice(f"Check {i} " + "<sample>" * 12, 3 if i == 6 else i - 1)
                    for i in range(6, 31)
                ],
                intents=[dict(quote=rule, nodes=[2])],
            ),
            turn="history",
            texts=(rule,),
        )
        b.change(b.rows[4], key_override=True)
        c.use([30])
        window = 32000
        before = c.project("first", window)["context"]
        original = c.context((30,), window)[0]
        self.assertNotIn("D01", {r["id"] for r in before["choices"]})
        b.change(b.rows[1], key_override=True)
        current = c.project("first", window)["context"]
        self.assertEqual(c.context((30,), window)[0], original)
        self.assertEqual(current["work"], ["D30"])
        self.assertEqual(current["user_intent"], before["user_intent"])
        self.assertIn(rule, str(current))
        self.assertLessEqual(projected_bytes(current), window // 12)
        inline = [r["id"] for r in current["choices"] if "decision" in r]
        self.assertEqual(inline[:2], ["D30", "D29"])
        self.assertIn("D01", inline)
        self.assertNotIn("D04", str(current))
        self.assertEqual(current["dependency_groups"][0], ["D01"])
        rest = [r["id"] for page in self.pages(current) for r in page["choices"]]
        closure = [f"D{n:02}" for group in original.groups for n in group]
        self.assertEqual(rest, [n for n in closure if n not in inline])
        self.assertCountEqual(inline + rest, closure)
        b.change(b.rows[1], key_override=False)
        restored = c.project("first", window)["context"]
        self.assertEqual(restored["choices"], before["choices"])
        self.assertEqual(restored["dependency_groups"], before["dependency_groups"])

    def test_one_path_recovers_a_cycle_once_even_when_pages_split_it(self):
        b, c = self.b, self.c
        b.record(
            dict(
                decisions=[
                    choice(f"Step {n} " + "x" * 206, n - 1 if n > 6 else 26, 1)
                    for n in range(6, 27)
                ]
            )
        )
        b.record(dict(decisions=[dict(id=15, revision=1, key=True, links=[4])]))
        c.use([26, 2])
        packet = c.project("cycle", 8192)["context"]
        pages = list(self.pages(packet))
        self.assertGreaterEqual(len(pages), 2)
        present = {r["id"] for r in packet["choices"] if "decision" in r}
        recovered = [item for page in pages for item in page["choices"]]
        self.assertEqual(len(recovered), pages[0]["decision_total"])
        selected = c.context((26, 2), 8192)[0]
        order = [f"D{n:02}" for group in selected.groups for n in group]
        self.assertEqual(
            [item["id"] for item in recovered], [n for n in order if n not in present]
        )
        self.assertNotIn("D04", order)
        for item in recovered:
            n = int(item["id"][1:])
            self.assertEqual(item.get("key", False), n == 15)
            self.assertEqual(item["decision"], b.rows[n]["value"]["decision"])
            self.assertNotIn("links", item)
            if n >= 6:
                self.assertEqual(item["cycle"], "D26")
        self.assertNotIn("decision_cursor", c.project("cycle", 256000)["context"])
        self.assertEqual(c.native_pages, ())

    def test_hidden_review_markers_never_reveal_old_choices(self):
        b, c = self.b, self.c
        b.record(
            dict(decisions=[choice(f"Obsolete rule {n}", n - 1) for n in range(6, 35)])
        )
        replacement = "🧪" * 1200
        b.correct(b.rows[1], replacement)
        c.use([34])
        data = c.project("edit", 8192)["context"]
        self.assertIn("omitted_count", data)
        recovered = [row for p in self.pages(data) for row in p["choices"]]
        self.assertTrue(any(r.get("status") == "needs_review" for r in recovered))
        items = data["choices"] + recovered
        self.assertEqual(len(items), 34)
        self.assertEqual(len({r["id"] for r in items}), 34)
        self.assertNotIn("Obsolete rule", packed(items))
        self.assertNotIn("Split by window", packed(items))
        for row in items:
            if row["id"] == "D01":
                self.assertEqual(
                    row,
                    dict(
                        id="D01", revision=2, status="user_edit", decision=replacement
                    ),
                )
            elif row["id"] != "D04":
                self.assertEqual(row["status"], "needs_review")
                self.assertNotIn("decision", row)
                self.assertEqual(row["review_from"], "D01")
        # The old text is available only in a separate, read-only response.
        self.assertLessEqual(projected_bytes(data), 1024)
        pages = list(self.pages(data, "review_cursor"))
        self.assertGreater(len(pages), 1)
        self.assertEqual(pages[0]["pending_total"], 32)
        self.assertEqual(
            [item for page in pages for item in page.get("review_changes", [])],
            [
                dict(
                    id="D01",
                    revision=2,
                    previous_revision=1,
                    previous_decision="Split by window",
                )
            ],
        )
        pending = [item for page in pages for item in page["pending"]]
        self.assertEqual(
            [r["id"] for r in pending], [f"D{n:02}" for n in range(2, 35) if n != 4]
        )
        self.assertEqual(pending[-1]["previous_decision"], "Obsolete rule 34")
        self.assertTrue(
            all(r["review_from"] == "D01" and "decision" not in r for r in pending)
        )

    def test_only_a_history_read_distinguishes_two_earlier_split_policies(self):
        def inspect(previous, mode):
            b = Board(self.home, str(uuid4()))
            b.toggle(True)
            b.record(
                dict(
                    decisions=[
                        choice(previous),
                        choice("Publish class counts", 1),
                        choice("Round the scores", 1),
                        choice("Plot the scores", 3),
                    ]
                )
            )
            Composer(b).use([2])
            b.record(
                dict(decisions=[dict(choice("Hold out people"), id=1, revision=1)]),
                turn="change",
            )
            b.record(
                dict(decisions=[dict(id=n, revision=2, review="keep") for n in (3, 4)])
            )
            b = Board(self.home, b.thread)
            c = Composer(b)
            before = b.db.read_bytes()
            with patch.object(b, "review_change", wraps=b.review_change) as history:
                if mode == "native":
                    plan = c.project("later", 8192, 1)["context"]
                    pages = c.native_pages
                else:
                    plan, pages = c.portable_selection(c.work)
                history.assert_not_called()
                args = dict(decisions=[], review_cursor=plan["review_cursor"])
                page = b.record(args, context_pages=pages)
                history.assert_called_once_with(1)
            self.assertNotIn("review_id", page)
            self.assertNotIn("plot", str(page).lower())
            self.assertFalse(b.receipts)
            self.assertEqual(b.db.read_bytes(), before)
            self.assertEqual(c.work, (2,))
            self.assertEqual(page["pending_total"], 1)
            self.assertEqual(
                page["review_changes"],
                [
                    dict(
                        id="D01",
                        revision=2,
                        previous_revision=1,
                        previous_decision=previous,
                    )
                ],
            )
            return {k: v for k, v in plan.items() if k != "review_cursor"}, page[
                "pending"
            ]

        for mode in ("native", "portable"):
            with self.subTest(mode=mode):
                self.assertEqual(
                    inspect("Split by device", mode), inspect("Split by window", mode)
                )

    def test_review_changes_use_the_first_write_of_the_live_batch(self):
        b = self.b
        b.record(
            dict(
                decisions=[
                    dict(choice("Private draft"), id=1, revision=1),
                    dict(choice("Split by session"), id=1, revision=2),
                    dict(choice("Normalize features"), id=4, revision=1),
                ]
            ),
            turn="first",
        )
        b.change(b.rows[1], key_override=True)
        self.c.use([5])
        packet = self.c.project("before", 8192)["context"]
        (page,) = self.pages(packet, "review_cursor")
        self.assertEqual(
            page["review_changes"],
            [
                dict(
                    id="D01",
                    revision=4,
                    previous_revision=1,
                    previous_decision="Split by window",
                ),
                dict(
                    id="D04",
                    revision=2,
                    previous_revision=1,
                    previous_decision="Retain features",
                ),
            ],
        )
        self.assertNotIn("Private draft", packed(page))
        b.correct(b.rows[1], "Use a household split")
        with self.assertRaisesRegex(ValueError, "map changed"):
            next(self.pages(packet, "review_cursor"))
        current = self.c.project("before", 8192)["context"]
        (page,) = self.pages(current, "review_cursor")
        self.assertEqual(
            page["review_changes"][0]["previous_decision"], "Split by session"
        )
        self.assertNotIn("Split by window", packed(page))

    def test_review_pages_never_extend_a_rewired_selection(self):
        b, c = self.b, self.c
        b.correct(b.rows[1], "Assign whole families")
        b.record(dict(decisions=[dict(id=3, revision=2, depends_on=[4])]))
        c.use([3])
        selected = c.project("after", 128000)["context"]
        self.assertNotIn("review_from", selected["choices"][0])
        (page,) = self.pages(selected, "review_cursor")
        self.assertEqual(page["pending_total"], 1)
        self.assertEqual(page["pending"][0]["depends_on"], ["D04"])
        self.assertNotIn("review_from", page["pending"][0])
        self.assertNotIn("review_changes", page)
        self.assertNotIn("D01", packed([selected, page]))
        self.assertNotIn("Assign folds", packed([selected, page]))
        self.assertNotIn("Assign whole families", packed([selected, page]))
        self.assertTrue(b.rows[3]["needs_review"])
        self.assertEqual(c.work, (3,))

    def test_review_host_does_not_become_a_new_input_until_reconnected(self):
        b, c = self.b, self.c
        c.use([3])
        b.record(
            dict(decisions=[dict(choice("Test sessions", 1), id=2, revision=1)]),
            turn="sessions",
        )
        b.record(
            dict(decisions=[dict(choice("Split by household"), id=1, revision=1)]),
            turn="split",
        )
        packet = c.project("before", 128000)["context"]
        pages = c.native_pages
        b.record(dict(decisions=[dict(id=2, revision=3, review="retire")]))
        with self.assertRaisesRegex(ValueError, "map changed"):
            b.record(
                dict(decisions=[], review_cursor=packet["review_cursor"]),
                context_pages=pages,
            )
        current = c.project("after", 128000)["context"]
        (page,) = self.pages(current, "review_cursor")
        self.assertEqual(page["pending"][0]["missing_input_count"], 1)
        self.assertEqual(page["pending"][0]["depends_on"], [])
        for ref in ("D01", "D02", "Test sessions", "Split by household"):
            self.assertNotIn(ref, packed([current, page]))
        c.use([3, 1])
        both = c.project("both", 128000)["context"]
        self.assertEqual(both["choices"][0]["review_from"], "D01")
        c.use([3])
        b.record(
            dict(decisions=[dict(id=3, revision=4, review="keep", depends_on=[1])])
        )
        settled = c.project("settled", 128000)["context"]
        self.assertEqual([r["id"] for r in settled["choices"]], ["D03", "D01"])
        self.assertNotIn("review_cursor", settled)
        self.assertEqual(settled["choices"][0]["revision"], 5)

    def test_review_pages_expire_on_selection_change_or_rewrite(self):
        b, c = self.b, self.c
        b.correct(b.rows[1], "Use participant splits")
        c.use([3])
        first = c.project("one", 8192)["context"]
        args = dict(decisions=[], review_cursor=first["review_cursor"])
        seq = b.seq
        self.assertEqual(
            first["review_cursor"], c.project("one", 128000)["context"]["review_cursor"]
        )
        for request in (
            dict(args, review_id=1),
            dict(args, decisions=[dict(id=2, revision=2, review="keep")]),
            dict(args, intents=[]),
            dict(args, material_cursor=args["review_cursor"]),
            dict(decisions=[], decision_cursor=args["review_cursor"]),
        ):
            with self.assertRaises(ValueError):
                b.record(request, context_pages=c.native_pages)
        self.assertEqual(seq, b.seq)
        c.start("one", (4,))
        self.assertNotIn("review_cursor", c.project("one", 8192)["context"])
        with self.assertRaisesRegex(ValueError, "active request"):
            b.record(args, context_pages=c.native_pages)
        c.finish("one", True)
        current = c.project("two", 8192)["context"]
        self.assertNotEqual(current["review_cursor"], args["review_cursor"])
        external = Board(self.home, self.thread)
        external.correct(external.rows[1], "Use a different split")
        with self.assertRaisesRegex(ValueError, "changed"):
            b.record(
                dict(decisions=[], review_cursor=current["review_cursor"]),
                context_pages=c.native_pages,
            )
        c.finish("two", False)
        self.assertFalse(c.native_pages)

    def test_pending_join_pages_only_current_edges_and_never_split_text(self):
        b, c = self.b, self.c
        for start in range(6, 306, 30):
            b.record(
                dict(decisions=[choice(f"Input {n}") for n in range(start, start + 30)])
            )
        b.record(dict(decisions=[choice("Combined report", *range(1, 306))]))
        long_text = "🧪" * 1200
        b.correct(b.rows[306], long_text)
        b.change(b.rows[306], correction=None)
        b.correct(b.rows[1], "Different split")
        c.use([306])
        data = c.project("join", 8192)["context"]
        self.assertNotIn(long_text, packed(data))
        self.assertLessEqual(projected_bytes(data), 1024)
        pages = list(self.pages(data, "review_cursor"))
        reports = [r for p in pages for r in p["pending"] if r["id"] == "D306"]
        self.assertEqual(len(reports), 1)
        self.assertEqual(reports[0]["previous_decision"], long_text)
        edges = reports[0]["depends_on"] + [
            p
            for page in pages
            for group in page.get("more_dependencies", ())
            for p in group["depends_on"]
        ]
        self.assertEqual(edges, [f"D{n:02}" for n in range(1, 306)])

    def test_long_earlier_edits_share_a_cursor_with_large_pending_inputs(self):
        b = self.b
        original = "<>" * 600
        b.correct(b.rows[5], original)
        b.change(b.rows[5], correction=None)
        b.correct(b.rows[1], ">" * 1200)
        b.change(b.rows[1], correction=None)
        b.correct(b.rows[1], "Split by participant")
        self.c.use([5])
        packet = self.c.project("return", 8192)["context"]
        pages = list(self.pages(packet, "review_cursor"))
        for page in pages:
            self.assertLessEqual(max(tool_bytes(page), projected_bytes(page)), 8192)
        self.assertEqual(
            [
                entry["previous_decision"]
                for page in pages
                for entry in page.get("review_changes", ())
            ],
            [">" * 1200],
        )
        (tip,) = [r for page in pages for r in page["pending"] if r["id"] == "D05"]
        self.assertEqual(tip["previous_decision"], original)
        self.assertEqual(
            [r for page in pages for r in page.get("more_dependencies", ())],
            [dict(id="D05", depends_on=["D03", "D04"])],
        )

    def test_full_length_history_and_large_input_changes_fit_on_one_page(self):
        b, c = self.b, self.c
        ids = list(range(10**18, 10**18 + 48))
        with b.write() as db:
            for n in ids:
                b.append(db, dict(b.rows[4], id=n))
            b.append(
                db,
                dict(b.rows[3], value=dict(b.rows[3]["value"], depends_on=[1, *ids])),
            )
        b.correct(b.rows[1], "Reassign the participants")
        c.use([3])
        plan = c.project("compare", 8192)["context"]
        inputs = {
            key: ids[i : i + 8]
            for i, key in enumerate(
                (
                    "added",
                    "removed",
                    "added_results",
                    "removed_results",
                    "replaced_results",
                    "changed_results",
                )
            )
        }
        old = dict(
            previous_revision=1, previous_decision="<" * 1200, input_change=inputs
        )
        with patch.object(b, "review_change", return_value=old):
            pages = list(self.pages(plan, "review_cursor"))
        for page in pages:
            self.assertLessEqual(max(tool_bytes(page), projected_bytes(page)), 8192)
        (change,) = [row for page in pages for row in page.get("review_changes", ())]
        self.assertEqual(change["previous_decision"], "<" * 1200)
        delta = change["input_change"]
        for key, values in inputs.items():
            self.assertEqual(
                len(delta.get(key, [])) + delta.get("more_" + key, 0), len(values)
            )

    def test_wide_join_pages_all_direct_inputs_and_keeps_the_edit_whole(self):
        b, c = self.b, self.c
        for start in range(6, 1206, 30):
            b.record(
                dict(decisions=[choice(f"Input {n}") for n in range(start, start + 30)])
            )
        b.record(dict(decisions=[choice("Join reports", *range(1, 1206))]))
        text = "🗂" * 1200
        b.correct(b.rows[1206], text)
        c.use([1206])
        data = c.project("join", 8192)["context"]
        self.assertEqual(data["choices"][0]["status"], "read_details")
        pages = list(self.pages(data))
        (join,) = [
            item for page in pages for item in page["choices"] if item["id"] == "D1206"
        ]
        self.assertEqual(join["decision"], text)
        self.assertEqual(join["dependency_count"], 1205)
        parents = list(join["depends_on"])
        for page in pages:
            for block in page.get("more_dependencies", ()):
                self.assertEqual(block["id"], "D1206")
                parents.extend(block["depends_on"])
        self.assertEqual(parents, [f"D{n:02}" for n in range(1, 1206)])

    def test_scoped_reads_must_match_the_data_type_and_live_request(self):
        b, c = self.b, self.c
        quotes = tuple(f"Use {n} " + "x" * 224 for n in range(8))
        b.record(
            dict(
                decisions=[
                    choice(f"Output {n} " + "<>" * 100, n - 1) for n in range(6, 21)
                ],
                intents=[dict(quote=t, project=True) for t in quotes],
            ),
            turn="seed",
            texts=quotes,
        )
        c.use([20])
        for window in (8192, 16000, 32000, 128000, 256000):
            data = c.project("view", window)["context"]
            self.assertLessEqual(
                projected_bytes(data), max(1024, min(16384, window // 12))
            )
        data = c.project("view", 8192)["context"]
        token, rules = data["decision_cursor"], data["intent_cursor"]
        self.assertNotEqual(token, rules)
        self.assertEqual(
            c.project("view", 8192, 1)["context"]["decision_cursor"], token
        )
        read = dict(decisions=[], decision_cursor=token)
        for args in (
            dict(read, intents=[]),
            dict(read, review_id=1),
            dict(read, after_id=0),
            dict(read, after_intent_id=0),
            dict(read, intent_cursor=rules),
            dict(read, decisions=[choice("Injected")]),
            dict(read, decision_cursor=rules),
            dict(decisions=[], intent_cursor=token),
            dict(read, decision_cursor=token + "0"),
        ):
            with self.subTest(args=args), self.assertRaises(ValueError):
                b.record(args, context_pages=c.native_pages)
        self.assertEqual(len(b.rows), 20)
        self.assertTrue(list(self.pages(data)))
        other = Board(self.home, self.thread)
        other.correct(other.rows[1], "Different split")
        with self.assertRaisesRegex(ValueError, "changed"):
            b.record(read, context_pages=c.native_pages)
        c.finish("view", False)
        self.assertEqual(c.native_pages, ())
        with self.assertRaisesRegex(ValueError, "active request"):
            b.record(read, context_pages=c.native_pages)

    def test_cached_request_rechecks_other_clients_without_reloading_each_page(self):
        b, c = self.b, self.c
        b.record(
            dict(
                decisions=[
                    choice(f"Rule {n} " + "x" * 206, n - 1) for n in range(6, 36)
                ]
            )
        )
        c.use([35])
        packet = c.project("reading", 8192)["context"]
        with patch.object(
            intent, "read", side_effect=AssertionError("unchanged board")
        ):
            self.assertIs(c.project("reading", 8192)["context"], packet)
            self.assertGreater(len(list(self.pages(packet))), 1)
        other = Board(self.home, self.thread)
        other.correct(other.rows[1], "Keep participant folds intact")
        refreshed = c.project("reading", 8192)["context"]
        self.assertNotEqual(packet["decision_cursor"], refreshed["decision_cursor"])
        self.assertNotIn("Rule 35", packed(refreshed))
        self.assertIn(
            "Keep participant folds intact", packed(list(self.pages(refreshed)))
        )
        with self.assertRaisesRegex(ValueError, "active request"):
            list(self.pages(packet))
        # A change to the quotations alone also invalidates a cached packet.
        text = "Exclude participants with no test records."
        other.record(
            dict(decisions=[], intents=[dict(quote=text, nodes=[1])]),
            turn="other",
            texts=(text,),
        )
        revised = c.project("reading", 8192)["context"]
        self.assertIn(text, packed(revised))
        self.assertNotEqual(refreshed["decision_cursor"], revised["decision_cursor"])

    def test_keep_whole_quotes_and_measure_the_escaped_payload(self):
        seed = ("a", "控", "🗂", "<xml>", "\n", '"', "\\", "\u0001")
        rules = {
            i: dict(quote=s * (230 // len(s)), revision=12, nodes=[1, 3, 5])
            for i, s in enumerate(seed, 1)
        }
        rules[9] = dict(quote="Keep this.", revision=1, project=True)

        def size(value):
            return len(
                packed(value).replace("<", "\\u003c").replace(">", "\\u003e").encode()
            )

        for limit in range(0, 4097, 13):
            # Slow reference implementation serializes even oversized rows.
            remaining, expected = limit, []
            for ref, item in rules.items():
                row = dict(
                    id=f"I{ref:02}", revision=item["revision"], quote=item["quote"]
                )
                if item.get("project"):
                    row["project"] = True
                else:
                    row["nodes"] = ["D01", "D03", "D05"]
                cost = size(row) + 1
                if cost <= remaining:
                    remaining -= cost
                    expected.append(row)
            actual = intent_packet(rules, tuple(rules), limit)
            self.assertEqual(actual.get("user_intent", []), expected)
            self.assertEqual(
                actual.get("omitted_intent_count", 0), len(rules) - len(expected)
            )

        for i in range(4):
            texts = tuple(f"Source {i}-{n} " + "<ml>" * 50 for n in range(8))
            self.b.record(
                dict(
                    decisions=[],
                    intents=[dict(quote=text, project=True) for text in texts],
                ),
                turn=f"seed-{i}",
                texts=texts,
            )
        self.save_reply(3, "notes", "x < y > z " * 35)
        self.c.use([5])
        for window in (8192, 16000, 32000, 128000, 256000):
            plan = self.c.project("next", window, 1)
            data = dict(plan["context"])
            if plan["recalled"]:
                data["prior_replies"] = [
                    dict(turn=t, nodes=plan["reply_nodes"][t], text=s)
                    for t, s in plan["recalled"]
                ]
            self.assertIn("intent_cursor", data)
            self.assertLessEqual(size(data), max(1024, min(16384, window // 12)))

    def test_last_withdrawal_can_take_the_space_of_a_continuation(self):
        # The final short notice is smaller than a cursor. At the exact
        # boundary all four notices fit, though three plus a cursor do not.
        notices = tuple(
            ReleaseRef(intent.Release(n, n, 2, (), None), ()) for n in range(4, 0, -1)
        )

        def page():
            return Remainder(
                "a" * 32, "intent_cursor", (), (), 0, review_id=42, notices=notices
            )

        full = page().page(self.b, 0)
        self.assertEqual(full["withdrawals"], [notice.render() for notice in notices])
        self.assertNotIn("intent_cursor", full)
        raw = json.dumps(full, ensure_ascii=False)
        size = len(json.dumps(raw, ensure_ascii=False).encode()) - 2
        with patch("context_pages.INTENT_PAGE_BYTES", size):
            self.assertEqual(page().page(self.b, 0), full)
        with patch("context_pages.INTENT_PAGE_BYTES", size - 1):
            receipt = page()
            first = receipt.page(self.b, 0)
            self.assertEqual(first["intent_cursor"], receipt.cursor(2))
            last = receipt.page(self.b, 2)
            self.assertEqual(last["intent_page"], first["intent_cursor"])
            self.assertEqual(
                first["withdrawals"] + last["withdrawals"], full["withdrawals"]
            )
            self.assertLess(tool_bytes(first), size)
            self.assertLess(tool_bytes(last), size)

    def test_short_rules_pack_by_bytes_and_retry_from_visible_boundaries(self):
        b, c = self.b, self.c
        rules = [f'Keep "{n}" in the index.' for n in range(128)]
        for offset in range(0, len(rules), 8):
            batch = rules[offset : offset + 8]
            b.record(
                dict(
                    decisions=[], intents=[dict(quote=q, project=True) for q in batch]
                ),
                texts=tuple(batch),
                turn=f"batch-{offset}",
            )

        def read(cursor):
            return b.record(
                dict(decisions=[], intent_cursor=cursor), context_pages=c.native_pages
            )

        data = c.project("read", 8192)["context"]
        first = data["intent_cursor"]
        with self.assertRaisesRegex(ValueError, "position"):
            read(first[:-1] + "1")
        pages = list(self.pages(data, "intent_cursor"))
        self.assertGreaterEqual(len(pages), 3)
        self.assertGreater(len(pages[0]["intents"]), 12)
        all_rows = data.get("user_intent", []) + [
            row for page in pages for row in page["intents"]
        ]
        self.assertCountEqual([r["quote"] for r in all_rows], rules)
        # Even after a complete read the request can survive without one or
        # more results. Rebuild it after compaction and retry in reverse order.
        self.assertEqual(c.project("read", 8192, 1)["context"]["intent_cursor"], first)
        for page in reversed(pages):
            self.assertEqual(read(page["intent_page"]), page)
        with self.assertRaisesRegex(ValueError, "position"):
            read(first[:-1] + "1")

    def test_project_only_and_native_pages_match_the_original_view(self):
        b, c = self.b, self.c
        quotes = tuple(f"Report {n} " + "字" * 216 for n in range(8))
        b.record(
            dict(decisions=[], intents=[dict(quote=q, project=True) for q in quotes]),
            texts=quotes,
            turn="seed",
        )

        def read(token, **changes):
            return b.record(
                dict({"decisions": [], "intent_cursor": token}, **changes),
                context_pages=c.native_pages,
            )

        data = c.project("before", 8192)["context"]
        self.assertNotIn("work", data)
        token = data["intent_cursor"]
        self.assertIs(c.project("before", 8192)["context"], data)
        self.assertEqual(
            c.project("before", 8192, 1)["context"]["intent_cursor"], token
        )
        page = read(token)
        self.assertEqual(read(token), page)
        self.assertEqual(page["intent_page"], token)
        self.assertIn("intent_cursor", page)
        rest = read(page["intent_cursor"])
        self.assertEqual(rest["intent_page"], page["intent_cursor"])
        self.assertNotIn("intent_cursor", rest)
        self.assertEqual(
            tuple(r["quote"] for r in page["intents"] + rest["intents"]), quotes
        )
        for changes in (
            dict(after_id=0),
            dict(after_intent_id=0),
            dict(review_id=1),
            dict(intents=[]),
            dict(decisions=[choice("Extra")]),
        ):
            with self.assertRaises(ValueError):
                read(token, **changes)
        for bad in (
            None,
            True,
            7,
            "",
            token + "0",
            token + "1",
            token[:-1] + "١",
            token.replace(":0", ":-1"),
            token + "9" * 80,
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                read(bad)
        self.assertEqual(len(b.rows), 5)
        c.finish("before", True)
        with self.assertRaises(ValueError):
            read(token)
        c.use([3])
        active = c.project("after", 8192)["context"]["intent_cursor"]
        self.assertNotEqual(active, token)
        # Work set during a turn takes effect on the next turn. Rebuilding
        # this one leaves its own receipt available until input changes.
        c.use([4])
        self.assertEqual(c.project("after", 8192)["context"]["intent_cursor"], active)
        self.assertEqual(read(active)["intents"], page["intents"])
        other = Board(self.home, self.thread)
        other.record(
            dict(
                decisions=[],
                intents=[
                    dict(id=1, revision=1, retire=True, release_quote="Remove it.")
                ],
            ),
            turn="other",
            texts=("Remove it.",),
        )
        with self.assertRaisesRegex(ValueError, "changed"):
            read(active)
        new = c.project("after", 8192)["context"]["intent_cursor"]
        self.assertNotEqual(active, new)
        self.assertNotIn(1, [row["id"] for row in read(new)["intents"]])


if __name__ == "__main__":
    unittest.main()
