"""Inspect the evidence for one review while working on a different branch."""

from contextlib import chdir
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from review_rule_test import ReviewProject, choice
import agent_results
import board as board_module
from board import Board
from compose import Composer
from context_pages import tool_bytes
from graph import label
from handoff import change_result, select
from impact import Impact
from reviews import StaleReview, UnreadReplacement


REPORT = "The export keeps 21 participants and one row per participant."


class ReviewReports(ReviewProject):
    # D01 -> D02 -> D04 <- D03. D05 is the unrelated working card.
    def setUp(self):
        super().setUp()
        self.cwd.mkdir(exist_ok=True)
        self.enterContext(chdir(self.cwd))
        self.enterContext(patch.dict(os.environ, CODEX_HOME=str(self.root)))
        self.other = self.add_choice("Design the cover")

    def accept(self, n=3, text=REPORT, **fields):
        plan = dict(thread=self.thread, work=[label(n)], **fields)
        change_result(plan, select(plan)["handoff"], text)
        self.board.refresh()

    def replace(self, n, text, *sources, parents=None):
        row = self.board.rows[n]
        parents = row["value"]["depends_on"] if parents is None else parents
        return dict(
            choice(text, *parents),
            id=n,
            revision=row["revision"],
            uses_results=list(sources),
        )

    def cite(self, n=4, *sources, parents=None):
        inputs = parents or [n]
        received = {}
        for source in inputs:
            packet, _ = self.c.portable_selection([source])
            received.update(agent_results.received(packet))
        item = self.replace(
            n, "Report by participant", *(sources or [3]), parents=parents
        )
        self.board.record(dict(decisions=[item]), received_results=received)

    def open_review(self, **fields):
        self.begin("edit", (self.other,))
        return self.change(**fields)

    def lookup(self, receipt, n=4, source=3, **overrides):
        request = dict(id=n, revision=self.board.rows[n]["revision"], source=source)
        return self.call(review_id=receipt, replacement_result={**request, **overrides})

    def keep(self, n):
        return dict(id=n, revision=self.board.rows[n]["revision"], review="keep")

    def rebind(self, n, *sources):
        return self.replace(n, self.board.rows[n]["value"]["decision"], *sources)

    def reports(self, packet):
        results = []
        seen = set()
        while True:
            self.assertLessEqual(tool_bytes(packet) + 64, 8192)
            for item in packet.get("agent_results", ()):
                self.assertEqual(set(item), {"node", "text", "packet_sha256"})
                results.append((item["node"], item["text"]))
            if not (cursor := packet.get("decision_cursor")):
                return results
            self.assertNotIn(cursor, seen)
            seen.add(cursor)
            packet = self.call(decision_cursor=cursor)
            self.assertEqual(packet, self.call(decision_cursor=cursor))
            self.assertTrue(packet["review_only"])

    def test_inline_citation_only_for_the_correct_pending_card(self):
        self.accept()
        self.cite()
        receipt = self.open_review()
        updated = self.replace(4, "Preserve one row per person", 3)
        self.assertNotIn(REPORT, str(self.call(after_id=0)))
        with self.assertRaisesRegex(ValueError, "received"):
            self.call(updated, review_id=receipt)
        page = self.call(review_id=receipt)
        self.assertNotIn("decision_cursor", page)
        self.assertEqual(self.reports(page), [("D03", REPORT)])
        self.assertEqual(page["review_id"], receipt)
        self.assertTrue(page["review_only"])
        self.assertEqual(self.c.focus, (self.other,))
        self.assertNotIn(REPORT, str(self.c.read_work()))
        extra = dict(choice("Independent plot", 3), uses_results=[3])
        for item in (extra, updated):
            with self.assertRaisesRegex(ValueError, "received"):
                self.call(item)
        self.call(updated, review_id=receipt)
        self.assertEqual(agent_results.cited(self.board.rows[4]), [3])
        self.assertFalse(self.board.rows[4].get("needs_review"))
        self.assertEqual(self.c.work, (self.other,))

    def test_cited_prerequisite_across_a_long_review(self):
        self.accept()
        self.cite()
        start = self.add_choice("Compare unit and window estimates", 4)
        for i in range(19):
            self.add_choice(f"Appendix {i}", start)
        self.begin("edit", (self.other,))
        (summary,) = self.call(self.replace(start, "Compare both schemes"))["reviews"]
        receipt = summary["review_id"]
        page = self.call(review_id=receipt)
        self.assertIn("next_after_id", page)
        token = page["decision_cursor"]
        last = self.call(review_id=receipt, after_id=page["next_after_id"])
        self.assertEqual(last["decision_cursor"], token)
        updated = self.replace(start + 1, "Show participant counts", 3)
        with self.assertRaisesRegex(ValueError, "received"):
            self.call(updated, review_id=receipt)
        self.assertEqual(self.reports(last), [("D03", REPORT)])
        self.call(updated, review_id=receipt)
        self.assertEqual(agent_results.cited(self.board.rows[start + 1]), [3])
        with self.assertRaisesRegex(ValueError, "changed"):
            self.call(decision_cursor=token)

    def test_graph_review_offers_the_receipt_even_when_all_choices_fit(self):
        self.accept()
        self.cite()
        self.board.correct(self.board.rows[1], "Hold out people")
        self.c.use((self.other,))
        params = {}
        launch = self.b.repair_event(
            params, self.board.rows[1], [self.board.rows[n] for n in (2, 4)]
        )
        event = json.loads(params["additionalContext"]["decision_event"]["value"])
        self.assertEqual(event["review_id"], launch.receipt[1])
        self.assertNotIn(REPORT, str(params))
        self.b.turn = "review"
        self.b.start_review("review", launch)
        self.assertEqual(
            self.reports(self.call(review_id=event["review_id"])), [("D03", REPORT)]
        )
        revised = self.replace(4, "Compare by participant", 3)
        extra = dict(choice("An unrelated report", 3), uses_results=[3])
        with self.assertRaisesRegex(ValueError, "received"):
            self.call(revised, extra)
        self.assertTrue(self.board.rows[4]["needs_review"])
        self.call(revised)
        self.assertEqual(agent_results.cited(self.board.rows[4]), [3])
        self.assertEqual(self.c.work, (self.other,))

    def test_partial_pages_only_credit_the_exact_results_read(self):
        sources = [3] + [self.add_choice(f"Reference {n}") for n in range(7)]
        texts = {n: f"Measurement {n} " + '漢"\\' * 190 for n in sources}
        for n, text in texts.items():
            self.accept(n, text)
        self.cite(4, *sources, parents=[2, *sources])
        receipt = self.open_review()
        page = self.call(review_id=receipt)
        self.assertNotIn("agent_results", page)
        first = self.call(decision_cursor=page["decision_cursor"])
        delivered = agent_results.received(first)
        self.assertTrue(delivered)
        self.assertLess(len(delivered), len(sources))
        unseen = next(n for n in sources if n not in delivered)
        with self.assertRaisesRegex(ValueError, "received"):
            self.call(self.replace(4, "Unread report", unseen), review_id=receipt)
        self.assertEqual(self.reports(page), [(label(n), texts[n]) for n in sources])
        self.call(self.replace(4, "All reports", *sources), review_id=receipt)
        self.assertEqual(agent_results.cited(self.board.rows[4]), sources)

    def test_deduplicate_and_require_current_upstream_edges_in_the_write(self):
        self.accept()
        self.cite()
        another = self.add_choice("Second caption", 4)
        self.cite(another, 3)
        receipt = self.open_review()
        page = self.call(review_id=receipt)
        self.assertEqual(self.reports(page), [("D03", REPORT)])
        with self.assertRaisesRegex(ValueError, "current, upstream"):
            self.call(
                self.replace(4, "Drop the evidence", parents=[2]),
                self.replace(another, "No longer supported", 3),
                review_id=receipt,
            )
        self.assertTrue(self.board.rows[4]["needs_review"])
        self.assertTrue(self.board.rows[another]["needs_review"])
        self.call(self.replace(another, "Both charts agree", 3), review_id=receipt)

    def test_one_missing_report_does_not_discard_an_independent_citation(self):
        self.accept()
        sibling = self.add_choice("Independent source")
        self.accept(sibling, "Second result")
        self.cite(4, 3, sibling, parents=[2, 3, sibling])
        receipt = self.open_review()
        self.assertEqual(len(self.reports(self.call(review_id=receipt))), 2)
        self.accept(sibling, None)
        current = self.call(review_id=receipt)
        chart = next(r for r in current["records"] if r["id"] == 4)
        self.assertEqual(chart["uses_results"], [3])
        self.assertEqual(chart["lost_results"], [sibling])
        self.assertEqual(self.reports(current), [("D03", REPORT)])
        with self.assertRaisesRegex(ValueError, "received"):
            self.call(
                self.replace(4, "Use the withdrawn result", sibling), review_id=receipt
            )
        self.call(self.replace(4, "Use the first result", 3), review_id=receipt)

    def test_new_assignment_with_the_same_text_never_substitutes_for_the_original(self):
        self.accept()
        self.cite()
        receipt = self.open_review()
        self.assertEqual(self.reports(self.call(review_id=receipt)), [("D03", REPORT)])
        old = self.board.results[3]["packet_sha256"]
        self.accept(access={"D03": {"allowed_read": [{"path": "private.csv"}]}})
        self.assertNotEqual(old, self.board.results[3]["packet_sha256"])
        with self.assertRaises(ValueError):
            self.call(self.replace(4, "Keep the old source", 3), review_id=receipt)
        page = self.call(review_id=receipt)
        self.assertNotIn("private.csv", str(page))
        for result in (page, self.call(after_id=3)):
            chart = next(r for r in result["records"] if r["id"] == 4)
            self.assertNotIn("uses_results", chart)
            self.assertEqual(chart["lost_results"], [3])
        self.assertFalse(self.reports(page))
        self.assertIn(REPORT, str(self.c.portable_selection([3])[0]))

    def test_two_choices_can_cite_different_versions_of_the_same_source(self):
        self.accept()
        legend = self.add_choice("Show participant counts", 1, 3)
        self.cite(4, 3, parents=[2, 3, legend])
        before = self.board.results[3]["packet_sha256"]
        receipt = self.open_review()
        first = self.call(review_id=receipt)
        self.assertEqual(first["agent_results"][0]["packet_sha256"], before)

        # A second assignment has the same output on a new set of inputs.
        self.accept(access={"D03": {"allowed_read": [{"path": "current.csv"}]}})
        current = self.board.results[3]["packet_sha256"]
        self.assertNotEqual(current, before)
        self.cite(legend, 3)
        page = self.call(review_id=receipt)
        self.assertNotIn("current.csv", str(page))
        self.assertNotIn(before, str(page))
        self.assertEqual(page["agent_results"][0]["packet_sha256"], current)
        label_row = next(r for r in page["live_context"] if r["id"] == legend)
        self.assertEqual(label_row["uses_results"], [3])
        self.assertNotIn("lost_results", label_row)
        chart = next(r for r in page["records"] if r["id"] == 4)
        self.assertEqual(chart["lost_results"], [3])
        self.assertNotIn("uses_results", chart)
        ui = SimpleNamespace(board=self.board, message="")
        panel = Impact(ui, self.board.review_before(1))
        lines = [s for _, s in panel.content(ui)]
        self.assertIn("Lost citation   D03", lines)
        self.assertEqual(lines.count("Lost citation   D03"), 1)
        self.call(
            dict(id=4, revision=chart["revision"], review="keep"),
            review_id=receipt,
        )
        self.assertNotIn("result_refs", self.board.rows[4])
        self.assertEqual(agent_results.cited(self.board.rows[legend]), [3])
        self.assertEqual(self.c.work, (self.other,))

    def test_targeted_read_rebinds_one_choice_without_a_citing_sibling(self):
        self.accept()
        self.cite()
        receipt = self.open_review()
        old = self.board.results[3]["packet_sha256"]
        self.accept(access={"D03": {"allowed_read": [{"path": "local.csv"}]}})
        current = self.board.results[3]["packet_sha256"]
        self.assertNotEqual(old, current)
        request = self.replace(4, "Use the new cohort", 3)
        with self.assertRaises(UnreadReplacement) as conflict:
            self.call(request, review_id=receipt)
        retry = conflict.exception.retry_read
        self.assertEqual(
            retry,
            dict(
                decisions=[],
                review_id=receipt,
                replacement_result=dict(id=4, revision=request["revision"], source=3),
            ),
        )
        self.assertFalse(self.c.replacement_reads)
        self.assertFalse(self.reports(self.call(review_id=receipt)))
        snapshot = self.board.seq
        reply = self.lookup(receipt)
        self.assertEqual(
            reply,
            dict(
                review_id=receipt,
                review_only=True,
                replacement_for=dict(id=4, revision=request["revision"], source=3),
                agent_results=[dict(node="D03", text=REPORT, packet_sha256=current)],
            ),
        )
        self.assertEqual(self.lookup(receipt), reply)
        self.assertEqual(self.board.seq, snapshot)
        self.assertFalse(self.reports(self.call(review_id=receipt)))
        self.assertNotIn(REPORT, str(self.c.read_work()))
        self.assertNotIn(REPORT, str(self.c.project("edit", 128000)))
        self.assertNotIn(REPORT, str(self.call(after_id=0)))
        self.assertNotIn(REPORT, str(self.call(review_cursor="current")))
        with self.assertRaisesRegex(ValueError, "received"):
            self.call(request)
        self.call(request, review_id=receipt)
        self.assertEqual(
            self.board.rows[4]["result_refs"]["sources"],
            {"3": agent_results.identity(self.board.results[3])},
        )
        self.assertEqual(self.c.work, self.c.focus)
        self.assertEqual(self.c.work, (self.other,))
        with self.assertRaisesRegex(ValueError, "pending"):
            self.lookup(receipt)

    def test_late_replacement_rechecks_settled_work_and_expires_an_old_approval(self):
        self.accept()
        self.cite()
        chart = self.add_choice("Publish one row", 4)
        caption = self.add_choice("Explain the score", 4)
        layout = self.add_choice("Reserve a short table", chart)
        self.board.record(dict(decisions=[dict(id=self.other, revision=1, links=[4])]))
        other = self.board.rows[self.other]
        receipt = self.open_review()
        self.accept(access={"D03": {"allowed_read": [{"path": "private.csv"}]}})
        self.call(*(self.keep(i) for i in (2, chart, layout)), review_id=receipt)
        late = self.keep(caption)
        before = self.board.seq
        replacement = self.lookup(receipt)
        self.assertEqual(self.board.seq, before)
        self.assertFalse(self.board.rows[chart].get("needs_review"))
        reply = self.call(self.rebind(4, 3), review_id=receipt)
        (review,) = reply["reviews"]
        self.assertEqual(review["id"], 4)
        self.assertEqual(review["input_change"], dict(replaced_results=[3]))
        self.assertEqual([r["id"] for r in review["review"]], [chart, layout])
        self.assertNotIn(REPORT, str(reply))
        self.assertEqual(self.board.rows[caption]["review_owner"], receipt)
        self.assertEqual(self.board.rows[caption]["revision"], late["revision"] + 1)
        with self.assertRaises(StaleReview) as conflict:
            self.call(late, review_id=receipt)
        retry = self.b.stale_review(conflict.exception)["current_review"]
        self.assertEqual(retry["records"][0]["id"], caption)
        self.assertEqual(retry["agent_results"], replacement["agent_results"])
        page = self.call(review_id=review["review_id"])
        self.assertEqual(page["input_change"], review["input_change"])
        self.assertEqual(page["agent_results"], replacement["agent_results"])
        self.assertNotIn("private.csv", str(page))
        self.assertNotIn(REPORT, str(self.c.read_work()))
        self.assertEqual(self.c.work, (self.other,))
        resumed = Board(self.root, self.thread, cwd=self.cwd)
        self.assertEqual(resumed.reviews.pending(4), [chart, layout])
        self.assertEqual(resumed.reviews.pending(1), [caption])
        _, pages = Composer(resumed).portable_selection((layout,))
        review = next(p for p in pages if p.field == "review_cursor")
        history = review.page(resumed, 0)
        (item,) = history["review_changes"]
        self.assertEqual(item["id"], "D04")
        self.assertEqual(item["input_change"], dict(replaced_results=["D03"]))
        for hidden in (
            "previous_decision",
            "agent_results",
            "packet_sha256",
            "private.csv",
            REPORT,
        ):
            self.assertNotIn(hidden, str(item))
        self.assertEqual(resumed.rows[self.other], other)
        ui = SimpleNamespace(board=resumed, message="")
        panel = Impact(ui, resumed.review_before(4))
        self.assertIn("Replaced report   D03", "".join(panel.render(ui, 26, 80)))

    def test_clearing_an_expired_reference_does_not_repeat_the_review(self):
        self.accept()
        self.cite()
        child = self.add_choice("Keep the public chart", 4)
        receipt = self.open_review()
        self.accept(text="Other participants")
        self.call(self.keep(child), review_id=receipt)
        prior = self.board.rows[child]
        self.lookup(receipt)
        self.board.change(self.board.rows[4], needs_review=False)
        self.assertNotIn("result_refs", self.board.rows[4])
        self.assertEqual(self.board.rows[child], prior)

    def test_graph_reopens_the_citing_source_after_a_short_review_and_resume(self):
        self.accept()
        self.cite()
        child = self.add_choice("Check the caption", 4)
        self.accept(text="New participant count")
        receipt = self.board.rows[4]["review_span"][0]
        self.b.turn = "first"
        self.c.start("first", (4,), repair=True, review=(4, receipt))
        self.call(self.keep(child))
        self.lookup(receipt)
        (review,) = self.call(self.rebind(4, 3))["reviews"]
        self.assertEqual(review["input_change"], dict(replaced_results=[3]))
        self.finish()
        self.c.use((self.other,))
        params = {}
        launch = self.b.repair_event(
            params, self.board.rows[4], [self.board.rows[child]]
        )
        event = json.loads(params["additionalContext"]["decision_event"]["value"])
        self.assertEqual(event["review_id"], review["review_id"])
        self.assertEqual(event["input_change"], review["input_change"])
        self.b.turn = "second"
        self.b.start_review("second", launch)
        page = self.call(review_id=event["review_id"])
        self.assertEqual(self.reports(page), [("D03", "New participant count")])
        self.board.change(self.board.rows[self.other], key_override=True)
        self.call(self.replace(child, "Cite the count", 3))
        self.assertEqual(agent_results.cited(self.board.rows[child]), [3])
        self.assertEqual(self.c.work, (self.other,))

    def test_only_live_removed_citations_count_when_one_was_already_lost(self):
        self.accept()
        second = self.add_choice("Independent score")
        self.accept(second, "Validation over windows")
        self.cite(4, 3, second, parents=[2, 3, second])
        child = self.add_choice("Write the chart", 4)
        receipt = self.open_review()
        self.accept(text=None)
        self.call(self.keep(child), review_id=receipt)
        reply = self.call(self.rebind(4), review_id=receipt)
        (review,) = reply["reviews"]
        self.assertEqual(review["input_change"], dict(removed_results=[second]))
        self.assertEqual(self.board.reviews.pending(4), [child])
        self.assertFalse(self.reports(self.call(review_id=review["review_id"])))

    def test_settled_citations_follow_the_final_edges_and_ignore_order(self):
        self.accept()
        self.accept(1, "Window audit")
        child = self.add_choice("Draw the comparison", 4)
        moved = self.add_choice("Another diagram", 4)
        same = self.add_choice("Keep this caption", 4)
        received = agent_results.received(self.c.portable_selection([4])[0])

        def write(*edits):
            return self.board.record(
                dict(decisions=list(edits)), turn="change", received_results=received
            )

        reply = write(
            self.rebind(4, 3, 1),
            dict(id=moved, revision=1, depends_on=[self.other]),
            self.rebind(same),
        )
        (review,) = reply["reviews"]
        self.assertEqual(review["input_change"], dict(added_results=[1, 3]))
        self.assertEqual(self.board.reviews.pending(4), [child])
        write(self.keep(child))
        self.assertNotIn("reviews", write(self.rebind(4, 1, 3)))
        self.assertFalse(self.board.reviews.pending(4))
        reply = write(self.rebind(4, 1))
        (review,) = reply["reviews"]
        self.assertEqual(review["input_change"], dict(removed_results=[3]))
        self.assertEqual(self.board.reviews.pending(4), [child, same])
        self.assertFalse(self.board.rows[moved].get("needs_review"))

    def test_replacement_keeps_jointly_resolved_children_and_reaches_beyond_them(self):
        self.accept()
        self.cite()
        first = self.add_choice("Use one panel", 4)
        last = self.add_choice("Keep the caption", first)
        receipt = self.open_review()
        self.accept(text="95% for unseen people.")
        self.call(self.keep(last), review_id=receipt)
        self.lookup(receipt)
        self.call(self.keep(first), self.rebind(4, 3), review_id=receipt)
        self.assertFalse(self.board.rows[first].get("needs_review"))
        self.assertEqual(self.board.reviews.pending(4), [last])
        self.assertEqual(self.board.reviews.pending(1), [2])

    def test_long_and_short_packets_credit_only_results_main_actually_reads(self):
        from focused_review_test import launch

        self.b.native = False
        self.b.tool_config = {"command": "/adapter"}
        self.c.use((self.other,))
        sources = [3] + [self.add_choice(f"Measurement {n}") for n in range(7)]
        for n in sources:
            self.accept(n, f"Result {n}" + '漢"\\' * 20)
        score = self.add_choice("Calculate the median", 2, *sources)
        report = self.add_choice("Summarize the median", score)
        self.seed(
            *(dict(quote=f"Rule {i} " + "界" * 227, nodes=[report]) for i in range(7))
        )
        self.board.correct(self.board.rows[1], "<" * 1200)
        launch(self, self.board.path_review(1, report))
        first = self.call(self.keep(report))["decision_context"]
        # Leave less room beside the receipt than beside the single write.
        with patch("bridge.REPAIR_BYTES", 3400):
            short = self.call(review_cursor="current")["decision_context"]
        self.assertNotEqual(first["decision_cursor"], short["decision_cursor"])
        source = sources[-1]
        update = self.replace(score, "Check the score", source)
        with self.assertRaisesRegex(ValueError, "received"):
            self.call(update)
        page = self.call(decision_cursor=first["decision_cursor"])
        self.assertIn(source, agent_results.received(page))
        self.call(update)
        self.assertEqual(agent_results.cited(self.board.rows[score]), [source])

    def test_replacing_the_source_report_renews_only_the_selected_path(self):
        from focused_review_test import launch

        self.accept()
        self.cite()
        chart = self.add_choice("Chart", 4)
        caption = self.add_choice("Separate caption", 4)
        self.accept(text="A new assessment")
        path = self.board.path_review(4, chart)
        self.assertEqual(path.nodes, (chart, 4))
        launch(self, path)
        self.lookup(path.receipt)
        (receipt,) = self.call(self.rebind(4, 3))["reviews"]
        self.assertEqual([r["id"] for r in receipt["review"]], [chart])
        self.assertNotIn("Separate caption", str(receipt))
        self.assertNotEqual(receipt["review_id"], path.receipt)
        self.c.project("review", 128000)
        self.assertFalse(self.c.chat_receipts)
        (opened,) = self.call(review_cursor="current")["open_reviews"]
        self.assertEqual(opened["review_id"], receipt["review_id"])
        self.assertEqual(opened["review_path"], chart)
        self.assertEqual(opened["review_count"], 1)
        self.assertEqual(self.call(review_id=opened["review_id"])["total"], 1)
        with self.assertRaises(ValueError):
            self.call(review_id=path.receipt)
        with self.assertRaisesRegex(ValueError, "review path"):
            self.call(self.keep(caption))
        self.call(self.keep(chart))
        self.assertEqual(self.board.local_pending(4), [caption])
        self.assertFalse(self.call(review_cursor="current")["open_reviews"])

    def test_focused_review_can_read_a_replacement_only_for_its_target(self):
        from focused_review_test import launch

        self.accept()
        self.cite()
        sibling = self.add_choice("Validation caption", 1, 3)
        self.cite(sibling, 3)
        receipt = self.open_review()
        self.finish()
        self.accept(text="Updated household counts")
        path = self.board.path_review(1, 4)
        self.assertEqual(path.nodes, (4, 2))
        event, _, _ = launch(self, path)
        self.assertEqual(event["review_id"], receipt)
        with self.assertRaisesRegex(ValueError, "review path"):
            self.lookup(receipt, sibling)
        replacement = self.lookup(receipt)
        self.assertEqual(
            replacement["agent_results"][0]["text"], "Updated household counts"
        )
        self.call(self.keep(2), self.rebind(4, 3))
        self.assertEqual(agent_results.cited(self.board.rows[4]), [3])
        self.assertEqual(self.board.local_pending(1), [sibling])
        self.assertEqual(self.board.review_losses[sibling], [3])
        self.assertEqual(self.c.work, (self.other,))

    def test_disconnected_input_loses_its_replacement_lookup_mid_review(self):
        from focused_review_test import launch

        self.accept()
        self.cite()
        chart = self.add_choice("Chart", 4, 3)
        sibling = self.add_choice("Appendix", 1)
        receipt = self.open_review()
        self.finish()
        self.accept(text="Updated household counts")
        path = self.board.path_review(1, chart)
        self.assertEqual(path.nodes, (chart, 4, 2))
        launch(self, path)
        self.call(dict(self.keep(chart), depends_on=[3]))
        self.c.project("review", 128000)
        self.assertEqual(self.call(review_id=receipt)["total"], 0)
        with self.assertRaisesRegex(ValueError, "review path"):
            self.lookup(receipt)
        self.assertEqual(set(self.board.local_pending(1)), {2, 4, sibling})
        self.assertEqual(self.board.review_losses[4], [3])

    def test_lookup_does_not_credit_a_sibling_or_a_second_review(self):
        self.accept()
        self.cite()
        sibling = self.add_choice("Validation caption", 1, 3)
        self.cite(sibling, 3)
        elsewhere = self.add_choice("Independent analysis")
        note = self.add_choice("Report the spread", elsewhere, 3)
        self.cite(note, 3)
        receipt = self.open_review()
        (second,) = self.call(self.replace(elsewhere, "Report variability"))["reviews"]
        other = second["review_id"]
        self.accept(text="Reassess the comparison")
        self.lookup(receipt)
        with self.assertRaisesRegex(ValueError, "pending"):
            self.lookup(receipt, note)
        snapshot = self.board.seq
        chart = self.replace(4, "Revised chart", 3)
        for key, items in (
            (receipt, [chart, self.replace(sibling, "Unseen evidence", 3)]),
            (receipt, [self.replace(sibling, "Same source", 3), chart]),
            (other, [self.replace(note, "Different review", 3)]),
        ):
            with self.assertRaisesRegex(ValueError, "received"):
                self.call(*items, review_id=key)
            self.assertEqual(self.board.seq, snapshot)
        self.lookup(other, note)
        self.call(self.replace(note, "New measurement", 3), review_id=other)
        self.call(chart, review_id=receipt)
        self.assertTrue(self.board.rows[sibling]["needs_review"])
        self.assertEqual(
            self.lookup(receipt, sibling)["replacement_for"]["id"], sibling
        )

    def test_keep_after_lookup_drops_only_the_expired_citation(self):
        self.accept()
        sibling = self.add_choice("Control group")
        self.accept(sibling, "Check the comparison")
        self.cite(4, 3, sibling, parents=[2, 3, sibling])
        receipt = self.open_review()
        self.accept(text="New group")
        self.lookup(receipt)
        with self.assertRaisesRegex(ValueError, "lost_results"):
            self.lookup(receipt, source=sibling)
        self.call(
            dict(id=4, revision=self.board.rows[4]["revision"], review="keep"),
            review_id=receipt,
        )
        self.assertEqual(agent_results.cited(self.board.rows[4]), [sibling])

    def test_lookup_validates_the_live_receipt_and_does_not_follow_links(self):
        self.accept()
        self.cite()
        receipt = self.open_review(links=[3])
        with self.assertRaisesRegex(ValueError, "lost_results"):
            self.lookup(receipt)
        self.accept(text="Another cohort")
        query = dict(id=4, revision=self.board.rows[4]["revision"], source=3)
        for bad in (
            None,
            [],
            {},
            dict(query, foo=1),
            dict(query, id=4.0),
            dict(query, revision=False),
            dict(query, source=True),
            dict(query, id=-1),
            dict(query, revision=0),
        ):
            with self.assertRaises(ValueError):
                self.call(review_id=receipt, replacement_result=bad)
        for extra in (
            {},
            dict(review_id=receipt + 1),
            dict(review_id=receipt, after_id=0),
            dict(review_id=receipt, intents=[]),
            dict(review_id=receipt, decision_cursor="x"),
        ):
            with self.assertRaises(ValueError):
                self.call(replacement_result=query, **extra)
        with self.assertRaises(ValueError):
            self.call(
                self.replace(4, "Invalid", 3),
                review_id=receipt,
                replacement_result=query,
            )
        with self.assertRaisesRegex(ValueError, "lost_results"):
            self.lookup(receipt, 2)
        self.assertFalse(self.c.replacement_reads)
        self.lookup(receipt)
        self.steer(1)
        self.assertFalse(self.c.replacement_reads)
        with self.assertRaisesRegex(ValueError, "active review"):
            self.lookup(receipt)

    def test_changed_replacement_and_choice_revision_require_new_reads(self):
        self.accept()
        self.cite()
        receipt = self.open_review()
        self.accept(text="New reference")
        first = self.lookup(receipt)
        self.accept(
            text="New reference",
            access={"D03": {"allowed_read": [{"path": "reissued.csv"}]}},
        )
        with self.assertRaisesRegex(ValueError, "received"):
            self.call(self.replace(4, "Try a new assignment", 3), review_id=receipt)
        with self.assertRaises(StaleReview):
            self.lookup(receipt, revision=first["replacement_for"]["revision"])
        self.lookup(receipt)
        row = self.board.rows[4]
        self.board.record(
            dict(decisions=[dict(id=4, revision=row["revision"], title="New heading")])
        )
        with self.assertRaisesRegex(ValueError, "received"):
            self.call(self.replace(4, "New revision", 3), review_id=receipt)
        self.lookup(receipt)
        self.board.record(dict(decisions=[dict(id=self.other, revision=1, links=[4])]))
        with self.assertRaisesRegex(ValueError, "current, upstream"):
            self.call(
                self.replace(4, "Remove the source", 3, parents=[2]), review_id=receipt
            )
        self.call(self.replace(4, "New revision", 3), review_id=receipt)

    def test_no_replacement_for_withdrawn_or_changed_inputs(self):
        self.accept()
        self.cite()
        receipt = self.open_review()
        self.accept(text=None)
        missing = self.lookup(receipt)
        self.assertEqual(missing["status"], "unavailable")
        self.assertEqual(missing["result_status"], "withdrawn")
        self.assertNotIn("refresh_first", missing)
        self.assertNotIn("agent_results", missing)
        self.assertFalse(self.c.replacement_reads)
        with self.assertRaisesRegex(ValueError, "No replacement"):
            self.call(self.replace(4, "Still missing", 3), review_id=receipt)
        self.accept(text="Second independent group")
        self.lookup(receipt)
        self.seed(dict(quote="Use only eligible windows.", nodes=[3]))
        with self.assertRaises(ValueError):
            self.call(self.replace(4, "Invalid choice", 3), review_id=receipt)
        changed = self.lookup(receipt)
        self.assertEqual(changed["status"], "unavailable")
        self.assertEqual(changed["result_status"], "inputs_changed")
        self.assertEqual(changed["refresh_first"], ["D03"])
        self.assertNotIn("agent_results", changed)

    def test_review_refreshes_the_mean_before_the_chart_on_another_branch(self):
        metric = self.add_choice("Compute the mean", 3)
        summary = self.add_choice("Describe the mean", metric)
        chart = self.add_choice("Plot the comparison", summary)
        chain = (metric, summary, chart)
        for n in chain:
            self.accept(n, "Earlier result " + label(n))
        self.cite(4, chart, parents=[2, chart])
        receipt = self.open_review()
        self.seed(dict(nodes=[metric], quote="Use the corrected split."))
        original = self.c.work
        for i, n in enumerate(chain):
            page = self.call(review_id=receipt)
            self.assertEqual(page["records"][-1]["lost_results"], [chart])
            live = page["live_context"]
            self.assertEqual(
                [row["id"] for row in live if row.get("refresh_first")], [n]
            )
            self.assertEqual(
                [row["id"] for row in live if row.get("result_status")], list(chain[i:])
            )
            self.assertNotIn("Earlier result", str(page))
            self.assertNotIn("agent_results", page)
            missing = self.lookup(receipt, 4, chart)
            self.assertEqual(missing["refresh_first"], [label(n)])
            self.assertNotIn("agent_results", missing)
            self.assertFalse(self.c.replacement_reads)
            self.accept(n, "New result " + label(n))
        self.assertNotIn("refresh_first", str(self.call(review_id=receipt)))
        with self.assertRaises(UnreadReplacement):
            self.call(self.rebind(4, chart), review_id=receipt)
        self.assertEqual(
            self.lookup(receipt, 4, chart)["agent_results"][0]["text"],
            "New result " + label(chart),
        )
        self.call(self.keep(2), self.rebind(4, chart), review_id=receipt)
        self.assertEqual(agent_results.cited(self.board.rows[4]), [chart])
        self.assertEqual(self.c.work, original)

    def test_review_pages_show_all_independent_starts_only_for_lost_citations(self):
        inputs = [self.add_choice(f"Measurement {i}", 3) for i in range(17)]
        outside = self.add_choice("Uncited reference", 3)
        chart = self.add_choice("Combine the measures", *inputs)
        for n in (*inputs, outside, chart):
            self.accept(n, "Original source " + label(n))
        self.cite(4, chart, parents=[2, chart, outside])
        receipt = self.open_review()
        self.seed(dict(nodes=[3], quote="Use the corrected sample."))
        answer = self.lookup(receipt, 4, chart)
        self.assertEqual(answer["refresh_first_total"], len(inputs))
        self.assertEqual(len(answer["refresh_first"]), 12)
        self.assertLessEqual(tool_bytes(answer) + 64, 4096)
        self.assertNotIn("agent_results", answer)
        expected = set(map(label, inputs))
        self.assertTrue(expected.issuperset(answer["refresh_first"]))
        page = self.call(review_id=receipt)
        starts = []
        while cursor := page.get("decision_cursor"):
            page = self.call(decision_cursor=cursor)
            self.assertEqual(page["review_id"], receipt)
            self.assertLessEqual(tool_bytes(page), 8192)
            self.assertNotIn("Original source", str(page))
            for item in page["choices"]:
                if item["id"] == label(outside):
                    self.assertNotIn("result_status", item)
                if item.get("refresh_first"):
                    starts.append(item["id"])
        self.assertCountEqual(starts, expected)
        self.assertFalse(self.c.replacement_reads)

    def test_two_replacements_are_independent_and_fit_the_response_budget(self):
        self.accept()
        other = self.add_choice("Second control")
        self.accept(other, "Different control")
        self.cite(4, 3, other, parents=[2, 3, other])
        receipt = self.open_review()
        self.accept(text="𠮷" * 600)
        self.accept(other, '"\\' * 300)
        read = self.lookup(receipt)
        self.assertLessEqual(tool_bytes(read) + 64, 4096)
        choice = self.replace(4, "Use both revised results", 3, other)
        with self.assertRaisesRegex(ValueError, "received"):
            self.call(choice, review_id=receipt)
        self.assertLessEqual(tool_bytes(self.lookup(receipt, source=other)) + 64, 4096)
        self.call(choice, review_id=receipt)
        self.assertEqual(agent_results.cited(self.board.rows[4]), [3, other])

    def test_graph_review_read_expires_when_the_turn_ends(self):
        self.accept()
        self.cite()
        receipt = self.open_review()
        self.accept(text="Use the new comparison")
        self.lookup(receipt)
        self.finish()
        with self.assertRaisesRegex(ValueError, "active review"):
            self.lookup(receipt)
        self.b.turn = "graph"
        self.c.start("graph", (1,), repair=True, review=(1, receipt))
        with self.assertRaisesRegex(ValueError, "received"):
            self.call(self.replace(4, "Previous read", 3))
        self.lookup(receipt)
        extra = dict(choice("Another report", 3), uses_results=[3])
        with self.assertRaisesRegex(ValueError, "received"):
            self.call(self.replace(4, "Narrow read", 3), extra)
        self.call(self.replace(4, "Narrow read", 3))
        self.assertEqual(self.c.work, (self.other,))

    def test_replacement_at_the_review_root_is_accessible_after_resume(self):
        self.accept()
        self.cite()
        self.accept(text="Report for a different group")
        root = self.board.rows[4]
        receipt = root["review_span"][0]
        self.assertTrue(root["needs_review"])
        board = Board(self.root, self.thread, cwd=self.cwd)
        c = Composer(board)
        c.use((self.other,))
        c.start("resume", (4,), repair=True, review=(4, receipt))
        query = dict(id=4, revision=root["revision"], source=3)
        args = dict(decisions=[], review_id=receipt, replacement_result=query)
        scope = dict(
            turn=c.turn, review=c.review, replacement_reads=c.replacement_reads
        )
        self.assertEqual(board.record(args, **scope)["replacement_for"], query)
        updated = self.replace(4, "Revise the comparison", 3)
        board.record(dict(decisions=[updated]), **scope)
        self.assertFalse(board.rows[4].get("needs_review"))
        self.assertEqual(agent_results.cited(board.rows[4]), [3])
        self.assertEqual(c.work, (self.other,))

    def test_repeated_targeted_reads_share_the_citation_check(self):
        self.accept()
        self.cite()
        others = [self.add_choice(f"Panel {i}", 2, 3) for i in range(14)]
        for other in others:
            self.cite(other, 3)
        receipt = self.open_review()
        self.accept(text="Separate evaluation")
        with patch.object(
            board_module, "lost_results", wraps=board_module.lost_results
        ) as checks:
            self.call(review_id=receipt)
            for n in [4, *others, 4]:
                self.assertEqual(self.lookup(receipt, n)["replacement_for"]["id"], n)
            self.assertEqual(checks.call_count, 1)
        self.assertEqual(len(self.c.replacement_reads), len(others) + 1)

    def test_changed_report_reaches_the_original_chat_and_graph_reviews(self):
        self.accept()
        self.cite()
        self.begin("chat", (self.other,))
        # Editing a report's own input blocks the previously accepted result.
        (preview,) = self.call(self.replace(3, "Use a different cohort"))["reviews"]
        self.assertEqual(preview["review"][0]["lost_results"], [3])
        self.assertNotIn("uses_results", preview["review"][0])
        source = self.board.rows[3]
        params = {}
        self.b.repair_event(params, source, [self.board.rows[4]])
        data = json.loads(params["additionalContext"]["decision_continuity"]["value"])
        self.assertEqual(data["before_review"][0]["lost_results"], [3])
        self.assertNotIn("uses_results", data["before_review"][0])
        self.assertNotIn(REPORT, str(params))
        page = self.call(review_id=preview["review_id"])
        self.assertEqual(page["records"][0]["lost_results"], [3])

    def test_rebinding_a_changed_source_requires_a_new_read_and_an_explicit_citation(
        self,
    ):
        self.accept()
        legend = self.add_choice("Label the comparison", 1, 3)
        self.cite(4, 3, parents=[2, 3, legend])
        receipt = self.open_review()
        self.call(review_id=receipt)
        self.accept(text="Use the updated cohort.")
        self.cite(legend, 3)
        update = self.replace(4, "Compare the new cohort", 3)
        with self.assertRaisesRegex(ValueError, "received"):
            self.call(update, review_id=receipt)
        self.assertEqual(
            self.reports(self.call(review_id=receipt)),
            [("D03", "Use the updated cohort.")],
        )
        self.call(update, review_id=receipt)
        self.assertEqual(
            self.board.rows[4]["result_refs"], self.board.rows[legend]["result_refs"]
        )

    def test_one_citation_check_across_all_pages_until_the_next_change(self):
        self.accept()
        self.cite()
        for n in range(30):
            self.add_choice(f"Appendix {n}", 4)
        receipt = self.open_review()
        self.accept(text=None)
        with patch.object(
            board_module, "lost_results", wraps=board_module.lost_results
        ) as checks:
            self.c.portable_selection([self.other])
            self.assertEqual(checks.call_count, 0)
            for _ in range(2):
                page = self.call(review_id=receipt)
                self.assertEqual(page["records"][1]["lost_results"], [3])
                while "next_after_id" in page:
                    page = self.call(review_id=receipt, after_id=page["next_after_id"])
            self.assertEqual(checks.call_count, 1)
            self.assertNotIn("lost_results", self.board.rows[4])

    def test_record_continuations_keep_citation_status_on_the_initial_page(self):
        self.accept()
        self.cite()
        receipt = self.open_review()
        self.accept(text=None)
        row = self.board.rows[4]
        self.board.change(
            row, value=dict(row["value"], links=list(range(10000, 13000)))
        )
        page = self.call(review_id=receipt, after_id=3)
        (item,) = page["records"]
        self.assertEqual(item["lost_results"], [3])
        self.assertNotIn("uses_results", item)
        self.assertLessEqual(tool_bytes(page) + 64, 8192)
        self.assertIn("record_cursor", item)
        links = item.get("links", [])
        while token := item.get("record_cursor"):
            item = self.call(record_cursor=token)
            self.assertNotIn("uses_results", item["fields"])
            self.assertNotIn("lost_results", item["fields"])
            self.assertEqual(item["offset"], len(links))
            links.extend(item["fields"]["links"])
        self.assertEqual(links, list(range(10000, 13000)))

    def test_no_citation_via_link_work_or_an_unconfirmed_reference(self):
        self.accept()
        self.cite(2, 3, parents=[1, 3])
        extra = self.add_choice("Style choice")
        self.board.record(
            dict(decisions=[dict(id=4, revision=1, depends_on=[2, 3, extra])])
        )
        self.begin("edit", (self.other,))
        (review,) = self.call(self.replace(extra, "New style"))["reviews"]
        b = review["review_id"]
        a = self.change(links=[3])
        # D02 is not a confirmed input for D04 until the D01 review settles.
        self.assertFalse(self.reports(self.call(review_id=b)))
        self.assertEqual(self.reports(self.call(review_id=a)), [("D03", REPORT)])
        with self.assertRaisesRegex(ValueError, "received"):
            self.call(self.replace(4, "Try using another receipt", 3), review_id=b)
        self.call(self.replace(2, "Rechecked score", 3), review_id=a)
        self.assertEqual(self.reports(self.call(review_id=b)), [("D03", REPORT)])

    def test_review_of_a_local_rewrite_never_reads_a_different_checkout(self):
        self.accept()
        self.cite()
        tip = self.add_choice("Keep the private scale", 4)
        receipt = self.open_review()
        seq = self.board.seq
        target = self.root / "other"
        target.mkdir()
        with chdir(target):
            plan = dict(thread=self.thread, work=["D03"])
            change_result(plan, select(plan)["handoff"], REPORT)
            board = Board(self.root, self.thread, cwd=target)
            self.assertNotEqual(board.files.workspace, self.board.files.workspace)
            self.assertEqual(board.results[3]["text"], REPORT)
            c = Composer(board)
            c.start("other", (1,), repair=True, review=(1, receipt))
            page = board.record(dict(decisions=[], review_id=receipt))
            c.review_list(page, receipt)
            self.assertNotIn(REPORT, str(page))
            self.assertNotIn("Report by participant", str(page))
            self.assertNotIn("Keep the private scale", str(page))
            self.assertNotIn("lost_results", str(page))
            self.assertEqual(
                [(r["id"], r.get("reason")) for r in page["records"] if r["id"] != 2],
                [(4, "other_workspace"), (tip, "other_workspace")],
            )
            self.assertNotIn("decision_cursor", page)
            reads = {}
            with self.assertRaisesRegex(ValueError, "working directory"):
                board.record(
                    dict(
                        decisions=[],
                        review_id=receipt,
                        replacement_result=dict(
                            id=4, revision=board.rows[4]["revision"], source=3
                        ),
                    ),
                    turn=c.turn,
                    review=c.review,
                    replacement_reads=reads,
                )
            self.assertFalse(reads)
            for n in [4, tip]:
                keep = dict(id=n, revision=board.rows[n]["revision"], review="keep")
                with self.assertRaisesRegex(ValueError, "working directory"):
                    board.record(dict(decisions=[keep]), review=(1, receipt))
                reroute = dict(id=n, revision=keep["revision"], depends_on=[3])
                with self.assertRaisesRegex(ValueError, "working directory"):
                    board.record(dict(decisions=[reroute]), review=(1, receipt))
            self.assertEqual(board.seq, seq)
        self.assertEqual(self.reports(self.call(review_id=receipt)), [("D03", REPORT)])

    def test_mixed_review_reads_only_local_files_quotes_and_prerequisites(self):
        other = self.root / "copy"
        other.mkdir()
        local_rule = "Label every column."
        held_rule = "Verify every exported record."
        input_rule = "Compare against the reference file."
        self.seed(
            dict(quote=local_rule, nodes=[2]),
            dict(quote=held_rule, nodes=[4]),
            dict(quote=input_rule, nodes=[3]),
        )
        self.accept()
        self.cite()
        original = self.board
        self.b.cwd = self.cwd = other
        self.b.select(self.thread)
        self.b.tracking = True
        b = self.board = self.b.board
        self.c = self.b.composer
        # A local path can predate a cross-directory citation. It must not
        # become a file hint for the other checkout's part of a review.
        self.save("caption.py", "available", (2,))
        self.save("export.py", "held", (4,))
        self.save("shared.py", "shared", (2, 4))
        self.begin("chat", (self.other,))
        (summary,) = self.call(self.replace(1, "Hold out entire households"))["reviews"]
        owner = summary["review_id"]
        self.assertEqual(summary["review"][1]["reason"], "other_workspace")
        self.assertNotIn("Exporter", str(summary))
        packet = self.call(review_id=owner)
        files = self.call(patch_cursor=packet["patch_cursor"])
        self.assertEqual(
            files["past_patches"], [dict(path="caption.py", nodes=["D02"])]
        )
        rules = self.call(intent_cursor=packet["intent_cursor"])
        self.assertEqual([r["quote"] for r in rules["intents"]], [local_rule])
        current = self.call(review_cursor="current")["open_reviews"]
        self.assertEqual(current[0]["unavailable_count"], 1)
        self.finish()
        ui = SimpleNamespace(board=b, message="")
        dialog = Impact(ui, b.review_before(1))
        self.assertIn("Continue review", dialog.footer(ui, 60))
        params = {}
        launch = self.b.repair_event(params, b.rows[1], dialog.pending(ui))
        extra = params["additionalContext"]
        event = json.loads(extra["decision_event"]["value"])
        self.assertEqual(event["unavailable_count"], 1)
        self.assertEqual(event["review_count"], 2)
        self.assertEqual(event["review"], [dict(id=2, revision=2)])
        state = json.loads(extra["decision_continuity"]["value"])
        self.assertEqual([r["id"] for r in state["before_review"]], [2])
        self.assertEqual(state["past_patches"], files["past_patches"])
        self.assertIn(local_rule, str(state))
        for text in (
            held_rule,
            input_rule,
            "shared.py",
            "export.py",
            "Exporter",
            REPORT,
        ):
            self.assertNotIn(text, str((params, packet, files, rules)))
        self.b.turn = "continue"
        self.b.start_review("continue", launch)
        self.call(self.keep(2))
        self.assertEqual(self.call(review_cursor="current")["open_reviews"], [])
        self.assertEqual(self.call(review_id=owner).keys(), {"total", "records"})
        self.assertNotIn("Continue review", dialog.footer(ui, 60))
        with self.assertRaisesRegex(ValueError, "original working directory"):
            self.b.repair_event({}, b.rows[1], dialog.pending(ui))
        original.refresh()
        self.assertEqual(original.reviews.pending(1), [4])
        self.assertEqual(original.rows[4]["result_refs"], b.rows[4]["result_refs"])

    def test_review_cursor_shows_only_citations_on_the_current_path(self):
        self.accept()
        other = self.add_choice("Independent check")
        self.accept(other, "Independent check passed")
        self.cite(4, 3, other, parents=[2, 3, other])
        self.open_review()
        self.accept(text="Replacement result for other data")
        composer = Composer(self.board)
        _, pages = composer.portable_selection([4])
        review = next(p for p in pages if p.field == "review_cursor")
        details = review.page(self.board, 0)["pending"]
        chart = next(r for r in details if r["id"] == "D04")
        self.assertEqual(chart["lost_results"], ["D03"])
        self.assertEqual(chart["uses_results"], [label(other)])
        self.assertNotIn("packet_sha256", str(details))
        self.assertNotIn("Replacement result", str(details))

    def test_withdrawn_edges_never_promote_an_unselected_report(self):
        self.accept()
        self.cite()
        self.board.record(dict(decisions=[dict(id=4, revision=2, depends_on=[2])]))
        _, pages = self.c.portable_selection([4])
        review = next(p for p in pages if p.field == "review_cursor")
        page = review.page(self.board, 0)
        (item,) = page["pending"]
        (change,) = page["review_changes"]
        self.assertEqual(change["input_change"], dict(more_changed_results=1))
        self.assertNotIn("D03", str(page))
        self.assertEqual(item["lost_result_count"], 1)
        self.assertNotIn("D03", str(item))
        self.assertNotIn("lost_results", item)
        self.assertNotIn("uses_results", item)
        receipt = self.board.rows[4]["review_span"][0]
        full = self.board.record(dict(decisions=[], review_id=receipt))
        self.assertEqual(full["records"][0]["lost_results"], [3])
        self.assertNotIn("uses_results", full["records"][0])
        self.c.start("graph", (4,), repair=True, review=(4, receipt))
        self.b.turn = "graph"
        page = self.lookup(receipt)
        self.assertEqual(page["status"], "unavailable")
        self.assertNotIn(REPORT, str(page))
        self.seed(dict(nodes=[3], quote="Different sample."))
        detached = self.lookup(receipt)
        self.assertNotIn("result_status", detached)
        self.assertNotIn("refresh_first", detached)

    def test_no_delivery_from_an_oversize_stale_write_preview(self):
        self.accept(text="測" * 600)
        self.cite(4, 3)
        self.begin("edit", (self.other,))
        # Editing D02 makes only D04 pending. Fill its retry response.
        (review,) = self.call(self.replace(2, "New score"))["reviews"]
        receipt = review["review_id"]
        before = self.board.rows[4]
        self.board.change(
            before, value=dict(before["value"], reason="測" * 400, impact="測" * 400)
        )
        retry = self.b.stale_review(StaleReview(4, receipt))
        self.assertNotIn("測" * 600, str(retry))
        with self.assertRaisesRegex(ValueError, "received"):
            self.call(self.replace(4, "Not delivered yet", 3), review_id=receipt)
        page = self.call(review_id=receipt)
        self.assertEqual(self.reports(page), [("D03", "測" * 600)])
        self.call(self.replace(4, "Read the report", 3), review_id=receipt)

    def test_metadata_on_an_unrelated_branch_does_not_require_a_second_read(self):
        self.accept()
        self.cite()
        receipt = self.open_review()
        self.assertEqual(self.reports(self.call(review_id=receipt)), [("D03", REPORT)])
        self.board.record(dict(decisions=[dict(id=self.other, revision=1, links=[4])]))
        self.call(self.replace(4, "Revised wording", 3), review_id=receipt)
        self.assertEqual(agent_results.cited(self.board.rows[4]), [3])

    def test_dropping_the_last_citing_input_removes_the_review_only_permission(self):
        self.accept()
        self.cite()
        other = self.add_choice("Caption without citations", 2, 3)
        receipt = self.open_review()
        self.assertEqual(self.reports(self.call(review_id=receipt)), [("D03", REPORT)])
        self.call(self.replace(4, "No measurements"), review_id=receipt)
        with self.assertRaisesRegex(ValueError, "received"):
            self.call(self.replace(other, "Expired evidence", 3), review_id=receipt)
        self.assertNotIn("agent_results", self.call(review_id=receipt))

    def test_citation_survives_unrelated_revision_and_interleaved_reads(self):
        self.accept()
        self.cite()
        start = self.add_choice("Separate input")
        self.add_choice("Output from the other input", start)
        receipt = self.open_review()
        self.assertEqual(self.reports(self.call(review_id=receipt)), [("D03", REPORT)])
        (other,) = self.call(self.replace(start, "Different input"))["reviews"]
        self.assertEqual(self.reports(self.call(review_id=other["review_id"])), [])
        self.call(self.replace(4, "Revised caption", 3), review_id=receipt)
        self.assertEqual(agent_results.cited(self.board.rows[4]), [3])

    def test_report_omitted_if_its_inputs_change_while_pending(self):
        self.accept()
        self.cite()
        receipt = self.open_review()
        self.assertEqual(self.reports(self.call(review_id=receipt)), [("D03", REPORT)])
        self.seed(dict(quote="Measure the normalized score.", nodes=[3]))
        with self.assertRaises(ValueError):
            self.call(
                self.replace(4, "New wording on old evidence", 3), review_id=receipt
            )
        page = self.call(review_id=receipt)
        chart = next(r for r in page["records"] if r["id"] == 4)
        self.assertEqual(chart["lost_results"], [3])
        self.assertNotIn("uses_results", chart)
        self.assertEqual(self.reports(page), [])

    def test_new_graph_work_cannot_inherit_an_active_reviews_credit(self):
        self.accept()
        self.cite()
        receipt = self.open_review()
        self.call(review_id=receipt)
        # The list of review pages is never a normal work basis, even when
        # the packet is too small and the caller supplies all known pages.
        basis = self.c.input_basis((self.other,), pages=self.c.input_pages)
        self.assertFalse(basis.results)
        self.finish()
        self.begin("later", (self.other,))
        page = self.call(review_id=receipt)
        self.assertEqual(self.reports(page), [])
        with self.assertRaisesRegex(ValueError, "this chat turn"):
            self.call(self.replace(4, "Late", 3), review_id=receipt)


