"""Selection of bounded excerpts after compaction, including actual saved turns."""

from collections import Counter
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / p) for p in ("plugin", "dist/deps")]
from board import Board
from compose import Composer, projected_bytes, reply_cost
from context_selector import (
    DecisionIndex,
    Material,
    Reply,
    deferred_excerpts,
    evidence_distances,
    select_context,
    select_excerpts,
)


def eligible(parents, roots, targets):
    index = DecisionIndex(parents, dict.fromkeys(parents, "v"))
    replies = [
        Reply(i, dict.fromkeys(t if isinstance(t, tuple) else (t,), "v"), True)
        for i, t in enumerate(targets)
    ]
    return index, select_context(index, roots, replies)


class Excerpts(unittest.TestCase):

    def test_a_shared_registration_checks_writes_without_joining_later_answers(self):
        index = DecisionIndex(
            parents={1: (), 2: (), 3: ()},
            versions=dict.fromkeys((1, 2, 3), "v"),
            path_versions={1: "split", 2: "score", 3: "other"},
        )
        owners = {1: "split", 2: "score"}
        receipt = Reply("seed", owners, path_versioned=True, registration=True)
        extra = Reply(
            "rule",
            owners,
            path_versioned=True,
            evidence={2: {3: "other"}},
            registration=True,
        )
        joint = Reply("pair", owners, path_versioned=True)
        for records, inherited in (
            ([receipt], {}),
            ([receipt, extra], {3: "other"}),
            ([receipt, joint], {2: "score"}),
            ([joint, receipt], {2: "score"}),
        ):
            plan = select_context(index, [1], records, visible=[r.ref for r in records])
            self.assertEqual(plan.reply_inputs, {2: "score", **inherited})
            self.assertEqual(plan.inherited_inputs, inherited)
            self.assertFalse(plan.omit or plan.recall)
        index.path_versions[2] = "new score"
        stale = select_context(index, [1], [receipt], visible=["seed"])
        self.assertEqual(stale.omit, {"seed": "superseded"})
        self.assertFalse(stale.reply_inputs or stale.inherited_inputs)

    def test_present_turns_have_exact_sources_and_cannot_use_excerpt_slots(self):
        index = DecisionIndex({1: (), 2: (), 3: ()}, dict.fromkeys((1, 2, 3), "v"))
        parts = {-1: Material(1, 1), -2: Material(1, 1)}
        replies = [
            Reply("note", {1: "v"}, True, targets={-1: 1}),
            Reply("notes", {1: "v"}, True, targets={-1: 1, -2: 1}),
            Reply("shared", {1: "v", 2: "v"}),
            Reply("foreign", {3: "v"}, True),
            Reply("ambiguous", {1: "v", 3: "v"}, True),
            Reply("wrong-owner", {2: "v"}, True, targets={-1: 2}),
            Reply("swapped", {1: "v", 2: "v"}, True, targets={1: 2, 2: 1}),
            Reply("missing", {2: "v"}, True),
            Reply("current", {2: "v"}, True),
        ]
        present = {r.ref for r in replies} - {"missing"}
        plan = select_context(
            index,
            [-1, -2, 2],
            replies,
            current="current",
            material=parts,
            visible=present,
        )
        self.assertEqual(
            plan.visible_targets,
            {"note": (-1,), "notes": (-1, -2), "shared": (1, 2)},
        )
        self.assertEqual(plan.recall_targets, {"missing": (2,)})
        self.assertEqual(plan.omit, {"foreign": "outside_selection"})
        unverified = select_context(index, [-1, -2, 2], replies, material=parts)
        self.assertNotIn("wrong-owner", unverified.recall)
        self.assertNotIn("swapped", unverified.recall)

    def choose(self, parents, roots, targets, **kwargs):
        index, plan = eligible(parents, roots, targets)
        self.assertEqual(plan.recall, tuple(range(len(targets))))
        return select_excerpts(index, plan, roots, 100, lambda _: 1, **kwargs)

    def test_recent_output_on_one_input_cannot_fill_the_report(self):
        graph = {1: (), 2: (), 3: (1, 2)}
        targets = [2, 2, 2, 3, 1]
        self.assertEqual(self.choose(graph, [3], targets), (3, 0, 4))
        self.assertEqual(self.choose(graph, [1, 2], [2, 2, 2, 1]), (0, 3, 1))

    def test_deferred_sources_get_a_turn_before_another_busy_path_reply(self):
        _, plan = eligible(
            {1: (), 2: (), 3: (), 4: (1, 2, 3)},
            [4],
            [(1, 2, 3, 4), 3, 3, 3, (3, 2), 2, 2, 1],
        )
        # Direct scores for branches 1 and 2 are missing, even though the
        # initial setup included both branches.
        self.assertEqual(deferred_excerpts(plan, [0, 1]), (5, 7, 4, 2, 6, 3))
        self.assertEqual(deferred_excerpts(plan, plan.recall), ())

    def test_deferred_joint_work_precedes_remote_inputs_in_each_round(self):
        index, plan = eligible(
            {1: (), 2: (1,), 3: (2,), 4: (2,), 5: ()},
            [3, 4],
            [1, (1, 5), 2, (1, 3), (3, 1), 4, 4, (2, 4), 3, 3],
        )
        distances = evidence_distances(index, plan, [3, 4])
        self.assertEqual(
            deferred_excerpts(plan, (), distances=distances),
            (5, 8, 3, 7, 2, 0, 6, 9, 4),
        )
        self.assertEqual(
            deferred_excerpts(plan, (5, 3), distances=distances),
            (8, 7, 2, 0, 6, 9, 4),
        )
        self.assertEqual(plan.recall_targets[3], (1, 3))
        self.assertEqual(plan.recall_targets[4], (3, 1))

    def test_distinct_joins_with_one_busy_tip_share_a_round_with_a_quiet_tip(self):
        index, plan = eligible(
            {1: (), 2: (), 3: (), 4: (1, 2, 3), 5: (1,)},
            [4, 5],
            [(1, 4), (4, 2), (4, 3), (5, 1), 3],
        )
        self.assertEqual(
            deferred_excerpts(
                plan, (), distances=evidence_distances(index, plan, [4, 5])
            ),
            (0, 3, 1, 2, 4),
        )

    def test_deferred_sources_exclude_partial_stale_and_visible_answers(self):
        index = DecisionIndex({1: (), 2: (), 3: ()}, dict.fromkeys([1, 2, 3], "v"))
        replies = [
            Reply("visible", {2: "v"}, True),
            Reply("more", {2: "v"}, True),
            Reply("pending", {1: "v", 3: "v"}, True),
            Reply("old", {1: "old"}, True),
            Reply("once", {2: "v"}, True, discussion=-1),
            Reply("quiet", {1: "v"}, True),
        ]
        plan = select_context(index, [1, 2], replies, visible=["visible"])
        self.assertEqual(deferred_excerpts(plan, ()), ("quiet", "more"))

    def test_shared_reply_covers_both_paths_and_costs_one_slot(self):
        graph = {1: (), 2: (), 3: (1, 2)}
        self.assertEqual(self.choose(graph, [3], [(2, 3), 2, 2, 1]), (0, 3, 1))
        self.assertEqual(self.choose(graph, [3], [3, (2, 3), 2, 1]), (0, 2, 3))
        self.assertEqual(self.choose(graph, [3], [3, (2, 3), 3, 1]), (0, 3, 1))
        self.assertEqual(self.choose(graph, [1, 2], [(2, 1), 2, 2, 1]), (0, 1, 3))

    def test_nested_metric_splits_and_a_shared_ancestor(self):
        graph = {1: (2, 3), 2: (4, 5), 3: (6,), 4: (7,), 5: (), 6: (7,), 7: ()}
        self.assertEqual(self.choose(graph, [1], [4, 5, 7, 6]), (0, 3, 1))
        self.assertEqual(self.choose(graph, [1], [1, 4, 5, 6]), (0, 1, 3))
        self.assertEqual(self.choose(graph, [1], [7, 7, 7, 6]), (0, 3, 1))

    def test_feedback_does_not_swallow_the_inputs_of_a_loop(self):
        graph = {1: (2, 3), 2: (1, 4), 3: (), 4: ()}
        self.assertEqual(self.choose(graph, [1], [1, 2, 2, 3, 4]), (0, 3, 4))
        chain = {i: (i + 1,) for i in range(10000)}
        chain[10000] = ()
        self.assertEqual(self.choose(chain, [0], [10, 20, 30, 0]), (3, 0, 1))
        chain[10000] = (0,)
        self.assertEqual(self.choose(chain, [0], [10, 20, 30, 0]), (3, 0, 1))

    def test_only_eligible_replies_can_use_slots_or_bytes(self):
        index = DecisionIndex(
            {1: (), 2: (), 3: (), 4: ()},
            dict.fromkeys(range(1, 6), "v"),
            review={2},
        )
        roots = [1, 2, 3]
        replies = [
            Reply("old", {1: "old"}, True),
            Reply("partial", {1: "v", 4: "v"}, True),
            Reply("unknown", {1: "v", 6: "v"}, True),
            Reply("discuss", {1: "v"}, True, discussion=-1),
            Reply("pending", {2: "v"}, True),
            Reply("retired", {5: "v"}, True),
            Reply("now", {3: "v"}, True),
            Reply("visible", {3: "v"}),
            Reply("valid", {3: "v"}, True),
            Reply("valid", {3: "v"}, True),
        ]
        plan = select_context(index, roots, replies, current="now")
        self.assertEqual(plan.recall_targets, {"valid": (3,)})
        self.assertEqual(plan.recall, ("valid",))
        cost = {"valid": 5}.__getitem__
        self.assertEqual(select_excerpts(index, plan, roots, 5, cost), ("valid",))
        self.assertFalse(select_excerpts(index, plan, roots, 4, cost))

    def test_skip_large_replies_and_charge_each_candidate_at_most_once(self):
        index, plan = eligible({1: (), 2: (), 3: (1, 2)}, [3], [3, 1, 1, 2, 3])
        reads = Counter()

        def cost(ref):
            reads[ref] += 1
            return (99, 3, 2, 2, 5)[ref]

        self.assertFalse(select_excerpts(index, plan, [3], 0, cost))
        self.assertFalse(select_excerpts(index, plan, [3], 9, cost, limit=0))
        self.assertFalse(reads)
        self.assertEqual(select_excerpts(index, plan, [3], 9, cost), (4, 1))
        self.assertEqual(max(reads.values()), 1)
        self.assertEqual(select_excerpts(index, plan, [3], 10, cost), (4, 1, 3))

    def test_paths_reach_their_owners_even_when_review_hides_a_note(self):
        index = DecisionIndex(
            {1: (), 2: (), 3: (1, 2)}, dict.fromkeys((1, 2, 3), "v"), review={3}
        )
        parts = {-1: Material(3, 3)}
        replies = [Reply(i, {n: "v"}, True) for i, n in enumerate((1, 1, 1, 2))]
        plan = select_context(index, [-1], replies, material=parts)
        self.assertFalse(plan.material)
        self.assertEqual(
            select_excerpts(index, plan, [-1], 10, lambda _: 1, material=parts),
            (0, 3, 1),
        )


