"""A temporary review may narrow a receipt. Its saved membership stays intact."""

import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from review_rule_test import ReviewProject, choice
from patch_page_test import groups
from bridge import encode
from compose import Composer
from context_pages import projected_bytes, tool_bytes
from impact import Impact
from reviews import StaleReview


def launch(project, path, edit=None):
    b, board = project.b, project.board
    if edit is not None:
        before = board.impact(board.rows[path.source])
        b.correct(before[0], edit, expected=before, path=path)
    else:
        before = board.review_before(path.source)
        b.review(
            path.source, [board.rows[n] for n in path.nodes], expected=before, path=path
        )
    req = json.loads(b.writer.write.call_args.args[0])
    data = req["params"]["additionalContext"]
    event = json.loads(data["decision_event"]["value"])
    context = (
        json.loads(data["decision_continuity"]["value"])
        if "decision_continuity" in data
        else {}
    )
    b.server(encode(dict(id=req["id"], result=dict(turn=dict(id="review")))))
    project.notify("turn/started", turn=dict(id="review"))
    project.notify(
        "item/completed",
        turnId="review",
        item=dict(type="userMessage", content=req["params"]["input"]),
    )
    plan = (
        project.c.project("review", 128000)["context"]
        if b.native
        else json.loads(data["decision_context"]["value"])
    )
    return event, context, plan


