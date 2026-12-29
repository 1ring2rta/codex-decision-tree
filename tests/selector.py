"""Run in isolation with python3 -IS tests/selector.py."""

from dataclasses import replace
from itertools import product
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugin"))
from context_selector import (
    DecisionIndex,
    Material,
    Reply,
    ReplyIndex,
    Retirement,
    adjacent_relations,
    answer_inputs,
    dependency_order,
    dependency_schedule,
    dependents,
    direct_branches,
    direct_excerpts,
    evidence_distances,
    follow_work,
    nearest_causes,
    pending_by_edit,
    pending_on_path,
    prioritize_blockers,
    prioritize_changes,
    prioritize_results,
    reconnect_work,
    remaining_scopes,
    replacement_choices,
    review_paths,
    review_prerequisites,
    review_tips,
    select_context,
    select_key_choices,
    shared_prerequisites,
    targets_by_input,
    split_work,
    work_blockers,
)


class SelectionPolicy(unittest.TestCase):
    def test_extending_a_path_leaves_covered_inputs_alone(self):
        class Parents(dict):
            def __contains__(self, ref):
                if ref == "old":
                    raise AssertionError("Walked the existing path again")
                return super().__contains__(ref)

        parents = Parents(a=("b", "old"), b=("old", "a"), other=("missing", "b"))
        initial = {"old"}
        self.assertEqual(
            list(dependency_order(parents, ("a", "other"), covered=initial)),
            ["a", "other", "b"],
        )
        self.assertEqual(initial, {"old"})

    def test_schedule_stays_on_selected_inputs_even_when_cutting_a_loop(self):
        class Parents(dict):
            def __getitem__(self, n):
                if n == "outside":
                    raise AssertionError("Read an unrelated branch")
                return super().__getitem__(n)

        parents = Parents(
            {
                "tip": ("right", "left", "outside"),
                "left": ("base", "right"),
                "right": ("left", "outside"),
                "base": ("retired",),
                "outside": ("tip",),
            }
        )
        self.assertEqual(
            dependency_schedule(parents, iter(("tip", "right", "left", "base"))),
            (("base",), ("right", "left"), ("tip",)),
        )
        self.assertEqual(
            dependency_schedule(parents, ("tip", "left", "base")),
            (("base",), ("left",), ("tip",)),
        )

    def test_schedule_reads_a_shared_dag_once_and_keeps_feedback_order(self):
        class Inputs(dict):
            def __getitem__(self, n):
                if n in seen:
                    raise AssertionError("Repeated the forward walk")
                seen.add(n)
                return super().__getitem__(n)

        seen = set()
        parents = Inputs(
            root=(),
            left=("root",),
            right=("root",),
            tip=("root", "left", "right"),
            outside=("tip",),
        )
        order = ("tip", "left", "right", "root")
        schedule = dependency_schedule(parents, iter(order))
        self.assertEqual(seen, set(order))
        self.assertEqual(schedule, (("root",), ("left",), ("right",), ("tip",)))
        # Closing the join includes both paths in a single feedback group.
        cycle = dict(parents, root=("tip",))
        self.assertEqual(dependency_schedule(cycle, order), (order,))

    def test_shared_inputs_exclude_selected_results_and_ignore_missing_roots(self):
        parents = {
            "split": (),
            "unit": ("split", "left"),
            "left": ("unit", "label"),
            "right": ("unit",),
            "label": (),
            "unrelated": (),
        }
        self.assertEqual(
            shared_prerequisites(parents, ("left", "right")), ("unit", "label", "split")
        )
        for tips in [(), ("left", "unrelated"), ("left", "unknown")]:
            self.assertEqual(shared_prerequisites(parents, tips), ())

    def test_inputs_only_reach_the_selected_results_that_use_them(self):
        parents = {
            "report": ("units", "split"),
            "split": ("report", "units"),
            "units": (),
            "audit": ("split", "metric"),
            "metric": (),
            "unrelated": (),
        }
        tips = ("unrelated", "audit", "report", "audit")
        self.assertEqual(
            targets_by_input(parents, tips, iter(parents)),
            {
                "split": ("audit", "report"),
                "units": ("audit", "report"),
                "metric": ("audit",),
            },
        )
        self.assertEqual(
            targets_by_input(parents, tips, ["units"]), {"units": ("audit", "report")}
        )
        self.assertFalse(targets_by_input(parents, (*tips, "removed"), parents))
        self.assertFalse(targets_by_input(parents, tips, tips))
        self.assertEqual(
            targets_by_input(parents, tips, ["report", "audit"], include_results=True),
            {"report": ("audit", "report"), "audit": ("audit",)},
        )

    def test_joined_review_keeps_only_the_shared_edit_and_nearest_depth(self):
        # A -> B -> C -> D, B -> E. D also has its own premise F.
        parents = {
            "A": (),
            "B": ("A",),
            "C": ("B",),
            "D": ("C", "F"),
            "E": ("B",),
            "F": (),
            "other": (),
            "handoff": (),
        }
        owners = dict(A="A", B="A", C="A", D="A", E="A", F="F")
        plan = pending_by_edit(parents, "D", owners, also=("E",))
        self.assertEqual(list(plan), ["A"])
        self.assertEqual(
            list(plan["A"].items()), [("D", 0), ("E", 0), ("C", 1), ("B", 1), ("A", 2)]
        )
        for target in ("unknown", "other"):
            self.assertFalse(pending_by_edit(parents, "D", owners, also=(target,)))
        self.assertEqual(
            pending_by_edit(parents, "D", {"E": "A"}, also=("E",)), {"A": {"E": 0}}
        )
        # A shared pending node may have been passed to a new receipt.
        inherited = dict(B="handoff", handoff="handoff", C="F")
        plan = pending_by_edit(parents, "D", inherited, also=("E",))
        self.assertEqual(plan, {"handoff": {"B": 1, "handoff": 6}})

    def test_settled_join_reaches_separate_pending_edits_in_one_walk(self):
        parents = {
            "report": ("unit", "band", "removed"),
            "unit": ("score",),
            "score": ("unit", "calibration"),
            "band": ("calibration",),
            "calibration": (),
            "split": (),
            "local": (),
        }
        owners = dict(
            score="split",
            unit="split",
            split="split",
            band="calibration",
            calibration="calibration",
            local="local",
            removed="local",
        )
        actual = pending_by_edit(parents, "report", owners)
        self.assertEqual(list(actual), ["split", "calibration"])
        self.assertEqual(actual["split"], {"unit": 1, "score": 2, "split": 5})
        self.assertEqual(actual["calibration"], {"band": 1, "calibration": 2})
        self.assertEqual(pending_by_edit(parents, "gone", owners), {})
        self.assertEqual(pending_by_edit(parents, "report", {"local": "local"}), {})

        # An edit with many independent inputs should not walk the
        # common report for each original decision.
        class Count(dict):
            reads = 0

            def __getitem__(self, n):
                self.reads += 1
                return super().__getitem__(n)

        mapping = Count({n: () for n in range(1000)})
        mapping["report"] = tuple(range(1000))
        self.assertEqual(
            len(pending_by_edit(mapping, "report", {n: n for n in range(1000)})), 1000
        )
        self.assertEqual(mapping.reads, 1001)

    def test_one_review_path_crosses_settled_inputs_without_claiming_them(self):
        parents = {1: (), 2: (1, 3), 3: (2,), 4: (2,), 5: (1,), 6: (4, 3)}
        self.assertEqual(
            pending_on_path(parents, 6, 1, iter([1, 3, 5, 6])), {6: 0, 3: 1, 1: 3}
        )
        self.assertEqual(
            list(pending_on_path(parents, 6, 1, [2, 3, 4, 5, 6])), [6, 4, 3, 2]
        )
        self.assertEqual(pending_on_path(parents, 2, 1, [1, 6]), {})
        # D05 inherited D06 from a retired review without acquiring an edge.
        self.assertEqual(list(pending_on_path(parents, 6, 5, [2, 5, 6])), [6, 2, 5])
        deep = {n: (n - 1,) for n in range(12000)}
        self.assertEqual(
            list(pending_on_path(deep, 11999, 0, deep)), list(reversed(deep))
        )

    def test_page_distance_uses_work_and_only_the_first_stale_reports(self):
        parents = {
            "common": (),
            1: ("common",),
            2: (1, 3),
            3: (2,),
            "chart": (3,),
            "other": (1,),
        }
        index = DecisionIndex(
            parents, {}, result_status=dict.fromkeys((1, 2, "other"), "inputs_changed")
        )
        notes = {
            "a": Material("chart", "chart"),
            "b": Material("chart", "a"),
            "private": Material("chart", "chart"),
        }
        plan = select_context(index, ["b"], material=notes)
        self.assertEqual(plan.refresh_first, (1,))
        self.assertEqual(
            evidence_distances(index, plan, ["b", "other"], material=notes),
            {"b": 0, 1: 0, "a": 1, "common": 1, "chart": 2, 3: 3, 2: 4},
        )
        self.assertEqual(plan, select_context(index, ["b"], material=notes))

    def test_page_distance_takes_shortest_route_across_work_points(self):
        index = DecisionIndex({1: (), 2: (1,), 3: (2,), 4: (3,), 5: (1,)}, {})
        plan = select_context(index, [4, 5])
        self.assertEqual(
            evidence_distances(index, plan, [4, 5]),
            {4: 0, 5: 0, 3: 1, 1: 1, 2: 2},
        )

    def test_refresh_crosses_plain_choices_and_keeps_independent_inputs(self):
        parents = {
            1: (),
            2: (1,),
            3: (2,),
            4: (3,),
            5: (1,),
            6: (4, 5),
            7: (1,),
        }
        stale = "inputs_changed"
        index = DecisionIndex(
            parents,
            {},
            result_status={
                1: "withdrawn",
                2: stale,
                4: stale,
                5: stale,
                6: stale,
                7: stale,
            },
        )
        plan = select_context(index, [6])
        self.assertCountEqual(plan.refresh_first, (2, 5))
        self.assertEqual(select_context(index, [4]).refresh_first, (2,))
        self.assertNotIn(7, plan.order)
        self.assertEqual(
            select_context(replace(index, review={3}), [4]).refresh_first, (2,)
        )
        self.assertEqual(
            select_context(replace(index, review={1}), [6]).refresh_first, ()
        )
        index = replace(index, result_status={4: stale, 5: stale, 6: stale})
        self.assertCountEqual(select_context(index, [6]).refresh_first, (4, 5))
        self.assertEqual(
            select_context(replace(index, result_status={6: stale}), [6]).refresh_first,
            (6,),
        )
        self.assertEqual(plan.groups, select_context(index, [6]).groups)

    def test_refresh_takes_one_stable_entry_per_cycle_and_rechecks_on_return(self):
        parents = {"x": (10, 2), 10: ("x",), 2: (10,), "end": ("x",)}
        index = DecisionIndex(
            parents, {}, result_status=dict.fromkeys(parents, "inputs_changed")
        )
        for root in parents:
            self.assertEqual(select_context(index, [root]).refresh_first, (2,))
        for node, expected in [(2, 10), (10, "x"), ("x", "end")]:
            index = replace(
                index,
                result_status={
                    n: s for n, s in index.result_status.items() if n != node
                },
            )
            self.assertEqual(select_context(index, ["end"]).refresh_first, (expected,))

    def test_refresh_on_a_deep_chain_is_iterative(self):
        parents = {n: (n - 1,) if n else () for n in range(5000)}
        index = DecisionIndex(
            parents, {}, result_status={0: "inputs_changed", 4999: "inputs_changed"}
        )
        self.assertEqual(select_context(index, [4999]).refresh_first, (0,))

    def test_key_ranking_uses_only_the_selected_path(self):
        order = ("tip", "near", "ordinary", "rare", "shared", "manual")
        parents = {
            "tip": ("near",),
            "near": ("ordinary", "shared"),
            "ordinary": ("rare", "shared", "manual"),
            "rare": (),
            "shared": (),
            "manual": (),
            "outside": ("rare",),
            "another": ("rare",),
        }
        shown = dict.fromkeys(order[:3], 10)

        def rank(marked=(), processed=(), large=()):
            selected = select_key_choices(
                parents,
                order,
                ["tip"],
                shown,
                1,
                lambda n: 12 if n in large else 11,
                keys=set(order[3:]) | {"outside"},
                marked=set(marked),
                processed=set(processed),
                protected=set(),
            )
            self.assertEqual(selected[:2], ("tip", "near"))
            self.assertEqual(len(selected), 3)
            return selected[-1]

        self.assertEqual(rank(), "shared")
        self.assertEqual(rank(processed=["rare"]), "rare")
        self.assertEqual(rank(["manual", "outside"], ["rare"]), "manual")
        self.assertEqual(rank(["manual"], ["rare"], ["manual"]), "rare")
        self.assertEqual(rank(large=order[3:]), "ordinary")

    def test_join_keeps_an_input_per_root_and_protected_evidence(self):
        parents = {
            "left": ("a", "b"),
            "right": ("c",),
            "a": ("b",),
            "b": ("old",),
            "evidence": (),
            "c": ("evidence",),
            "old": (),
        }
        order = ("left", "right", "a", "b", "evidence", "c", "old")
        result = select_key_choices(
            parents,
            order,
            order[:2],
            dict.fromkeys(order[:-1], 1),
            0,
            lambda _: 1,
            keys={"old"},
            marked={"old"},
            processed=set(),
            protected={"evidence"},
        )
        self.assertEqual(result, order[:-1])

    def test_a_long_automatic_key_cannot_replace_two_shorter_ones(self):
        order = ("tip", "a", "b", "one", "two", "early")
        parents = dict(zip(order, [(n,) for n in order[1:]] + [()]))
        shown = dict.fromkeys(order[:-1], 10)

        def pick(marked):
            return select_key_choices(
                parents,
                order,
                ("tip",),
                shown,
                0,
                lambda n: 20,
                keys={"one", "two", "early"},
                marked=marked,
                processed={"early"},
                protected=set(),
            )

        self.assertEqual(pick(set()), order[:-1])
        self.assertEqual(pick({"early"}), ("tip", "a", "b", "early"))
        self.assertEqual(pick({"one", "early"}), order[:-1])

    def test_direct_branches_match_the_original_selection_as_a_set(self):
        origins = [
            ("first", ["split"]),
            ("joint", ["note", "split"]),
            ("another", ["split"]),
            ("retired_source", ["split", "retired"]),
            ("later", ["first"]),
            ("root", []),
        ]
        self.assertEqual(direct_branches([], origins), ())
        self.assertEqual(direct_branches(["note"], origins), ())
        self.assertEqual(direct_branches(["split"], origins), ("first", "another"))
        self.assertEqual(direct_branches(["split", "note"], origins), ("joint",))

    def test_cited_inputs_cross_a_wide_join_without_widening_the_selection(self):
        parents = {
            "chart": ("join",),
            "join": ("alternative", "report", "waiting"),
            "waiting": (),
            "alternative": ("split",),
            "report": ("metric",),
            "metric": ("split",),
            "split": (),
            "unrelated": (),
        }
        index = DecisionIndex(
            parents,
            {},
            result_inputs=dict.fromkeys(parents, "current"),
            result_citations={
                "chart": ("report", "unrelated", "waiting"),
                "waiting": ("alternative",),
                "unrelated": ("alternative",),
            },
            review={"waiting"},
        )
        material = {"note": Material("chart", "chart")}
        original = select_context(index, ["note"], material=material)
        focused = prioritize_results(index, original, ["note"], material=material)
        self.assertEqual(original.order[:4], ("chart", "join", "alternative", "report"))
        self.assertEqual(focused.order[:4], ("chart", "report", "metric", "split"))
        self.assertEqual(focused.priority_results[:4], focused.order[:4])
        self.assertEqual(focused.result_prerequisites, {"report", "metric", "split"})
        self.assertEqual(focused.groups, original.groups)
        self.assertEqual(focused.results, original.results)
        self.assertEqual(focused.material, ("note",))
        self.assertCountEqual(focused.order, original.order)
        self.assertNotIn("unrelated", focused.order)
        self.assertNotIn("waiting", focused.priority_results)

    def test_work_and_direct_citations_precede_shared_results_through_a_cycle(self):
        index = DecisionIndex(
            {1: (), 2: (1, 3), 3: (2,), 4: (3,), 5: (4,), 6: (4, 3)},
            {},
            result_inputs=dict.fromkeys([1, 2, 3, 4, 6], "current"),
            result_citations={5: [4], 6: [3, 4]},
        )
        roots = [5, 6, 5]
        chosen = prioritize_results(index, select_context(index, roots), roots)
        self.assertEqual(chosen.order, (5, 6, 4, 3, 2, 1))
        self.assertEqual(chosen.priority_results, (6, 4, 3, 2, 1))
        self.assertEqual(chosen.result_prerequisites, {4, 3, 2, 1})
        self.assertEqual(chosen.groups[1], (3, 2))

    def test_result_walk_is_iterative_and_keeps_other_branches_available(self):
        parents = {n: (n - 1,) for n in range(1, 12000)}
        parents.update({0: (), "side": (), "work": ("side", 11999)})
        index = DecisionIndex(
            parents,
            {},
            result_inputs={0: "first", 11999: "last", "side": "other"},
            result_citations={"work": (11999,)},
        )
        selection = select_context(index, ["work"])
        focused = prioritize_results(index, selection, ["work"])
        self.assertEqual(focused.priority_results, (11999, 0))
        self.assertIn("side", focused.results)
        self.assertEqual(len(focused.result_prerequisites), 12000)
        self.assertEqual(len(focused.order), len(parents))
        self.assertIs(
            prioritize_results(index, selection, ["work"]).groups, selection.groups
        )

    def test_default_order_when_no_selected_choice_relies_on_a_result(self):
        index = DecisionIndex(
            {1: (), 2: (1,), 3: ()},
            {},
            result_inputs={1: "score"},
            result_citations={3: (1,)},
        )
        selection = select_context(index, [2])
        self.assertIs(prioritize_results(index, selection, [2]), selection)

    def test_pending_citation_can_rank_an_explanation_but_no_active_result(self):
        index = DecisionIndex(
            {1: (), 2: (1,), 3: (2,), 4: (), 5: (4, 3), 6: ()},
            {},
            review={5},
            result_inputs={1: "input", 4: "replacement"},
            result_citations={5: (3, 4, 6)},
            result_status={2: "withdrawn", 3: "inputs_changed", 6: "withdrawn"},
        )
        original = select_context(index, [5])
        focused = prioritize_results(index, original, [5])
        self.assertEqual(focused.order, (5, 3, 2, 1, 4))
        self.assertEqual(focused.priority_results, ())
        self.assertEqual(focused.result_status, {2: "withdrawn", 3: "inputs_changed"})
        self.assertEqual(focused.results, original.results)

    def test_change_hints_preserve_work_citations_schedule_and_scope(self):
        index = DecisionIndex(
            {1: (), 2: (1,), 3: (), 4: (2,), 5: (4, 3), 6: ()},
            {},
            result_inputs={1: "target", 3: "score", 6: "elsewhere"},
            result_status={5: "inputs_changed"},
            result_citations={5: (3,)},
        )
        notes = {"note": Material(5, 5)}
        tips = ["note"]
        base = select_context(index, tips, material=notes)
        ranked = prioritize_results(index, base, tips, material=notes)
        changed = replace(ranked, result_changes={5: (None, 1, 6)})
        focused = prioritize_changes(changed, tips, material=notes)
        self.assertEqual(focused.choice_order, (5, 3, 1, 4, 2))
        self.assertEqual(focused.priority_results, (3, 1))
        self.assertEqual(focused.direct_result_count, 1)
        self.assertEqual(focused.order, ranked.order)
        self.assertEqual(focused.groups, base.groups)
        self.assertEqual(focused.results, base.results)
        self.assertEqual(focused.material, ("note",))
        held = replace(changed, work_blockers={5: (2,)})
        self.assertIs(prioritize_changes(held, tips, material=notes), held)

    def test_blocker_ranking_keeps_owners_and_citations_before_the_causes(self):
        graph = {
            "tip": ("caption",),
            "caption": ("join", "source"),
            "join": ("source", "loop"),
            "loop": ("join",),
            "source": ("base",),
            "free": ("other", "score"),
            "other": (),
            "score": ("base",),
            "base": (),
            "extra": ("external",),
            "external": (),
        }
        children = dependents(graph)
        nearest = nearest_causes(children, ("join", "source", "external"))
        self.assertEqual(nearest["tip"], "join")
        self.assertEqual(nearest["loop"], "join")
        self.assertEqual(nearest["source"], "source")
        self.assertNotIn("free", nearest)
        index = DecisionIndex(
            graph,
            {},
            review=frozenset(nearest),
            result_inputs={"score": "v"},
            result_citations={"free": ("score",)},
        )
        material = {"note": Material("tip", "tip")}
        roots = ["note", "free"]
        original = select_context(index, roots, material=material)
        ranked = prioritize_results(index, original, roots, material=material)
        plan = prioritize_blockers(index, ranked, roots, nearest, material=material)
        self.assertEqual(
            plan.choice_order[:5], ("tip", "free", "score", "base", "join")
        )
        self.assertEqual(plan.blocker_prerequisites, {"join", "loop", "base", "source"})
        self.assertEqual(plan.work_blockers, {"note": ("join", "source")})
        self.assertCountEqual(plan.choice_order, original.order)
        for key in (
            "order",
            "groups",
            "intents",
            "review",
            "results",
            "priority_results",
            "reply_inputs",
        ):
            self.assertIs(getattr(plan, key), getattr(ranked, key))
        self.assertIs(
            prioritize_blockers(index, ranked, roots, {"free": "external"}), ranked
        )
        self.assertIs(prioritize_blockers(index, ranked, ["free"], nearest), ranked)

    def test_each_blocked_tip_gets_a_cause_and_shared_causes_appear_once(self):
        graph = {n: (n - 1,) for n in range(1, 12001)}
        graph.update({0: (), "left": (12000,), "right": ("report",), "report": ()})
        causes = nearest_causes(dependents(graph), ["report", 0])
        index = DecisionIndex(graph, {}, review=frozenset(graph))
        roots = [12000, "right", "left"]
        selected = select_context(index, roots)
        plan = prioritize_blockers(index, selected, roots, causes)
        self.assertEqual(plan.choice_order[:5], (*roots, 0, "report"))
        self.assertEqual(plan.blocker_prerequisites, {0, "report"})
        self.assertEqual(
            plan.work_blockers, {12000: (0,), "right": ("report",), "left": (0,)}
        )
        self.assertCountEqual(plan.choice_order, graph.keys())

    def test_first_blockers_stop_at_repairs_and_follow_independent_paths_around_them(
        self,
    ):
        graph = {
            "a": ("b", "repair"),
            "b": ("a", "left"),
            "repair": ("old", "a"),
            "old": (),
            "left": (),
            "other": ("repair",),
            "free": (),
        }
        nearest = nearest_causes(dependents(graph), ("repair", "old", "left"))
        tips = [(n, n) for n in graph] + [("note", "repair"), ("question", "a")]
        result = work_blockers(graph, frozenset(nearest), tips, nearest)
        self.assertEqual(
            result,
            {
                "a": ("repair", "left"),
                "b": ("left", "repair"),
                "other": ("repair",),
                "note": ("repair",),
                "question": ("repair", "left"),
            },
        )
        # A stale hint from another path cannot introduce a new ID.
        invalid = dict(nearest, other="old")
        self.assertEqual(
            work_blockers(graph, set(nearest), [("other", "other")], invalid), {}
        )

    def test_many_ends_share_one_causal_walk(self):
        class Parents(dict):
            reads = 0

            def __getitem__(self, n):
                self.reads += 1
                return super().__getitem__(n)

        graph = Parents({0: (), 1: (), 2: (0, 1)})
        graph.update({n: (n - 1,) for n in range(3, 1003)})
        graph.update({n: (1002,) for n in range(1003, 2003)})
        nearest = nearest_causes(dependents(graph), (1, 0))
        roots = range(1003, 2003)
        result = work_blockers(graph, set(graph), zip(roots, roots), nearest)
        self.assertEqual(result, {n: (1, 0) for n in roots})
        self.assertLessEqual(graph.reads, len(graph))

    def test_blocking_is_local_to_the_selected_dependency_paths(self):
        graph = {
            "ship": ("release", "checks"),
            "release": ("owner", "checks"),
            "checks": ("release",),
            "owner": ("base",),
            "analysis": ("base",),
            "base": (),
        }
        self.assertEqual(
            split_work(graph, ("ship", "analysis", "owner"), {"release", "owner"}),
            (("analysis",), {"ship": ("release", "owner"), "owner": ("owner",)}),
        )
        self.assertEqual(
            split_work(graph, ["analysis", "ship"], {"base"}),
            ((), {"analysis": ("base",), "ship": ("base",)}),
        )
        self.assertEqual(split_work(graph, ["ship"], ()), (("ship",), {}))
        with self.assertRaises(ValueError):
            split_work(graph, ["missing"], ())
        with self.assertRaises(ValueError):
            split_work({1: (2,)}, [1], ())
        long = {n: (n - 1,) if n else () for n in range(10001)}
        self.assertEqual(split_work(long, [10000, 0], {1}), ((0,), {10000: (1,)}))

    def test_review_inputs_follow_causal_edges_once_across_merges_and_loops(self):
        parents = {
            "split": ("people",),
            "score": ("split", "metric"),
            "report": ("score", "length", "withdrawn"),
            "length": ("threshold", "metric"),
            "metric": ("people", "score"),
            "threshold": ("length",),
            "people": (),
            "chart": ("score",),
        }
        roots = ("split", "score", "report", "score")
        self.assertEqual(
            list(review_prerequisites(parents, iter(roots))),
            ["people", "metric", "length", "threshold"],
        )
        self.assertFalse(list(review_prerequisites(parents, ())))
        chain = {n: (n + 1,) for n in range(12000)}
        self.assertEqual(sum(1 for _ in review_prerequisites(chain, [0])), 11999)

    def test_direct_comparison_uses_newest_eligible_result_per_source(self):
        targets = {
            "summary": ("tree", "forest"),
            "latest": ("tree",),
            "older": ("tree",),
            "plot": ("note",),
            "single": ("forest",),
        }
        self.assertEqual(
            direct_excerpts(targets, ["forest", "tree", "note", "other"]),
            {"tree": "latest", "note": "plot", "forest": "single"},
        )
        self.assertEqual(direct_excerpts({"a": (1, 2)}, [1, 2]), {})
        self.assertEqual(direct_excerpts(targets, ()), {})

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

    def test_review_origins_describe_a_selection_without_expanding_it(self):
        index = DecisionIndex(
            parents={"task": ("split",), "split": (), "other": ()},
            versions={},
            review={"task", "other"},
            review_sources={"task": "split", "other": "split"},
        )
        task = select_context(index, ["task"])
        self.assertEqual(task.order, ("task", "split"))
        self.assertEqual(task.review_sources, {"task": "split"})
        other = select_context(index, ["other"])
        self.assertEqual(other.order, ("other",))
        self.assertEqual(other.review, {"other"})
        self.assertFalse(other.review_sources)
        self.assertFalse(select_context(index, ["split"]).review)

    def test_review_crosses_cycles_and_joins_once_from_the_nearest_change(self):
        edges = dependents(
            {1: (4,), 2: (1,), 3: (), 4: (2, 3), 5: (3, 1), 6: (5,), 7: ()}
        )
        self.assertEqual(
            list(review_paths(edges, [1, 3])), [(1, 2), (1, 5), (3, 4), (1, 6)]
        )
        self.assertEqual(
            list(review_paths(edges, [3, 1])), [(3, 4), (3, 5), (1, 2), (3, 6)]
        )
        chain = {n: [n + 1] for n in range(12000)}
        self.assertEqual(sum(1 for _ in review_paths(chain, [0])), 12000)

    def test_two_kinds_of_change_share_a_join_without_following_the_wrong_edges(self):
        before = {
            "text": ("common",),
            "inputs": ("moved", "common"),
            "common": ("was",),
            "was": ("common",),
        }
        current = {
            "text": ("new", "common"),
            "inputs": ("common",),
            "common": ("now",),
            "now": ("common",),
        }
        for first, second in [("text", "inputs"), ("inputs", "text")]:
            paths = list(
                review_paths(
                    before, [first, second], reconnected={"inputs"}, current=current
                )
            )
            self.assertEqual(paths[0], (first, "common"))
            self.assertCountEqual(paths[1:], [("text", "was"), ("inputs", "now")])
        # The rewritten choice was independent. Its new inputs run
        # through the other change. Only the final graph reaches the leaf.
        current = {"inputs": ("text",), "text": ("leaf",)}
        self.assertEqual(
            list(
                review_paths(
                    {}, ["inputs", "text"], reconnected={"inputs"}, current=current
                )
            ),
            [("inputs", "leaf")],
        )

    def test_candidate_roles_follow_each_direction_through_retired_cards(self):
        graph = {
            "split": (),
            "old": ("split", "feedback"),
            "metric": ("old",),
            "report": ("metric",),
            "feedback": ("report",),
            "sibling": ("split",),
            "beyond": ("feedback",),
        }
        self.assertEqual(
            adjacent_relations(graph, ["metric"], {"old", "metric", "report"}),
            {"split": "prerequisite", "feedback": "both"},
        )
        self.assertEqual(
            adjacent_relations(graph, ["metric"], {"metric"}),
            {"old": "prerequisite", "report": "dependent"},
        )
        self.assertFalse(adjacent_relations(graph, ["old", "metric"], {"old"}))
        self.assertFalse(adjacent_relations(graph, [], {"metric"}))

    def test_independent_paths_share_the_first_page_and_keep_their_own_coverage(self):
        paths = {
            "validation": {
                "model": "prerequisite",
                **dict.fromkeys(range(100), "dependent"),
            },
            "test": {"model": "dependent", "report": "dependent"},
            "pending": {},
        }
        candidates = replacement_choices(paths)
        self.assertEqual(list(candidates), ["model", "report", *range(100)])
        self.assertEqual(candidates["model"], "both")
        self.assertEqual(remaining_scopes(paths, ["report"]), ("validation", "pending"))
        self.assertEqual(remaining_scopes(paths, ["model"]), ("pending",))
        self.assertEqual(remaining_scopes(paths, ["report", 0]), ("pending",))
        self.assertEqual(
            remaining_scopes(paths, ["report"], release=["validation"]), ("pending",)
        )
        self.assertEqual(
            remaining_scopes(paths, [], release=["pending"]), ("validation", "test")
        )
        for old in ("test", "unrelated"):
            with self.assertRaises(ValueError):
                remaining_scopes(paths, ["model"], release=[old])
        self.assertEqual(paths["validation"]["model"], "prerequisite")

    def test_recovery_clips_neighbors_without_changing_the_active_inputs(self):
        index = DecisionIndex(
            parents=self.index.parents,
            versions=self.index.versions,
            review=self.index.review,
            recoverable={
                "api": ["rule"],
                "format": ["rule", "second", "rule"],
                "store": ["pending"],
                "ui": ["rule", "external"],
            },
        )
        selected = select_context(index, ["api"])
        self.assertEqual(
            selected.recoverable, {"rule": ("api", "format"), "second": ("format",)}
        )
        self.assertEqual(selected.order, ("api", "store", "format"))
        self.assertFalse(selected.intents)
        joined = select_context(index, ["ui", "api"])
        self.assertEqual(joined.recoverable["rule"], ("ui", "api", "format"))
        self.assertEqual(
            select_context(index, ["api"], allow_recovery=False),
            select_context(self.index, ["api"]),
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

    def test_complete_window_limits_exclusions_without_limiting_recall(self):
        replies = (
            Reply("latest", {"api": "2"}, True),
            Reply("recent", {"api": "1"}, True),
            Reply("remote", {"ui": "1"}, True),
            Reply("older", {"api": "2"}, True),
            Reply("shared", {"api": "2", "ui": "1"}, True),
            Reply("held", {"store": "7"}, True),
            Reply("unknown", {"missing": "1"}, True),
            Reply("unowned", {}),
            Reply("current", {"ui": "1"}),
        )
        for roots in (["api"], ["ui"], ["api", "ui"]):
            for bits in product((True, False), repeat=6):
                visible = {r.ref for r, yes in zip(replies, bits) if yes}
                visible.update(("current", "unowned", "unknown", "untracked"))
                args = dict(current="current", visible=visible)
                legacy = select_context(self.index, roots, replies, **args)
                exact = select_context(
                    self.index, roots, replies, complete_window=True, **args
                )
                self.assertIsNone(legacy.window_count)
                self.assertEqual(
                    exact,
                    replace(
                        legacy,
                        omit={t: r for t, r in legacy.omit.items() if t in visible},
                        window_count=sum(bits),
                    ),
                )

    def test_index_filters_candidates_without_changing_reply_order_or_scope(self):
        notes = {"note": Material("api", "api", turn="asked")}
        replies = (
            Reply("new", {"api": "2"}, True),
            Reply("asked", {"api": "2"}, discussion="note"),
            Reply("shared", {"api": "2", "ui": "1"}, True),
            Reply("wrong", {"api": "old"}, True),
            Reply("old", {"api": "2"}, True),
            *(Reply(i, {"theme": "2"}, True) for i in range(40)),
        )
        indexed = ReplyIndex(replies)
        candidates = indexed.candidates({"api", "note"}, {7, "old"})
        self.assertEqual(
            [r.ref for r in candidates], ["new", "asked", "shared", "wrong", "old", 7]
        )
        for roots in [("note",), ("api",), ("ui",), ("ui", "note"), ("theme",)]:
            for complete, visible in product(
                [False, True], [(), (7, "old"), ("asked",)]
            ):
                args = dict(material=notes, visible=visible, complete_window=complete)
                expected = select_context(self.index, roots, replies, **args)
                actual = select_context(self.index, roots, indexed, **args)
                self.assertEqual(actual, expected)
                self.assertEqual(tuple(actual.omit), tuple(expected.omit))
        duplicate = (*replies, Reply("old", {"ui": "1"}))
        self.assertIs(ReplyIndex(duplicate).candidates({"api"}, {"old"}), duplicate)

    def test_compacted_discussion_retains_its_own_fallback_only(self):
        items = {n: Material("api", "api", turn=n) for n in ("note", "sibling")}
        replies = [Reply(n, {"api": "2"}, discussion=n) for n in items]
        for owner in ("api", "note", "sibling"):
            for visible in ((), ("sibling",), ("note", "sibling")):
                args = dict(visible=visible, material=items)
                original = select_context(self.index, [owner], replies, **args)
                scoped = select_context(
                    self.index, [owner], replies, complete_window=True, **args
                )
                self.assertEqual(
                    scoped,
                    replace(
                        original,
                        omit={k: v for k, v in original.omit.items() if k in visible},
                        window_count=len(visible),
                    ),
                )

    def test_partial_ownership_always_preserves_the_original(self):
        for ref, version in product(
            ("api", "store", "theme", "missing"), ("1", "2", "")
        ):
            reply = Reply("prior", {ref: version, "unknown": "1"}, True)
            plan = select_context(self.index, ["api"], [reply])
            self.assertFalse(plan.omit or plan.recall)

    def test_joint_paths_survive_navigation_but_not_a_known_input_change(self):
        index = DecisionIndex(
            parents={"labels": (), "report": (), "score": (), "pending": ()},
            versions=dict(labels="1", report="1", score="2", pending="1", retired="1"),
            path_versions=dict(labels="A", report="B", score="C", pending="D"),
            review=frozenset({"pending"}),
        )

        def joint(name, source, version):
            return Reply(
                name,
                dict(labels="A", report="B"),
                True,
                path_versioned=True,
                targets={"labels": "labels", "note": "report"},
                evidence={"note": {source: version}},
            )

        replies = [
            joint("current", "score", "C"),
            joint("changed", "score", "old"),
            joint("unknown", "missing", "v1"),
            joint("pending", "pending", "D"),
            Reply("retired", dict(labels="A", retired="Z"), True, path_versioned=True),
        ]
        partial = select_context(index, ("labels",), replies)
        self.assertEqual(
            partial.omit, dict.fromkeys(("changed", "pending", "retired"), "superseded")
        )
        self.assertFalse(partial.recall)
        self.assertFalse(partial.reply_inputs)
        visible = select_context(index, ("labels",), replies, visible={"current"})
        self.assertEqual(visible.reply_inputs, {"report": "B", "score": "C"})
        self.assertEqual(visible.order, ("labels",))
        full = select_context(
            index,
            ("labels", "note"),
            replies,
            material={"note": Material("report", "report")},
        )
        self.assertEqual(full.omit, partial.omit)
        self.assertEqual(full.recall, ("current",))
        self.assertNotIn("score", full.order)
        self.assertEqual(full.recall_inputs, {"current": {"score": "C"}})
        # Missing current metadata for the report leaves its other
        # verified inputs intact. The stale score remains identifiable.
        incomplete = DecisionIndex(
            parents=index.parents,
            versions=index.versions,
            review=index.review,
            path_versions=dict(labels="A", score="C", pending="D"),
        )
        again = select_context(incomplete, ("labels",), replies)
        self.assertEqual(again.omit, partial.omit)
        self.assertFalse(again.recall)

    def test_missing_focus_never_scans_or_suppresses_history(self):
        def unreachable():
            raise AssertionError("unexpected history read")
            yield

        for roots in [(), ("retired",)]:
            plan = select_context(self.index, roots, unreachable())
            self.assertFalse(plan.order or plan.omit or plan.recall)

    def test_each_scope_gets_a_turn_before_repeating_a_scope(self):
        index = DecisionIndex(
            parents={
                "report": ("scores", "features"),
                "scores": ("split",),
                "features": (),
                "split": ("scores",),
                "unrelated": (),
            },
            versions={},
            project_intents=("global-1", "global-2", "global-3"),
            intents={
                "report": ("publish", "path"),
                "scores": ("metric", "average", "round"),
                "features": ("metric", "scaling"),
                "split": ("group",),
                "unrelated": ("other",),
            },
        )
        plan = select_context(index, ("report",))
        self.assertEqual(
            plan.intents,
            (
                "global-1",
                "publish",
                "metric",
                "scaling",
                "group",
                "global-2",
                "path",
                "average",
                "global-3",
                "round",
            ),
        )
        self.assertEqual(
            select_context(index, ("features",)).intents,
            ("global-1", "metric", "global-2", "scaling", "global-3"),
        )
        self.assertFalse(select_context(index, ()).intents)

    def test_long_chain_is_iterative(self):
        parents = {i: (i - 1,) for i in range(1, 10001)}
        parents[0] = (10000,)
        plan = select_context(DecisionIndex(parents, {}), [10000])
        self.assertEqual(plan.order, tuple(range(10000, -1, -1)))
        self.assertEqual(follow_work(parents, [0], [9999, 10000]), (9999, 10000))

    def test_answer_versions_preserve_the_stronger_source_in_both_orders(self):
        index = DecisionIndex(
            {"report": (), "score": ()},
            {"report": "1", "score": "2"},
            path_versions={"report": "A", "score": "B"},
            answer_versions={"report": "A1", "score": "B1"},
        )
        strong = {"report": "A1", "score": "B1"}
        weak = {"report": "A", "score": "B"}
        for a, b in ((strong, weak), (weak, strong)):
            cards = {
                "first": Material("report", "report", a),
                "later": Material("report", "first", b),
            }
            self.assertEqual(answer_inputs(index, cards, "later"), strong)
            replies = [
                Reply(
                    "joint",
                    {"report": "A"},
                    True,
                    path_versioned=True,
                    targets={"first": "report", "later": "report"},
                    evidence={"first": a, "later": b},
                )
            ]
            for visible in ((), ("joint",)):
                result = select_context(
                    index, ("later",), replies, material=cards, visible=visible
                )
                self.assertEqual(result.order, ("report",))
                if visible:
                    self.assertEqual(result.reply_inputs, strong)
                else:
                    self.assertEqual(result.recall_inputs, {"joint": strong})
            updated = replace(index, answer_versions={"report": "A1", "score": "B2"})
            result = select_context(updated, ("later",), replies, material=cards)
            self.assertEqual(result.omit, {"joint": "superseded"})
            self.assertEqual(len(result.outdated), 1)
            self.assertEqual(answer_inputs(updated, cards, "later"), {"score": "B"})

    def test_combined_material_stays_on_the_selected_parent_paths(self):
        index = DecisionIndex(
            {"score": ("split",), "split": (), "private": (), "held": ()},
            {"score": "a", "split": "b", "private": "c", "held": "d"},
            review={"held"},
            path_versions={"score": "1", "split": "2", "private": "3", "held": "4"},
        )
        material = {
            "a": Material("score", "common"),
            "b": Material("score", "common", {"score": "1", "private": "3"}, "ask"),
            "common": Material("score", "score", {"score": "old"}, "previous"),
            "sibling": Material("score", "common"),
            "visible": Material("split", "split"),
            "hidden": Material("held", "held"),
            "unrelated": Material("private", "private"),
        }
        replies = [
            Reply(t, {"score": "1"}, True, True) for t in ("ask", "previous", "other")
        ]
        plan = select_context(
            index, ["a", "visible", "b", "a", "hidden"], replies, material=material
        )
        self.assertEqual(plan.order, ("score", "split", "held"))
        self.assertEqual(plan.material, ("a", "visible", "b", "common"))
        self.assertEqual(plan.outdated, {"common"})
        self.assertEqual(plan.recall, ("other",))
        self.assertEqual(
            select_context(index, ["score"], material=material).material, ()
        )
        self.assertFalse(select_context(index, ["held"], material=material).material)
        material["b"] = Material("score", "common", {"score": "1", "held": "4"})
        self.assertEqual(
            select_context(index, ["b"], material=material).outdated, {"b", "common"}
        )

    def test_replies_follow_exact_cards_even_when_they_share_a_decision(self):
        links = {n: Material("api", "api") for n in ("one", "two", "other")}
        links["child"] = Material("api", "one")
        replies = [
            Reply("ordinary", {"api": "2"}, True, targets={"one": "api"}),
            Reply("pair", {"api": "2"}, True, targets={"one": "api", "two": "api"}),
            Reply(
                "cross",
                {"api": "2", "ui": "1"},
                True,
                targets={"one": "api", "ui": "ui"},
            ),
            Reply("incomplete", {"api": "2", "ui": "1"}, True, targets={"one": "api"}),
            Reply("legacy", {"api": "2"}, True),
        ]

        def select(*nodes):
            return select_context(self.index, nodes, replies, material=links)

        for n in ("other", "api"):
            view = select(n)
            self.assertEqual(set(view.omit), {"ordinary", "pair", "cross"})
            self.assertEqual(view.recall, ("legacy",))
        for n in ("one", "child"):
            view = select(n)
            self.assertFalse(view.omit)
            self.assertEqual(view.recall, ("ordinary", "legacy"))
        self.assertEqual(select("two", "ui").recall, ("legacy",))
        self.assertEqual(
            select("child", "two", "ui").recall, ("ordinary", "pair", "cross", "legacy")
        )

    def test_material_chains_are_iterative_and_cannot_escape_to_a_different_owner(self):
        items = {n: Material("api", n - 1) for n in range(1, 10001)}
        items[1] = Material("api", 10000)
        items["other"] = Material("ui", 5000)
        plan = select_context(self.index, [10000, 9999], material=items)
        self.assertEqual(plan.material, tuple(range(10000, 0, -1)))
        split = select_context(self.index, ["other", "api"], material=items)
        self.assertEqual(split.material, ("other",))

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
        self.assertEqual(
            follow_work(parents, [40, 41], [44], keep_unrelated=True), (44, 40, 41)
        )
        self.assertEqual(
            follow_work(parents, [40, 41], [43], keep_unrelated=True), (43, 40)
        )
        self.assertEqual(follow_work(parents, [40, 41], [44]), (44,))
        self.assertEqual(follow_work(parents, [40], [44]), (44,))
        self.assertFalse(follow_work(parents, [], [43]))
        self.assertEqual(follow_work(parents, [40], []), (40,))

    def test_reconnect_stops_at_live_inputs_across_a_cycle_and_a_join(self):
        parents = {
            "model": ("data",),
            "data": (),
            "raw": ("model", "report"),
            "report": ("raw", "data"),
            "copy": ("raw", "model"),
        }
        work = ("report", "copy")
        self.assertEqual(reconnect_work(parents, work, {"report"}), ("copy",))
        self.assertEqual(
            reconnect_work(parents, work, {"report", "copy", "raw"}),
            ("data", "model"),
        )
        self.assertEqual(reconnect_work(parents, work, set(parents)), ())

    def test_work_respects_withdrawal_batches_and_late_transfers(self):
        work = ("intervals", "balance", "summary")
        retired = {
            "intervals": Retirement(1, "score"),
            "balance": Retirement(2, "split"),
            "summary": Retirement(3, "split"),
        }
        self.assertEqual(review_tips(work, work, retired).selected, work[1:])
        self.assertEqual(review_tips(work[2:], work, retired).selected, work[1:])
        joint = dict(retired, intervals=Retirement(3, "score"))
        self.assertEqual(review_tips(work, work, joint).selected, work)
        inputs = ("class map", "split")
        merged = dict(retired, intervals=Retirement(1, "split"))
        self.assertEqual(review_tips(inputs, work, merged, "split").selected, work)
        self.assertEqual(review_tips(inputs, work, merged).selected, inputs)
        for change in (None, Retirement(1, None)):
            unknown = dict(merged)
            if change is None:
                del unknown["intervals"]
            else:
                unknown["intervals"] = change
            self.assertEqual(
                review_tips(inputs, work, unknown, "split").selected, inputs
            )
        merged["class map"] = Retirement(4, "other")
        self.assertEqual(
            review_tips(inputs, work, merged, "split").selected, ("split",)
        )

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