class SavedTurns(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.board = b = Board(Path(folder.name), str(uuid4()))
        b.toggle(True)
        b.record(
            dict(
                decisions=[
                    dict(
                        decision=text,
                        reason="Validation",
                        impact="Report",
                        depends_on=deps,
                    )
                    for text, deps in (("Split", []), ("Score", []), ("Report", [1, 2]))
                ]
            )
        )
        self.composer = Composer(b)

    def save(self, ref, node, text=None):
        c = self.composer
        c.use([node])
        c.project(ref, 128000, 1)
        c.reply = text or ref
        c.finish(ref, True)

    def read(self, roots, *, thread=None, epoch=2, window=128000):
        b = self.board
        c = Composer(Board(b.home, thread or b.thread))
        c.use(roots)
        return c.project("read", window, epoch)["recalled"]

    def offer(self, count=6, *, node=2, text="Detail", window=128000):
        for i in range(count):
            self.save(str(i), node, f"{i} {text}")
        c = self.composer
        c.use([3])
        return c.project("report", window, 2)

    def load(self, cursor):
        return self.composer.read_replies(dict(decisions=[], reply_cursor=cursor))

    def compare(self, *refs, **extra):
        return self.composer.read_replies(
            dict(decisions=[], compare_replies=list(refs), **extra)
        )

    def test_only_a_whole_local_rule_is_a_shared_registration(self):
        c = self.composer
        c.use([1, 2])
        rule = "Use all folds."
        local = dict(quote=rule, nodes=[1])
        for turn, text, intents in (
            ("rule", rule, [local]),
            ("part", rule + " Compare both reports.", [local]),
            ("combined", rule, [local, dict(local, nodes=[2])]),
            ("old", rule, [dict(local, source="history")]),
            ("edit", rule, [dict(local, id=1, revision=1)]),
            ("global", rule, [dict(quote=rule, project=True)]),
            ("answer", rule, []),
        ):
            c.project(turn, 128000, 1)
            c.remember_chat([text])
            if intents:
                c.saved_intents(intents)
            c.reply = "Acknowledged"
            c.finish(turn, True)
        restored = Composer(Board(self.board.home, self.board.thread))
        replies = restored.history(1).replies
        self.assertEqual(len(replies), 7)
        self.assertEqual([r.ref for r in replies if r.registration], ["rule"])
        restored.use([2])
        for r in replies:
            packet = restored.project("next", 128000, 1, assistant_turns=[r.ref])
            basis = restored.cache.delivered_basis(packet)
            self.assertEqual(set(basis.paths), {1, 2})
            self.assertEqual(
                set(basis.inherited or {}), set() if r.registration else {1}
            )

    def test_only_a_delivered_page_can_pass_on_an_indirect_reply_source(self):
        b, c = self.board, self.composer
        c.use([1, 2])
        c.project("joint", 128000, 1)
        c.reply = "Averaged per fold"
        c.finish("joint", True)
        c.use([1])
        p = c.project("follow", 128000, 1, assistant_turns=["joint"])
        c.basis = c.cache.delivered_basis(p)
        c.reply = "Name the column fold_mean"
        c.finish("follow", True)
        for i in range(5):
            self.save(f"independent-{i}", 1)

        for turn in ("staged", "sent", "replaced"):
            plan = c.project(turn, 128000, 2)
            c.basis = c.cache.delivered_basis(plan)
            self.assertEqual(set(c.basis.paths), {1})
            self.load(plan["context"]["reply_cursor"])
            self.assertIn("follow", c.cache.packet["reply_nodes"])
            if turn != "staged":
                page = c.project(turn, 128000, 2)
                c.basis = c.cache.delivered_basis(page)
                self.assertEqual(set(c.basis.paths), {1, 2})
                self.assertNotIn("D02", str(page))
            if turn == "replaced":
                self.compare("D01")
                last = c.project(turn, 128000, 2)
                self.assertNotIn("follow", last["reply_nodes"])
                c.basis = c.cache.delivered_basis(last)
                self.assertEqual(set(c.basis.paths), {1})
            c.reply = "Answer to " + turn
            c.finish(turn, True)
        restored = Composer(Board(b.home, b.thread))
        self.assertEqual(restored.work, (1,))
        old = restored.project("before", 128000, 3)
        self.assertEqual(set(old["reply_nodes"]), {"sent", "staged", "replaced"})
        b.correct(b.rows[2], "Count each participant once")
        now = restored.project("later", 128000, 3)
        self.assertEqual(set(now["omit"]), {"joint", "follow", "sent"})
        self.assertEqual(
            set(now["reply_nodes"]), {"staged", "replaced", "independent-4"}
        )

    def test_direct_comparison_does_not_consume_or_duplicate_the_stream(self):
        c = self.composer
        self.save("old", 1)
        self.save("recent", 1)
        self.save("newest", 2)
        c.use([3])

        def project():
            return c.project("report", 8192, 2)

        packet = project()
        self.assertEqual(len(packet["recalled"]), 3)
        self.assertNotIn("reply_cursor", packet["context"])
        self.assertEqual(
            self.compare("D01", "recent", "D02"), dict(compared_reply_count=2)
        )
        self.assertEqual(project(), packet)
        c.finish("report", False)
        # Force the latest two answers out of the automatic slots.
        # Only these two should be added, in the order requested.
        self.save("fresh", 1, "<" * 400)
        self.save("score", 2, ">" * 400)
        c.use([3])
        original = project()
        cursor = original["context"]["reply_cursor"]
        with patch.object(c, "history", side_effect=AssertionError("index rescan")):
            self.assertEqual(self.compare("D01", "D02"), dict(compared_reply_count=2))
            shown = project()
            self.assertEqual(shown["context"], original["context"])
            self.assertEqual(shown["recalled"][:3], original["recalled"])
            self.assertEqual(
                shown["recalled"][3:], [["fresh", "<" * 400], ["score", ">" * 400]]
            )
            self.assertEqual(shown["reply_nodes"]["score"], ["D02"])
            self.compare("fresh", "D01", reply_cursor=cursor)
            combined = project()
            self.assertEqual(combined["recalled"], shown["recalled"])
            self.assertNotIn("reply_cursor", combined["context"])
            self.assertIn("reply_cursor", original["context"])

    def test_carry_a_specific_older_answer_without_dropping_unseen_turns(self):
        c = self.composer
        initial = self.offer(33)
        cursor = initial["context"]["reply_cursor"]
        self.load(cursor)
        with self.assertRaisesRegex(ValueError, "compare_replies"):
            self.compare("22")
        first = c.project("report", 128000, 2)
        self.assertEqual(len(first["recalled"]), 15)
        evidence = dict(first["recalled"][3:])
        self.assertIn("22", evidence)
        cursor = first["context"]["reply_cursor"]
        for size in (11, 7):
            receipt = self.compare("22", "D02", reply_cursor=cursor)
            self.assertEqual(receipt["loaded_reply_count"], size)
            self.assertEqual(receipt["compared_reply_count"], 2)
            view = c.project("report", 128000, 2)
            self.assertEqual(view["recalled"][:3], initial["recalled"])
            self.assertEqual(view["recalled"][3], ["22", evidence["22"]])
            self.assertEqual(len(view["recalled"]), size + 4)
            for ref, text in view["recalled"][4:]:
                self.assertNotIn(ref, evidence)
                evidence[ref] = text
            cursor = receipt.get("reply_cursor")
        self.assertIsNone(cursor)
        self.assertEqual(list(evidence), [str(i) for i in range(29, -1, -1)])
        self.compare("22", "0")
        narrowed = c.project("report", 128000, 2)
        self.assertEqual(list(narrowed["reply_nodes"])[3:], ["22", "0"])
        self.compare("0")
        c.project("report", 128000, 2)
        with self.assertRaisesRegex(ValueError, "compare_replies"):
            self.compare("22")

    def test_budget_failure_is_atomic_and_does_not_advance_the_cursor(self):
        c = self.composer
        initial = self.offer(8, text="<" * 390, window=8192)
        cursor = initial["context"]["reply_cursor"]
        self.load(cursor)
        page = c.project("report", 8192, 2)
        items = list(page["reply_nodes"])
        self.assertEqual(len(items), 3)
        token = page["context"]["reply_cursor"]
        with self.assertRaisesRegex(ValueError, "fewer compare_replies"):
            self.compare(*items, reply_cursor=token)
        self.assertIs(c.project("report", 8192, 2), page)
        self.compare(*items[:2], reply_cursor=token)
        following = c.project("report", 8192, 2)
        self.assertEqual(list(following["reply_nodes"]), [*items[:2], "4"])
        records = [
            dict(turn=t, nodes=following["reply_nodes"][t], text=txt)
            for t, txt in following["recalled"]
        ]
        self.assertLessEqual(projected_bytes(dict(prior_replies=records)), 8192)

    def test_direct_comparison_never_silently_drops_a_large_candidate(self):
        c, b = self.composer, self.board
        notes = [c.parts.add(1, b.rows[1], str(i)) for i in range(4)]
        for n in notes:
            self.save(f"answer-{n}", n, ">" * 400)
        c.use(notes)
        view = c.project("report", 8192, 2)
        self.assertFalse(view["recalled"])
        with self.assertRaisesRegex(ValueError, "fewer compare_replies"):
            self.compare("C01", "C02", "C03", "C04")
        self.assertIs(c.project("report", 8192, 2), view)
        self.compare("C04", "C01")
        subset = c.project("report", 8192, 2)
        self.assertEqual(list(subset["reply_nodes"].values()), [["C04"], ["C01"]])
        self.assertEqual(view["context"], subset["context"])

    def test_read_cannot_revive_an_answer_from_a_changed_user_constraint(self):
        self.save("split", 1)
        self.save("score", 2)
        c, b = self.composer, self.board
        c.use([3])
        original = c.project("report", 128000, 2)
        self.assertEqual(set(original["reply_nodes"]), {"split", "score"})
        quote = "Use the corrected class labels."
        b.record(
            dict(decisions=[], intents=[dict(quote=quote, nodes=[2])]),
            turn="revision",
            texts=(quote,),
        )
        with self.assertRaisesRegex(ValueError, "Evidence changed"):
            self.compare("D01", "D02")
        updated = c.project("report", 128000, 2)
        self.assertEqual(updated["reply_nodes"], {"split": ["D01"]})
        for ref in ("D02", "score"):
            with self.assertRaisesRegex(ValueError, "compare_replies"):
                self.compare("D01", ref)
            self.assertIs(c.project("report", 128000, 2), updated)
        self.assertEqual(self.compare("D01"), dict(compared_reply_count=1))

    def test_a_joint_answer_can_only_be_carried_by_its_exact_turn(self):
        c, b = self.composer, self.board
        a, other = (c.parts.add(1, b.rows[1], text) for text in ("A", "B"))
        self.save("sibling", other)
        self.save("note", a)
        c.use([a, 2])
        c.project("both", 128000, 1)
        c.reply = "Both inputs"
        c.finish("both", True)
        c.use([a, 2])
        view = c.project("report", 128000, 2)
        for bad in ("D01", "C02", "D02", "sibling", "D03"):
            with self.assertRaisesRegex(ValueError, "compare_replies"):
                self.compare("C01", bad)
            self.assertIs(c.project("report", 128000, 2), view)
        self.assertEqual(self.compare("C01", "both"), dict(compared_reply_count=2))
        joined = c.project("report", 128000, 2)
        self.assertEqual(joined["reply_nodes"]["both"], ["C01", "D02"])
        self.assertEqual(joined["reply_nodes"]["note"], ["C01"])
        c.use([a])
        c.project("next", 128000, 2)
        with self.assertRaisesRegex(ValueError, "compare_replies"):
            self.compare("both")

    def test_comparison_rejects_unshown_turns_malformed_requests_and_writes(self):
        c, b = self.composer, self.board
        original = self.offer()
        seq = b.seq
        for refs in (
            None,
            False,
            2,
            "D02",
            (),
            [],
            {},
            ["D02"] * 2,
            ["D02", "D01"],
            ["0"],
            ["report"],
            ["D2"],
            ["D０２"],
            ["D00"],
            ["D02", None],
            [[]],
            [3],
            [""],
            ["t" * 129],
            [str(i) for i in range(9)],
        ):
            with self.subTest(refs=refs), self.assertRaisesRegex(
                ValueError, "compare_replies"
            ):
                c.read_replies(dict(decisions=[], compare_replies=refs))
        for extra in (
            dict(decisions=[dict(id=1, revision=1, review="retire")]),
            dict(reply_detail="4"),
            dict(reply_cursor="foreign:0"),
            dict(reply_cursor=None),
            dict(after_id=0),
            dict(intents=[]),
        ):
            args = dict(decisions=[], compare_replies=["D02"])
            args.update(extra)
            with self.assertRaises(ValueError):
                c.read_replies(args)
            with self.assertRaises(ValueError):
                b.record(args)
        self.assertIs(c.project("report", 128000, 2), original)
        self.assertEqual(b.seq, seq)
        for visible in (None, ["0", "1", "2", "3", "4", "5"]):
            c.project("report", 128000, 2, assistant_turns=visible)
            with self.assertRaisesRegex(ValueError, "compare_replies"):
                self.compare("D02")

    def test_rewind_and_changed_prerequisites_expire_comparisons(self):
        c, b = self.composer, self.board
        page = self.offer()
        self.load(page["context"]["reply_cursor"])
        c.project("report", 128000, 2)
        other = Board(b.home, b.thread)
        other.revert_turns(["0", "5"])
        with self.assertRaisesRegex(ValueError, "Evidence changed"):
            self.compare("0")
        fresh = c.project("report", 128000, 2)
        self.assertNotIn("5", fresh["reply_nodes"])
        with self.assertRaises(ValueError):
            self.compare("0")
        self.compare("D02")
        self.assertIn("4", c.project("report", 128000, 2)["reply_nodes"])
        other.correct(other.rows[2], "Use different folds")
        with self.assertRaisesRegex(ValueError, "Evidence changed"):
            self.compare("D02")
        self.assertFalse(c.project("report", 128000, 2)["recalled"])
        with self.assertRaisesRegex(ValueError, "compare_replies"):
            self.compare("D02")

    def test_requested_page_replaces_only_the_previous_supplement(self):
        c = self.composer
        initial = self.offer(32)
        inline = initial["recalled"]
        self.assertEqual(len(inline), 3)
        ctx = initial["context"]
        first = cursor = ctx["reply_cursor"]
        self.assertEqual(ctx["omitted_reply_count"], 29)
        seen = []
        with patch.object(
            c, "history", side_effect=AssertionError("scanned all replies again")
        ):
            for count in (12, 12, 5):
                receipt = self.load(cursor)
                self.assertEqual(receipt, self.load(cursor))
                self.assertNotIn("Detail", str(receipt))
                self.assertEqual(receipt["loaded_reply_count"], count)
                self.assertEqual(receipt["reply_total"], 29)
                loaded = c.project("report", 128000, 2)
                self.assertIs(c.project("report", 128000, 2), loaded)
                self.assertEqual(len(loaded["recalled"]), len(inline) + count)
                self.assertEqual(loaded["recalled"][:3], inline)
                seen.extend(loaded["recalled"][3:])
                self.assertEqual(
                    set(loaded["reply_nodes"]), {r for r, _ in loaded["recalled"]}
                )
                cursor = receipt.get("reply_cursor")
                self.assertEqual(cursor, loaded["context"].get("reply_cursor"))
                self.assertEqual(
                    loaded["context"].get("omitted_reply_count", 0), 29 - len(seen)
                )
        self.assertIsNone(cursor)
        self.assertEqual([r for r, _ in seen], list(map(str, reversed(range(29)))))
        self.assertEqual(initial["context"]["reply_cursor"], first)
        self.assertEqual(len(initial["recalled"]), 3)
        self.load(first)
        self.assertEqual(c.project("report", 128000, 2)["recalled"][3:], seen[:12])

    def test_escaped_excerpt_can_be_requested_when_none_fits_inline(self):
        c = self.composer
        initial = self.offer(11, text="<Δ>" * 132, window=8192)
        self.assertEqual(initial["recalled"], [])
        self.assertLessEqual(projected_bytes(initial["context"]), 1024)
        pages, seen = 0, []
        batch = initial
        while cursor := batch["context"].get("reply_cursor"):
            self.load(cursor)
            batch = c.project("report", 8192, 2)
            entries = [
                dict(turn=t, nodes=batch["reply_nodes"][t], text=s)
                for t, s in batch["recalled"]
            ]
            self.assertTrue(entries)
            self.assertLessEqual(projected_bytes(dict(prior_replies=entries)), 8192)
            self.assertTrue(
                all(
                    r["nodes"] == ["D02"] and r["text"].endswith("<Δ>" * 132)
                    for r in entries
                )
            )
            seen.extend(r["turn"] for r in entries)
            pages += 1
            self.assertLess(pages, 12)
        self.assertGreater(pages, 1)
        self.assertEqual(seen, list(map(str, reversed(range(11)))))

    def test_cursor_expires_on_new_turn_reselection_or_history_change(self):
        c = self.composer
        packet = self.offer()
        old = packet["context"]["reply_cursor"]
        self.load(old)
        self.assertEqual(len(c.project("report", 128000, 2)["recalled"]), 6)
        c.finish("report", False)
        with self.assertRaisesRegex(ValueError, "reply_cursor"):
            self.load(old)
        new = c.project("another", 128000, 2)["context"]["reply_cursor"]
        self.assertNotEqual(old, new)
        with self.assertRaisesRegex(ValueError, "reply_cursor"):
            self.load(old)
        c.use([1])
        with self.assertRaisesRegex(ValueError, "reply_cursor"):
            self.load(new)
        self.assertNotIn("reply_cursor", c.project("fresh", 128000, 2)["context"])
        c.use([2])
        cursor = c.project("more", 128000, 2)["context"]["reply_cursor"]
        after = c.project("more", 128000, 3, assistant_turns=["2", "1", "0"])
        self.assertNotIn("reply_cursor", after["context"])
        self.assertEqual(len(after["recalled"]), 3)
        with self.assertRaisesRegex(ValueError, "reply_cursor"):
            self.load(cursor)

    def test_rewind_between_pages_drops_pending_and_loaded_excerpts(self):
        c, b = self.composer, self.board
        cursor = self.offer(20)["context"]["reply_cursor"]
        receipt = self.load(cursor)
        loaded = c.project("report", 128000, 2)
        self.assertIn("16", loaded["reply_nodes"])
        other = Board(b.home, b.thread)
        other.revert_turns(["19", "16", "0"])
        with self.assertRaisesRegex(ValueError, "reply_cursor"):
            self.load(receipt["reply_cursor"])
        next_packet = c.project("report", 128000, 2)
        self.assertEqual(len(next_packet["recalled"]), 3)
        self.assertEqual(next_packet["context"]["omitted_reply_count"], 14)
        active = next_packet["context"]["reply_cursor"]
        self.assertNotEqual(active, cursor)
        while active:
            active = self.load(active).get("reply_cursor")
            self.assertTrue(
                {"19", "16", "0"}.isdisjoint(
                    c.project("report", 128000, 2)["reply_nodes"]
                )
            )

    def test_rule_replacement_and_decision_edit_drop_loaded_evidence(self):
        c, b = self.composer, self.board
        cursor = self.offer()["context"]["reply_cursor"]
        self.load(cursor)
        b.correct(b.rows[2], "Use held-out households")
        with self.assertRaisesRegex(ValueError, "reply_cursor"):
            self.load(cursor)
        edited = c.project("report", 128000, 2)
        self.assertFalse(edited["recalled"])
        self.assertNotIn("reply_cursor", edited["context"])
        c.finish("report", False)
        cursor = self.offer(node=1)["context"]["reply_cursor"]
        self.load(cursor)
        quote = "Exclude failed checks"
        b.record(
            dict(decisions=[], intents=[dict(quote=quote, project=True)]),
            turn="user",
            texts=(quote,),
        )
        with self.assertRaisesRegex(ValueError, "reply_cursor"):
            self.load(cursor)
        self.assertFalse(c.project("report", 128000, 2)["recalled"])

    def test_reply_cursor_is_read_only_and_rejects_arbitrary_offsets(self):
        c, b = self.composer, self.board
        initial = self.offer()
        key = initial["context"]["reply_cursor"]
        seq = b.seq
        for token in (
            None,
            [],
            False,
            0,
            "",
            key + "0",
            key[:-1] + "1",
            key[:-1] + "-1",
            key[:-1] + "０",
            "X" * 57,
            "foreign:0",
        ):
            with self.assertRaisesRegex(ValueError, "reply_cursor"):
                self.load(token)
        for extra in (
            dict(decisions=[dict(id=1, revision=1, review="retire")]),
            dict(intents=[]),
            dict(after_id=0),
            dict(decision_cursor=key),
        ):
            args = dict(decisions=[], reply_cursor=key)
            args.update(extra)
            with self.assertRaisesRegex(ValueError, "reply_cursor"):
                c.read_replies(args)
            with self.assertRaisesRegex(ValueError, "reply_cursor"):
                b.record(args)
        self.assertIs(c.project("report", 128000, 2), initial)
        self.assertEqual(b.seq, seq)
        self.assertEqual(self.load(key)["loaded_reply_count"], 3)
        b.toggle(False)
        with self.assertRaisesRegex(ValueError, "reply_cursor"):
            self.load(key)

    def test_legacy_and_portable_views_do_not_offer_an_unusable_read(self):
        c = self.composer
        packet = self.offer()
        cursor = packet["context"]["reply_cursor"]
        legacy = c.project("report", 128000, 2, assistant_turns=None)
        self.assertEqual(legacy["recalled"], packet["recalled"])
        self.assertNotIn("reply_cursor", legacy["context"])
        self.assertNotIn("omitted_reply_count", legacy["context"])
        with self.assertRaisesRegex(ValueError, "reply_cursor"):
            self.load(cursor)
        data, _ = c.portable_selection((3,))
        self.assertNotIn("reply_cursor", data)
        self.assertNotIn("omitted_reply_count", data)

    def test_branch_fork_never_reuses_the_parent_offer_or_withdrawn_scores(self):
        c, b = self.composer, self.board
        parent = self.offer()
        child = str(uuid4())
        b.copy_to(child, excluded=["4", "0"])
        fork = Composer(Board(b.home, child))
        fork.use([3])
        view = fork.project("read", 128000, 2)
        self.assertEqual(view["context"]["omitted_reply_count"], 1)
        with self.assertRaisesRegex(ValueError, "reply_cursor"):
            fork.read_replies(
                dict(decisions=[], reply_cursor=parent["context"]["reply_cursor"])
            )
        fork.read_replies(
            dict(decisions=[], reply_cursor=view["context"]["reply_cursor"])
        )
        self.assertEqual(
            set(fork.project("read", 128000, 2)["reply_nodes"]), {"1", "2", "3", "5"}
        )
        self.assertIs(c.project("report", 128000, 2), parent)

    def test_pages_keep_shared_note_owners_together_without_sibling_evidence(self):
        c, b = self.composer, self.board
        a, other, sibling = (
            c.parts.add(1, b.rows[1], name) for name in ("A", "Other", "Sibling")
        )
        self.save("outside", sibling)
        c.use([a, other, 2])
        c.project("together", 128000, 1)
        c.reply = "From two notes and a score"
        c.finish("together", True)
        for n in (a, other, 2):
            for i in range(2):
                self.save(f"{n}/{i}", n)
        c.use([a, other, 2])
        packet = c.project("check", 128000, 2)
        self.assertNotIn("together", packet["reply_nodes"])
        self.load(packet["context"]["reply_cursor"])
        joined = c.project("check", 128000, 2)
        self.assertEqual(joined["reply_nodes"]["together"], ["C01", "C02", "D02"])
        self.assertNotIn("outside", joined["reply_nodes"])
        c.use([a, 2])
        active = c.project("partial", 128000, 2)
        self.load(active["context"]["reply_cursor"])
        partial = c.project("partial", 128000, 2)
        self.assertTrue({"together", "outside"}.isdisjoint(partial["reply_nodes"]))
        self.assertEqual(len(partial["reply_nodes"]), 4)

    def test_rewind_and_partial_fork_recover_the_next_valid_reply(self):
        self.save("audit", 1)
        for i in range(5):
            self.save(f"score-{i}", 2)
        self.save("report", 3)
        self.assertFalse(self.read([3], epoch=1))
        child = str(uuid4())
        self.board.copy_to(child, excluded=["score-4"])
        self.assertEqual(
            [t for t, _ in self.read([3], thread=child)], ["report", "score-3", "audit"]
        )
        self.assertEqual([t for t, _ in self.read([3])], ["report", "score-4", "audit"])
        self.board.revert_turns(["audit", "score-4"])
        self.assertEqual(
            [t for t, _ in self.read([3])], ["report", "score-3", "score-2"]
        )

    def test_notes_sharing_an_owner_have_distinct_evidence(self):
        b, c = self.board, self.composer
        first, second, other = (
            c.parts.add(1, b.rows[1], f"Note {i}") for i in range(3)
        )
        child = c.parts.add(first, b.rows[1], "Follow-up")
        self.save("quiet", first)
        for i in range(4):
            self.save(f"busy-{i}", second)
        self.save("outside", other)
        self.assertEqual(
            [t for t, _ in self.read([child, second])], ["busy-3", "quiet", "busy-2"]
        )
        self.assertEqual(self.read([child]), [["quiet", "quiet"]])
        self.assertFalse(self.read([1]))

    def test_project_rule_change_invalidates_every_input(self):
        for i, n in enumerate((1, 2, 2, 2, 3)):
            self.save(str(i), n)
        self.assertEqual(len(self.read([3])), 3)
        quote = "Count each participant once."
        self.board.record(
            dict(decisions=[], intents=[dict(quote=quote, project=True)]),
            turn="requirement",
            texts=(quote,),
        )
        self.assertFalse(self.read([3]))

    def test_multibyte_text_and_escaped_brackets_share_the_native_budget(self):
        for i, n in enumerate((1, 2, 2, 2)):
            self.save(str(i), n, "Δ" * 75)
        self.save("report", 3, "<Δ>" * 120)
        self.assertEqual(len(self.read([3])), 3)
        small = self.read([3], window=12000)
        self.assertEqual([t for t, _ in small], ["3", "0", "2"])
        _, _, space = self.composer.context((3,), 12000)
        self.assertLessEqual(
            sum(reply_cost(t, ["D01" if t == "0" else "D02"], s) for t, s in small),
            space,
        )

    def test_message_positions_follow_omissions_and_keep_unknown_slots(self):
        self.save("split", 1)
        self.save("metric", 2)
        self.save("report", 3)
        c = self.composer
        c.use([1, 2])
        # The newest eligible answer has a preceding commentary message.
        # Another message has unknown ownership and one is protected.
        turns = ["metric", "metric", "report", "other", None, "split", None]
        p = c.project("read", 128000, 2, assistant_turns=turns)
        self.assertEqual(p["omit"], ["report"])
        self.assertEqual(
            p["context"]["recent_assistant_nodes"], [["D01"], None, None, None, ["D02"]]
        )
        self.assertFalse(p["recalled"])
        self.assertNotIn("reply_nodes", p)
        self.assertIs(c.project("read", 128000, 2, assistant_turns=turns), p)
        # Reusing a turn and epoch cannot reuse a different input window.
        q = c.project("read", 128000, 2, assistant_turns=["split"])
        self.assertEqual(q["context"]["recent_assistant_nodes"], [["D01"]])
        self.assertEqual(q["reply_nodes"], {"metric": ["D02"]})
        self.assertEqual(q["recalled"], [["metric", "metric"]])
        self.assertEqual(p["context"]["recent_assistant_nodes"][-1], ["D02"])

    def test_only_one_shared_record_with_all_original_note_ids(self):
        b, c = self.board, self.composer
        a, other = (c.parts.add(1, b.rows[1], name) for name in ("Split A", "Split B"))
        child = c.parts.add(a, b.rows[1], "Inspect")
        c.use([a, other, 2])
        c.project("joint", 128000, 1)
        c.reply = "A shared answer"
        c.finish("joint", True)
        c.use([child, 2])
        half = c.project("one", 128000, 2, assistant_turns=["joint"])
        self.assertNotIn("recent_assistant_nodes", half["context"])
        self.assertNotIn("reply_nodes", half)
        self.assertFalse(half["recalled"] or half["omit"])
        c.use([child, other, 2])
        expected = ["C01", "C02", "D02"]
        live = c.project("two", 128000, 2, assistant_turns=["joint"])
        self.assertEqual(live["context"]["recent_assistant_nodes"], [expected])
        recalled = c.project("two", 128000, 2)
        self.assertEqual(recalled["reply_nodes"], {"joint": expected})
        self.assertEqual(recalled["recalled"], [["joint", "A shared answer"]])

    def test_limit_applies_to_the_remaining_messages_after_filtering(self):
        c = self.composer
        self.save("first", 1)
        self.save("other", 2)
        self.save("last", 1)
        c.use([1])
        turns = ["other"] * 4094 + ["last", "first"]
        filtered = c.project("next", 128000, 1, assistant_turns=turns)
        self.assertEqual(
            filtered["context"]["recent_assistant_nodes"], [["D01"], ["D01"]]
        )
        recent = c.project(
            "next", 128000, 1, assistant_turns=["last"] + [None] * 31 + ["first"]
        )
        self.assertEqual(recent["context"]["recent_assistant_nodes"], [["D01"]])
        edge = c.project("next", 128000, 1, assistant_turns=[None] * 31 + ["first"])
        self.assertEqual(
            edge["context"]["recent_assistant_nodes"], [["D01"]] + [None] * 31
        )
        stale = c.project("next", 128000, 1, assistant_turns=[None] * 32 + ["first"])
        self.assertNotIn("recent_assistant_nodes", stale["context"])

    def test_source_metadata_and_text_fit_together_at_every_byte_boundary(self):
        turns = [str(uuid4()) for _ in range(8)]
        for i, ref in enumerate(turns):
            self.save(ref, 1 + i % 2, "Δ<score>" * (1 + i * 3))
        c = self.composer
        c.use([3])
        observed = set()
        for budget in range(1024, 2200, 5):
            p = c.project(
                "read", budget * 12, 2, assistant_turns=[turns[0], None, turns[1]]
            )
            data = dict(p["context"])
            sources = p.get("reply_nodes", {})
            self.assertEqual(set(sources), {t for t, _ in p["recalled"]})
            if sources:
                data["prior_replies"] = [
                    dict(turn=t, nodes=sources[t], text=txt) for t, txt in p["recalled"]
                ]
            self.assertLessEqual(projected_bytes(data), budget)
            if recent := data.get("recent_assistant_nodes"):
                self.assertEqual(recent, [["D02"], None, ["D01"]][-len(recent) :])
            observed.add((len(sources), bool(recent)))
        self.assertGreaterEqual(len(observed), 3)
        self.assertIn((3, True), observed)


if __name__ == "__main__":
    unittest.main()
