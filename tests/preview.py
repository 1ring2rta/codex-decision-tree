"""Graph legibility and read-only planning with a temporary thread."""

import json
import re
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / p) for p in ("plugin", "dist/deps")]
from board import Board
from bridge import Bridge
from canvas import Layout
from context_selector import ReplyIndex
from graph import Graph, link_version
from handoff import change_result, select
from panel import Panel, width, ENTER, ESC, END, LEFT, RIGHT
from patch_paths import TurnPatches

ANSI = re.compile(r"\x1b\[[\d;]*m")


class GraphPreview(unittest.TestCase):
    def setUp(self):
        home = TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.ui = ui = Panel(Mock())
        self.bridge = ui.bridge = bridge = Bridge(Path(home.name), ui)
        bridge.native = True
        bridge.experimental = True
        bridge.select(str(uuid4()))
        ui.command("on")
        self.composer = ui.composer
        self.board = bridge.board
        self.board.record(
            {
                "decisions": [
                    dict(
                        decision=f"Decision {n}",
                        reason="Why",
                        impact="Effect",
                        depends_on=parents,
                        links=[6] if n == 3 else [],
                        key=n == 3,
                    )
                    for n, parents in enumerate([[], [], [1, 2], [3], [3], []], 1)
                ]
            }
        )
        self.composer.use([3])
        ui.command("")
        self.view = ui.project

    def screen(self, h=32, w=140):
        lines = [ANSI.sub("", s) for s in self.view.render(h, w)]
        self.assertEqual(len(lines), h)
        for row in lines:
            self.assertEqual(sum(map(width, row)), w, row)
        return "\n".join(lines)

    def test_scoped_file_locations_follow_the_context_preview(self):
        patches = TurnPatches()
        patches.begin(dict(id="patch", status="inProgress"), (2,))
        patches.complete(
            self.board.files.root,
            dict(
                id="patch",
                status="completed",
                changes=[
                    dict(path=p, kind=dict(type="add"))
                    for p in ("score.py", "rules.py")
                ],
            ),
        )
        with self.board.write() as db:
            patches.store(db, "first", self.board.files.workspace)
        self.board.refresh()
        for native in (True, False):
            self.bridge.native = native
            self.view.select(3)
            self.assertIn("Patched  rules.py  +1", self.screen(46, 180))
            self.view.select(6)
            self.assertNotIn("Patched", self.screen(46, 180))
            self.assertEqual(self.composer.work, (3,))

    def test_checked_result_is_visible_only_on_the_work_path(self):
        b = self.board
        plan = dict(thread=b.thread, work=["D02"])
        with patch.dict("os.environ", CODEX_HOME=str(b.home)):
            change_result(plan, select(plan)["handoff"], "93.79% by person")
        b.refresh()
        for native in (True, False):
            self.bridge.native = native
            self.view.select(3)
            self.assertIn("Result D02  93.79% by person", self.screen(46, 180))
            self.view.select(6)
            self.assertNotIn("93.79%", self.screen(46, 180))
            self.assertEqual(self.composer.work, (3,))
        with patch.dict("os.environ", CODEX_HOME=str(b.home)):
            change_result(plan, select(plan)["handoff"], None)
        b.refresh()
        for native in (True, False):
            self.bridge.native = native
            self.view.select(3)
            preview = self.screen(46, 180)
            self.assertIn("Result D02 · withdrawn", preview)
            self.assertNotIn("93.79%", preview)
            self.view.select(6)
            self.assertNotIn("withdrawn", self.screen(46, 180))

    def test_expired_result_names_the_changed_input_on_its_own_path(self):
        b = self.board
        with patch.dict("os.environ", CODEX_HOME=str(b.home)):
            for node, text in (
                ("D02", "First score"),
                ("D03", "Old chart"),
                ("D02", "New score"),
            ):
                plan = dict(thread=b.thread, work=[node])
                change_result(plan, select(plan)["handoff"], text)
        b.refresh()
        for native in (True, False):
            self.bridge.native = native
            self.view.select(3)
            preview = self.screen(46, 180)
            self.assertIn("Result D03 · changed at D02", preview)
            self.assertIn("New score", preview)
            self.assertNotIn("Old chart", preview)
            self.assertNotIn("inputs changed", preview)
            self.view.select(6)
            self.assertNotIn("changed at", self.screen(46, 180))
            self.assertEqual(self.composer.work, (3,))

    def test_stale_chain_has_one_starting_point_without_moving_work(self):
        b = self.board
        with patch.dict("os.environ", CODEX_HOME=str(b.home)):
            for node, text in (
                ("D01", "Old sample"),
                ("D03", "Mean"),
                ("D04", "Chart"),
                ("D01", "New sample"),
            ):
                plan = dict(thread=b.thread, work=[node])
                change_result(plan, select(plan)["handoff"], text)
        b.refresh()
        for native in (True, False):
            self.bridge.native = native
            self.view.select(4)
            self.assertIn("Refresh first  D03", self.screen(46, 180))
            self.view.select(6)
            self.assertNotIn("Refresh first", self.screen(46, 180))
            self.assertEqual(self.composer.work, (3,))

    def test_local_result_hold_is_visible_without_offering_a_review(self):
        b = self.board
        plan = dict(thread=b.thread, work=["D02"])
        with patch.dict("os.environ", CODEX_HOME=str(b.home)):
            change_result(plan, select(plan)["handoff"], "Original measurement")
        self.composer.project("first", 128000)
        bound = b.record(
            dict(
                decisions=[dict(b.rows[3]["value"], id=3, revision=1, uses_results=[2])]
            ),
            received_results=self.composer.cache.basis.results,
        )
        # Citing D02 changes the basis of two existing choices. Finish
        # that review here, before switching to an unrelated checkout.
        (review,) = bound["reviews"]
        self.assertEqual(review["input_change"], dict(added_results=[2]))
        self.assertEqual(b.reviews.pending(3), [4, 5])
        b.record(
            dict(
                decisions=[
                    dict(id=n, revision=b.rows[n]["revision"], review="keep")
                    for n in (4, 5)
                ]
            )
        )
        self.assertFalse(b.reviews.pending(3))
        self.bridge.cwd = b.home
        self.bridge.select(b.thread)
        self.ui.command("")
        self.view = self.ui.project
        self.view.select(3)
        for native in (True, False):
            self.bridge.native = native
            display = self.screen(46, 180)
            self.assertIn("Unavailable here  D03", display)
            self.assertNotIn("Original measurement", display)
            self.assertNotIn("1 decision on request", display)
        self.assertEqual(b.seq, self.bridge.board.seq)
        self.assertFalse(b.reviews.pending(3))

    def test_working_directory_holds_survive_resize_and_mode_switch(self):
        from actions import Actions

        b = self.board
        plan = dict(thread=b.thread, work=["D02"])
        with patch.dict("os.environ", CODEX_HOME=str(b.home)):
            change_result(plan, select(plan)["handoff"], "Original measurement")
        self.composer.project("first", 128000)
        b.record(
            dict(
                decisions=[dict(b.rows[3]["value"], id=3, revision=1, uses_results=[2])]
            ),
            received_results=self.composer.cache.basis.results,
        )
        text = "Print the original estimate"
        b.correct(b.rows[4], text)
        before = b.seq
        self.bridge.cwd = b.home
        self.bridge.select(b.thread)
        self.ui.command("")
        self.view = self.ui.project
        self.view.select(4)
        self.assertEqual(self.ui.held, {3, 4, 5})
        self.assertIn("Blocked by D03", self.screen(46, 180))
        self.assertTrue(self.ui.held.isdisjoint(self.ui.candidates))
        menu = Actions(self.view)
        commands = [row[0] for row in menu.picker.rows]
        self.assertNotIn("edit", commands)
        self.assertNotIn("accept", commands)
        more = next(c for c, name, _ in menu.picker.rows if name == "More actions")
        self.assertIn("mark", [r[0] for r in more])
        self.assertNotIn("trials", [r[0] for r in more])
        with self.assertRaisesRegex(ValueError, "working directory"):
            self.ui.begin(self.ui.board.rows[4])
        self.assertFalse(self.ui.editing)
        for w, h in ((180, 46), (72, 18), (36, 9)):
            for mode in ("map", "details", "timeline", "reading"):
                self.view.inspect = mode == "details"
                self.view.timeline = mode == "timeline"
                self.view.reading = mode == "reading"
                displayed = self.screen(h, w)
                self.assertNotIn(text, displayed)
                self.assertNotIn("Original measurement", displayed)
                self.assertNotIn("Decision 3", displayed)
                self.assertNotIn("Decision 5", displayed)
        self.ui.project = None
        self.ui.tree()
        self.ui.go_to(4)
        self.ui.focus = True
        lines = "\n".join(ANSI.sub("", s) for s in self.ui.render(28, 60))
        self.assertNotIn("Enter edit", lines)
        self.assertNotIn("Space accept", lines)
        self.assertNotIn(text, lines)
        self.assertIn("Unavailable here", lines)
        self.assertEqual(self.ui.board.seq, before)
        self.assertEqual(self.ui.board.rows[4]["correction"], text)

    def test_shared_patch_notice_follows_visible_sources_only(self):
        patches = TurnPatches()
        for key, owners in (("split", (1,)), ("export", (2,)), ("other", (6,))):
            patches.begin(dict(id=key, status="inProgress"), owners)
            patches.complete(
                self.board.files.root,
                dict(
                    id=key,
                    status="completed",
                    changes=[dict(path="run/settings.py", kind=dict(type="update"))],
                ),
            )
        with self.board.write() as db:
            patches.store(db, "first", self.board.files.workspace)
        self.board.refresh()
        for native in (True, False):
            self.bridge.native = native
            self.view.select(3)
            self.assertIn("Shared  D01 · D02  settings.py", self.screen(46, 180))
            for node in (1, 2, 6):
                self.view.select(node)
                screen = self.screen(46, 180)
                self.assertNotIn("Shared  ", screen)
                self.assertIn("Patched  run/settings.py", screen)

    def test_file_page_notice_is_scoped_and_does_not_create_or_consume_cursors(self):
        changes = TurnPatches()
        changes.begin(dict(id="edit", status="inProgress"), (1,))
        changes.complete(
            self.board.files.root,
            dict(
                id="edit",
                status="completed",
                changes=[
                    dict(path=f"model/{i}.py", kind=dict(type="update"))
                    for i in range(20)
                ],
            ),
        )
        with self.board.write() as db:
            changes.store(db, "edit", self.board.files.workspace)
        packet = self.composer.project("inspect", 128000)["context"]
        token = packet["patch_cursor"]
        pages = self.composer.native_pages
        with patch.object(
            self.board.files, "pages", side_effect=AssertionError("cursor")
        ):
            self.view.select(3)
            self.assertIn(
                "Patched  model/19.py  +7 · more on request", self.screen(46, 180)
            )
            self.view.select(6)
            self.assertNotIn("on request", self.screen(46, 180))
        self.assertIs(self.composer.native_pages, pages)
        page = self.board.record(
            dict(decisions=[], patch_cursor=token), context_pages=pages
        )
        self.assertEqual(page["patch_group_total"], 12)

    def test_frontier_ignores_references_notes_and_processing(self):
        b = self.board
        b.change(b.rows[4], aligned=True, processed=True)
        note = self.ui.parts.add(4, b.rows[4], "Note")
        reply = self.ui.parts.add(note, b.rows[4], "Question", "done")
        g = Graph(b.rows)
        self.assertEqual(g.frontier_path, (5, 4))
        self.assertEqual(g.standalone, {6})
        self.view.select(3)
        display = self.screen()
        self.assertNotIn("Frontier", display)
        self.assertIn("From D01 D02", display)
        layout = self.view.canvas.layout
        self.assertEqual(
            {n for n, (x, _) in layout.pos.items() if x == layout.width - 1},
            {4, 5, note, reply},
        )
        for item in (note, reply):
            self.assertEqual(layout.pos[item][0], layout.pos[4][0])
        self.assertRegex(display, r"Depends on +D01 D02")
        self.assertRegex(display, r"Feeds +D04 D05")
        self.assertRegex(display, r"Related +D06")
        self.view.act("frontier")
        self.assertEqual(self.view.node, 5)
        self.view.act("frontier")
        self.assertEqual(self.view.node, 4)
        self.assertEqual(self.composer.work, (3,))
        self.view.act("timeline")
        self.assertNotIn("⚑", self.screen())
        self.assertIn("Context", self.screen(22, 70))

    def test_terminal_cycle_has_no_false_exit(self):
        b = self.board
        b.record({"decisions": [dict(id=1, revision=1, depends_on=[4])]})
        self.assertEqual(Graph(b.rows).frontier, {5})
        b.change(b.rows[5], retired=True)
        self.assertEqual(Graph(b.rows).frontier, {1, 3, 4})
        self.view.select(3)
        self.assertNotIn("⚑", self.screen())
        layout = self.view.canvas.layout
        self.assertEqual({layout.pos[n][0] for n in (1, 3, 4)}, {layout.width - 1})
        n = 2500
        rows = {i: {"value": {"depends_on": [i - 1 if i else n - 1]}} for i in range(n)}
        self.assertEqual(len(Graph(rows).frontier), n)

    def test_material_does_not_add_depth_to_a_terminal_loop(self):
        rows = {
            1: {"value": {"depends_on": [2]}},
            2: {"value": {"depends_on": [1]}},
        }
        items = {-1: {"parent": 2, "root": 2, "also": []}}
        graph = Graph(rows, items)
        layout = Layout(graph, items)
        self.assertEqual(graph.frontier, {1, 2})
        self.assertEqual(layout.width, 1)
        self.assertEqual({n for _, n in layout.lines[1][0]}, {1, 2, -1})
        self.assertEqual(layout.pos[-1][0], 0)

    def test_opening_at_the_right_edge_previews_a_decision_even_near_a_note(self):
        b, v = self.board, self.view
        note = self.ui.parts.add(4, b.rows[4], "Follow-up")
        v.select(6)
        self.screen(24, 60)
        layout = v.canvas.layout
        column, row = layout.pos[note]
        self.assertEqual(column, layout.width - 1)
        self.assertEqual(layout.pos[6], (0, row))
        v.canvas.slide(v, 1, 2, opening=True)
        self.assertEqual(v.node, 4)
        self.assertEqual(self.composer.work, (3,))
        self.assertIn("2–3 / 3", self.screen(24, 60))
        self.assertIn(4, v.canvas.cards)

    def test_standalone_only_map_has_single_card_branches(self):
        b, v = self.board, self.view
        for n in (3, 4, 5):
            b.change(b.rows[n], retired=True)
        v.select(6)
        self.screen()
        self.assertEqual(v.graph.frontier, {1, 2, 6})
        self.assertEqual(v.canvas.column_ids, (0,))
        self.assertIsNone(v.bar)
        self.assertEqual(set(v.canvas.cards), {1, 2, 6})
        drawing = [ANSI.sub("", s) for s in v.canvas.arrange(v, 24, 100)]
        self.assertTrue(any(s.startswith("┏◇ D06") for s in drawing))
        self.assertFalse(any(s[50:].strip() for s in drawing))

    def test_dependency_order_and_contiguous_intermediate_columns(self):
        b, v = self.board, self.view
        b.record(
            {
                "decisions": [
                    dict(decision="Later prerequisite", reason="Why", impact="Effect")
                ]
            }
        )
        b.record({"decisions": [dict(id=1, revision=1, depends_on=[7])]})
        v.select(7)
        self.screen(24, 74)
        layout = v.canvas.layout
        # D07 precedes D01 despite its ID. D02 starts on the left even
        # though its path to the join at D03 is shorter.
        self.assertEqual(v.graph.columns, {7: 0, 2: 0, 6: 0, 1: 1, 3: 2, 4: 3, 5: 3})
        self.assertEqual(v.canvas.column_ids, (0, 1))
        self.assertEqual(set(v.canvas.cards), {7, 2, 6, 1})
        drawing = "".join(v.canvas.arrange(v, 12, 74))
        self.assertNotIn("▶", drawing)
        self.assertIn("From D07", drawing)
        self.assertNotIn("From D03", drawing)
        for columns in (74, 112, 148, 80):
            self.screen(32, columns)
            self.assertIs(v.canvas.layout, layout)
            self.assertEqual(v.canvas.column_ids, tuple(range(v.canvas.viewport[2])))
            self.assertEqual({n for _, n in layout.lines[1][3]}, v.graph.frontier)

    def test_joins_stay_after_the_deepest_dependency_or_work_origin(self):
        b, v = self.board, self.view
        b.record(
            {
                "decisions": [
                    dict(decision="Derived only", reason="why", impact="effect")
                ]
            },
            origins=[4],
        )
        b.record(
            {
                "decisions": [
                    dict(
                        decision="Later", reason="why", impact="effect", depends_on=[7]
                    )
                ]
            },
            origins=(4,),
        )
        v.select(7)
        text = self.screen(32, 158)
        self.assertIn("Derived from D04", text)
        self.assertNotIn("▷", text)
        self.assertNotIn("⚑", text)
        self.assertEqual(v.context_preview.summary.order, (7,))
        self.assertEqual(v.graph.frontier, {5, 8})
        self.assertEqual(v.graph.parents[7], [])
        self.assertEqual(v.graph.derived[4], [7, 8])
        self.assertEqual(list(v.graph.affected(4)), [])
        self.assertEqual(v.graph.links(4).count(7), 1)
        for size in [(26, 82), (38, 150), (28, 96)]:
            self.screen(*size)
            layout = v.canvas.layout
            self.assertEqual(
                {n for n, (x, _) in layout.pos.items() if x == layout.width - 1}, {8}
            )
            self.assertEqual(layout.pos[5][0], layout.pos[4][0])
            self.assertEqual(layout.pos[5][0], 2)
            self.assertEqual(layout.pos[8][0], 4)
            for n, parents in v.graph.path_parents.items():
                self.assertTrue(
                    all(layout.pos[p][0] < layout.pos[n][0] for p in parents)
                )
        v.select(4)
        self.assertIn("Led to", self.screen())
        self.assertIn("‹ 2–3 / 5 ›", self.screen(24, 74))
        self.assertEqual(v.canvas.column_ids, (1, 2))
        layout = v.canvas.layout
        self.assertEqual(layout.pos[4][0], 2)
        self.assertEqual(layout.pos[7][0], 3)
        self.assertEqual(layout.pos[8][0], 4)
        self.assertIn(5, v.canvas.cards)
        self.assertNotIn(8, v.canvas.cards)
        self.assertIn("8 choices", self.screen(28, 140).splitlines()[0])
        v.select(8)
        self.screen()
        positions = v.canvas.layout.pos
        self.assertEqual(positions[7][0], positions[4][0] + 1)
        self.assertEqual(positions[8][0], positions[4][0] + 2)
        self.assertIs(positions, layout.pos)
        self.assertEqual(v.context_preview.summary.order, (8, 7))
        v.select(7)
        self.screen()
        self.assertEqual(v.canvas.layout.pos[8][0], 4)
        for key in (ENTER, RIGHT, ENTER, ESC):
            v.key(key)
        self.assertEqual(v.node, 8)
        v.act("return")
        for key in (ENTER, LEFT, ENTER, ESC):
            v.key(key)
        self.assertEqual(v.node, 4)

    def test_dependency_depth_condenses_loops_and_ignores_links(self):
        # Two converging paths upstream, two downstream, a loop at the
        # cursor, and an unrelated chain connected only by a reference.
        paths = [[], [1], [2], [1, 3, 5], [4], [5], [6], [7, 4], [8], [], [10]]
        rows = {
            n: {"value": {"depends_on": parents}} for n, parents in enumerate(paths, 1)
        }
        g = Graph(rows)
        rank = g.columns
        self.assertEqual([rank[n] for n in rows], [0, 1, 2, 3, 3, 4, 5, 6, 7, 0, 1])
        self.assertEqual((rank[10], rank[11]), (0, 1))
        rows[4]["value"]["links"] = [2, 7, 11]
        self.assertEqual(Graph(rows).columns, rank)
        self.assertEqual(g.frontier, {9, 11})

    def test_navigation_updates_before_paint_and_keeps_work(self):
        b, v = self.board, self.view
        b.record({"decisions": [dict(id=4, revision=1, depends_on=[3, 1])]})
        v.select(4)
        self.screen(28, 110)
        layout = v.canvas.layout
        self.assertEqual(layout.pos[1][0] + 1, layout.pos[3][0])
        self.assertEqual(layout.pos[2][0] + 1, layout.pos[3][0])
        self.assertEqual(layout.pos[3][0] + 1, layout.pos[4][0])
        self.ui.key(LEFT)
        self.assertEqual(v.node, 3)
        self.ui.key(RIGHT)
        self.screen(24, 82)
        self.assertIs(v.canvas.layout, layout)
        self.assertIn(v.node, v.canvas.cards)
        self.assertEqual(self.composer.work, (3,))

    def test_focus_keeps_vertical_order_and_arrows_follow_direct_paths(self):
        # Two endpoints previously traded rows when moving up between them.
        paths = {
            18: [],
            20: [],
            21: [20],
            22: [20],
            24: [18],
            26: [21],
            27: [18, 20],
            28: [],
            29: [27, 28],
            30: [20],
        }
        g = Graph({n: {"value": {"depends_on": ps}} for n, ps in paths.items()})
        base = Layout(g, {})
        self.assertLess(base.pos[29][1], base.pos[26][1])
        self.assertEqual(base.move(26, 1, -1), 29)
        self.assertNotEqual(base.move(29, 1, -1), 26)
        # The card on the same row can belong to a parallel branch.
        self.assertIn(base.move(29, 0, -1), (27, 28))

    def test_arrows_reach_every_card_without_reflow(self):
        def check(rows, items):
            graph = Graph(rows, items)
            base = Layout(graph, items)
            transitions = {}
            for n in base.pos:
                transitions[n] = {
                    base.move(n, axis, sign) for axis in (0, 1) for sign in (-1, 1)
                }
            for start in transitions:
                seen = {start}
                todo = [start]
                while todo:
                    for card in transitions[todo.pop()] - seen:
                        seen.add(card)
                        todo.append(card)
                self.assertEqual(seen, set(base.pos), (rows, start))

        # Enumerate every possible subset of the ten forward links on five
        # cards. In particular, 2 → 3 → 4 plus 2 → 4 used to strand D03.
        edges = [(n, p) for n in range(1, 6) for p in range(1, n)]
        for mask in range(1 << len(edges)):
            rows = {n: {"value": {"depends_on": []}} for n in range(1, 6)}
            for bit, (n, p) in enumerate(edges):
                if mask & (1 << bit):
                    rows[n]["value"]["depends_on"].append(p)
            check(rows, {})

        # Include shortcuts, a loop and a shared note on separate paths.
        paths = [[], [1], [1], [], [1, 2, 4], [], [1, 2, 5, 6], [1, 5]]
        rows = {n: {"value": {"depends_on": ps}} for n, ps in enumerate(paths, 1)}
        check(rows, {})
        rows[4]["derived_from"] = [-1]
        rows[5]["value"]["depends_on"].append(7)
        rows[9] = {"value": {"links": [1]}}
        check(rows, {-1: {"root": 3, "parent": 3, "also": [6]}})

    def test_note_tracks_the_owner_and_work_origins_do_not_enter_context(self):
        b, v = self.board, self.view
        note = self.ui.parts.add(1, b.rows[1], "Origin")
        b.record(
            {
                "decisions": [
                    dict(
                        decision="Joined", reason="Why", impact="Effect", depends_on=[4]
                    )
                ]
            },
            origins=(note,),
        )
        v.select(7)
        self.screen()
        pos = v.canvas.layout.pos
        self.assertEqual(pos[7][0] - pos[note][0], 3)
        self.assertEqual(pos[note][0], pos[1][0])
        self.assertEqual(pos[1][0] + 2, pos[4][0])
        v.select(note)
        self.screen()
        pos = v.canvas.layout.pos
        self.assertEqual(pos[7][0] - pos[1][0], 3)
        self.assertEqual(pos[note][0], pos[1][0])
        self.assertNotIn(7, v.context_preview.summary.order)

    def test_capture_only_new_rows_and_actual_work_cards(self):
        b, c = self.board, self.composer
        note = self.ui.parts.add(1, b.rows[1], "A private local note")
        c.use([4, note])
        c.start("first")
        c.use([5])
        choice = dict(decision="Mixed", reason="why", impact="effect")
        b.record({"decisions": [choice]}, origins=c.focus)
        self.assertEqual(b.rows[7]["derived_from"], [4, note])
        b.record(
            {"decisions": [choice, dict(id=7, revision=1, key=True)]}, origins=(6,)
        )
        b.correct(b.rows[7], "Revised")
        b.record(
            {"decisions": [dict(id=7, revision=3, decision="Revised")]}, origins=(5,)
        )
        self.view.select(7)
        self.screen()
        self.assertEqual(self.view.graph.origins[7], [4, note])
        self.assertEqual(self.view.graph.derived[note], [7])
        self.assertEqual(self.view.context_preview.summary.order, (7,))
        self.assertNotIn("A private local note", str(b.record({"decisions": []})))
        c.start("second", (2,))
        b.record({"decisions": [dict(choice, decision="One shot")]}, origins=c.focus)
        self.assertEqual(b.rows[8]["derived_from"], [2])
        c.use([])
        c.start("third")
        b.record(
            {"decisions": [dict(choice, decision="Without focus")]}, origins=c.focus
        )
        self.assertNotIn("derived_from", b.rows[9])
        with self.assertRaises(ValueError):
            b.record({"decisions": [dict(choice, derived_from=[1])]})
        b.clear(b.seq)
        b.undo_clear()
        board = Board(self.bridge.home, b.thread)
        records = board.record({"decisions": [], "after_id": 6})["records"]
        self.assertEqual(records[0]["derived_from"], ["D04", "C01"])

    def suggest(self, source=4, target=6):
        b = self.board
        b.record(
            {
                "decisions": [
                    dict(
                        id=source,
                        revision=b.rows[source]["revision"],
                        suggest_link=dict(id=target, reason="Shared export policy"),
                    )
                ]
            }
        )
        return target in Graph(b.rows).related(source)

    def test_direct_link_and_removal_from_the_other_end_stay_local(self):
        b, v = self.board, self.view
        self.assertTrue(self.suggest())
        self.assertEqual(Graph(b.rows).related(6), [3, 4])
        self.assertEqual(b.rows[4]["value"]["links"], [6])
        self.assertNotIn("link_hint", b.rows[4])
        v.select(6)
        self.assertNotIn("Suggested link", self.screen())
        self.ui.key(ENTER)
        self.assertNotIn("Review link", self.screen())
        menu = v.menu
        more = next(
            i for i, row in enumerate(menu.picker.rows) if row[1] == "More actions"
        )
        self.ui.key(str(more + 1))
        self.ui.key(END)
        for h, w in [(32, 140), (16, 80), (12, 50), (24, 82)]:
            self.assertIn("Remove link to D04", self.screen(h, w))
        self.assertIn("Decision 4", self.screen())
        self.ui.key(ENTER)
        self.assertEqual(Graph(b.rows).related(6), [3])
        self.assertFalse(self.suggest())
        self.assertFalse(self.suggest(6, 4))
        b.record(
            dict(decisions=[dict(id=4, revision=b.rows[4]["revision"], links=[6])])
        )
        self.assertNotIn(6, Graph(Board(self.bridge.home, b.thread).rows).related(4))
        self.assertFalse(self.bridge.writer)
        self.assertEqual(self.composer.work, (3,))
        b.record(
            dict(
                decisions=[
                    dict(
                        id=6,
                        revision=b.rows[6]["revision"],
                        decision="Updated",
                        reason="why",
                        impact="effect",
                    )
                ]
            )
        )
        self.assertTrue(self.suggest())

    def test_link_additions_preserve_context_dependencies_and_other_links(self):
        b = self.board
        b.record({"decisions": [dict(id=4, revision=1, links=[2])]})
        self.assertTrue(self.suggest(4, 2))
        self.assertTrue(self.suggest(2, 4))
        self.assertFalse(self.suggest(4, 3))
        self.assertFalse(self.suggest(3, 4))
        self.assertEqual(b.rows[4]["revision"], 2)
        before = Graph(b.rows)
        self.assertTrue(self.suggest())
        self.assertTrue(self.suggest(6, 4))
        self.assertTrue(self.suggest())
        after = Graph(b.rows)
        self.assertEqual(before.frontier, after.frontier)
        self.assertEqual(after.references[4], [2, 6])
        self.assertEqual(after.references[6], [])
        self.assertEqual(b.rows[4]["revision"], 3)
        self.assertIn(4, after.links(6))
        self.assertEqual(list(after.affected(6)), [])
        self.assertEqual(b.record({"decisions": []})["records"][3]["links"], [2, 6])
        selection, packet, _ = self.composer.context([4], 128000)
        self.assertEqual(selection.order, (4, 3, 1, 2))
        self.assertNotIn("Shared export policy", str(packet))
        self.assertNotIn("D06", str(packet))
        for target in [4, 999, True]:
            with self.assertRaises(ValueError):
                self.suggest(4, target)

    def test_repeating_a_link_on_a_root_leaves_every_dependent_alone(self):
        b = self.board
        b.record(
            dict(decisions=[dict(decision="Export", reason="Why", impact="Effect")])
        )
        before = {n: row for n, row in b.rows.items() if n != 1}
        self.assertTrue(self.suggest(1, 7))
        self.assertEqual({n: b.rows[n] for n in before}, before)
        self.assertFalse(any(r.get("needs_review") for r in b.rows.values()))
        self.assertEqual(self.composer.work, (3,))
        seq = b.seq
        repeated = dict(
            b.rows[1]["value"],
            id=1,
            revision=2,
            suggest_link=dict(id=7, reason="Shared export policy"),
        )
        b.record(dict(decisions=[repeated]))
        self.assertEqual(b.seq, seq)
        b.remove_link(7, 1, 1, 2)
        seq = b.seq
        b.record(dict(decisions=[dict(id=7, revision=1, links=[1])]))
        self.assertEqual(b.seq, seq)
        self.assertFalse(Graph(b.rows).related(7))
        self.assertFalse(any(r.get("needs_review") for r in b.rows.values()))

    def test_stale_removal_preserves_link_and_existing_review(self):
        b = self.board
        self.suggest()
        first, second = b.rows[4]["revision"], b.rows[6]["revision"]
        other = Board(self.bridge.home, b.thread)
        other.correct(other.rows[6], "Incoming correction")
        with self.assertRaisesRegex(ValueError, "changed"):
            b.remove_link(4, first, 6, second)
        self.assertIn(6, Graph(b.rows).related(4))
        self.assertEqual(b.rows[6]["correction"], "Incoming correction")
        self.assertFalse(b.rows[4].get("needs_review"))

    def test_reading_an_older_board_honors_removals_and_both_versions(self):
        b = self.board
        hint = dict(
            id=6,
            reason="Shared export policy",
            version=link_version(b.rows[4], b.rows[6]),
        )
        with b.write() as db:
            b.append(db, dict(b.rows[4], link_hint=hint))
        seq = b.seq
        b = Board(self.bridge.home, b.thread)
        self.assertEqual(Graph(b.rows).related(4), [6])
        record = b.record({"decisions": []})["records"][3]
        self.assertNotIn("suggest_link", record)
        self.assertEqual(record["links"], [6])
        self.assertEqual(b.seq, seq)
        other = b.rows[6]
        for changed in (
            dict(other, dismissed_links={"4": hint["version"]}),
            dict(other, value=dict(other["value"], decision="Revised")),
            dict(other, retired=True),
        ):
            self.assertFalse(Graph({**b.rows, 6: changed}).related(4))
        b.remove_link(6, other["revision"], 4, b.rows[4]["revision"])
        self.assertFalse(Graph(Board(self.bridge.home, b.thread).rows).related(4))

    def test_reciprocal_links_disappear_together_without_review(self):
        b = self.board
        b.record(
            dict(
                decisions=[
                    dict(id=4, revision=1, links=[6, 2]),
                    dict(id=6, revision=1, links=[4]),
                ]
            )
        )
        b.remove_link(4, 2, 6, 2)
        self.assertEqual(Graph(b.rows).related(4), [2])
        self.assertNotIn(4, Graph(b.rows).related(6))
        self.assertFalse(any(r.get("needs_review") for r in b.rows.values()))
        with self.assertRaisesRegex(ValueError, "Link changed"):
            b.remove_link(4, 3, 6, 3)

    def test_movement_uses_the_request_plan_without_mutating_it(self):
        c = self.composer
        for n in (3, 6):
            c.use([n])
            c.project(str(n), 128000, 2)
            c.reply = "Private reply " + str(n)
            c.finish(str(n), True)
        c.use([3])
        sent = c.project("active", 128000, 3)
        self.assertEqual(sent["omit"], ["6"])
        with patch.object(c, "history", wraps=c.history) as read:
            text = self.screen()
            self.assertIn("Index ≈ 2 · 1 out · 1 recalled", text)
            self.assertNotIn("Private reply", text)
            self.assertEqual(self.view.context_preview.summary.order, (3, 1, 2))
            self.view.select(6)
            text = self.screen()
            self.assertIn("Preview", text)
            self.assertIn("+ D06   − D03 D01 D02", text)
            self.assertIn("Working · D03", text)
            self.view.act("pick")
            self.view.select(3)
            self.assertIn("Index ≈ 2 · 2 recalled", self.screen())
            self.assertEqual(
                self.view.context_preview.reply_line(), "Index ≈ 2 · 2 recalled"
            )
            self.assertEqual(self.view.context_preview.summary.order, (3, 6, 1, 2))
            read.assert_not_called()
            self.assertEqual(c.focus, (3,))
            self.assertEqual(c.work, (3,))
            self.assertEqual(c.turn, "active")
            self.assertIs(sent, c.project("active", 128000, 3))
            c.finish("active", True)
            self.screen()
            read.assert_called_once_with(3)
        self.assertFalse(self.bridge.writer)
        self.assertEqual(self.board.seq, 6)

    def test_recall_sources_follow_the_delivered_plan_without_showing_text(self):
        c = self.composer
        for i, n in enumerate((1, 2, 2, 2, 3)):
            c.use([n])
            c.project(str(i), 128000, 2)
            c.reply = "Private reply " + str(i)
            c.finish(str(i), True)
        c.use([3])
        sent = c.project("active", 128000, 3)
        self.assertEqual([ref for ref, _ in sent["recalled"]], ["4", "3", "0"])
        with patch.object(c, "history", wraps=c.history) as read:
            screen = self.screen()
            preview = self.view.context_preview
            self.assertIn("3 recall", screen)
            self.assertIn("2 more replies on request", screen)
            self.assertNotIn(sent["context"]["reply_cursor"], screen)
            self.assertRegex(screen, r"Recall from +D03 D02 D01")
            self.assertEqual(preview.summary.recall_sources, (3, 2, 1))
            self.assertNotIn("Private reply", screen)
            self.assertIn(
                "3 recalled · D03 D02 D01",
                next(preview.workspace_context(self.view, 120, True))[1],
            )
            self.view.select(2)
            self.assertIn("3 recall", self.screen())
            self.assertEqual(preview.summary.recall_sources, (2,))
            self.view.select(6)
            self.assertNotIn("Recall from", self.screen())
            self.assertFalse(preview.summary.recall_sources)
            read.assert_not_called()
            self.assertIs(sent, c.project("active", 128000, 3))

    def test_repeated_projection_refreshes_visibility_without_rereading_history(self):
        c = self.composer
        c.use([1])
        c.project("audit", 128000, 0)
        c.reply = "Check overlap"
        c.finish("audit", True)
        c.use([3])
        with patch.object(c, "history", wraps=c.history) as read:
            visible = c.project("review", 128000, 1, assistant_turns=["audit"])
            self.assertFalse(visible["recalled"])
            with patch.object(c, "context", wraps=c.context) as plan:
                self.assertNotIn("Recall from", self.screen())
                plan.assert_not_called()
            replayed = c.project("review", 128000, 1, assistant_turns=[])
            self.assertIn("Recall from", self.screen())
            self.assertEqual(replayed["reply_nodes"], {"audit": ["D01"]})
            self.assertIs(replayed, c.project("review", 128000, 1))
            self.assertNotIn("Check overlap", self.screen())
            read.assert_called_once_with(1)

    def test_only_repeated_narrow_windows_build_a_reply_index(self):
        c = self.composer
        for i in range(12):
            c.use([6 if i else 1])
            c.project(str(i), 128000, 1)
            c.reply = f"Answer {i}"
            c.finish(str(i), True)
        c.use([3])

        def project(*turns, complete=True, epoch=2):
            return c.project(
                "now", 128000, epoch, assistant_turns=turns, complete_window=complete
            )

        with (
            patch("compose.ReplyIndex", wraps=ReplyIndex) as build,
            patch("compose.REPLY_INDEX_MIN", 12),
        ):
            self.assertEqual(project("1")["omit"], ["1"])
            project(*map(str, range(12)))
            project("0", complete=False)
            build.assert_not_called()
            self.assertEqual(project("2")["recalled"], [["0", "Answer 0"]])
            self.assertEqual(project("0")["recalled"], [])
            self.view.select(6)
            self.assertIn("3 recalled", self.screen())
            build.assert_called_once()
            # The same turns in a new epoch may no longer be restorable.
            self.assertEqual(project("1", epoch=1)["recalled"], [])
            self.assertEqual(project("2", epoch=1)["recalled"], [])
            self.assertEqual(build.call_count, 2)

    def test_visible_replies_and_excerpts_have_separate_counts(self):
        c = self.composer
        for n, ref in ((1, "old"), (2, "seen"), (6, "other"), (6, "distant")):
            c.use([n])
            c.project(ref, 128000, 1)
            c.reply = "Private notes for " + ref
            c.finish(ref, True)
        c.use([3])
        turns = ("other", "seen", "seen", "unknown", None)
        live = c.project("now", 128000, 2, assistant_turns=turns, complete_window=True)
        self.assertEqual(live["omit"], ["other"])
        self.assertEqual(live["recalled"], [["old", "Private notes for old"]])
        with patch.object(c, "plan", wraps=c.plan) as plan:
            screen = self.screen()
            self.assertIn("Replies  1 in · 1 out · 1 recalled", screen)
            self.assertNotIn("Private notes", screen)
            plan.assert_not_called()
            self.view.select(6)
            self.assertIn("Replies  1 in · 1 out · 1 recalled", self.screen())
            self.assertEqual(self.view.context_preview.summary.recall_sources, (6,))
            self.assertEqual(plan.call_count, 1)
            self.view.select(3)
            self.screen()
            self.assertEqual(self.view.context_preview.summary.recall_sources, (1,))
            self.assertEqual(plan.call_count, 1)
            self.assertIs(c.cache.plan, live)
            self.assertEqual(c.work, (3,))
            # A change without a new projection invalidates both previews.
            self.board.correct(self.board.rows[1], "Split by account")
            self.assertNotIn("1 recalled", self.screen())
            self.assertIsNone(c.projected_work(c.work, self.view.parts))
            self.assertEqual(plan.call_count, 2)
        self.assertFalse(self.bridge.writer)

    def test_reading_a_page_updates_the_display_only_on_the_next_request(self):
        c = self.composer
        for i in range(7):
            c.project(str(i), 128000, 1)
            c.reply = "Private text " + str(i)
            c.finish(str(i), True)
        opts = dict(assistant_turns=[], complete_window=True)
        first = c.project("now", 128000, 2, **opts)
        first_bytes = c.cache.encoded
        self.assertEqual(json.loads(first_bytes), dict(first, protocol=1))
        with patch.object(c, "plan", side_effect=AssertionError("second plan")):
            self.assertIn("Replies  3 recalled", self.screen())
            read = first["context"]["reply_cursor"]
            c.read_replies(dict(decisions=[], reply_cursor=read))
            self.assertFalse(c.cache.projected)
            self.assertIn("Replies  3 recalled", self.screen())
            self.assertIn("4 more replies on request", self.screen())
            next_request = c.project("now", 128000, 2, **opts)
            self.assertEqual(len(next_request["recalled"]), 7)
            self.assertEqual(
                json.loads(c.cache.encoded), dict(next_request, protocol=1)
            )
            self.assertIsNot(c.cache.encoded, first_bytes)
            screen = self.screen()
            self.assertIn("Replies  7 recalled", screen)
            self.assertNotIn("more replies on request", screen)
            self.assertNotIn("Private text", screen)
            self.assertNotIn(read, screen)
            self.assertEqual(len(first["recalled"]), 3)
            self.assertIs(c.project("now", 128000, 2, **opts), next_request)

    def test_shared_reply_index_tracks_compaction_and_another_clients_revert(self):
        c = self.composer
        c.project("audit", 128000, 0)
        c.reply = "Private check"
        c.finish("audit", True)
        with patch.object(c, "history", wraps=c.history) as read:
            self.assertFalse(c.project("review", 128000, 0)["recalled"])
            self.assertNotIn("Recall from", self.screen())
            self.assertEqual(
                c.project("review", 128000, 1)["recalled"], [["audit", "Private check"]]
            )
            self.assertIn("Recall from", self.screen())
            # An independent writer can withdraw a reply without a new decision.
            seq = self.board.seq
            Board(self.bridge.home, self.board.thread).revert_turns(["audit"])
            self.board.refresh()
            self.assertNotIn("Recall from", self.screen())
            self.assertFalse(c.project("review", 128000, 1)["recalled"])
            self.assertEqual(seq, self.board.seq)
            self.assertEqual(
                [call.args for call in read.call_args_list], [(0,), (1,), (1,)]
            )

    def test_revert_in_this_client_invalidates_the_preview_before_refresh(self):
        c = self.composer
        c.project("audit", 128000, 0)
        c.reply = "Private check"
        c.finish("audit", True)
        c.project("review", 128000, 1)
        self.assertIn("Recall from", self.screen())
        self.bridge.reverts[42] = self.board, "audit", ["audit"]
        self.bridge.reverted(
            dict(id=42, result=dict(thread=dict(id=self.board.thread)))
        )
        self.assertNotIn("Recall from", self.screen())
        self.assertFalse(c.project("review", 128000, 1)["recalled"])

    def test_review_and_selected_material(self):
        v = self.view
        v.select(3)
        v.act("note")
        self.ui.key("Only the selected note")
        self.ui.key(ENTER)
        self.assertIn("Notes / replies  C01", self.screen())
        self.assertEqual(self.composer.work, (3,))
        b = self.board
        b.correct(b.rows[1], "New choice")
        preview = self.screen()
        self.assertIn("Review from D01", preview)
        self.assertNotIn("Notes / replies", preview)
        self.assertIn("Review only", self.screen(23, 82))
        self.assertIn("New choice", preview)

    def test_portable_and_off_never_read_history(self):
        self.bridge.native = False
        with patch.object(self.composer, "history", side_effect=AssertionError):
            self.assertIn("Chat only · Full history", self.screen())
            self.assertIn("Chat only", self.screen(24, 82))
            self.ui.key(ESC)
            self.ui.command("off")
            self.ui.command("")
            self.view = self.ui.project
            self.assertNotIn("Main input", self.screen())

    def test_material_preview_uses_the_same_whole_cards_as_the_request(self):
        b, c = self.board, self.composer
        node = 3
        for n in range(8):
            node = self.ui.parts.add(node, b.rows[3], f"Topic {n} " + "x" * 820)
        c.use([node])
        self.view.select(node)
        packet = c.project("report", 32000)["context"]
        text = self.screen()
        count = len(packet["material"])
        self.assertTrue(0 < count < 8)
        self.assertIn(f"{count} in · {8-count} on request", text)
        self.assertNotIn(packet["material_cursor"], text)
        self.assertIs(c.project("report", 32000)["context"], packet)
        self.ui.parts.finish(node, "interrupted", "Do not rely on this")
        before = c.project("report", 32000)["context"]
        self.assertNotIn("Do not rely on this", str(before))
        self.assertEqual(before["material"][0]["reply_status"], "interrupted")

    def test_withdrawal_preview_shows_missing_wording_without_granting_a_read(self):
        board, c = self.board, self.composer
        board.record(
            dict(decisions=[], intents=[dict(quote="Old rule.", nodes=[1])]),
            texts=("Old rule.",),
            turn="add",
        )
        text = "Drop the old rule. " + "🔎" * 180
        board.record(
            dict(
                decisions=[],
                intents=[dict(id=1, revision=1, retire=True, release_quote=text)],
            ),
            texts=(text,),
            turn="drop",
        )
        self.view.select(3)
        c.last_window = 8192
        self.assertIn("Withdrawn  I01 · D01 · details on request", self.screen(36, 180))
        self.view.act("details")
        partial = self.screen(36, 180)
        self.assertIn("Withdrawn  I01 · D01", partial)
        self.assertIn("No wording in this request", partial)
        self.assertIn("More withdrawal details on request", partial)
        self.assertNotIn("Drop the old rule", partial)
        self.assertNotIn("Old rule.", partial)
        self.ui.key(ESC)
        rules = ("a" * 115, "b" * 102)
        board.record(
            dict(decisions=[], intents=[dict(quote=q, nodes=[1]) for q in rules]),
            turn="new",
            texts=rules,
        )
        self.assertIn("Withdrawals on request", self.screen(36, 180))
        self.view.act("details")
        missing = self.screen(36, 180)
        self.assertIn("Withdrawals on request", missing)
        self.assertNotIn("Withdrawn  I01", missing)
        self.assertNotIn("Drop the old rule", missing)
        self.ui.key(ESC)
        self.view.select(6)
        self.assertNotIn("Withdraw", self.screen(36, 180))
        self.assertFalse(c.native_pages or c.input_pages)

    def test_window_limits_match_the_next_request(self):
        self.board.record(
            {
                "decisions": [
                    dict(
                        decision=f"Step {i} " + "x" * 220,
                        reason="Why",
                        impact="Effect",
                        depends_on=[i - 1],
                    )
                    for i in range(7, 27)
                ]
            }
        )
        c = self.composer
        c.use([26])
        self.view.select(26)
        packet = c.project("test", 8192)["context"]
        text = self.screen()
        summary = self.view.context_preview.summary
        self.assertEqual(
            [f"D{n:02}" for n in summary.order],
            [item["id"] for item in packet["choices"]],
        )
        self.assertEqual(summary.missing, packet["omitted_count"])
        self.assertIn("ID only · budget", text)
        sent = sum("decision" in item for item in packet["choices"])
        pending = 21 - sent
        self.assertIn(f"{sent} of 21 decisions", text)
        self.assertIn(f"{pending} decisions on request", text)
        self.assertIn("decision_cursor", packet)
        self.assertNotIn(packet["decision_cursor"], text)
        self.assertIn("ID only", self.screen(24, 82))
        c.project("test", 128000)
        self.assertNotIn("on request", self.screen())
        self.assertEqual(len(self.view.context_preview.summary.order), 21)

    def test_preview_labels_sparse_choices_and_skips_the_unselected_branch(self):
        b, c = self.board, self.composer
        b.record(
            dict(
                decisions=[
                    dict(
                        decision=f"Layer {i} " + "x" * 154,
                        reason="Reason",
                        impact="Effect",
                        depends_on=[3 if i == 7 else i - 1],
                    )
                    for i in range(7, 27)
                ]
            )
        )
        b.change(b.rows[1], key_override=True)
        b.change(b.rows[6], key_override=True)
        c.use([26])
        self.view.select(26)
        packet = c.project("sparse", 32000)["context"]
        self.screen()
        preview = self.view.context_preview
        ids = tuple(int(item["id"][1:]) for item in packet["choices"])
        self.assertIn(1, ids)
        self.assertNotIn(6, ids)
        self.assertEqual(preview.summary.order, ids)
        self.assertEqual(tuple(preview.baseline), c.cache.projection.selection.order)
        self.assertIn(
            "↳ D01  Decision 1", [item.heading for item in preview.summary.items]
        )
        self.assertEqual(
            [item.decision for item in preview.summary.items],
            [item.get("decision", "") for item in packet["choices"]],
        )
        self.assertEqual(preview.summary.missing, packet["omitted_count"])

        # Making an already reachable card the tip can move many entries
        # between pages. The only change to this path is the loss of D26.
        self.view.select(25)
        self.assertIn("− D26", self.screen())
        self.assertEqual(preview.difference(48), "− D26")
        self.view.picks = {26: None}
        self.screen()
        self.assertFalse(preview.difference(48))
        self.view.select(6)
        self.screen()
        self.assertEqual(preview.difference(48), "+ D06")
        self.assertIs(packet, c.project("sparse", 32000)["context"])

    def test_preview_uses_the_complete_path_even_without_a_live_request(self):
        v, c = self.view, self.composer
        self.board.record(
            dict(
                decisions=[
                    dict(
                        decision=f"Layer {i} " + "x" * 194,
                        reason="Why",
                        impact="Effect",
                        depends_on=[3 if i == 7 else i - 1],
                    )
                    for i in range(7, 37)
                ]
            )
        )
        c.use([36])
        c.last_window = 8192
        for native in (True, False):
            self.bridge.native = native
            v.select(35)
            with patch.object(c, "context", wraps=c.context) as plan:
                self.screen()
                preview = v.context_preview
                self.assertGreater(preview.summary.missing, 0)
                self.assertEqual(preview.difference(40), "− D36")
                self.screen(40, 156)
                plan.assert_called_once()
            v.select(3)
            self.assertIn("30 removed", self.screen())
            self.assertEqual(preview.difference(5), "−30")
            v.select(6)
            self.assertIn("1 added · 33 removed", self.screen())
            v.select(35)
            self.assertIn("− D36", self.screen())
        self.assertFalse(c.native_pages or c.input_pages or self.bridge.writer)
        self.assertEqual(c.work, (36,))

    def test_review_marker_is_not_a_decision_body(self):
        self.board.correct(self.board.rows[1], "A different constraint")
        self.view.select(3)
        packet = self.composer.project("review", 32000)["context"]
        self.assertIn("review_cursor", packet)
        self.assertNotIn("decision_cursor", packet)
        self.assertEqual(sum("decision" in c for c in packet["choices"]), 2)
        text = self.screen()
        self.assertIn("Review from D01", text)
        self.assertIn("2 of 3 decisions", text)
        self.assertIn("1 decision on request", text)

    def test_widths_and_viewport(self):
        v = self.view
        v.select(3)
        self.screen()
        self.assertTrue({1, 2, 3}.issubset(v.canvas.cards))
        for h, w in (
            (4, 12),
            (11, 30),
            (14, 42),
            (19, 66),
            (24, 82),
            (21, 112),
            (25, 114),
            (38, 148),
        ):
            text = self.screen(h, w)
            if h >= 14:
                self.assertIn("Context", text)
        self.ui.key(END)
        self.assertIn("Standalone decision", self.screen())
        self.ui.key(ENTER)
        self.assertIn("Work from here", self.screen())
        self.ui.key(ESC)
        self.assertEqual(v.node, 6)

    def test_scrollbar_tracks_an_unbounded_path_and_keeps_work(self):
        b, v, c = self.board, self.view, self.composer
        # Use a synthetic in-memory graph so the test measures the map alone.
        c.use([6])
        self.ui.select(b)
        self.ui.command("")
        self.view = v = self.ui.project
        for n in range(7, 10007):
            b.rows[n] = dict(b.rows[6], id=n, derived_from=[n - 1])
        b.seq += 10000
        work, seq = c.work, b.seq
        display = self.screen(25, 80)
        layout, bar = v.canvas.layout, v.bar
        self.assertEqual(layout.width, 10001)
        self.assertEqual(layout.move(10006, 0, 1), 10006)
        self.assertIn("10000–10001 / 10001", display)
        self.assertTrue(display.splitlines()[bar.row].endswith("━━"))
        self.assertEqual(v.node, 10006)
        self.assertEqual(v.canvas.origin[0], bar.limit)
        self.assertLess(
            len(layout.visible_routes(v.canvas.cards, v.canvas.viewport)), 12
        )
        v.mouse(0, bar.width - 1, bar.row, False)
        v.mouse(32, 0, bar.row - 1, False)
        self.assertTrue(self.screen(25, 80).splitlines()[bar.row].startswith("━━"))
        self.assertEqual(v.canvas.origin[0], 0)
        self.assertIn(v.node, v.canvas.cards)
        v.mouse(32, bar.width // 2, bar.row, False)
        self.screen(25, 80)
        self.assertEqual(v.canvas.origin[0], bar.offset(bar.width // 2 - 1))
        self.assertIn(v.node, v.canvas.cards)
        v.mouse(0, 0, bar.row, True)
        v.mouse(32, 0, bar.row, False)
        middle = v.canvas.origin[0]
        self.assertGreater(middle, 0)
        v.mouse(66, 5, 5, False)
        v.mouse(66, 5, 5, False)
        self.screen(25, 80)
        self.assertEqual(v.canvas.origin[0], middle - 2)
        v.mouse(69, 5, 5, False)
        v.mouse(65, 5, bar.row, False)
        self.assertEqual(v.canvas.origin[0], middle)
        self.assertEqual(layout.pos[v.node][0], middle)
        self.assertNotEqual(v.node, 10006)
        self.ui.key(LEFT)
        self.screen(25, 80)
        self.assertEqual(layout.pos[v.node][0], middle - 1)
        self.assertEqual(v.canvas.origin[0], middle - 1)
        v.mouse(0, bar.width - 1, bar.row, False)
        self.screen(25, 80)
        self.assertEqual(v.canvas.origin[0], bar.limit)
        self.assertIs(layout, v.canvas.layout)
        self.assertEqual(c.work, work)
        self.assertEqual(seq, b.seq)
        self.assertFalse(self.bridge.writer)

    def test_moving_across_gaps_keeps_the_same_distance_and_id_ties(self):
        self.screen()
        layout = self.view.canvas.layout
        # The nearest column has two equidistant cards. A later column
        # also ties on distance. Material IDs participate in the same order.
        layout.pos = {8: (0, 4), 5: (1, 2), -1: (1, 6), 3: (3, 5), 2: (6, 3)}
        layout.routes.clear()
        layout.index_positions()
        self.assertEqual(layout.move(8, 0, 1), -1)
        self.assertEqual(layout.move(8, 1, -1), 5)
        self.assertEqual(layout.move(3, 0, 1), 2)
        self.assertEqual(layout.move(5, 1, 1), -1)
        self.assertEqual(layout.move(8, 0, -1), 8)

    def test_arrow_navigation_resize_and_reopen(self):
        b, v = self.board, self.view
        b.record(
            {
                "decisions": [
                    dict(
                        decision=f"Step {n}",
                        reason="Why",
                        impact="Effect",
                        depends_on=[n - 1],
                    )
                    for n in range(7, 17)
                ]
            }
        )
        self.screen(25, 80)
        bar = v.bar
        self.assertEqual(v.canvas.origin[0], bar.limit)
        for key, target in ((LEFT, 0), (RIGHT, bar.limit), (LEFT, 0)):
            for _ in range(12):
                self.ui.key(key)
                self.screen(25, 80)
                self.assertIn(v.node, v.canvas.cards)
            self.assertEqual(v.canvas.origin[0], target)
        self.ui.key(ESC)
        self.ui.command("")
        self.view = v = self.ui.project
        self.screen(25, 80)
        self.assertEqual(v.canvas.origin[0], v.bar.limit)
        # The shorter branch ends at D04 long before the last column.
        self.assertEqual(v.node, 16)
        self.assertNotIn(4, v.canvas.cards)
        self.ui.key(END)
        self.assertEqual(v.node, 16)
        for w in (114, 71, 140):
            self.screen(30, w)
            self.assertEqual(v.canvas.origin[0], v.bar.limit)
        self.ui.key(ENTER)
        self.screen()
        self.assertIsNone(v.bar)
        self.ui.key(ESC)
        self.screen(28, 600)
        self.assertIsNone(v.bar)
        self.assertEqual(self.composer.work, (3,))


if __name__ == "__main__":
    unittest.main()
