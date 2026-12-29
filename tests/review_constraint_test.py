"""Changing the user's rule must not approve a report based on an earlier read."""

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parent))
from review_reconnect_test import choice, keep, resume, write
from review_rule_test import ReviewProject
from board import Board
from compose import Composer, graph_index, rule_index
from context_pages import REPAIR_BYTES, Remainder, projected_bytes, tool_bytes
from context_selector import select_context
from reconcile import Withdrawal, sources
from reviews import StaleReview


OLD = "A short summary is enough at 90%."
NEW = "Require 95% for a short summary."


def amend(board, *rules, turn="later", changes=()):
    return board.record(
        dict(decisions=list(changes), intents=list(rules)),
        turn=turn,
        texts=tuple(r.get("quote", "Remove this rule.") for r in rules),
    )


class PendingConstraints(ReviewProject):
    # The report D04 joins D01 -> D02 and D03. D05 is independent.
    def setUp(self):
        super().setUp()
        self.other = self.add_choice("Separate figure")

    def open_review(self):
        self.begin("format", (self.other,))
        (entry,) = self.call(choice("Markdown", id=3, revision=1))["reviews"]
        return entry["review_id"]

    def launch(self, *, source=3, pending=(4,), portable=False):
        self.c.use((self.other,))
        self.b.native = not portable
        params = {}
        launch = self.b.repair_event(
            params, self.board.rows[source], [self.board.rows[n] for n in pending]
        )
        data = {
            k: json.loads(value["value"])
            for k, value in params["additionalContext"].items()
        }
        self.assertEqual(self.c.work, (self.other,))
        return launch, data

    def collect(self, packet, pages):
        rules = list(packet.get("user_intent", ()))
        token = packet.get("intent_cursor")
        loaded = []
        while token:
            data = Remainder.read(
                self.board, pages, dict(decisions=[], intent_cursor=token)
            )
            self.assertEqual(data["intent_page"], token)
            self.assertLessEqual(tool_bytes(data) + 64, 4096)
            loaded.extend(data["intents"])
            self.assertLessEqual(len(loaded), packet["omitted_intent_count"])
            token = data.get("intent_cursor")
        self.assertEqual(len(loaded), packet.get("omitted_intent_count", 0))
        return rules, loaded

    def test_unrelated_work_stays_a_reference_during_both_edit_and_resume(self):
        self.seed(
            dict(quote=OLD, nodes=[5]),
            dict(quote=NEW, nodes=[1]),
            dict(quote="No identifiers.", project=True),
            dict(quote="Add a chart.", nodes=[2, 5]),
        )
        b = self.board
        b.record(dict(decisions=[dict(id=3, revision=1, links=[5])]))
        b.correct(b.rows[3], "Markdown")
        for portable in (False, True):
            launch, data = self.launch(portable=portable)
            packet = data["decision_continuity"]
            self.assertIn(5, {r["id"] for r in packet["live_context"]})
            self.assertNotIn(OLD, json.dumps(data))
            rules = {r["quote"]: r for r in packet["user_intent"]}
            self.assertEqual(set(rules), {NEW, "No identifiers.", "Add a chart."})
            self.assertEqual(rules["Add a chart."]["nodes"], ["D02"])
            self.assertEqual(rules["Add a chart."]["other_node_count"], 1)
            self.assertEqual(launch.nodes, (3,))
        self.assertEqual(b.intents[4]["nodes"], [2, 5])
        self.assertEqual(self.c.context((5,), 128000)[1]["work"], ["D05"])

    def test_latest_withdrawal_is_scoped_even_with_no_current_quotes(self):
        self.seed(
            dict(quote="Keep all values.", nodes=[1, 5]),
            dict(quote="Keep the labels.", nodes=[5]),
        )
        receipt = self.open_review()
        change = "Drop the value requirement."
        private = "Remove labels on the separate figure."
        for ref, text in enumerate((change, private), 1):
            self.board.record(
                dict(
                    decisions=[],
                    intents=[dict(id=ref, revision=1, retire=True, release_quote=text)],
                ),
                turn=f"release-{ref}",
                texts=(text,),
            )
        self.assertFalse(self.board.intents)
        expected = dict(id="I01", nodes=["D01"], release_quote=change)
        page = self.call(review_id=receipt)
        self.assertEqual(page["released_intent"], expected)
        self.assertNotIn("intent_cursor", page)
        self.assertNotIn(private, str(page))
        for portable in (False, True):
            launch, data = self.launch(portable=portable)
            self.assertEqual(data["decision_continuity"]["released_intent"], expected)
            self.assertNotIn(private, str(data))
            if portable:
                packet = data["decision_context"]
            else:
                self.b.start_review("resume", launch)
                packet = self.c.project("resume", 128000)["context"]
            self.assertEqual(packet["released_intent"], expected)
            self.assertNotIn("user_intent", packet)
        self.assertEqual(
            self.c.context((5,), 128000)[1]["released_intent"]["release_quote"], private
        )

    def test_long_review_has_one_stream_even_when_opening_the_tail_first(self):
        last = 0
        for i in range(51):
            last = self.add_choice(
                f"Score split {i}. " + "Check the fold. " * (i % 10), 3
            )
        live = [f"Use the final training split for group {n}." for n in range(32)]
        removed = [f"Include participant {n} again. " + "🔎" * 55 for n in range(24)]
        self.seed(
            *(dict(quote=f"Exclude participant {n}.", nodes=[3, 5]) for n in range(24)),
            *(dict(quote=q, nodes=[2, 5]) for q in live),
            dict(quote="Only the independent chart.", nodes=[5]),
        )
        for start in range(0, 24, 8):
            texts = removed[start : start + 8]
            self.board.record(
                dict(
                    decisions=[],
                    intents=[
                        dict(id=i, revision=1, retire=True, nodes=[3], release_quote=q)
                        for i, q in enumerate(texts, start + 1)
                    ],
                ),
                texts=tuple(texts),
                turn=f"withdraw-{start}",
            )
        receipt = self.open_review()
        tail = self.call(review_id=receipt, after_id=last - 1)
        self.assertEqual([r["id"] for r in tail["records"]], [last])
        self.assertNotIn("intent_batch", tail)
        token = tail["intent_cursor"]
        with patch("context_pages.recent_releases", side_effect=AssertionError):
            pages = [self.call(review_id=receipt)]
            while after := pages[-1].get("next_after_id"):
                pages.append(self.call(review_id=receipt, after_id=after))
        self.assertEqual(len(pages), 5)
        self.assertEqual(sum(len(p["records"]) for p in pages), 52)
        for packet in pages:
            self.assertEqual(packet["intent_cursor"], token)
            self.assertLessEqual(tool_bytes(packet) + 64, 8192)
            self.assertNotIn("released_intent", packet)
            self.assertNotIn("earlier_releases", packet)
        self.assertTrue(all("intent_batch" not in p for p in pages[1:]))
        continuation = pages[0]["intent_batch"]["intent_cursor"]
        self.assertEqual(
            self.call(intent_cursor=continuation)["intent_page"], continuation
        )
        self.assertEqual(pages[0]["intent_batch"], self.call(intent_cursor=token))
        answers = []
        while token:
            page = self.call(intent_cursor=token)
            self.assertEqual(page["intent_page"], token)
            self.assertEqual(page["review_id"], receipt)
            self.assertEqual((page["intent_total"], page["withdrawal_total"]), (32, 24))
            self.assertNotIn("independent chart", str(page))
            self.assertLessEqual(tool_bytes(page) + 64, 4096)
            answers.append(page)
            token = page.get("intent_cursor")
        rules = [i for p in answers for i in p["intents"]]
        changes = [r for p in answers for r in p.get("withdrawals", ())]
        self.assertEqual([r["quote"] for r in rules], live)
        self.assertTrue(
            all(r["nodes"] == [2] and r["other_node_count"] == 1 for r in rules)
        )
        self.assertEqual([r["release_quote"] for r in changes], removed[::-1])
        self.assertTrue(all(r["nodes"] == ["D03"] for r in changes))
        self.assertEqual(
            sum(
                p.field == "intent_cursor" and p.review_id == receipt
                for p in self.c.input_pages
            ),
            1,
        )
        # Compaction can drop any subset of results. Retries do not depend
        # on a delivery flag or on list traversal order.
        for page in reversed(answers):
            self.assertEqual(self.call(intent_cursor=page["intent_page"]), page)
        amend(
            self.board, dict(quote="Exclude participant 23.", nodes=[3]), turn="restore"
        )
        for page in answers:
            with self.assertRaises(ValueError):
                self.call(intent_cursor=page["intent_page"])
        reopened = self.call(review_id=receipt)
        self.assertNotEqual(reopened["intent_cursor"], tail["intent_cursor"])
        self.assertEqual(
            self.call(intent_cursor=reopened["intent_cursor"])["withdrawal_total"], 23
        )

    def test_two_long_reviews_partition_the_same_withdrawal_without_live_rules(self):
        write(self.board, dict(id=4, revision=1, depends_on=[3]))
        for parent in (1, 3):
            for i in range(15):
                self.add_choice(f"Check {parent}, fold {i}.", parent)
        self.seed(dict(quote="Skip short sequences.", nodes=[2, 4]))
        restored = "Count short sequences again."
        self.board.record(
            dict(
                decisions=[],
                intents=[dict(id=1, revision=1, retire=True, release_quote=restored)],
            ),
            texts=(restored,),
            turn="restore",
        )
        self.begin("two", (self.other,))
        a, b = self.call(
            choice("Hold out people", id=1, revision=1),
            choice("Export JSON", id=3, revision=1),
        )["reviews"]
        pages = [self.call(review_id=r["review_id"]) for r in (a, b)]
        self.assertNotEqual(pages[0]["intent_cursor"], pages[1]["intent_cursor"])
        for first, review, owner in zip(reversed(pages), (b, a), ("D04", "D02")):
            follow = self.call(
                review_id=review["review_id"], after_id=first["next_after_id"]
            )
            self.assertNotIn("intent_batch", follow)
            self.assertEqual(follow["intent_cursor"], first["intent_cursor"])
            batch = first["intent_batch"]
            self.assertEqual(batch, self.call(intent_cursor=follow["intent_cursor"]))
            self.assertEqual(batch["review_id"], review["review_id"])
            self.assertEqual(batch["intents"], [])
            self.assertNotIn("intent_cursor", batch)
            self.assertEqual(
                batch["withdrawals"],
                [dict(id="I01", nodes=[owner], release_quote=restored)],
            )
        self.assertEqual(self.c.focus, (self.other,))
        self.assertNotIn("intent_cursor", self.c.project("two", 8192)["context"])
        self.finish()
        self.begin("later")
        for first in pages:
            with self.assertRaises(ValueError):
                self.call(intent_cursor=first["intent_cursor"])

    def test_single_list_sizes_its_inline_notices_from_the_full_record_page(self):
        for i in range(5):
            last = self.add_choice(f"Plot {i}. " + "🧩" * 228, 3)
        self.seed(*(dict(quote=f"Hold out {i}.", nodes=[3]) for i in range(8)))
        drops = [f"Restore {i}. " + "🔎" * 115 for i in range(8)]
        self.board.record(
            dict(
                decisions=[],
                intents=[
                    dict(id=i, revision=1, retire=True, release_quote=q)
                    for i, q in enumerate(drops, 1)
                ],
            ),
            texts=tuple(drops),
            turn="withdraw",
        )
        receipt = self.open_review()
        tail = self.call(review_id=receipt, after_id=last - 1)
        first = self.call(review_id=receipt)
        self.assertEqual(len(first["records"]), first["total"])
        self.assertLessEqual(tool_bytes(first) + 64, 8192)
        self.assertTrue(first["released_intent"])
        self.assertEqual(first["intent_cursor"], tail["intent_cursor"])
        self.assertEqual(first["released_intent"], tail["released_intent"])
        self.assertEqual(first.get("earlier_releases"), tail.get("earlier_releases"))
        self.assertEqual(tail, self.call(review_id=receipt, after_id=last - 1))

    def test_byte_split_does_not_issue_a_hidden_continuation(self):
        for i in range(9):
            last = self.add_choice(f"Fold {i}. " + "📊" * 220, 3)
        rules = [f"Quote {i}. " + "🔎" * 220 for i in range(8)]
        self.seed(
            *(dict(quote=q, nodes=[3]) for q in rules), dict(quote="Old.", nodes=[3])
        )
        amend(
            self.board,
            dict(id=9, revision=1, retire=True, release_quote="Remove this rule."),
        )
        receipt = self.open_review()
        tail = self.call(review_id=receipt, after_id=last - 1)
        self.assertNotIn("released_intent", tail)
        first = self.call(review_id=receipt)
        self.assertIn("next_after_id", first)
        self.assertNotIn("intent_batch", first)
        self.assertEqual(first["total"], 10)
        self.assertLessEqual(tool_bytes(first) + 64, 8192)
        token = first["intent_cursor"]
        self.assertEqual(token, tail["intent_cursor"])
        for n in range(1, 9):
            with self.assertRaisesRegex(ValueError, "position"):
                self.call(intent_cursor=token[:-1] + str(n))
        result = self.call(intent_cursor=token)
        self.assertEqual(result["withdrawal_total"], 1)
        self.assertTrue(self.call(intent_cursor=result["intent_cursor"])["intents"])

    def test_withdrawals_complete_each_review_page_even_after_a_later_read(self):
        count = 24
        active = dict(quote="Preserve the unit labels.", nodes=[2, 5])
        self.seed(
            *(dict(quote=f"Old rule {n}.", nodes=[1, 3, 5]) for n in range(count)),
            dict(quote="Chart only.", nodes=[5]),
            active,
        )
        receipt = self.open_review()
        drops = [f"Drop metric {n}. " + '"\\🔎' * 70 for n in range(1, count + 1)]
        private = "Remove the chart labels."
        for start in range(0, count + 1, 8):
            texts = (drops + [private])[start : start + 8]
            self.board.record(
                dict(
                    decisions=[],
                    intents=[
                        dict(id=n, revision=1, retire=True, release_quote=q)
                        for n, q in enumerate(texts, start + 1)
                    ],
                ),
                texts=tuple(texts),
                turn=f"release-{start}",
            )
        first = self.call(review_id=receipt)
        with patch("context_pages.recent_releases", side_effect=AssertionError):
            last = self.call(review_id=receipt, after_id=4)
            self.assertEqual(first, self.call(review_id=receipt))
        for packet in (last, first):
            self.assertLessEqual(tool_bytes(packet) + 2, 8192)
            self.assertNotIn(private, str(packet))
            inline = [packet["released_intent"], *packet.get("earlier_releases", ())]
            self.assertEqual(inline[0]["id"], "I24")
            read = [row for row in inline if "release_quote" in row]
            token = packet["intent_cursor"]
            rules = []
            while token:
                page = self.call(intent_cursor=token)
                self.assertEqual(page["intent_page"], token)
                self.assertLessEqual(tool_bytes(page) + 64, 4096)
                self.assertEqual(page["review_id"], receipt)
                self.assertEqual(page["intent_total"], 1)
                self.assertNotIn(private, str(page))
                self.assertNotIn("Old rule", str(page))
                rules.extend(page["intents"])
                self.assertEqual(len(rules), 1)
                read.extend(page["withdrawals"])
                token = page.get("intent_cursor")
            self.assertEqual(rules[0]["nodes"], [2])
            self.assertEqual(rules[0]["other_node_count"], 1)
            self.assertEqual([r["release_quote"] for r in read], drops[::-1])
            self.assertTrue(all(r["nodes"] == ["D01", "D03"] for r in read))

        # Reinstatement on just one of the two visible nodes narrows one
        # notice. Replaying either list with its old cursor is now invalid.
        amend(self.board, dict(quote="Old rule 23.", nodes=[3]), turn="restore")
        for packet in (first, last):
            with self.assertRaises(ValueError):
                self.call(intent_cursor=packet["intent_cursor"])
        self.assertEqual(
            self.call(review_id=receipt)["released_intent"]["nodes"], ["D01"]
        )

    def test_release_only_review_pages_follow_the_edit_and_its_prerequisites(self):
        self.seed(
            *(dict(quote=f"Filter {n}.", nodes=[1, 3, 5]) for n in range(12)),
            dict(quote="Private note.", nodes=[5]),
        )
        receipt = self.open_review()
        changes = [f"Remove filter {n}. " + "🔎" * 215 for n in range(12)]
        for start in (0, 8):
            quotes = (changes + ["Drop private note."])[start : start + 8]
            self.board.record(
                dict(
                    decisions=[],
                    intents=[
                        dict(id=i, revision=1, retire=True, release_quote=q)
                        for i, q in enumerate(quotes, start + 1)
                    ],
                ),
                texts=tuple(quotes),
                turn=f"drop-{start}",
            )
        self.assertFalse(self.board.intents)
        views = [(self.call(review_id=receipt), self.c.input_pages)]
        for portable in (True, False):
            launch, data = self.launch(portable=portable)
            views.append((data["decision_continuity"], launch.pages))
            if portable:
                views.append((data["decision_context"], launch.pages))
            else:
                self.b.start_review("resume", launch)
                views.append(
                    (self.c.project("resume", 8192)["context"], self.c.native_pages)
                )
        for packet, receipts in views:
            self.assertNotIn("private note", str(packet))
            inline = [packet["released_intent"], *packet.get("earlier_releases", ())]
            read = [v for v in inline if "release_quote" in v]
            token = packet["intent_cursor"]
            while token:
                page = Remainder.read(
                    self.board, receipts, dict(decisions=[], intent_cursor=token)
                )
                self.assertEqual(page["intents"], [])
                read.extend(page["withdrawals"])
                token = page.get("intent_cursor")
            self.assertEqual([v["release_quote"] for v in read], changes[::-1])
            self.assertTrue(all(v["nodes"] == ["D01", "D03"] for v in read))

    def test_multiple_releases_follow_the_review_and_its_current_revisions(self):
        self.seed(
            dict(quote=OLD, nodes=[1, 5]),
            dict(quote=NEW, nodes=[3]),
            dict(quote="Label samples.", nodes=[5]),
        )
        receipt = self.open_review()
        original = "Drop the short summary exception."
        latest = "Drop the 95% threshold."
        private = "Skip the sample labels."
        for ref, change in enumerate((original, latest, private), 1):
            self.board.record(
                dict(
                    decisions=[],
                    intents=[
                        dict(id=ref, revision=1, retire=True, release_quote=change)
                    ],
                ),
                turn=f"drop-{ref}",
                texts=(change,),
            )
        page = self.call(review_id=receipt)
        self.assertEqual(
            page["released_intent"], dict(id="I02", nodes=["D03"], release_quote=latest)
        )
        self.assertEqual(
            page["earlier_releases"],
            [dict(id="I01", nodes=["D01"], release_quote=original)],
        )
        self.assertNotIn(private, str(page))
        for portable in (False, True):
            _, data = self.launch(portable=portable)
            context = data["decision_continuity"]
            self.assertEqual(context["earlier_releases"], page["earlier_releases"])
            self.assertNotIn(private, str(data))
        amend(self.board, dict(quote=NEW, nodes=[3]), turn="reinstate")
        refreshed = self.call(review_id=receipt)
        self.assertEqual(refreshed["released_intent"], page["earlier_releases"][0])
        self.assertNotIn("earlier_releases", refreshed)
        self.assertNotIn(latest, str(refreshed))
        self.assertNotIn(private, str(refreshed))

    def test_graph_pages_cover_only_affected_owners_even_beyond_first_screen(self):
        shared = [
            dict(quote=f"Policy {i}. " + "漢" * 180, nodes=[3, 5]) for i in range(19)
        ]
        self.seed(dict(quote=OLD, nodes=[5]), *shared)
        self.open_review()
        for portable in (False, True):
            launch, data = self.launch(portable=portable)
            packet = data["decision_continuity"]
            self.assertLessEqual(projected_bytes(packet), REPAIR_BYTES)
            if portable:
                focus = data["decision_context"]
                pages = launch.pages
            else:
                self.b.start_review("resume", launch)
                # This window cannot fit even one full multilingual rule.
                small = self.c.project("resume", 8192)["context"]
                first, later = self.collect(small, self.c.native_pages)
                self.assertFalse(first)
                self.assertEqual(len(later), len(shared))
                self.assertTrue(all(i["nodes"] == [3] for i in later))
                self.assertTrue(all(i["other_node_count"] == 1 for i in later))
                focus = self.c.project("resume", 128000)["context"]
                pages = self.c.native_pages
            for view, receipts in ((packet, launch.pages), (focus, pages)):
                first, later = self.collect(view, receipts)
                self.assertTrue(first and later)
                self.assertTrue(all(i["nodes"] == ["D03"] for i in first))
                self.assertTrue(all(i["nodes"] == [3] for i in later))
                self.assertTrue(all(i["other_node_count"] == 1 for i in first + later))
                self.assertCountEqual(
                    [r["quote"] for r in first + later], [r["quote"] for r in shared]
                )
        self.assertEqual(self.board.intents[2]["nodes"], [3, 5])

    def test_shared_owners_follow_the_pending_join_and_shrink_after_approval(self):
        self.seed(dict(quote=NEW, nodes=[1, 3, 5]), dict(quote=OLD, nodes=[5]))
        receipt = self.open_review()
        _, portable = self.launch(portable=True)
        launch, native = self.launch()
        self.b.turn = "join"
        self.b.start_review(self.b.turn, launch)
        for packet in (
            portable["decision_context"],
            portable["decision_continuity"],
            native["decision_continuity"],
            self.c.project("join", 128000)["context"],
        ):
            (rule,) = packet["user_intent"]
            self.assertEqual(rule["nodes"], ["D01", "D03"])
            self.assertEqual(rule["other_node_count"], 1)
            self.assertEqual(rule["quote"], NEW)
        page = self.call(review_id=receipt)
        (rule,) = self.call(intent_cursor=page["intent_cursor"])["intents"]
        self.assertEqual(rule["nodes"], [1, 3])
        self.assertEqual(rule["other_node_count"], 1)
        self.call(keep(4))
        (rule,) = self.c.project("join", 128000)["context"]["user_intent"]
        self.assertEqual(rule["nodes"], ["D03"])
        self.assertEqual(rule["other_node_count"], 2)
        self.assertEqual(self.board.intents[1]["nodes"], [1, 3, 5])

    def test_explicit_trial_input_survives_first_packet_and_live_reread(self):
        merged = self.add_choice("Include confidence intervals")
        self.seed(
            dict(quote=OLD, nodes=[5]),
            dict(quote=NEW, nodes=[merged]),
            dict(quote="Preserve units.", nodes=[1, merged, 5]),
        )
        receipt = self.open_review()
        self.board.change(self.board.rows[3], merge_roots=[3, merged])
        launch, data = self.launch()
        self.assertEqual(launch.nodes, (3, merged))
        first = data["decision_continuity"]["user_intent"]
        self.assertEqual({r["quote"] for r in first}, {NEW, "Preserve units."})
        self.assertEqual(
            next(i for i in first if i["quote"] != NEW)["other_node_count"], 1
        )
        self.b.turn = "merged"
        self.b.start_review(self.b.turn, launch)
        page = self.call(review_id=receipt)
        rules = self.call(intent_cursor=page["intent_cursor"])["intents"]
        self.assertEqual({r["quote"] for r in rules}, {NEW, "Preserve units."})
        self.assertEqual(
            next(i for i in rules if i["quote"] != NEW)["nodes"], [1, merged]
        )
        self.assertEqual(self.c.work, (5,))

    def test_old_page_cannot_reveal_a_previous_or_wider_scope(self):
        self.seed(
            *(dict(quote=f"Item {n} " + "漢" * 175, nodes=[2, 5]) for n in range(13))
        )
        self.open_review()
        launch, data = self.launch()
        token = data["decision_continuity"]["intent_cursor"]
        amend(resume(self.board), dict(id=1, revision=1, quote=NEW, nodes=[5]))
        with self.assertRaisesRegex(ValueError, "map changed"):
            Remainder.read(
                self.board, launch.pages, dict(decisions=[], intent_cursor=token)
            )
        latest, data = self.launch()
        first, later = self.collect(data["decision_continuity"], latest.pages)
        self.assertNotIn(NEW, [i["quote"] for i in first + later])
        self.assertEqual(len(first + later), 13)

    def test_preview_and_retry_use_the_same_rules_without_rebuilding_reply_history(
        self,
    ):
        self.seed(
            dict(quote=OLD, nodes=[1, 5]),
            dict(quote="Include an appendix.", nodes=[4]),
            dict(quote="Anonymize reports.", project=True),
            dict(quote="Private figure.", nodes=[5]),
        )
        receipt = self.open_review()
        b = self.board
        expected = graph_index(b.rows, b.intents, b.intent_text_versions)
        with (
            patch(
                "compose.graph_index", side_effect=AssertionError("full reply index")
            ),
            patch("compose.rule_index", wraps=rule_index) as indexed,
        ):
            for roots in ((4,), (5,), (1, 3), (4, 5), (999,)):
                self.assertEqual(
                    self.c.intent_refs(roots), select_context(expected, roots).intents
                )
            page = self.call(review_id=receipt)
            self.assertEqual(indexed.call_count, 1)
            amend(resume(b), dict(id=1, revision=1, nodes=[1], quote=NEW))
            with self.assertRaises(StaleReview) as error:
                self.call(keep(4), review_id=receipt)
            current = self.b.stale_review(error.exception)["current_review"]
            self.assertNotEqual(current["intent_cursor"], page["intent_cursor"])
            self.assertEqual(indexed.call_count, 2)
            self.assertEqual(self.c.intent_refs((4,)), (3, 2, 5))
            self.assertEqual(indexed.call_count, 2)
        full = self.c.decision_index()
        self.assertTrue(full.path_versions)
        self.assertEqual(select_context(full, (4,)).intents, (3, 2, 5))
        self.assertIs(self.c.review_rules(), full)

    def test_reconcile_after_disabled_resume_defers_every_change_until_on(self):
        self.seed(dict(quote=OLD, nodes=[1]))
        receipt = self.open_review()
        b = self.board
        amend(b, dict(id=1, revision=1, nodes=[1], quote=NEW))
        with b.write() as db:
            withdrawal = Withdrawal(b.thread, sources(db), frozenset(["later"]), None)
        b.toggle(False)
        off = resume(b)
        off.reconcile(withdrawal)
        self.assertFalse(off.rows)
        self.assertFalse(off.enabled)
        off.toggle(True)
        self.assertEqual(off.intents[1]["quote"], OLD)
        self.assertEqual(off.rows[4]["revision"], 4)
        with self.assertRaises(StaleReview):
            write(off, keep(4, 3), review=(3, receipt))
        off.revert_turns(["later"])
        self.assertEqual(off.rows[4]["revision"], 4)
        write(off, keep(4, 4), review=(3, receipt))

    def test_replace_read_and_rewind_across_clients(self):
        self.seed(dict(quote=OLD, nodes=[1]), dict(quote="Private figure.", nodes=[5]))
        receipt = self.open_review()
        prior = self.call(review_id=receipt)
        old = self.board.rows[4]
        peer = resume(self.board)
        amend(peer, dict(id=1, revision=1, quote=NEW, nodes=[1]))
        self.assertEqual(peer.rows[4], dict(old, revision=3))
        self.assertEqual(peer.reviews.sources, {4: 3})
        with self.assertRaisesRegex(ValueError, "Decision changed"):
            self.board.change(old, aligned=True, needs_review=False)
        with self.assertRaises(ValueError):
            self.call(intent_cursor=prior["intent_cursor"])
        for edit in (
            keep(4),
            choice("Detailed", id=4, revision=2),
            dict(id=4, revision=2, review="retire"),
        ):
            with self.assertRaises(StaleReview) as conflict:
                self.call(edit, review_id=receipt)
            self.assertEqual(self.board.seq, peer.seq)
        packet = self.b.stale_review(conflict.exception)["current_review"]
        self.assertEqual(packet["records"][0]["revision"], 3)
        quotes = self.call(intent_cursor=packet["intent_cursor"])["intents"]
        self.assertEqual(quotes, [dict(id=1, revision=2, quote=NEW, nodes=[1])])
        peer.revert_turns(["later"])
        with self.assertRaises(StaleReview):
            self.call(keep(4, 3), review_id=receipt)
        again = self.call(review_id=receipt)
        self.assertEqual(again["records"][0]["revision"], 4)
        self.assertEqual(
            self.call(intent_cursor=again["intent_cursor"])["intents"][0]["quote"], OLD
        )
        self.call(keep(4, 4), review_id=receipt)
        self.assertFalse(resume(self.board).reviews.pending(3))
        self.assertEqual(self.c.work, (self.other,))

    def test_one_shared_rule_can_change_on_the_other_branch(self):
        sibling = self.add_choice("Figure legend", self.other, 3)
        self.seed(dict(quote=OLD, nodes=[1, self.other]))
        receipt = self.open_review()
        first = self.board.rows[4]
        amended = amend(
            resume(self.board), dict(id=1, revision=1, quote=NEW, nodes=[self.other])
        )
        self.assertEqual(
            amended["saved_intents"][0]["retained"], dict(id=1, revision=2, nodes=[1])
        )
        page = self.call(review_id=receipt)
        self.assertEqual(
            [(r["id"], r["revision"]) for r in page["records"]], [(4, 2), (sibling, 3)]
        )
        self.assertEqual(self.board.rows[4], first)
        with self.assertRaises(StaleReview):
            self.call(keep(4), keep(sibling), review_id=receipt)
        self.assertTrue(resume(self.board).rows[4]["needs_review"])
        self.call(keep(4), keep(sibling, 3), review_id=receipt)

    def test_new_global_rule_and_retraction_reach_every_pending_review_once(self):
        self.begin("both")
        a, c = self.call(
            choice("By person", id=1, revision=1), choice("Markdown", id=3, revision=1)
        )["reviews"]
        b = self.board
        amend(b, dict(quote=OLD, project=True), dict(quote=NEW, nodes=[1, 2, 4]))
        self.assertEqual(
            [b.rows[n]["revision"] for n in (1, 2, 3, 4, 5)], [2, 3, 2, 3, 1]
        )
        self.assertEqual(b.reviews.sources, {2: 1, 4: 3})
        seq = b.seq
        amend(b, dict(id=1, revision=1, project=True, quote=OLD), turn="same")
        self.assertEqual(b.seq, seq)
        amend(
            b,
            dict(id=1, revision=1, retire=True, release_quote="Remove this rule."),
            turn="drop",
            changes=[keep(2, 3)],
        )
        self.assertFalse(b.rows[2]["needs_review"])
        self.assertEqual(b.rows[4]["revision"], 4)
        self.assertEqual(self.call(review_id=a["review_id"])["total"], 0)
        self.call(keep(4, 4), review_id=c["review_id"])
        b.revert_turns(["drop"])
        self.assertEqual(b.intents[1]["quote"], OLD)
        self.assertFalse(b.reviews.sources)

    def test_current_edges_only_with_a_cycle_and_a_separate_link(self):
        b = self.board
        linked = self.add_choice("Legend", 3)
        write(b, dict(id=linked, revision=1, links=[1]))
        self.open_review()
        write(
            b,
            dict(id=2, revision=1, depends_on=[1, 4]),
            dict(id=4, revision=2, depends_on=[2, 3]),
        )
        before = b.rows.copy()
        amend(b, dict(quote=OLD, nodes=[1]))
        self.assertEqual(b.rows[linked], before[linked])
        self.assertEqual(b.rows[4], dict(before[4], revision=before[4]["revision"] + 1))
        write(b, dict(id=2, revision=b.rows[2]["revision"], depends_on=[5]))
        latest = b.rows[4]
        amend(b, dict(id=1, revision=1, quote=NEW, nodes=[1]), turn="updated")
        self.assertEqual(b.rows[4], latest)
        amend(b, dict(quote="Include every run.", nodes=[5]), turn="other")
        self.assertEqual(b.rows[4]["revision"], latest["revision"] + 1)

    def test_multiple_causes_rollback_and_a_same_call_resolution(self):
        self.add_choice("Caption", 4)
        receipt = self.open_review()
        b = self.board
        with self.assertRaises(ValueError):
            amend(
                b,
                dict(quote=OLD, nodes=[1]),
                dict(quote=NEW, nodes=[999]),
                changes=[choice("By household", id=1, revision=1)],
            )
        self.assertEqual(resume(b).rows, b.rows)
        self.assertEqual(b.intents, {})
        amend(
            b,
            dict(quote=OLD, nodes=[1]),
            dict(quote=NEW, nodes=[4]),
            changes=[choice("By household", id=1, revision=1), keep(4)],
        )
        self.assertEqual(b.rows[4]["revision"], 3)
        self.assertFalse(b.rows[4]["needs_review"])
        self.assertEqual(b.rows[6]["revision"], 3)
        self.assertEqual(b.reviews.receipt(b.rows[6]), receipt)
        self.assertEqual(b.rows[2]["revision"], 2)

    def test_resumed_graph_review_reads_live_rules_separately_from_the_working_card(
        self,
    ):
        self.seed(
            dict(quote=OLD, nodes=[1, 5]), dict(quote="Other request.", nodes=[5])
        )
        receipt = self.open_review()
        self.b.turn = "review"
        self.c.start("review", (3,), repair=True, review=(3, receipt))
        old = self.call(review_id=receipt)
        peer = resume(self.board)
        amend(peer, dict(id=1, revision=1, quote=NEW, nodes=[1]))
        with self.assertRaises(StaleReview) as conflict:
            self.call(keep(4))
        page = self.b.stale_review(conflict.exception)["current_review"]
        with self.assertRaises(ValueError):
            self.call(intent_cursor=old["intent_cursor"])
        rules = self.call(intent_cursor=page["intent_cursor"])
        self.assertEqual(rules["review_id"], receipt)
        self.assertEqual(
            rules["intents"], [dict(id=3, revision=1, quote=NEW, nodes=[1])]
        )
        self.assertNotIn("patch_cursor", page)
        self.assertEqual(self.c.work, (5,))
        self.assertEqual(self.c.focus, (3,))
        self.call(keep(4, 3))
        self.assertNotIn("intent_cursor", self.call(review_id=receipt))

    def test_excluding_an_editor_from_a_fork_changes_only_the_copy(self):
        self.seed(dict(quote=OLD, nodes=[2]))
        receipt = self.open_review()
        b = self.board
        amend(b, dict(id=1, revision=1, nodes=[2], quote=NEW))
        target = str(uuid4())
        b.copy_to(target, excluded=("later",))
        child = Board(b.home, target)
        self.assertEqual(child.intents[1]["quote"], OLD)
        self.assertEqual(child.rows[4]["revision"], 4)
        self.assertEqual(child.reviews.receipt(child.rows[4]), receipt)
        with self.assertRaises(StaleReview):
            write(child, keep(4, 3), review=(3, receipt))
        self.assertEqual(resume(b).intents[1]["quote"], NEW)
        self.assertEqual(b.rows[4]["revision"], 3)
        self.call(keep(4, 3), review_id=receipt)

    def test_restoring_an_intermediate_card_reconnects_the_earlier_rule(self):
        self.seed(dict(quote=OLD, nodes=[1]))
        receipt = self.open_review()
        b = self.board
        before = b.rows[4]
        b.change(b.rows[2], retired=True)
        self.assertNotIn("intent_cursor", self.call(review_id=receipt))
        self.assertEqual(b.rows[4], dict(before, revision=3))
        b.change(b.rows[2], retired=False)
        with self.assertRaises(StaleReview):
            self.call(keep(4, 3), review_id=receipt)
        page = self.call(review_id=receipt)
        self.assertEqual(
            self.call(intent_cursor=page["intent_cursor"])["intents"][0]["quote"], OLD
        )
        self.assertEqual(b.rows[4], dict(before, revision=4))
        b.change(b.rows[5], retired=True)
        self.call(keep(4, 4), review_id=receipt)

    def test_no_op_title_and_new_rule_return_the_final_review_revision(self):
        receipt = self.open_review()
        self.call(dict(id=4, revision=2, title="Table"))
        self.c.user_texts.append(NEW)
        result = self.call(
            dict(id=4, revision=3, title="Table"), intents=[dict(nodes=[1], quote=NEW)]
        )
        (report,) = result["saved"]
        self.assertEqual(report, dict(id=4, revision=4))
        self.call(dict(report, review="keep"), review_id=receipt)

    def test_restore_with_a_local_cursor_reaches_a_different_review(self):
        self.seed(dict(quote=OLD, nodes=[2]))
        b = self.board
        write(b, dict(id=4, revision=1, depends_on=[1, 3]))
        write(
            b,
            choice("Markdown", id=3, revision=1),
            choice("By person", id=1, revision=1),
        )
        write(b, dict(id=2, revision=2, review="retire"))
        self.assertEqual(b.reviews.sources, {4: 3})
        self.assertEqual(b.pending_intents(1)[1]["quote"], OLD)
        c = Composer(b)
        c.use([1])
        c.start("restore")
        packet = c.project("restore", 128000)["context"]

        def local(**args):
            return b.record(
                dict(decisions=[], **args),
                context_pages=c.native_pages,
                origins=c.focus,
                turn=c.turn,
            )

        token = local(recovery_cursor=packet["recovery_cursor"])["restore_cursor"]
        before = b.rows[4]
        local(restore_cursor=token, intents=[dict(id=1, revision=1, nodes=[1])])
        self.assertEqual(b.intents[1]["nodes"], [1])
        self.assertEqual(b.rows[4], dict(before, revision=before["revision"] + 1))
        self.assertEqual(resume(b).reviews.sources, {4: 3})
        b.revert_turns(["restore"])
        self.assertEqual(b.rows[4]["revision"], before["revision"] + 2)
        self.assertFalse(b.intents)


if __name__ == "__main__":
    unittest.main()