class OpenReviews(ReviewProject):
    def recover(self, cursor="current", **extra):
        packet = self.call(review_cursor=cursor, **extra)
        self.assertLessEqual(tool_bytes(packet) + 64, 4096)
        return packet

    def test_counts_follow_partial_writes_and_unregister_settled_choices(self):
        work = self.add_choice("Independent")
        self.begin("edit", (work,))
        self.assertEqual(self.recover(), dict(open_reviews=[], review_total=0))
        receipt = self.change()
        state = self.c.work, self.c.focus, self.c.basis
        (item,) = self.recover()["open_reviews"]
        self.assertEqual(
            item,
            dict(
                id=1,
                revision=2,
                review_id=receipt,
                review_count=2,
                decision="Hold out people",
            ),
        )
        self.assertEqual((self.c.work, self.c.focus, self.c.basis), state)
        self.call(dict(id=2, revision=2, review="keep"), review_id=receipt)
        self.assertEqual(self.recover()["open_reviews"], [dict(item, review_count=1)])
        self.call(dict(id=4, revision=2, review="keep"), review_id=receipt)
        self.assertEqual(self.recover(), dict(open_reviews=[], review_total=0))

    def test_long_lists_page_whole_entries_and_expire_on_real_changes(self):
        roots = []
        for batch in range(3):
            a = max(self.board.rows) + 1
            rows = []
            for i in range(16):
                n = a + 2 * i
                roots.append(n)
                rows.extend([choice(f"Input {n}"), choice(f"Report {n}", n)])
            self.board.record(dict(decisions=rows))
        self.begin("bulk", (3,))
        edits = [dict(choice(f"{n} " + "🎛" * 228), id=n, revision=1) for n in roots]
        for start in range(0, len(roots), 16):
            self.call(*edits[start : start + 16])
        packet = self.recover()
        first = packet["review_cursor"]
        ids = []
        while True:
            self.assertEqual(packet["review_total"], len(roots))
            self.assertTrue(packet["open_reviews"])
            ids.extend(i["id"] for i in packet["open_reviews"])
            if not (cursor := packet.get("review_cursor")):
                break
            packet = self.recover(cursor)
        self.assertCountEqual(ids, roots)
        self.assertEqual(first, self.recover()["review_cursor"])
        self.board.record(dict(decisions=[choice("A separate decision")]))
        with self.assertRaisesRegex(ValueError, "changed"):
            self.recover(first)
        self.assertNotEqual(first, self.recover()["review_cursor"])

    def test_detached_quotes_keep_an_otherwise_empty_review_open(self):
        self.seed(dict(quote="Record the model version.", nodes=[4]))
        self.begin("edit", (3,))
        receipt = self.change()
        self.call(
            dict(id=2, revision=2, review="keep"),
            dict(id=4, revision=2, review="retire"),
            review_id=receipt,
        )
        one = self.recover()
        self.assertNotIn("Record the model version", str(one))
        (item,) = one["open_reviews"]
        self.assertEqual(item["review_count"], 0)
        self.assertTrue(item["detached_quotes"])
        self.call(intents=[dict(id=1, revision=1, retire=True)], review_id=receipt)
        self.assertFalse(self.recover()["open_reviews"])

    def test_steering_next_turn_reopened_graph_and_wrong_thread(self):
        self.begin("edit", (3,))
        receipt = self.change()
        self.assertEqual(self.recover()["review_total"], 1)
        self.steer(2)
        self.assertFalse(self.recover()["open_reviews"])
        self.finish()
        with self.assertRaisesRegex(ValueError, "active turn"):
            self.recover()
        self.begin("later", (3,))
        self.assertFalse(self.recover()["open_reviews"])
        self.assertEqual(self.call(review_id=receipt)["total"], 2)
        launch = self.b.repair_event(
            {}, self.board.rows[1], [self.board.rows[n] for n in (2, 4)]
        )
        self.b.start_review("later", launch)
        (info,) = self.recover()["open_reviews"]
        self.assertTrue(info["graph_edit"])
        self.assertEqual(info["review_id"], receipt)
        self.b.foreign_context = {"decision_context": {}}
        with self.assertRaisesRegex(ValueError, "active turn"):
            self.recover()
        self.b.foreign_context = {}
        self.board.toggle(False)
        with self.assertRaisesRegex(ValueError, "tracking is off"):
            self.recover()

    def test_only_the_original_edit_can_be_recovered(self):
        self.begin("edit", (3,))
        old = self.change()
        self.assertEqual(self.recover()["review_total"], 1)
        peer = Board(self.root, self.thread, cwd=self.cwd)
        peer.record(
            dict(decisions=[dict(choice("Other client"), id=1, revision=2)]),
            turn="peer",
        )
        self.assertNotEqual(peer.rows[1]["review_span"][0], old)
        self.assertFalse(self.recover()["open_reviews"])
        self.assertFalse(self.call(review_id=old).get("live_context"))

    def test_directory_cannot_be_combined_with_other_reads_or_writes(self):
        self.begin("edit", (3,))
        receipt = self.change()
        seq = self.board.seq
        for args in (
            dict(after_id=0),
            dict(review_id=receipt),
            dict(intents=[]),
            dict(branch_cursor="current"),
            dict(intent_cursor="other"),
            dict(work_cursor="current"),
        ):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.recover(**args)
        with self.assertRaises(ValueError):
            self.call(choice("Should not save"), review_cursor="current")
        with self.assertRaises(ValueError):
            self.recover("open-1:1")
        self.assertEqual(self.board.seq, seq)


if __name__ == "__main__":
    unittest.main()