class Focused(ReviewProject):
    # D01 -> D02 -> D04 <- D03. D05 shares the change, D06 is independent.
    def setUp(self):
        super().setUp()
        self.add_choice("Private sibling", 1)
        self.add_choice("Independent work")
        self.c.use((6,))

    def open_path(self, tip=4):
        self.board.correct(self.board.rows[1], "Stratify by household")
        path = self.board.path_review(1, tip)
        return path, launch(self, path)

    def keep(self, n, **fields):
        return dict(
            id=n, revision=self.board.rows[n]["revision"], review="keep", **fields
        )

    def portable(self):
        self.b.native = False
        self.b.tool_config = {"command": "/adapter"}

    def edit_input(self, source=1, tip=4):
        before = self.board.impact(self.board.rows[source])
        path = self.board.edit_path(before, tip)
        return launch(self, path, "Use a weekly schedule")

    def pair(self):
        # D04 and D08 share D02. D05 uses the same edit but is deferred.
        self.add_choice("Choose an interval", 2)
        self.add_choice("Publish intervals", 7)
        return self.board.edit_path(self.board.impact(self.board.rows[1]), 4, also=(8,))

    def test_shared_edit_has_one_receipt_and_one_copy_of_every_shared_input(self):
        path = self.pair()
        self.assertEqual(path.nodes, (4, 8, 2, 7))
        self.assertEqual(path.outside, 1)
        self.seed(
            dict(quote="Show both intervals.", nodes=[4, 5, 8]),
            dict(quote="Private delivery rule.", nodes=[5]),
        )
        self.save("both.py", "both", (4, 8))
        self.save("mixed.py", "mixed", (4, 5))
        self.c.use((6,))
        event, continuity, plan = launch(self, path, "Use a daily schedule.")
        self.assertEqual(event["review_targets"], [4, 8])
        self.assertNotIn("review_path", event)
        self.assertNotIn("read_only_targets", event)
        self.assertEqual(plan["work"], ["D04", "D08", "D01"])
        self.assertEqual([r["id"] for r in event["review"]], list(path.nodes))
        self.assertEqual((event["review_count"], event["outside_count"]), (4, 1))
        self.assertEqual(sum(r["id"] == "D02" for r in plan["choices"]), 1)
        self.assertEqual(plan["user_intent"][0]["nodes"], ["D04", "D08"])
        self.assertEqual(continuity["user_intent"], plan["user_intent"])
        records = self.call(review_id=event["review_id"])
        self.assertEqual([r["id"] for r in records["records"]], [1, 2, 4, 7, 8])
        files = self.call(patch_cursor=records["patch_cursor"])
        quotes = self.call(intent_cursor=records["intent_cursor"])
        data = str((plan, event, continuity, files, quotes, records))
        self.assertIn("both.py", data)
        for other in ("mixed.py", "Private", "Independent work"):
            self.assertNotIn(other, data)
        seq = self.board.seq
        with self.assertRaisesRegex(ValueError, "review path"):
            self.call(self.keep(4), self.keep(8), self.keep(5))
        self.assertEqual(seq, self.board.seq)
        self.call(
            dict(id=1, revision=2, decision="Use a daily schedule."), self.keep(2)
        )
        self.call(self.keep(4), self.keep(7), self.keep(8))
        self.assertFalse(self.call(review_cursor="current")["open_reviews"])
        self.finish()
        self.assertEqual(self.board.reviews.sources, {5: 1})
        self.assertEqual(self.c.work, (6,))

    def test_joined_review_recomputes_each_live_branch_after_compaction(self):
        self.portable()
        path = self.pair()
        self.seed(
            dict(quote="Explain the score.", nodes=[2]),
            dict(quote="Label intervals.", nodes=[7]),
        )
        self.save("interval.py", "first", (7,))
        self.c.use((6,))
        event, _, _ = launch(self, path, "New input")
        receipt = event["review_id"]
        first = self.call(review_id=receipt)
        # Leaving D08 connected only to D02 removes D07 from this turn.
        self.call(self.keep(8, depends_on=[2]))
        self.c.observed_compaction()
        current = self.call(review_cursor="current")
        (item,) = current["open_reviews"]
        self.assertEqual(item["review_targets"], [4, 8])
        self.assertEqual(item["read_only_targets"], [8])
        self.assertEqual(item["review_count"], 3)
        self.assertEqual(current["decision_context"]["work"], ["D04", "D08", "D01"])
        self.assertNotIn("Label intervals", str(current))
        self.assertIn("Explain the score", str(current))
        page = self.call(review_id=receipt)
        self.assertEqual([r["id"] for r in page["records"]], [1, 2, 4])
        self.assertNotIn("patch_cursor", page)
        with self.assertRaises(ValueError):
            self.call(patch_cursor=first["patch_cursor"])
        with self.assertRaisesRegex(ValueError, "review path"):
            self.call(self.keep(7))
        self.call(dict(id=1, revision=2, decision="New input"), self.keep(2))
        self.call(self.keep(4))
        self.finish()
        self.assertEqual(self.board.reviews.sources, {5: 1, 7: 1})
        self.assertEqual(self.c.work, (6,))

    def test_review_one_change_across_a_pending_and_a_read_only_result(self):
        self.pair()
        self.board.record(
            dict(decisions=[dict(choice("Export only"), id=3, revision=1)]),
            turn="other",
        )
        self.board.correct(self.board.rows[1], "Change split")
        (path,) = self.board.path_reviews(4, also=(8,))
        self.assertEqual(path.nodes, (8, 2, 7, 1))
        self.assertEqual(path.references, (4,))
        self.assertEqual(path.outside, 1)
        first = self.board.rows[4].copy()
        event, _, context = launch(self, path)
        self.assertEqual(event["read_only_targets"], [4])
        self.assertEqual(context["work"], ["D04", "D08", "D01"])
        self.assertNotIn("Compare", str(context))
        self.assertEqual(
            [r["id"] for r in self.call(review_id=path.receipt)["records"]],
            [1, 2, 7, 8],
        )
        with self.assertRaisesRegex(ValueError, "review path"):
            self.call(self.keep(4))
        with self.assertRaises(ValueError):
            self.call(review_id=self.board.rows[3]["review_span"][0])
        self.call(dict(id=1, revision=2, decision="Change split"), self.keep(2))
        self.call(self.keep(7), self.keep(8))
        self.finish()
        self.assertEqual(self.board.rows[4], first)
        self.assertEqual(self.board.reviews.sources, {4: 3, 5: 1})

    def test_stale_secondary_result_and_unrelated_cards_cannot_widen_the_edit(self):
        path = self.pair()
        board = self.board
        for also in [(4,), (6,), (7, 99), (-1,)]:
            self.assertFalse(list(board.editable_inputs(4, also=also)))
        self.assertEqual(list(board.editable_inputs(4, also=(8,))), [2, 1])
        with self.assertRaisesRegex(ValueError, "Inputs changed"):
            board.edit_path(board.impact(board.rows[3]), 4, also=(8,))
        board.record(dict(decisions=[dict(id=8, revision=1, depends_on=[])]))
        with self.assertRaisesRegex(ValueError, "Inputs changed"):
            self.b.correct(board.rows[1], "Fail", path=path)
        self.assertFalse(board.rows[1].get("correction"))
        self.assertFalse(self.b.writer.write.called)

    def test_joint_answers_need_both_paths_for_recall_and_expire_together(self):
        path = self.pair()
        launch(self, path, "New split")
        self.call(dict(id=1, revision=2, decision="New split"), self.keep(2))
        self.call(self.keep(4), self.keep(7), self.keep(8))
        self.c.project("review", 128000)
        self.c.reply = "Report and intervals checked."
        self.finish()
        for nodes in [(1,), (5,), (4,), (8,), (8, 4)]:
            view = Composer(self.board)
            view.use(nodes)
            recent = view.project("next", 128000, assistant_turns=["review"])
            compact = view.project("next", 128000, 1)
            self.assertEqual("review" in recent["omit"], nodes in ((1,), (5,)))
            self.assertEqual(
                "review" in compact.get("reply_nodes", {}), len(nodes) == 2
            )
        self.assertEqual(compact["reply_nodes"]["review"], ["D04", "D08"])
        self.board.record(
            dict(decisions=[dict(choice("Replace output"), id=8, revision=3)])
        )
        view = Composer(self.board)
        view.use((4,))
        self.assertIn(
            "review", view.project("next", 128000, assistant_turns=["review"])["omit"]
        )

    def test_scope_applies_to_the_first_edit_request(self):
        self.seed(
            dict(quote="Always include the date.", nodes=[2, 5]),
            dict(quote="Secret format for exports.", nodes=[5]),
        )
        self.save("private.py", "private", (5,))
        self.save("shared.py", "input", (2,))
        self.c.use((6,))
        event, continuity, plan = self.edit_input()
        params = json.loads(self.b.writer.write.call_args.args[0])["params"]
        self.assertEqual(params["input"][0]["text"], "Edit D01\nUse a weekly schedule")
        fields = params["additionalContext"]
        self.assertEqual(fields["decision_event"]["kind"], "untrusted")
        self.assertIn("review_path", fields["codex_decisions_repair"]["value"])
        for entry in fields.values():
            if entry["kind"] == "application":
                self.assertNotIn("D04", entry["value"])
        self.assertEqual(event["action"], "edit")
        self.assertEqual(event["previous"], "Split")
        self.assertEqual(event["review_path"], 4)
        self.assertEqual(event["review_count"], 2)
        self.assertEqual(event["outside_count"], 1)
        self.assertEqual([r["id"] for r in event["review"]], [4, 2])
        self.assertEqual(plan["work"], ["D04", "D01"])
        receipt = event["review_id"]
        records = self.call(review_id=receipt)
        self.assertEqual([r["id"] for r in records["records"]], [1, 2, 4])
        self.assertEqual(records["records"][0]["correction"], "Use a weekly schedule")
        rules = self.call(intent_cursor=records["intent_cursor"])
        files = self.call(patch_cursor=records["patch_cursor"])
        evidence = str((event, continuity, plan, records, rules, files))
        self.assertIn("shared.py", evidence)
        self.assertIn("Always include the date.", evidence)
        self.assertIn("Exporter", evidence)
        for private in (
            "Private sibling",
            "Independent work",
            "private.py",
            "Secret format",
        ):
            self.assertNotIn(private, evidence)
        before = self.board.seq
        with self.assertRaisesRegex(ValueError, "review path"):
            self.call(self.keep(2), self.keep(5))
        self.assertEqual(self.board.seq, before)
        self.assertEqual(self.board.reviews.sources, {2: 1, 4: 1, 5: 1})
        self.call(
            dict(id=1, revision=2, decision="Use a weekly schedule"),
            self.keep(2),
            self.keep(4),
        )
        self.assertEqual(self.call(review_id=receipt)["total"], 0)
        self.finish()
        self.assertEqual(self.c.work, (6,))
        self.assertEqual(self.board.reviews.sources, {5: 1})

    def test_input_edit_after_portable_compaction_recovers_only_the_selected_checks(
        self,
    ):
        self.portable()
        event, _, _ = self.edit_input()
        self.call(dict(id=1, revision=2, decision="Use a weekly schedule"))
        self.c.observed_compaction()
        restored = self.call(review_cursor="current")
        (opened,) = restored["open_reviews"]
        self.assertEqual(opened["review_id"], event["review_id"])
        self.assertEqual(opened["review_count"], 2)
        self.assertEqual(restored["decision_context"]["work"], ["D04", "D01"])
        self.assertNotIn("Private sibling", str(restored))
        with self.assertRaisesRegex(ValueError, "review path"):
            self.call(self.keep(5))
        self.call(self.keep(2), self.keep(4))
        self.finish()
        self.assertEqual(self.board.reviews.sources, {5: 1})

    def test_full_path_cannot_fall_back_to_an_unrestricted_edit(self):
        event, _, _ = self.edit_input(3)
        self.assertEqual(event["outside_count"], 0)
        self.assertEqual(event["review_path"], 4)
        self.assertIsNone(self.board.path_review(3, 4))
        with self.assertRaisesRegex(ValueError, "review path"):
            self.call(choice("Unrelated work"))
        self.call(
            dict(id=3, revision=2, decision="Use a weekly schedule"), self.keep(4)
        )
        self.finish()
        self.assertFalse(self.board.reviews.sources)

    def test_request_row_keeps_a_path_even_when_the_menu_would_deduplicate_it(self):
        self.board.correct(self.board.rows[3], "Compare by site")
        self.assertIsNone(self.board.path_review(3, 4))
        path = self.board.path_review(3, 4, include_full=True)
        self.assertEqual(path.nodes, (4, 3))
        event, _, _ = launch(self, path)
        self.assertEqual(event["review_path"], 4)
        self.assertEqual(event["outside_count"], 0)
        with self.assertRaisesRegex(ValueError, "review path"):
            self.call(choice("Unrelated work"))

    def test_other_edit_still_owns_the_report(self):
        self.board.correct(self.board.rows[3], "Check sources")
        event, _, _ = self.edit_input()
        self.assertTrue(event["read_only_tip"])
        self.assertEqual([item["id"] for item in event["review"]], [2])
        with self.assertRaisesRegex(ValueError, "review path"):
            self.call(self.keep(4))
        self.call(
            dict(id=1, revision=2, decision="Use a weekly schedule"), self.keep(2)
        )
        self.finish()
        self.assertEqual(self.board.reviews.sources, {4: 3, 5: 1})

    def test_edit_from_a_running_turn_waits_for_actual_delivery(self):
        self.begin("ongoing", (6,))
        before = self.board.impact(self.board.rows[1])
        path = self.board.edit_path(before, 4)
        self.b.correct(before[0], "New schedule", expected=before, path=path)
        request = json.loads(self.b.writer.write.call_args.args[0])
        self.assertEqual(request["method"], "turn/steer")
        self.b.server(encode(dict(id=request["id"], result=dict(turnId="ongoing"))))
        self.assertIsNone(self.c.review_path)
        self.assertEqual(self.c.focus, (6,))
        self.notify(
            "item/completed",
            turnId="ongoing",
            item=dict(type="userMessage", content=request["params"]["input"]),
        )
        self.assertEqual(self.c.review_path.nodes, (4, 2, 1))
        self.assertEqual(self.c.focus, (4, 1))
        with self.assertRaisesRegex(ValueError, "review path"):
            self.call(self.keep(5))
        self.finish("interrupted")
        self.assertEqual(self.c.work, (6,))
        self.assertEqual(self.board.reviews.sources, {2: 1, 4: 1, 5: 1})

    def test_reject_stale_scope_and_roll_back_unsubmitted_edits(self):
        board = self.board
        before = board.impact(board.rows[1])
        path = board.edit_path(before, 4)
        for method, effect in (
            ("path_review", ValueError("Changed")),
            ("repair_event", OSError("Cannot prepare")),
        ):
            target = self.b if method == "repair_event" else board
            with patch.object(target, method, side_effect=effect), self.assertRaises(
                type(effect)
            ):
                self.b.correct(before[0], "New", expected=before, path=path)
            self.b.writer.write.assert_not_called()
            self.assertEqual(board.rows[1]["value"]["decision"], "Split")
            self.assertFalse(board.reviews.sources)
            before = board.impact(board.rows[1])
        self.b.writer.write.side_effect = OSError
        with self.assertRaisesRegex(ValueError, "Send failed"):
            self.b.correct(before[0], "New", expected=before, path=path)
        self.assertFalse(board.reviews.sources)
        self.assertFalse(self.b.submissions)
        before = board.impact(board.rows[1])
        board.record(
            dict(
                decisions=[
                    dict(id=4, revision=board.rows[4]["revision"], depends_on=[3])
                ]
            )
        )
        now = board.seq
        with self.assertRaisesRegex(ValueError, "Impact changed"):
            self.b.correct(before[0], "New", expected=before, path=path)
        self.assertEqual(board.seq, now)
        self.assertFalse(board.reviews.sources)

    def test_approval_changes_the_live_path_and_the_quote_owners(self):
        self.seed(
            dict(quote="Label each series.", nodes=[3, 4, 5]),
            dict(quote="Export a table.", nodes=[3]),
        )
        path, _ = self.open_path()
        initial = self.call(review_cursor="current")
        self.assertNotIn("read_only_tip", initial["open_reviews"][0])
        self.call(self.keep(4, depends_on=[2]))
        current = self.call(review_cursor="current")
        self.assertTrue(current["open_reviews"][0]["read_only_tip"])
        self.assertNotIn("decision_context", current)
        page = self.call(review_id=path.receipt)
        (rule,) = self.call(intent_cursor=page["intent_cursor"])["intents"]
        self.assertEqual(rule["nodes"], [4])
        self.assertEqual(rule["other_node_count"], 2)
        self.assertNotIn("Exporter", str(page))
        self.assertEqual(self.c.work, (6,))

    def test_confirmed_input_drops_disconnected_pages_in_portable_review(self):
        self.portable()
        self.seed(dict(quote="Check the score.", nodes=[2]))
        self.save("score.py", "score", [2])
        self.c.use((6,))
        path, (_, _, start) = self.open_path()
        page = self.call(review_id=path.receipt)
        self.assertIn("score.py", str(self.call(patch_cursor=page["patch_cursor"])))
        retained = self.call(review_cursor="current")
        self.assertNotIn("work_cursor", retained)
        self.assertEqual(retained["decision_context"], start)
        self.assertIn(
            "Check the score.", str(self.call(intent_cursor=page["intent_cursor"]))
        )
        saved = self.call(self.keep(4, depends_on=[3]))
        fresh = self.call(review_cursor="current")
        self.assertEqual(fresh["decision_context"], saved["decision_context"])
        (opened,) = fresh["open_reviews"]
        self.assertTrue(opened["read_only_tip"])
        self.assertEqual(opened["review_count"], 1)
        self.assertNotIn("score.py", str(fresh))
        self.assertNotIn("Check the score.", str(fresh))
        for field in ("intent_cursor", "patch_cursor", "review_cursor"):
            cursor = start[field] if field == "review_cursor" else page[field]
            with self.assertRaises(ValueError):
                self.call(**{field: cursor})
        with self.assertRaisesRegex(ValueError, "review path"):
            self.call(self.keep(2))
        self.assertEqual(self.c.work, (6,))

    def test_portable_compaction_loses_the_first_write_but_not_the_open_review(self):
        self.portable()
        self.open_path()
        self.c.observed_compaction()
        # No path change yet. The original submission is still sufficient.
        saved = self.call(self.keep(4, depends_on=[2]))
        self.assertEqual(saved["saved"], [dict(id=4, revision=3)])
        self.c.observed_compaction()
        before = self.board.seq
        pending = self.keep(2)
        conflict = self.call(pending)
        self.assertIn("Inputs changed", conflict["error"])
        self.assertEqual(self.board.seq, before)
        self.assertEqual(conflict["decision_context"], saved["decision_context"])
        self.assertNotIn("work_cursor", conflict)
        self.assertEqual(self.call(pending)["saved"], [dict(id=2, revision=3)])
        self.assertEqual(self.c.work, (6,))

    def test_portable_review_rejects_a_write_after_the_recovered_rule_changes(self):
        self.portable()
        first, _ = self.joined_report()
        launch(self, first)
        self.seed(dict(quote="Use seconds.", nodes=[4]))
        current = self.call(review_cursor="current")
        self.assertIn("Use seconds.", str(current["decision_context"]))
        self.seed(dict(quote="Always give the sample count.", nodes=[4]))
        before = self.board.seq
        conflict = self.call(self.keep(2))
        self.assertIn("Inputs changed", conflict["error"])
        self.assertIn("sample count", str(conflict["decision_context"]))
        self.assertNotIn("work_cursor", conflict)
        self.assertEqual(self.board.seq, before)
        self.seed(dict(quote="Do not upload raw scores.", nodes=[5]))
        accepted = self.call(self.keep(2))
        self.assertNotIn("raw scores", str(accepted))
        self.assertEqual(accepted["saved"], [dict(id=2, revision=3)])
        self.assertEqual(
            self.call(review_cursor="current"), dict(open_reviews=[], review_total=0)
        )
        self.assertEqual(self.c.work, (6,))

    def test_portable_review_refresh_failure_cannot_undo_a_commit(self):
        self.portable()
        self.open_path()
        with patch.object(
            self.c, "portable_selection", side_effect=ValueError("Changed")
        ):
            result = self.call(self.keep(4))
        self.assertEqual(
            result, dict(saved=[dict(id=4, revision=3)], work_notice="Changed")
        )
        self.assertFalse(self.board.rows[4]["needs_review"])
        refreshed = self.call(review_cursor="current")["decision_context"]
        self.assertEqual(refreshed["choices"][0]["revision"], 3)
        self.assertEqual(self.c.work, (6,))

    def test_compact_receipt_preserves_longer_pages_without_collecting_cursors(self):
        self.portable()
        tip = 2
        for n in range(15):
            tip = self.add_choice(str(n) + "界" * 232, tip)
        self.seed(
            *(dict(quote=f"Rule {i} " + "界" * 227, nodes=[tip]) for i in range(7))
        )
        self.board.correct(self.board.rows[1], "<" * 1200)
        path = self.board.path_review(1, tip)
        launch(self, path)
        written = self.call(self.keep(tip))
        current = self.call(review_cursor="current")
        self.assertLessEqual(
            max(projected_bytes(current), tool_bytes(current)) + 64, 4096
        )
        first, second = written["decision_context"], current["decision_context"]
        self.assertGreater(len(first["choices"]), len(second["choices"]))
        self.assertNotEqual(first["decision_cursor"], second["decision_cursor"])
        for packet in (first, second):
            for field in ("decision_cursor", "intent_cursor", "review_cursor"):
                page = self.call(**{field: packet[field]})
                self.assertLessEqual(tool_bytes(page), 8192)
        count = len(self.c.input_pages)
        for _ in range(4):
            self.assertEqual(self.call(review_cursor="current"), current)
            self.assertEqual(len(self.c.input_pages), count)
        self.call(self.keep(2))
        for packet in (first, second):
            with self.assertRaises(ValueError):
                self.call(decision_cursor=packet["decision_cursor"])

    def test_portable_reply_follows_the_refreshed_report_after_compaction(self):
        self.portable()
        self.begin("edit", (6,), project=False)
        self.change()
        self.finish()
        launch(self, self.board.path_review(1, 4))
        self.call(self.keep(2), self.keep(4))
        self.c.reply = "The interval report is ready."
        self.finish()
        self.c.observed_compaction()
        for n in (1, 2, 4, 5):
            view = Composer(self.board)
            view.use([n])
            plan = view.project("answer", 128000, 1)
            if n == 4:
                self.assertEqual(plan["reply_nodes"]["review"], ["D04"])
            else:
                self.assertIn("review", plan["omit"])

    def test_portable_review_retires_the_tip_without_reverting_to_saved_work(self):
        self.portable()
        path, _ = self.open_path()
        saved = self.call(dict(id=4, revision=2, review="retire"))
        self.assertEqual(saved["decision_context"]["work"], ["D01"])
        current = self.call(review_cursor="current")
        self.assertEqual(current["decision_context"]["work"], ["D01"])
        self.assertNotIn("Independent work", str(current))
        self.assertTrue(current["open_reviews"][0]["read_only_tip"])
        self.assertEqual(
            [r["id"] for r in self.call(review_id=path.receipt)["records"]], [1]
        )
        self.finish()
        self.assertEqual(Composer(self.board).work, (6,))

    def test_source_correction_and_shared_quotes_only_for_this_path(self):
        self.seed(
            dict(quote="Keep the unit constant.", nodes=[2, 5]),
            dict(quote="Export to a private table.", nodes=[5]),
            dict(quote="Use the deployment layout.", nodes=[6]),
            dict(quote="Keep observations local.", project=True),
        )
        self.board.record(dict(decisions=[dict(id=4, revision=1, links=[5])]))
        self.c.compacted = ("unrelated older message",)
        path, (event, continuity, plan) = self.open_path()
        self.assertEqual(path.nodes, (4, 2, 1))
        self.assertEqual([r["id"] for r in event["review"]], list(path.nodes))
        self.assertEqual(event["review_id"], path.receipt)
        self.assertEqual(event["outside_count"], 1)
        self.assertTrue(event["correction"])
        self.assertEqual(plan["work"], ["D04", "D01"])
        self.assertEqual(self.c.work, (6,))
        self.assertFalse(self.c.sources)
        self.assertFalse(self.c.patch_scope())
        packet = self.call(review_id=path.receipt)
        notes = self.call(intent_cursor=packet["intent_cursor"])["intents"]
        self.assertEqual({i["id"] for i in notes}, {1, 4})
        shared = next(i for i in notes if i["id"] == 1)
        self.assertEqual(shared["nodes"], [2])
        self.assertEqual(shared["other_node_count"], 1)
        data = str((event, continuity, plan, packet, notes))
        for hidden in (
            "Private sibling",
            "Independent work",
            "private table",
            "deployment layout",
            "older message",
        ):
            self.assertNotIn(hidden, data)
        self.assertIn("Exporter", data)
        self.assertEqual(
            self.call(review_cursor="current")["open_reviews"][0]["review_count"], 3
        )
        self.assertEqual(
            self.call(
                dict(id=1, revision=2, decision="One household per fold"),
                self.keep(2),
                self.keep(4),
            )["saved"],
            [dict(id=n, revision=self.board.rows[n]["revision"]) for n in (1, 2, 4)],
        )
        self.assertFalse(self.call(review_cursor="current")["open_reviews"])
        self.assertEqual(self.call(review_id=path.receipt)["total"], 0)
        self.finish()
        self.assertIsNone(self.c.review_path)
        self.assertEqual(self.c.work, (6,))
        self.assertEqual(self.board.reviews.sources, {5: 1})
        self.assertIsNone(self.board.path_review(1, 5))
        self.assertEqual(
            self.board.record(dict(decisions=[], review_id=path.receipt))["records"][0][
                "id"
            ],
            5,
        )

    def test_no_ambient_or_cross_receipt_reads_or_writes_even_in_one_batch(self):
        path, _ = self.open_path()
        for fields in (
            {},
            dict(after_id=0),
            dict(after_intent_id=0),
            dict(review_id=path.receipt + 1),
            dict(work_cursor="current"),
            dict(branch_cursor="current"),
            dict(workspace_repair=dict(id=5, revision=2)),
            dict(review_id=path.receipt, candidate_page=dict(intent_id=1)),
            dict(
                review_id=path.receipt,
                replacement_result=dict(id=5, revision=2, source=3),
            ),
            dict(intents=[dict(id=1, revision=1, retire=True)]),
        ):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.call(**fields)
        seq = self.board.seq
        for bad in (
            self.keep(5),
            self.keep(4, depends_on=[5]),
            choice("New work", 2),
            dict(id=3, revision=1, title="A new title"),
            dict(id=6, revision=1, links=[1]),
        ):
            with self.subTest(bad=bad), self.assertRaisesRegex(
                ValueError, "review path"
            ):
                self.call(self.keep(2), bad)
            self.assertEqual(self.board.seq, seq)
        with self.assertRaisesRegex(ValueError, "chat turn"):
            self.call(self.keep(4), review_id=path.receipt)
        self.call(self.keep(2))
        self.c.project("review", 128000)
        with self.assertRaisesRegex(ValueError, "review path"):
            self.call(dict(id=2, revision=3, title="Already confirmed"))
        self.assertEqual(
            [r["id"] for r in self.call(review_id=path.receipt)["records"]], [1, 4]
        )
        self.finish("interrupted")
        self.assertEqual(self.c.work, (6,))
        self.assertEqual(self.board.local_pending(1), [4, 5])

    def test_retired_host_moves_just_its_pending_card_without_adding_an_edge(self):
        self.begin("edit", (6,))
        self.call(dict(choice("Average per session", 1), id=2, revision=1))
        receipt = self.change()
        self.call(
            dict(id=2, revision=self.board.rows[2]["revision"], review="retire"),
            review_id=receipt,
        )
        self.finish()
        path = self.board.path_review(1, 4)
        self.assertEqual(path.nodes, (4,))
        self.assertEqual(path.receipt, receipt)
        self.assertEqual(self.board.reviews.inherited[1], {4: 2})
        original, transferred = self.board.path_before(path)
        self.assertEqual((original["id"], transferred["review_via"]), (1, 2))
        self.assertEqual(transferred["id"], 4)
        event, _, plan = launch(self, path)
        self.assertEqual(event["review_count"], 1)
        self.assertEqual(plan["work"], ["D04", "D01"])
        (item,) = self.call(review_id=receipt)["records"]
        self.assertEqual(item["retired_inputs"], [2])
        self.assertEqual(item["depends_on"], [3])
        self.call(self.keep(4, depends_on=[1, 3]))
        self.assertEqual(self.board.local_pending(1), [5])
        self.assertEqual(self.board.rows[4]["value"]["depends_on"], [1, 3])
        self.finish()
        self.assertEqual(self.c.work, (6,))

    def test_oversize_correction_never_reuses_full_map_detail_cursors(self):
        self.board.correct(self.board.rows[1], "Long correction. " * 450)
        path = self.board.path_review(1, 4)
        read = dict(decisions=[], review_id=path.receipt)
        full = self.board.record(read)["records"][0]["record_cursor"]
        launch(self, path)
        packet = self.call(review_id=path.receipt)
        token = packet["records"][0]["record_cursor"]
        self.assertNotEqual(token, full)
        with self.assertRaises(ValueError):
            self.call(record_cursor=full)
        with self.assertRaises(ValueError):
            self.board.record(dict(decisions=[], record_cursor=token))
        while token:
            detail = self.call(record_cursor=token)
            self.assertEqual(detail["id"], 1)
            self.assertLessEqual(tool_bytes(detail), 8192)
            token = detail.get("record_cursor")
        self.finish()
        self.assertEqual(
            self.board.record(dict(decisions=[], record_cursor=full))["id"], 1
        )

    def test_files_are_paged_by_tip_and_joint_patches_must_fit_wholly(self):
        for i, (name, nodes) in enumerate(
            [
                ("shared.py", (2, 4)),
                ("outside.py", (4, 5)),
                ("sibling.py", (5,)),
                ("source.py", (1,)),
                ("common.py", (4,)),
                ("common.py", (5,)),
            ]
        ):
            self.save(name, f"edit-{i}", nodes)
        for n in (2, 4):
            for i in range(19):
                self.save(f"stage{n}/{i}.py", f"stage-{n}-{i}", (n,))
        self.c.use((6,))
        path, (_, continuity, _) = self.open_path()
        page = self.call(review_id=path.receipt)
        self.assertIn("patch_cursor", page)
        seen = []
        token = page["patch_cursor"]
        while cursor := page.get("patch_cursor"):
            page = self.call(patch_cursor=cursor)
            self.assertTrue(page["review_only"])
            self.assertEqual(page["review_id"], path.receipt)
            self.assertLessEqual(max(projected_bytes(page), tool_bytes(page)), 8192)
            seen.extend(groups(page))
        self.assertTrue(all("D04" in nodes for _, nodes in seen[:12]))
        self.assertCountEqual(
            seen,
            [
                ("shared.py", ("D02", "D04")),
                ("common.py", ("D04",)),
                ("source.py", ("D01",)),
                *(
                    (f"stage{n}/{i}.py", (f"D{n:02}",))
                    for n in (2, 4)
                    for i in range(19)
                ),
            ],
        )
        initial = groups(continuity)
        while cursor := continuity.get("patch_cursor"):
            continuity = self.call(patch_cursor=cursor)
            initial.extend(groups(continuity))
        self.assertCountEqual(initial, [g for g in seen if g[0] != "source.py"])
        self.call(self.keep(2))
        with self.assertRaises(ValueError):
            self.call(patch_cursor=token)
        self.c.project("review", 128000)
        new = self.call(review_id=path.receipt)
        self.assertEqual(
            self.call(patch_cursor=new["patch_cursor"])["patch_group_total"], 21
        )
        self.steer(6)
        with self.assertRaises(ValueError):
            self.call(patch_cursor=new["patch_cursor"])
        self.assertEqual(self.call(review_id=path.receipt)["total"], 3)

    def test_selected_tip_is_in_first_batch_even_when_it_overflows(self):
        tip = 2
        for n in range(40):
            tip = self.add_choice(f"Rule {n} " + "Keep counts per household. " * 8, tip)
        path, (event, continuity, _) = self.open_path(tip)
        self.assertEqual(event["review"][0]["id"], tip)
        self.assertEqual(event["review_count"], 42)
        self.assertLessEqual(projected_bytes(continuity), 4096)
        after, seen = 0, []
        while True:
            page = self.call(review_id=path.receipt, after_id=after)
            self.assertLessEqual(max(tool_bytes(page), projected_bytes(page)), 8192)
            self.assertEqual(page["total"], 42)
            seen.extend(row["id"] for row in page["records"])
            if not (after := page.get("next_after_id")):
                break
        self.assertEqual(seen, sorted(path.nodes))
        self.assertEqual(self.c.work, (6,))

    def test_confirming_the_tip_keeps_the_owners_of_its_current_rules(self):
        self.seed(dict(quote="Label each series.", nodes=[3, 4, 5]))
        path, (_, _, before) = self.open_path()
        self.call(self.keep(4))
        after = self.c.project("review", 128000)["context"]
        self.assertEqual(after["user_intent"], before["user_intent"])
        (rule,) = after["user_intent"]
        self.assertEqual(rule["nodes"], ["D03", "D04"])
        self.assertEqual(rule["other_node_count"], 1)
        self.call(self.keep(2))
        self.assertEqual(self.call(review_id=path.receipt)["total"], 1)

    def joined_report(self, *, confirm=True):
        source = self.add_choice("Choose a reference population")
        self.add_choice("Separate appendix", source)
        self.board.record(dict(decisions=[dict(id=3, revision=1, depends_on=[source])]))
        for n in (1, source):
            self.board.record(
                dict(decisions=[dict(choice(f"Revised input {n}"), id=n, revision=1)]),
                turn=f"edit-{n}",
            )
        if confirm:
            self.board.record(dict(decisions=[self.keep(4)]))
        return tuple(self.board.path_reviews(4))

    def test_review_another_input_before_the_report_is_confirmed(self):
        self.seed(
            dict(quote="Show units on both axes.", nodes=[4]),
            dict(quote="Remove IDs from downloads.", nodes=[5]),
        )
        for name, owners in [
            ("metric.py", (2,)),
            ("labels.py", (3,)),
            ("join.py", (3, 4)),
            ("report.py", (4,)),
        ]:
            self.save(name, name, owners)
        self.c.use((6,))
        own, first, second = self.joined_report(confirm=False)
        self.assertEqual([p.source for p in (own, first, second)], [3, 1, 7])
        self.assertEqual([p.nodes for p in (own, first, second)], [(4,), (2,), (3,)])
        self.assertEqual([p.outside for p in (own, first, second)], [0, 1, 1])
        self.assertFalse(own.read_only_tip)
        self.assertTrue(first.read_only_tip and second.read_only_tip)
        original = self.board.rows[4].copy()
        event, continuity, plan = launch(self, second)
        self.assertEqual(plan["work"], ["D04", "D07"])
        self.assertEqual(plan["choices"][0]["status"], "needs_review")
        self.assertTrue(event["read_only_tip"])
        self.assertEqual([r["id"] for r in event["review"]], [3])
        self.assertEqual(plan["user_intent"][0]["nodes"], ["D04"])
        catalog = self.call(review_cursor="current")["open_reviews"]
        self.assertEqual([r["review_id"] for r in catalog], [second.receipt])
        self.assertTrue(catalog[0]["read_only_tip"])
        details = self.call(review_cursor=plan["review_cursor"])
        self.assertEqual([r["id"] for r in details["pending"]], ["D03"])
        self.assertEqual([r["id"] for r in details["review_changes"]], ["D07"])
        files = self.call(patch_cursor=details["patch_cursor"])
        self.assertEqual([r["path"] for r in files["past_patches"]], ["labels.py"])
        page = self.call(review_id=second.receipt)
        self.assertEqual([r["id"] for r in page["records"]], [3])
        visible = str((event, continuity, plan, catalog, details, files, page))
        for name in (
            "Compare",
            "Score",
            "metric.py",
            "join.py",
            "report.py",
            "Remove IDs",
            "Separate appendix",
            "Private sibling",
        ):
            self.assertNotIn(name, visible)
        seq = self.board.seq
        for other in (2, 4, 5, 8):
            with self.assertRaisesRegex(ValueError, "review path"):
                self.call(self.keep(3), self.keep(other))
            self.assertEqual(self.board.seq, seq)
        with self.assertRaises(ValueError):
            self.call(review_id=own.receipt)
        self.call(self.keep(3))
        self.assertFalse(self.call(review_cursor="current")["open_reviews"])
        self.finish()
        self.assertEqual(self.board.rows[4], original)
        self.assertEqual(self.board.reviews.sources, {2: 1, 4: 3, 5: 1, 8: 7})
        self.assertEqual(self.c.work, (6,))
        updated, remaining = self.board.path_reviews(4)
        self.assertEqual(remaining, first)
        self.assertEqual(updated.receipt, own.receipt)
        self.assertEqual(updated.nodes, (4,))
        # D03 was just confirmed. The older preview is no longer current.
        self.assertNotEqual(updated.revisions, own.revisions)
        with self.assertRaisesRegex(ValueError, "Review changed"):
            self.b.review(own.source, [], path=own)
        launch(self, first)
        self.call(self.keep(2))
        self.finish()
        self.assertEqual(self.board.rows[4], original)
        self.assertEqual(self.c.work, (6,))
        # With no other reachable edit, the full review covers just D04.
        self.assertEqual(list(self.board.path_reviews(4)), [])

    def test_two_edits_on_a_kept_report_never_share_old_wording_or_pending_files(self):
        self.seed(
            dict(quote="Show the units on the chart.", nodes=[4, 6]),
            dict(quote="Use a household mean.", nodes=[2]),
            dict(quote="Only for the raw export.", nodes=[5]),
        )
        for name, nodes in [
            ("score.py", (2,)),
            ("labels.py", (3,)),
            ("combined.py", (2, 3)),
            ("chart.py", (4,)),
            ("export.py", (5,)),
        ]:
            self.save(name, name, nodes)
        self.c.use((6,))
        first, second = self.joined_report()
        self.assertEqual([p.nodes for p in (first, second)], [(2,), (3,)])
        self.assertEqual([p.outside for p in (first, second)], [1, 1])
        original = self.board.rows[4].copy()
        event, continuity, plan = launch(self, first)
        self.assertTrue(event["read_only_tip"])
        self.assertEqual(event["review_path"], 4)
        self.assertEqual([r["id"] for r in event["review"]], [2])
        self.assertEqual(plan["work"], ["D04", "D01"])
        self.assertEqual(plan["choices"][0]["decision"], "Compare")
        self.assertEqual(continuity["user_intent"], plan["user_intent"])
        self.assertEqual(plan["user_intent"][0]["nodes"], ["D04"])
        self.assertEqual(plan["user_intent"][0]["other_node_count"], 1)
        (catalog,) = self.call(review_cursor="current")["open_reviews"]
        self.assertTrue(catalog["read_only_tip"])
        self.assertEqual((catalog["review_path"], catalog["review_count"]), (4, 1))
        page = self.call(review_id=first.receipt)
        self.assertEqual([r["id"] for r in page["records"]], [2])
        rules = self.call(intent_cursor=page["intent_cursor"])
        self.assertEqual([i["nodes"] for i in rules["intents"]], [[4], [2]])
        details = self.call(review_cursor=plan["review_cursor"])
        self.assertEqual([r["id"] for r in details["pending"]], ["D02"])
        self.assertEqual(
            details["review_changes"],
            [
                dict(
                    id="D01", revision=2, previous_revision=1, previous_decision="Split"
                )
            ],
        )
        patches = self.call(patch_cursor=details["patch_cursor"])
        self.assertEqual([p["path"] for p in patches["past_patches"]], ["score.py"])
        evidence = str((event, continuity, plan, page, rules, details, patches))
        for hidden in (
            "labels.py",
            "combined.py",
            "export.py",
            "Only for the raw export.",
            "Private sibling",
            "Exporter",
            "Separate appendix",
        ):
            self.assertNotIn(hidden, evidence)
        seq = self.board.seq
        for bad in (self.keep(4), self.keep(3), self.keep(5), self.keep(8)):
            with self.assertRaisesRegex(ValueError, "review path"):
                self.call(self.keep(2), bad)
            self.assertEqual(self.board.seq, seq)
        with self.assertRaises(ValueError):
            self.call(review_id=second.receipt)
        self.call(self.keep(2))
        self.assertNotIn("review_cursor", self.c.project("review", 128000)["context"])
        self.assertFalse(self.call(review_cursor="current")["open_reviews"])
        self.finish()
        self.assertEqual(self.board.rows[4], original)
        self.assertEqual(self.c.work, (6,))
        self.assertEqual(self.board.reviews.sources, {3: 7, 5: 1, 8: 7})
        self.assertIsNone(self.board.path_review(1, 4))
        self.assertEqual(list(self.board.path_reviews(4)), [second])
        _, _, second_plan = launch(self, second)
        self.assertEqual(second_plan["work"], ["D04", "D07"])
        self.call(self.keep(3))
        self.finish()
        self.assertEqual(self.board.reviews.sources, {5: 1, 8: 7})
        self.assertEqual(self.c.work, (6,))

    def test_confirmed_report_rules_still_constrain_premise_writes(self):
        first, _ = self.joined_report()
        launch(self, first)
        self.c.basis = self.c.cache.basis
        self.seed(dict(quote="Use the same units on both axes.", nodes=[4]))
        seq = self.board.seq
        self.assertIn("Inputs changed", self.call(self.keep(2))["error"])
        self.assertEqual(self.board.seq, seq)
        packet = self.c.project("review", 128000)["context"]
        self.assertIn("same units", str(packet["user_intent"]))
        self.c.basis = self.c.cache.basis
        self.seed(dict(quote="Keep the export private.", nodes=[5]))
        self.assertEqual(self.call(self.keep(2))["saved"][0]["id"], 2)
        self.assertEqual(self.board.reviews.sources, {3: 7, 5: 1, 8: 7})

    def test_changing_a_premise_reopens_the_report_under_a_separate_review(self):
        first, second = self.joined_report()
        launch(self, first)
        result = self.call(dict(choice("Weight by duration", 1), id=2, revision=2))
        self.assertEqual(result["omitted_review_count"], 1)
        self.assertNotIn("reviews", result)
        self.assertEqual(self.board.reviews.sources, {3: 7, 4: 2, 5: 1, 8: 7})
        request = self.c.project("review", 128000)["context"]
        self.assertEqual(request["choices"][0]["review_from"], "D02")
        self.assertNotIn("review_cursor", request)
        with self.assertRaisesRegex(ValueError, "review path"):
            self.call(self.keep(4))
        self.assertFalse(self.call(review_cursor="current")["open_reviews"])
        self.finish()
        self.assertEqual(self.c.work, (6,))

    def test_only_a_pending_correction_survives_the_first_pass(self):
        self.board.correct(self.board.rows[1], "Evaluate by household")
        self.board.record(dict(decisions=[self.keep(2), self.keep(4), self.keep(5)]))
        path = self.board.path_review(1, 4)
        self.assertEqual(path.nodes, (1,))
        self.assertEqual(path.outside, 0)
        event, _, plan = launch(self, path)
        self.assertTrue(event["read_only_tip"] and event["correction"])
        self.assertEqual(plan["work"], ["D04", "D01"])
        self.call(dict(id=1, revision=2, decision="Hold out whole households"))
        self.assertFalse(self.call(review_cursor="current")["open_reviews"])
        self.finish()
        self.assertFalse(list(self.board.path_reviews(4)))

    def test_read_only_tip_has_a_revision_even_when_no_premise_changed(self):
        first, _ = self.joined_report()
        before = self.board.review_before(1)
        self.board.record(
            dict(
                decisions=[
                    dict(id=4, revision=self.board.rows[4]["revision"], depends_on=[2])
                ]
            )
        )
        self.assertEqual(self.board.path_review(1, 4).nodes, first.nodes)
        self.b.writer.reset_mock()
        with self.assertRaisesRegex(ValueError, "Review changed"):
            self.b.review(1, [], expected=before, path=first)
        self.b.writer.write.assert_not_called()

    def test_relinking_the_tip_leaves_disconnected_choices_in_the_full_review(self):
        self.save("baseline.py", "score", [2])
        self.c.use((6,))
        path, _ = self.open_path()
        cursor = self.call(review_id=path.receipt)["patch_cursor"]
        self.call(self.keep(4, depends_on=[3]))
        self.c.project("review", 128000)
        (opened,) = self.call(review_cursor="current")["open_reviews"]
        self.assertEqual(opened["review_count"], 1)
        remaining = self.call(review_id=path.receipt)
        self.assertEqual([r["id"] for r in remaining["records"]], [1])
        self.assertNotIn("patch_cursor", remaining)
        with self.assertRaises(ValueError):
            self.call(patch_cursor=cursor)
        seq = self.board.seq
        update = dict(id=1, revision=2, decision="Use household folds")
        with self.assertRaisesRegex(ValueError, "review path"):
            self.call(update, self.keep(2))
        self.assertEqual(self.board.seq, seq)
        self.call(update)
        self.assertFalse(self.call(review_cursor="current")["open_reviews"])
        self.finish()
        full = self.board.record(dict(decisions=[], review_id=path.receipt))
        self.assertEqual([r["id"] for r in full["records"]], [2, 5])
        self.assertEqual(self.c.work, (6,))

    def test_retiring_the_tip_keeps_only_the_unconfirmed_edit(self):
        path, _ = self.open_path()
        self.call(dict(id=4, revision=2, review="retire"))
        self.c.project("review", 128000)
        remaining = self.call(review_id=path.receipt)
        self.assertEqual([r["id"] for r in remaining["records"]], [1])
        with self.assertRaisesRegex(ValueError, "review path"):
            self.call(self.keep(2))
        self.assertEqual(self.board.local_pending(1), [2, 5])

    def test_report_reply_never_belongs_to_the_shared_source_or_a_sibling(self):
        self.begin("edit", (6,))
        self.change()
        self.finish()
        launch(self, self.board.path_review(1, 4))
        self.call(self.keep(2), self.keep(4))
        self.c.project("review", 128000)
        self.c.reply = "The interval report is ready."
        self.finish()
        for n in (1, 2, 4, 5):
            view = Composer(self.board)
            view.use([n])
            recent = view.project("next", 128000, assistant_turns=["review"])
            compact = view.project("next", 128000, 1)
            if n == 4:
                self.assertEqual(recent["context"]["recent_assistant_nodes"], [["D04"]])
                self.assertEqual(compact["reply_nodes"]["review"], ["D04"])
            else:
                self.assertIn("review", recent["omit"])
                self.assertIn("review", compact["omit"])
                self.assertNotIn("interval report", str(compact))

    def test_unfinished_review_reply_does_not_return_after_later_confirmation(self):
        path, _ = self.open_path()
        self.c.basis = self.c.cache.basis
        self.c.reply = "Waiting for the report."
        self.finish()
        self.c.use((5,))
        self.assertIn("review", self.c.project("next", 128000)["omit"])
        self.finish()
        self.board.record(dict(decisions=[self.keep(4)]), review=(1, path.receipt))
        self.c.use((4,))
        self.assertIn("review", self.c.project("later", 128000, 1)["omit"])

    def test_inherited_review_reply_checks_a_disconnected_input_only_when_read(self):
        self.begin("edit", (6,))
        self.call(dict(choice("Session mean", 1), id=2, revision=1))
        receipt = self.change()
        self.call(
            dict(id=2, revision=self.board.rows[2]["revision"], review="retire"),
            review_id=receipt,
        )
        self.finish()
        launch(self, self.board.path_review(1, 4))
        self.call(self.keep(4, depends_on=[3]))
        self.c.project("review", 128000)
        self.c.reply = "Report checked against the split."
        self.finish()
        for i in range(4):
            self.begin(f"answer-{i}", (4,))
            self.c.reply = f"More recent answer {i}."
            self.finish()
        self.begin("ask", (4,), project=False)
        visible = self.c.project("ask", 128000, assistant_turns=["review"])
        self.assertIn(1, self.c.cache.delivered_basis(visible).paths)
        first = self.c.project("ask", 128000, 1)
        self.assertNotIn(1, self.c.cache.delivered_basis(first).paths)
        self.call(reply_cursor=first["context"]["reply_cursor"])
        expanded = self.c.project("ask", 128000, 1)
        self.assertIn("review", expanded["reply_nodes"])
        self.c.basis = self.c.cache.delivered_basis(expanded)
        self.assertIn(1, self.c.basis.paths)
        self.assertNotIn("D01", str(expanded["context"]))
        self.board.record(
            dict(decisions=[dict(choice("Rebalance"), id=1, revision=2)]),
            turn="elsewhere",
        )
        self.assertIn("Inputs changed", self.call(choice("New report", 4))["error"])
        self.assertIn("review", self.c.project("ask", 128000, 1)["omit"])

    def test_path_preview_loads_only_the_relevant_history(self):
        b = self.board
        b.correct(b.rows[1], "New split")
        path = b.path_review(1, 4)
        with patch.object(b, "receipt_before", side_effect=AssertionError):
            rows = b.path_before(path)
            self.assertEqual([r["id"] for r in rows], [1, 4, 2])
            self.b.writer.reset_mock()
            wrong = [*rows[:-1], dict(rows[-1], review_owner=0)]
            with self.assertRaisesRegex(ValueError, "Review changed"):
                self.b.review(1, [], expected=wrong, path=path)
            self.b.writer.write.assert_not_called()
        full = {r["id"]: r for r in b.review_before(1)}
        self.assertIn(5, full)
        self.assertEqual(rows, [full[n] for n in (1, 4, 2)])

    def test_preview_cannot_expand_after_another_client_changes_the_choice(self):
        self.board.correct(self.board.rows[1], "New split")
        path = self.board.path_review(1, 4)
        before = self.board.review_before(1)
        dialog = Impact(SimpleNamespace(board=self.board), before, path=path)
        body = str(list(dialog.content(SimpleNamespace(board=self.board))))
        self.assertNotIn("Private sibling", body)
        self.assertIn("Compare", body)
        self.assertIn("Score", body)
        self.board.record(
            dict(decisions=[dict(id=4, revision=2, depends_on=[2, 3, 5])])
        )
        self.b.writer.reset_mock()
        with self.assertRaisesRegex(ValueError, "Review changed"):
            self.b.review(1, [], expected=before, path=path)
        self.b.writer.write.assert_not_called()
        self.assertIsNone(self.board.path_review(1, 4))

    def test_stale_retry_and_shared_input_changes_obey_the_open_path(self):
        other = self.add_choice("Another comparison", 2)
        path, _ = self.open_path()
        prior = self.board.rows[other]
        self.call(dict(choice("Measure household counts", 1), id=2, revision=2))
        self.c.project("review", 128000)
        self.assertEqual(self.board.rows[other]["revision"], prior["revision"] + 1)
        self.assertEqual(self.board.rows[other]["review_owner"], path.receipt)
        self.assertEqual(self.board.rows[5]["revision"], 2)
        self.call(dict(id=1, revision=2, decision="One household per fold"))
        self.c.project("review", 128000)
        with self.assertRaises(StaleReview) as stale:
            self.call(dict(id=4, revision=2, review="keep"))
        retry = self.b.stale_review(stale.exception)
        self.assertEqual(retry["current_review"]["total"], 1)
        self.assertEqual(retry["current_review"]["records"][0]["id"], 4)
        self.assertNotIn("Another comparison", str(retry))
        self.call(self.keep(4))
        self.assertFalse(self.call(review_cursor="current")["open_reviews"])
        self.assertEqual(set(self.board.local_pending(1)), {other, 5})


if __name__ == "__main__":
    unittest.main()
