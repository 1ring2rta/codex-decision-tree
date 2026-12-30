"""Whole selected material, reply versions, and bounded scoped recovery."""

from contextlib import closing
from itertools import chain
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "plugin"), str(ROOT / "dist/deps")]
from board import Board
from compose import Composer, context_budget, projected_bytes
from components import Components
from context_pages import reply_cost, tool_bytes
import questions
import reconcile


def choice(text, *parents):
    return dict(decision=text, reason="Why", impact="Effect", depends_on=list(parents))


class MaterialTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home, self.thread = Path(tmp.name), str(uuid4())
        self.board = b = Board(self.home, self.thread)
        b.toggle(True)
        b.record(
            dict(
                decisions=[
                    choice("Split by session"),
                    choice("Score every fold", 1),
                    choice("Prepare export"),
                ]
            )
        )
        self.c = Composer(b)
        self.parts = self.c.parts

    def pages(self, packet, *, composer=None):
        c = composer or self.c
        seen = set()
        token = packet.get("material_cursor")
        while token:
            self.assertNotIn(token, seen)
            seen.add(token)
            args = dict(decisions=[], material_cursor=token)
            page = c.board.record(args, context_pages=c.native_pages)
            self.assertEqual(page["material_total"], packet["omitted_material_count"])
            self.assertTrue(0 < len(page["material"]) <= 12)
            self.assertLessEqual(
                len(json.dumps(page, ensure_ascii=False).encode()), 8192
            )
            self.assertEqual(c.board.record(args, context_pages=c.native_pages), page)
            yield page["material"]
            token = page.get("material_cursor")

    def test_only_selected_material_survives_resume_and_compaction(self):
        b, c, p = self.board, self.c, self.parts
        p.add(2, b.rows[2], "Private draft")
        common = p.add(2, b.rows[2], "Shared note")
        tips = [p.add(common, b.rows[2], name) for name in ("Alpha", "Beta")]
        p.add(2, b.rows[2], "Sibling")
        c.use(tips)
        for instance in (c, Composer(Board(self.home, self.thread))):
            packet = instance.project("work", 128000, 1)["context"]
            self.assertEqual(
                [r["note"] for r in packet["material"]],
                ["Alpha", "Beta", "Shared note"],
            )
            self.assertNotIn("material_cursor", packet)
            self.assertNotIn("Private draft", str(packet))
            self.assertNotIn("Sibling", str(packet))
            self.assertEqual(packet["work"], ["C03", "C04"])
        self.assertEqual(b.record(dict(decisions=[]))["total"], 3)
        c.use([2])
        self.assertNotIn("material", c.project("owner", 128000)["context"])
        c.use([])
        self.assertEqual(c.project("full", 128000), {})

    def test_question_uses_spare_bytes_and_pages_only_the_selected_cards(self):
        b, c = self.board, self.c
        large = [
            dict(
                decision=f"Use policy {i}.",
                reason="🧮" * 400,
                impact='<>"\\' * 100,
                depends_on=[1],
                links=[3],
            )
            for i in range(8)
        ]
        b.record(dict(decisions=large))
        selected = tuple(range(4, 12))
        c.start("question", selected)
        for window in (8192, 32000, 128000, 512000):
            base = c.project("question", window)["context"]
            with_details = c.project("question", window, asking=True)["context"]
            self.assertLessEqual(projected_bytes(with_details), context_budget(window))
            filtered = json.loads(json.dumps(with_details))
            for entry in filtered["choices"]:
                if details := entry.pop("codex_explanation", None):
                    self.assertIn(int(entry["id"][1:]), selected)
                    self.assertEqual(details["reason"], large[0]["reason"])
                    self.assertEqual(details["impact"], large[0]["impact"])
            self.assertEqual(filtered, base)
            packet, _ = c.portable_selection(selected, window=window, asking=True)
            self.assertLessEqual(projected_bytes(packet), context_budget(window))
        self.assertIn("codex_explanation", with_details["choices"][0])
        self.assertNotIn("codex_explanation", with_details["choices"][-1])
        self.assertNotIn("codex_explanation", str(c.project("question", window)))
        count = 0
        records = []
        after = 0
        while True:
            page = questions.records(b, reversed(selected), after)
            count += 1
            self.assertLessEqual(tool_bytes(page), 8192)
            self.assertEqual(page["total"], 8)
            records.extend(page["records"])
            if "next_after_id" not in page:
                break
            self.assertGreater(page["next_after_id"], after)
            after = page["next_after_id"]
        self.assertGreater(count, 1)
        self.assertEqual([r["id"] for r in records], list(selected))
        for r in records:
            self.assertNotIn("links", r)
            self.assertEqual(r["codex_explanation"]["impact"], large[0]["impact"])

    def test_question_shares_one_allowance_after_shorter_explanations(self):
        def explanation(n, cost):
            value = dict(reason="🧮<>", impact="Review")
            size = projected_bytes(dict(codex_explanation=value)) - 1
            self.assertGreaterEqual(cost, size)
            value["reason"] += "a" * (cost - size)
            return dict(id=n, value=value)

        def shown(budget, *costs, free=0):
            rows = {i: explanation(i, k) for i, k in enumerate(costs, 1)}
            data = dict(
                choices=[dict(id=f"D{n:02}", decision="Split") for n in rows],
                note="",
            )
            reply = ["earlier", "Use <fold> labels."]
            labels = ["D01"]
            reserved = len(',"prior_replies":[]') + reply_cost(
                reply[0], labels, reply[1]
            )
            data["note"] = "x" * (budget - free - projected_bytes(data) - reserved)
            questions.attach(
                rows,
                [1, *rows],
                data,
                budget,
                recalled=[reply],
                reply_nodes={reply[0]: labels},
            )
            self.assertLessEqual(
                projected_bytes(data) + reserved,
                min(16384, budget + min(512, budget // 8)),
            )
            return [r["id"] for r in data["choices"] if "codex_explanation" in r]

        self.assertEqual(shown(1024, 128), ["D01"])
        self.assertEqual(shown(1024, 129), [])
        self.assertEqual(shown(2666, 333), ["D01"])
        self.assertEqual(shown(2666, 334), [])
        self.assertEqual(shown(10666, 320, 192, 100), ["D01", "D02"])
        self.assertEqual(shown(10666, 320, 193, 100), ["D01", "D03"])
        self.assertEqual(shown(2666, 416, 100, free=100), ["D02"])
        self.assertEqual(shown(16200, 184), ["D01"])
        self.assertEqual(shown(16384, 80), [])
        self.assertEqual(shown(16384, 80, free=80), ["D01"])

    def test_busy_question_keeps_the_same_choices_intents_and_next_page(self):
        b, c = self.board, self.c
        rule = "Report every fold."
        b.record(
            dict(decisions=[], intents=[dict(quote=rule, nodes=[1])]),
            texts=(rule,),
            turn="request",
        )
        for start in range(4, 64, 12):
            b.record(
                dict(
                    decisions=[
                        choice(
                            f"Policy {i}. " + "Check the patient count. " * 8,
                            i - 1 if i > 4 else 2,
                        )
                        for i in range(start, start + 12)
                    ]
                )
            )
        b.record(
            dict(
                decisions=[
                    dict(
                        choice("Use a separate fold", 63),
                        reason="Calibration. " * 17,
                        impact="Fewer training records. " * 4,
                    )
                ]
            )
        )
        c.start("question", (64,))
        for window in (32000, 128000):
            base = c.project("question", window)["context"]
            self.assertIn("decision_cursor", base)
            request = c.project("question", window, asking=True)["context"]
            self.assertEqual(request["user_intent"][0]["quote"], rule)
            self.assertEqual(request["work"], ["D64"])
            self.assertEqual(request["decision_cursor"], base["decision_cursor"])
            clone = json.loads(json.dumps(request))
            self.assertEqual(
                clone["choices"][0].pop("codex_explanation"),
                questions.explanation(b.rows[64]),
            )
            self.assertEqual(clone, base)
            self.assertGreater(projected_bytes(request), context_budget(window))
            self.assertLessEqual(
                projected_bytes(request),
                context_budget(window) + min(512, context_budget(window) // 8),
            )
            self.assertEqual(c.project("question", window)["context"], base)
            page = b.record(
                dict(decisions=[], decision_cursor=base["decision_cursor"]),
                context_pages=c.native_pages,
            )
            self.assertTrue(page["choices"])
            self.assertNotIn("codex_explanation", str(page))

    def test_questions_never_revive_withheld_explanations(self):
        b = self.board
        b.correct(b.rows[1], "Split by participant")
        changed, pending = questions.records(b, [1, 2], 0)["records"]
        self.assertEqual(changed["decision"], "Split by participant")
        self.assertNotIn("codex_explanation", changed)
        self.assertEqual(pending, dict(id=2, revision=2, status="needs_review"))
        c = self.c
        c.start("question", (1, 2))
        for packet in (
            c.project("question", 128000, asking=True)["context"],
            c.portable_selection((1, 2), asking=True)[0],
        ):
            self.assertNotIn("codex_explanation", str(packet))
            self.assertNotIn("Score every fold", str(packet))
            self.assertNotIn("review_cursor", packet)
            self.assertNotIn("recovery_cursor", packet)
        b.toggle(False)
        self.assertFalse(c.project("question", 128000, asking=True))

    def test_explanation_revision_only_invalidates_answers_that_use_it(self):
        b, c, parts = self.board, self.c, self.parts
        index = c.decision_index()
        old = index.path_versions

        def ask(versions, text):
            node = parts.add(2, b.rows[2], text, "sent", sources=versions)
            parts.finish(node, "done", "Recorded " + text)
            return node

        legacy = ask({2: old[2]}, "legacy")
        live = ask({2: index.answer_versions[2]}, "current")
        other = ask({2: old[2], 3: index.answer_versions[3]}, "shared")
        c.use([live])
        plan = c.project("reply", 128000)
        basis = c.cache.delivered_basis(plan)
        c.reply = "Follow this rationale"
        c.finish("reply", True)
        b.record(dict(decisions=[dict(id=2, revision=1, key=True)]))
        self.assertFalse(c.inputs_changed(basis))
        # The upstream explanation was never selected. Leave it out of
        # the proof even if that decision was a necessary input.
        b.record(
            dict(
                decisions=[
                    dict(choice("Split by session"), id=1, revision=1, reason="New")
                ]
            )
        )
        self.assertFalse(c.inputs_changed(basis))
        b.record(
            dict(
                decisions=[
                    dict(choice("Score every fold", 1), id=2, revision=2, impact="New")
                ]
            )
        )
        self.assertTrue(c.inputs_changed(basis))
        self.assertEqual(old, c.decision_index().path_versions)
        c = Composer(Board(self.home, self.thread))
        c.use([live, legacy, other])
        plan = c.project("again", 128000, 1)
        self.assertEqual(plan["omit"], ["reply"])
        self.assertNotIn("Follow this rationale", str(plan))
        first, second, third = plan["context"]["material"]
        self.assertEqual(first["reply_status"], "outdated")
        self.assertEqual(second["reply"], "Recorded legacy")
        self.assertEqual(third["reply"], "Recorded shared")

    def test_reask_rebuilds_only_the_original_targets_and_verified_extra_sources(self):
        b, c, p = self.board, self.c, self.parts
        tip = p.add(2, b.rows[2], "Local schema")
        note = p.add(1, b.rows[1], "Sample names")
        versions = c.decision_index().answer_versions
        sources = {n: versions[n] for n in (2, 1, 3)}
        ask = p.add(
            tip, b.rows[2], "Which keys?", "sent", [(note, b.rows[1])], sources=sources
        )
        p.finish(ask, "done", "Use recordings", turn="first")

        def plan():
            return questions.reask_plan(p, c.decision_index(), ask)

        self.assertIsNone(plan())
        b.record(
            dict(
                decisions=[
                    dict(choice("Prepare export"), id=3, revision=1, reason="CSV")
                ]
            )
        )
        found = plan()
        self.assertEqual(found.original, (tip, note))
        self.assertEqual(found.extra, (3,))
        self.assertEqual(found.changed, (3,))
        self.assertEqual(found.targets, (tip, note, 3))
        self.assertEqual(found.text, "Which keys?")
        self.assertEqual(p.items[ask]["also"], [note])
        for unknown in (
            {3: versions[3]},
            {**sources, 1: ""},
            {**sources, 4: "unknown"},
        ):
            p.finish(ask, "done", "Unknown", turn="first", sources=unknown)
            self.assertIsNone(plan())
        p.finish(ask, "done", "Use recordings", turn="first", sources=sources)
        p.add(3, b.rows[3], "Independent")
        self.assertEqual(plan(), found)
        b.correct(b.rows[1], "Group by participant")
        self.assertIsNone(plan())

    def test_reask_never_silently_drops_targets_to_make_room(self):
        b, c, p = self.board, self.c, self.parts
        versions = c.decision_index().answer_versions
        notes = [p.add(1, b.rows[1], f"Sample {i}") for i in range(8)]
        ask = p.add(
            notes[0],
            b.rows[1],
            "Join these?",
            "sent",
            [(n, b.rows[1]) for n in notes[1:]],
            sources={1: versions[1], 3: versions[3]},
        )
        p.finish(ask, "done", "Combine", turn="first")
        text = "Keep test samples separate."
        b.record(
            dict(decisions=[], intents=[dict(quote=text, nodes=[3])]),
            texts=(text,),
            turn="new",
        )
        self.assertIsNone(questions.reask_plan(p, c.decision_index(), ask))

    def test_only_the_live_answer_version_can_be_delivered(self):
        b, c, p = self.board, self.c, self.parts
        sources = {1: c.decision_index().answer_versions[1]}
        node = p.add(1, b.rows[1], "Fold unit?", "sent", sources=sources)
        c.start("first", (1,))
        c.project("first", 128000, asking=True)
        c.reply = "By record"
        p.finish(node, "done", c.reply, turn="first")
        c.finish("first", True, discussion=node)
        text = "Use participants."
        b.record(
            dict(decisions=[], intents=[dict(quote=text, nodes=[1])]),
            texts=(text,),
            turn="rule",
        )
        c.start("second", (1,))
        c.project("second", 128000, asking=True)
        c.reply = "By participant"
        sources = {1: c.decision_index().answer_versions[1]}
        self.assertTrue(
            p.finish(
                node, "done", c.reply, previous="first", turn="second", sources=sources
            )
        )
        c.finish("second", True, discussion=node)
        c.use([node])
        visible = dict(assistant_turns=["first", "second"], complete_window=True)
        plan = c.project("next", 128000, 0, **visible)
        self.assertEqual(plan["omit"], ["first"])
        self.assertEqual(plan["context"]["material"][0]["reply_turn"], "second")
        self.assertNotIn("By record", str(plan))
        cold = Composer(Board(self.home, self.thread))
        compacted = cold.project("next", 128000, 1)
        self.assertEqual(compacted["context"]["material"][0]["reply"], "By participant")
        self.assertNotIn("By record", str(compacted))
        cold.use([1])
        self.assertEqual(
            set(cold.project("parent", 128000, **visible)["omit"]), {"first", "second"}
        )
        b.revert_turns({"second", "rule"})
        reopened = Composer(Board(self.home, self.thread))
        reopened.use([node])
        original = reopened.project("return", 128000, 1)
        self.assertEqual(original["context"]["material"][0]["reply"], "By record")
        self.assertNotIn("By participant", str(original))

    def test_rewind_skips_discarded_answers_in_details_and_future_retries(self):
        b, c, p = self.board, self.c, self.parts
        versions = {1: c.decision_index().answer_versions[1]}
        n = p.add(1, b.rows[1], "Group by?", "sent", sources=versions)
        c.use([n])
        previous = None
        for version in ("first", "second", "third", "fourth"):
            self.assertTrue(
                p.finish(
                    n,
                    "done",
                    version,
                    turn=version,
                    previous=previous,
                    sources=versions,
                )
            )
            previous = version
        # Retaining the second version must never present the third as older.
        thread = str(uuid4())
        b.copy_to(thread, excluded={"fourth", "third"})
        child = Composer(Board(self.home, thread)).parts
        self.assertEqual(child.items[n]["answer"], "second")
        self.assertEqual(child.earlier_answers(n), ("first",))
        self.assertTrue(
            child.finish(
                n, "done", "new", turn="new", previous="second", sources=versions
            )
        )
        self.assertEqual(child.earlier_answers(n), ("second", "first"))
        self.assertEqual(p.earlier_answers(n), ("third", "second", "first"))
        b.revert_turns({"second"})
        p.refresh()
        self.assertEqual(p.items[n]["answer"], "fourth")
        self.assertEqual(p.earlier_answers(n), ("third", "first"))
        b.revert_turns({"fourth", "third"})
        p.refresh()
        self.assertEqual(p.items[n]["answer"], "first")
        self.assertEqual(p.earlier_answers(n), ())

    def test_reask_versions_survive_compaction_fork_and_partial_rewind(self):
        b, c, p = self.board, self.c, self.parts
        versions = {1: c.decision_index().answer_versions[1]}
        node = p.add(1, b.rows[1], "Split how?", "sent", sources=versions)
        p.finish(node, "done", "By recording", turn="first")
        tip = p.add(node, b.rows[1], "One row per fold")
        c.use([tip])
        quote = "Separate the participants."
        b.record(
            dict(decisions=[], intents=[dict(quote=quote, nodes=[1])]),
            texts=(quote,),
            turn="rule",
        )
        new = {1: c.decision_index().answer_versions[1]}
        self.assertTrue(
            p.finish(
                node,
                "done",
                "By participant",
                previous="first",
                turn="second",
                sources=new,
            )
        )
        self.assertFalse(
            p.finish(
                node, "done", "Too late", previous="first", turn="racing", sources=new
            )
        )
        self.assertFalse(
            p.finish(node, "done", "\033", previous="second", turn="empty", sources=new)
        )
        self.assertEqual(p.earlier_answers(node), ("By recording",))
        self.assertEqual(p.items[node]["answer"], "By participant")
        self.assertTrue(
            p.finish(
                node,
                "done",
                "By person\033",
                previous="second",
                turn="third",
                sources=new,
            )
        )
        self.assertEqual(p.earlier_answers(node), ("By participant", "By recording"))
        restored = Composer(Board(self.home, self.thread))
        plan = restored.project("restore", 128000, 1)
        self.assertIn("By person", str(plan))
        self.assertNotIn("By participant", str(plan))
        self.assertNotIn("By recording", str(plan))
        with closing(sqlite3.connect(b.db)) as db:
            self.assertEqual(
                reconcile.sources(db), {"rule", "first", "second", "third"}
            )
        fork = str(uuid4())
        b.copy_to(fork, excluded={"second", "third"})
        child = Composer(Board(self.home, fork))
        self.assertEqual(child.parts.items[node]["answer"], "By recording")
        material = child.project("fork", 128000)["context"]["material"]
        self.assertEqual(material[1]["reply_status"], "outdated")
        self.assertNotIn("reply", material[1])
        b.revert_turns({"third"})
        p.refresh()
        self.assertEqual(p.items[node]["answer"], "By participant")
        self.assertEqual(p.earlier_answers(node), ("By recording",))
        self.assertEqual(p.links[node].turn, "second")
        b.revert_turns({"second", "rule"})
        p.refresh()
        self.assertEqual(p.links[node].turn, "first")
        self.assertEqual(p.earlier_answers(node), ())
        plan = c.project("restored", 128000)["context"]
        self.assertEqual(plan["material"][1]["reply"], "By recording")
        b.revert_turns({"first"})
        p.refresh()
        self.assertEqual(p.items[node]["state"], "reverted")
        self.assertFalse(
            p.finish(
                node,
                "done",
                "Too late",
                previous="first",
                turn="stale",
                sources=versions,
            )
        )

    def test_review_withholds_attached_text_then_keeps_only_the_question(self):
        b, c, p = self.board, self.c, self.parts
        source = c.decision_index().path_versions
        node = p.add(2, b.rows[2], "Which records?", "sent", sources={2: source[2]})
        p.finish(node, "done", "All sessions", turn="old")
        c.use([node])
        data = c.project("before", 128000)["context"]
        self.assertEqual(data["material"][0]["reply"], "All sessions")
        b.correct(b.rows[1], "Split by participant")
        pending = c.project("before", 128000)["context"]
        self.assertNotIn("material", pending)
        self.assertNotIn("material_cursor", pending)
        b.record(
            dict(
                decisions=[
                    dict(id=1, revision=2, decision="Split by participant"),
                    dict(id=2, revision=2, review="keep"),
                ]
            )
        )
        clean = Composer(Board(self.home, self.thread)).project("resumed", 128000)[
            "context"
        ]
        self.assertEqual(
            clean["material"][0],
            dict(
                id="C01",
                root="D02",
                parent="D02",
                question="Which records?",
                reply_status="outdated",
            ),
        )
        self.assertNotIn("All sessions", str(clean))
        self.assertEqual(p.items[node]["answer"], "All sessions")

    def test_complete_a_hidden_question_without_reopening_the_map(self):
        b, c, p = self.board, self.c, self.parts
        node = p.add(
            2,
            b.rows[2],
            "Which fold?",
            "sent",
            sources={2: c.decision_index().path_versions[2]},
        )
        b.clear(b.seq)
        p.refresh()
        p.finish(node, "done", "Second fold", turn="running")
        self.assertEqual(p.items, {})
        self.assertEqual(b.rows, {})
        b.undo_clear()
        c.use([node])
        restored = c.project("restore", 32000)["context"]["material"][0]
        self.assertEqual(restored["reply"], "Second fold")
        self.assertNotIn("reply_status", restored)

    def test_small_prerequisites_leave_room_for_more_complete_notes(self):
        b, c, p = self.board, self.c, self.parts
        parent = p.add(2, b.rows[2], "A" * 860)
        child = p.add(parent, b.rows[2], "B" * 860)
        c.use([child])
        data = c.project("selected", 32000)["context"]
        self.assertEqual(len(data["choices"]), 2)
        self.assertEqual([r["id"] for r in data["material"]], ["C02", "C01"])
        self.assertNotIn("material_cursor", data)
        self.assertLessEqual(projected_bytes(data), 32000 // 12)

    def test_combined_answer_checks_both_sources_without_replaying_other_notes(self):
        b, c, p = self.board, self.c, self.parts
        second = p.add(3, b.rows[3], "Private export note")
        path = c.decision_index().path_versions
        n = p.add(
            2,
            b.rows[2],
            "Compare",
            "sent",
            [(second, b.rows[3])],
            sources={2: path[2], 3: path[3]},
        )
        p.finish(n, "done", "Use the same metric", turn="compare")
        c.use([n])
        packet = c.project("report", 8192)["context"]
        self.assertNotIn("Private export", str(packet))
        self.assertEqual(packet["material"][0]["reply"], "Use the same metric")
        self.assertEqual({r["id"] for r in packet["choices"]}, {"D01", "D02"})
        b.record(dict(decisions=[dict(id=3, revision=1, key=True)]))
        self.assertIn("Use the same metric", str(c.project("report", 8192)))
        quote = "Round the export to three decimals."
        b.record(
            dict(decisions=[], intents=[dict(quote=quote, nodes=[3])]),
            texts=(quote,),
            turn="change",
        )
        data = c.project("report", 8192)["context"]
        self.assertNotIn(quote, str(data))
        self.assertEqual(data["material"][0]["reply_status"], "outdated")
        self.assertNotIn("Use the same metric", str(data))
        b.record(
            dict(
                decisions=[],
                intents=[
                    dict(
                        id=1,
                        revision=1,
                        retire=True,
                        release_quote="Drop the rounding requirement.",
                    )
                ],
            ),
            turn="release",
            texts=("Drop the rounding requirement.",),
        )
        after = c.project("report", 8192)["context"]
        self.assertEqual(after["material"][0]["reply_status"], "outdated")
        self.assertNotIn("Use the same metric", str(after))
        self.assertNotIn("D03", str(after))
        b.revert_turns({"change", "release"})
        restored = c.project("report", 8192)["context"]
        self.assertEqual(restored["material"][0]["reply"], "Use the same metric")

    def test_pagination_preserves_whole_notes_and_every_answer_character(self):
        b, c, p = self.board, self.c, self.parts
        hidden = p.add(2, b.rows[2], "Hidden")
        node = 2
        expected = {}
        for i in range(18):
            note = f"Entry {i} " + ("💾" if i % 2 else "<") * 1170
            node = p.add(node, b.rows[2], note)
            expected[f"C{-node:02}"] = note
        question = "Read this first " + "💾" * 1170
        n = p.add(
            node,
            b.rows[2],
            question,
            "sent",
            sources={2: c.decision_index().path_versions[2]},
        )
        answer = 'First line.\n💾*<x>"\\ ' * 1500
        p.finish(n, "done", answer, turn="long")
        c.use([n])
        self.assertNotEqual(n, hidden)
        for window in (8192, 32000, 128000, 256000):
            data = c.project("material", window)["context"]
            self.assertLessEqual(
                projected_bytes(data), max(1024, min(16384, window // 12))
            )
            pages = list(self.pages(data))
            self.assertGreater(len(pages), 1)
            rows = data.get("material", []) + list(chain.from_iterable(pages))
            self.assertNotIn("Hidden", str(rows))
            self.assertEqual(
                {r["id"]: r["note"] for r in rows if "note" in r}, expected
            )
            self.assertEqual(sum("note" in r for r in rows), 18)
            (main,) = [r for r in rows if "question" in r]
            self.assertEqual(main["question"], question)
            self.assertTrue(main["reply_truncated"])
            parts = [r for r in rows if "reply_part" in r]
            self.assertEqual(
                [r["reply_part"] for r in parts],
                list(range(1, main["reply_parts"] + 1)),
            )
            self.assertTrue(all(r["id"] == main["id"] for r in parts))
            self.assertEqual("".join(r["reply"] for r in parts), answer[:16000])

    def test_material_cursor_is_bound_to_the_submitted_view_and_revision(self):
        b, c, p = self.board, self.c, self.parts
        n = p.add(2, b.rows[2], "Check " + "x" * 1190, "sent")
        c.use([n])
        packet = c.project("ask", 8192)["context"]
        token = packet["material_cursor"]
        (page,) = list(self.pages(packet))
        self.assertEqual(page[0]["reply_status"], "sent")
        for invalid in (
            dict(after_id=0),
            dict(intents=[]),
            dict(decision_cursor=token),
            dict(intent_cursor=token),
            dict(review_id=1),
        ):
            with self.assertRaises(ValueError):
                b.record(
                    dict(decisions=[], material_cursor=token, **invalid),
                    context_pages=c.native_pages,
                )
        c.use([3])
        p.add(3, b.rows[3], "Another branch")
        self.assertEqual(list(self.pages(packet)), [page])
        other = Components(Board(self.home, self.thread))
        other.refresh()
        other.finish(n, "interrupted", "Partial answer")
        with self.assertRaisesRegex(ValueError, "changed"):
            list(self.pages(packet))
        fresh = c.project("ask", 8192)["context"]
        self.assertNotEqual(fresh["material_cursor"], token)
        (updated,) = list(self.pages(fresh))
        self.assertNotIn("Partial answer", str(updated))
        self.assertEqual(updated[0]["reply_status"], "interrupted")
        c.finish("ask", False)
        with self.assertRaisesRegex(ValueError, "active request"):
            list(self.pages(fresh))

    def test_legacy_local_store_is_readable_before_and_after_a_new_question(self):
        b, c, p = self.board, self.c, self.parts
        with closing(sqlite3.connect(b.db)) as db, db:
            db.execute(
                "CREATE TABLE components(id INTEGER PRIMARY KEY,root INTEGER,parent INTEGER,text TEXT,state TEXT,answer TEXT DEFAULT '')"
            )
            db.execute(
                "INSERT INTO components VALUES(1,2,2,'Older question','done','Legacy answer')"
            )
        c.use([-1])
        first = c.project("legacy", 8192)["context"]["material"][0]
        self.assertEqual(first["reply_status"], "unverified")
        self.assertEqual(first["reply"], "Legacy answer")
        added = p.add(-1, b.rows[2], "Local note")
        c.use([added])
        current = c.project("new", 8192)["context"]
        self.assertEqual(current["material"][1], first)

    def test_migrate_reply_index_and_keep_answers_off_sibling_paths(self):
        b, c, p = self.board, self.c, self.parts
        with closing(sqlite3.connect(b.db)) as db, db:
            db.execute(
                "CREATE TABLE turn_sources(turn TEXT PRIMARY KEY, owners TEXT NOT NULL, excerpt TEXT NOT NULL, epoch INTEGER NOT NULL)"
            )
        c.use([2])
        versions = c.decision_index().path_versions
        n = p.add(2, b.rows[2], "One shot", "sent", sources={2: versions[2]})
        c.start("ask", (2,))
        c.project("ask", 128000, 0)
        c.reply = "This reply belongs to C01."
        p.finish(n, "done", c.reply, turn="ask")
        c.finish("ask", True, discussion=n)
        sibling = p.add(2, b.rows[2], "Other analysis")
        resumed = Composer(Board(self.home, self.thread))
        for i, node in enumerate([2, sibling]):
            resumed.use([node])
            response = resumed.project(f"path-{i}", 128000, 1)
            self.assertEqual(response["omit"], ["ask"])
            self.assertEqual(response["recalled"], [])
        resumed.use([n])
        same = resumed.project("selected", 128000, 0)
        self.assertEqual(same["context"]["material"][0]["reply_turn"], "ask")
        self.assertNotIn("reply", same["context"]["material"][0])
        self.assertEqual(same["recalled"], [["ask", "This reply belongs to C01."]])
        self.assertEqual(same["reply_nodes"], {"ask": ["C01"]})
        present = resumed.project("selected", 128000, 1, assistant_turns=["ask"])
        self.assertEqual(present["context"]["recent_assistant_nodes"], [["C01"]])
        self.assertEqual(present["context"]["material"][0]["reply_turn"], "ask")
        self.assertNotIn("reply", present["context"]["material"][0])
        self.assertFalse(present["recalled"])
        self.assertNotIn("reply_nodes", present)
        compacted = resumed.project("selected", 128000, 1)
        self.assertEqual(
            compacted["context"]["material"][0]["reply"], "This reply belongs to C01."
        )
        self.assertEqual(compacted["recalled"], [])
        resumed.use([])
        self.assertEqual(resumed.project("full", 128000, 1), {})

    def test_visible_answer_does_not_duplicate_a_truncated_local_copy(self):
        b, c, p = self.board, self.c, self.parts
        c.use([2])
        c.project("long", 128000, 0)
        card = p.add(
            2,
            b.rows[2],
            "Explain",
            "sent",
            sources={2: c.decision_index().path_versions[2]},
        )
        c.reply = "x" * 18000
        p.finish(card, "done", c.reply, turn="long")
        c.finish("long", True, discussion=card)
        c.use([card])
        plan = c.project("next", 12000, 0, assistant_turns=["long"])
        self.assertFalse(plan["recalled"])
        item = plan["context"]["material"][0]
        self.assertEqual(item["reply_turn"], "long")
        self.assertEqual(item["question"], "Explain")
        self.assertNotIn("reply", item)
        self.assertNotIn("reply_truncated", item)
        self.assertEqual(plan["context"]["recent_assistant_nodes"], [["C01"]])
        self.assertTrue(p.items[card]["reply_meta"]["truncated"])

    def test_joint_reply_uses_last_projected_targets_after_browsing_and_restart(self):
        b, c, p = self.board, self.c, self.parts
        a, beta, other = (
            p.add(2, b.rows[2], text) for text in ("First", "Second", "Third")
        )
        child = p.add(a, b.rows[2], "Recheck the first")
        c.use([a, beta])
        c.project("pair", 32000)
        # A different position is saved while the original turn finishes.
        c.use([other])
        c.reply = "Joint answer"
        c.finish("pair", True)
        fresh = Composer(Board(self.home, self.thread))
        self.assertEqual(fresh.history(0).replies[0].targets, {a: 2, beta: 2})
        excluded = fresh.project("other", 32000, 1)
        self.assertEqual(excluded["omit"], ["pair"])
        self.assertEqual(excluded["recalled"], [])
        fresh.use([child])
        partial = fresh.project("partial", 32000, 1)
        self.assertEqual((partial["omit"], partial["recalled"]), ([], []))
        fresh.use([child, beta])
        self.assertEqual(
            fresh.project("all", 32000, 1)["recalled"], [["pair", "Joint answer"]]
        )
        fresh.use([2])
        resumed = Composer(Board(self.home, self.thread))
        self.assertEqual(resumed.project("owner", 32000, 1)["omit"], ["pair"])
        b.correct(b.rows[1], "Split by group")
        b.record(
            dict(
                decisions=[
                    dict(id=1, revision=2, decision="Split by group"),
                    dict(id=2, revision=2, review="keep"),
                ]
            )
        )
        resumed.use([a, beta])
        revised = resumed.project("revised", 32000, 1)
        self.assertEqual(revised["omit"], ["pair"])
        self.assertEqual(revised["recalled"], [])

    def test_discussion_link_and_fallback_share_the_same_byte_limit(self):
        b, c, p = self.board, self.c, self.parts
        turn = str(uuid4())
        c.use([2])
        c.project(turn, 32000)
        n = p.add(
            2,
            b.rows[2],
            "Compare",
            "sent",
            sources={2: c.decision_index().path_versions[2]},
        )
        answer = "<A>💾" * 64
        p.finish(n, "done", answer, turn=turn)
        c.reply = answer
        c.finish(turn, True, discussion=n)
        c.use([n])
        paths = set()
        for budget in range(1200, 1950, 11):
            plan = c.project("next", budget * 12)
            packet = plan["context"].copy()
            if plan["recalled"]:
                paths.add("history")
                packet["prior_replies"] = [
                    dict(turn=t, nodes=plan["reply_nodes"][t], text=s)
                    for t, s in plan["recalled"]
                ]
                self.assertEqual(
                    packet["prior_replies"],
                    [dict(turn=turn, nodes=["C01"], text=answer)],
                )
                self.assertEqual(packet["material"][0]["reply_turn"], turn)
                self.assertNotIn("reply", packet["material"][0])
            else:
                paths.add("page")
                (page,) = list(self.pages(packet))
                self.assertEqual(page[0]["reply"], answer)
            self.assertLessEqual(projected_bytes(packet), budget)
        self.assertEqual(paths, {"history", "page"})

    def test_question_that_changes_a_decision_keeps_ordinary_attribution(self):
        b, c, p = self.board, self.c, self.parts
        c.use([2])
        n = p.add(2, b.rows[2], "Choose a format", "sent")
        c.start("ask", (2,))
        c.project("ask", 128000, 0)
        before = b.rows.copy()
        saved = b.record(dict(decisions=[choice("Use a summary", 2)]), origins=c.focus)
        c.changed(before, saved["saved"])
        c.project("ask", 128000, 0)
        c.reply = "Use a summary"
        p.finish(n, "done", c.reply, turn="ask")
        c.finish("ask", True, discussion=n)
        self.assertIsNone(c.history(0).replies[0].discussion)
        self.assertFalse(c.project("follow-up", 128000, 0)["omit"])

    def test_all_three_cursors_share_a_budget_without_cross_reads(self):
        b, c, p = self.board, self.c, self.parts
        quotes = tuple(f"Rule {n} " + "☁" * 221 for n in range(8))
        b.record(
            dict(
                decisions=[
                    choice(f"Layer {n} " + "<" * 210, n - 1) for n in range(4, 25)
                ],
                intents=[dict(quote=q, project=True) for q in quotes],
            ),
            turn="seed",
            texts=quotes,
        )
        n = p.add(24, b.rows[24], "🧪" * 1200)
        c.use([n])
        packet = c.project("work", 8192)["context"]
        self.assertLessEqual(projected_bytes(packet), 1024)
        fields = ("material_cursor", "intent_cursor", "decision_cursor")
        self.assertEqual(len(c.native_pages), 3)
        for field in fields:
            for other in fields:
                args = {"decisions": [], field: packet[other]}
                if field == other:
                    page = b.record(args, context_pages=c.native_pages)
                    self.assertIn(field.replace("_cursor", "_total"), page)
                else:
                    with self.assertRaises(ValueError):
                        b.record(args, context_pages=c.native_pages)
        self.assertNotIn("material", str(b.record(dict(decisions=[]))))
        b.clear(b.seq)
        with self.assertRaisesRegex(ValueError, "changed"):
            list(self.pages(packet))


if __name__ == "__main__":
    unittest.main()
