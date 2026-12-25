"""Run in isolation with python3 -IS tests/selector.py."""

from itertools import product
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin"))
from context_selector import DecisionIndex, Reply, follow_work, select_context


class SelectionPolicy(unittest.TestCase):
    def setUp(self):
        self.index = DecisionIndex(
            parents={
                "api": ("store", "format"),
                "store": ("format",),
                "format": ("api",),
                "ui": (),
                "theme": (),
            },
            versions={"api": "2", "store": "7", "format": "3", "ui": "1", "theme": "2"},
            review=frozenset({"store"}),
        )

    def test_explicit_roots_first_even_across_a_cycle(self):
        plan = select_context(self.index, ["api", "ui", "api", "deleted"])
        self.assertEqual(plan.order, ("api", "ui", "store", "format"))
        self.assertEqual(plan.review, {"store"})
        self.assertNotIn("theme", plan.order)
        self.assertFalse(plan.omit)

    def test_omit_reasons_are_local_and_current_reply_is_protected(self):
        replies = [
            Reply("old", {"api": "1"}),
            Reply("external", {"theme": "2"}),
            Reply("pending", {"store": "7"}),
            Reply("now", {"theme": "2"}),
            Reply("anonymous", {}),
            Reply("unresolved", {"theme": "2", "missing": "5"}),
        ]
        plan = select_context(self.index, ["api"], replies, current="now")
        self.assertEqual(
            plan.omit,
            {
                "old": "superseded",
                "external": "outside_selection",
                "pending": "needs_review",
            },
        )
        self.assertFalse(plan.recall)
        self.assertEqual(
            plan, select_context(self.index, ["api"], replies, current="now")
        )

    def test_cross_branch_reply_survives_but_cannot_be_replayed(self):
        replies = [
            Reply("both", {"api": "2", "ui": "1"}, True),
            Reply("mixed", {"api": "2", "format": "1"}, True),
            Reply("current", {"api": "2"}, True),
            Reply("retained", {"api": "2"}),
        ]
        one = select_context(self.index, ["api"], replies, current="current")
        self.assertEqual((one.omit, one.recall), ({}, ()))
        two = select_context(self.index, ["api", "ui"], replies, current="current")
        self.assertEqual(two.recall, ("both",))

    def test_partial_ownership_always_preserves_the_original(self):
        for ref, version in product(
            ("api", "store", "theme", "missing"), ("1", "2", "")
        ):
            reply = Reply("prior", {ref: version, "unknown": "1"}, True)
            plan = select_context(self.index, ["api"], [reply])
            self.assertFalse(plan.omit or plan.recall)

    def test_missing_focus_never_scans_or_suppresses_history(self):
        def unreachable():
            raise AssertionError("unexpected history read")
            yield

        for roots in [(), ("retired",)]:
            plan = select_context(self.index, roots, unreachable())
            self.assertFalse(plan.order or plan.omit or plan.recall)

    def test_long_chain_is_iterative(self):
        parents = {i: (i - 1,) for i in range(1, 10001)}
        parents[0] = (10000,)
        plan = select_context(DecisionIndex(parents, {}), [10000])
        self.assertEqual(plan.order, tuple(range(10000, -1, -1)))
        self.assertEqual(follow_work(parents, [0], [9999, 10000]), (9999, 10000))

    def test_follow_parallel_tips_and_join_without_inheriting_origins(self):
        parents = {
            37: (),
            39: (37,),
            40: (39,),
            41: (39,),
            42: (),
            43: (41, 42),
            44: (),
        }
        self.assertEqual(follow_work(parents, [40], [41, 42]), (41, 42))
        self.assertEqual(follow_work(parents, [41, 42], [43]), (43,))
        self.assertEqual(follow_work(parents, [40], [42, 43, 41]), (43,))
        self.assertEqual(follow_work(parents, [40, 41], [43]), (43, 40))
        self.assertEqual(follow_work(parents, [40], [44]), (44,))
        self.assertFalse(follow_work(parents, [], [43]))
        self.assertEqual(follow_work(parents, [40], []), (40,))

    def test_follow_loops_and_transitive_paths(self):
        parents = {
            "first": (),
            "a": ("b", "first"),
            "b": ("a",),
            "middle": ("b",),
            "last": ("middle", "missing"),
            "other": (),
        }
        self.assertEqual(follow_work(parents, ["first"], ["b", "a"]), ("b", "a"))
        self.assertEqual(
            follow_work(parents, ["first", "other"], ["a", "last"]), ("last", "other")
        )
        self.assertEqual(
            follow_work(parents, ["first", "note"], ["last", "missing"]),
            ("last", "note"),
        )

    def test_follow_single_step_skips_dependency_walk(self):
        class NoWalk(dict):
            def __getitem__(self, key):
                raise AssertionError("walking the map for a single step")

        parents = NoWalk(first=(), next=("first",))
        self.assertEqual(follow_work(parents, ["first"], ["next"]), ("next",))


if __name__ == "__main__":
    unittest.main()
