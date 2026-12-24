"""Graph legibility and read-only planning with a temporary thread."""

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
from graph import Graph
from panel import Panel, width, ENTER, ESC, END, LEFT, RIGHT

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
        self.assertIn("▶", drawing)
        self.assertIn("From D07", drawing)
        self.assertNotIn("From D03", drawing)
        for compact in (True, False):
            v.canvas.compact = compact
            for width in (74, 112, 148, 80):
                self.screen(32, width)
                self.assertIs(v.canvas.layout, layout)
                self.assertEqual(
                    v.canvas.column_ids, tuple(range(v.canvas.viewport[2]))
                )
                self.assertEqual({n for _, n in layout.lines[1][3]}, v.graph.frontier)

    def test_focus_uses_nearest_dependency_or_work_origin(self):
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
        self.assertIn("▷", text)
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
        self.assertIn("‹ 2–3 / 4 ›", self.screen(24, 74))
        self.assertEqual(v.canvas.column_ids, (1, 2))
        layout = v.canvas.layout
        self.assertEqual(layout.pos[4][0], 2)
        self.assertEqual(layout.pos[7][0], 3)
        self.assertEqual(layout.pos[8][0], 3)
        self.assertIn(5, v.canvas.cards)
        self.assertNotIn(8, v.canvas.cards)
        self.assertIn("8 choices", self.screen(28, 140).splitlines()[0])
        v.select(8)
        self.screen()
        positions = v.canvas.layout.pos
        self.assertEqual(positions[4][0], positions[7][0])
        self.assertEqual(positions[8][0], positions[4][0] + 1)
        self.assertEqual(v.context_preview.summary.order, (8, 7))
        v.select(7)
        self.screen()
        self.assertEqual(v.canvas.layout.pos[8][0], 4)
        v.act("link")
        self.assertEqual(v.node, 8)
        v.act("return")
        v.act("link")
        self.assertEqual(v.node, 4)

    def test_shortest_directed_distances_condense_loops_and_ignore_links(self):
        # Two converging paths upstream, two downstream, a loop at the
        # cursor, and an unrelated chain connected only by a reference.
        paths = [[], [1], [2], [1, 3, 5], [4], [5], [6], [7, 4], [8], [], [10]]
        rows = {
            n: {"value": {"depends_on": parents}} for n, parents in enumerate(paths, 1)
        }
        g = Graph(rows)
        self.assertEqual(g.columns_from(4), g.columns_from(5))
        rank = g.columns_from(4)
        self.assertEqual(
            [rank[n] - rank[4] for n in rows], [-1, -2, -1, 0, 0, 1, 2, 1, 2, -2, -1]
        )
        self.assertEqual((rank[10], rank[11]), (0, 1))
        rows[4]["value"]["links"] = [2, 7, 11]
        self.assertEqual(Graph(rows).columns_from(5), rank)
        self.assertEqual(g.frontier, {9, 11})

    def test_relative_navigation_updates_before_paint_and_keeps_work(self):
        b, v = self.board, self.view
        b.record({"decisions": [dict(id=4, revision=1, depends_on=[3, 1])]})
        v.select(4)
        self.screen(28, 110)
        layout = v.canvas.layout
        self.assertEqual(layout.pos[1][0], layout.pos[3][0])
        self.assertEqual(layout.pos[2][0] + 1, layout.pos[3][0])
        self.assertEqual(layout.pos[3][0] + 1, layout.pos[4][0])
        self.assertIs(v.canvas.base.routes, layout.routes)
        self.ui.key(LEFT)
        self.assertIn(v.node, (1, 3))
        self.ui.key(RIGHT)
        self.screen(24, 82)
        self.assertIn(v.node, v.canvas.cards)
        self.assertEqual(self.composer.work, (3,))

    def test_focus_keeps_vertical_order_and_arrows_follow_direct_paths(self):
        # A short input to a join moves into the preceding column. Two
        # endpoints previously traded rows when moving up between them.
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
        for focus in (26, 29):
            layout = base.focused(g, {}, g.anchors.get(focus))
            self.assertLess(layout.pos[29][1], layout.pos[26][1])
            self.assertEqual(layout.move(26, 1, -1), 29)
            self.assertNotEqual(layout.move(29, 1, -1), 26)
        # The card on the same row can belong to a parallel branch.
        self.assertIn(base.move(29, 0, -1), (27, 28))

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
        self.assertEqual(pos[7][0] - pos[note][0], 1)
        self.assertEqual(pos[note][0], pos[1][0])
        self.assertEqual(pos[1][0], pos[4][0])
        v.select(note)
        self.screen()
        pos = v.canvas.layout.pos
        self.assertEqual(pos[7][0] - pos[1][0], 1)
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
        return Graph(b.rows).suggestions.get(source)

    def test_suggestion_is_local_dismissible_and_stale_safe(self):
        b, v = self.board, self.view
        v.select(2)
        original = self.suggest()
        self.assertIn("Suggested link  D04 ↔ D06", self.screen())
        self.assertNotIn(6, v.graph.links(4))
        self.ui.key(ENTER)
        self.ui.key(END)
        self.ui.key(ENTER)
        for h, w in [(32, 140), (16, 80), (12, 50), (24, 82)]:
            self.assertIn("Add link", self.screen(h, w))
        self.assertIn("Shared export policy", self.screen())
        self.ui.key("2")
        self.assertIn("Dismiss suggestion", self.screen())
        self.ui.key(ENTER)
        self.assertNotIn("Suggested link", self.screen())
        self.assertFalse(self.suggest())
        self.assertFalse(self.suggest(6, 4))
        self.assertFalse(Graph(Board(self.bridge.home, b.thread).rows).suggestions)
        b.record(
            {
                "decisions": [
                    dict(
                        id=6,
                        revision=b.rows[6]["revision"],
                        decision="Updated",
                        reason="why",
                        impact="effect",
                    )
                ]
            }
        )
        new = self.suggest()
        self.assertNotEqual(original, new)
        other = Board(self.bridge.home, b.thread)
        other.correct(other.rows[6], "Incoming correction")
        with self.assertRaisesRegex(ValueError, "changed"):
            b.resolve_link(4, new, True)
        self.assertFalse(Graph(b.rows).suggestions)
        self.assertNotIn(6, Graph(b.rows).links(4))
        self.assertFalse(self.bridge.writer)

    def test_accept_suggestion_preserves_context_and_existing_edges(self):
        b = self.board
        b.record({"decisions": [dict(id=4, revision=1, links=[2])]})
        self.assertFalse(self.suggest(4, 2))
        self.assertFalse(self.suggest(2, 4))
        self.assertFalse(self.suggest(4, 3))
        self.assertFalse(self.suggest(3, 4))
        hint = self.suggest()
        self.assertEqual(
            b.record({"decisions": []})["records"][3]["suggest_link"]["id"], 6
        )
        before = Graph(b.rows)
        b.resolve_link(4, hint, True)
        after = Graph(b.rows)
        self.assertEqual(before.frontier, after.frontier)
        self.assertEqual(after.references[4], [2, 6])
        self.assertIn(4, after.links(6))
        self.assertEqual(list(after.affected(6)), [])
        selection, packet, _ = self.composer.context([4], 128000)
        self.assertEqual(selection.order, (4, 3, 1, 2))
        self.assertNotIn("Shared export policy", str(packet))
        self.assertNotIn("D06", str(packet))
        with self.assertRaises(ValueError):
            b.resolve_link(4, hint, True)
        for target in [4, 999, True]:
            with self.assertRaises(ValueError):
                self.suggest(4, target)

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
            self.assertIn("1 keep   1 omit   1 recall", text)
            self.assertNotIn("Private reply", text)
            self.assertEqual(self.view.context_preview.summary.order, (3, 1, 2))
            self.view.select(6)
            text = self.screen()
            self.assertIn("Preview", text)
            self.assertIn("+ D06   − D03 D01 D02", text)
            self.assertIn("Working · D03", text)
            self.view.act("pick")
            self.view.select(3)
            self.assertIn("2 keep   0 omit   2 recall", self.screen())
            self.assertEqual(self.view.context_preview.summary.order, (3, 6, 1, 2))
            self.assertEqual(read.call_count, 1)
            self.assertEqual(c.focus, (3,))
            self.assertEqual(c.work, (3,))
            self.assertEqual(c.turn, "active")
            self.assertIs(sent, c.project("active", 128000, 3))
            c.finish("active", True)
            self.screen()
            self.assertEqual(read.call_count, 2)
        self.assertFalse(self.bridge.writer)
        self.assertEqual(self.board.seq, 6)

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
        self.assertIn("Review · ID only", preview)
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
        self.assertIn(f"{summary.missing} over budget", text)
        self.assertIn("ID only", self.screen(24, 82))
        c.project("test", 128000)
        self.assertNotIn("over budget", self.screen())
        self.assertEqual(len(self.view.context_preview.summary.order), 21)

    def test_widths_and_viewport(self):
        v = self.view
        v.select(3)
        self.screen()
        self.assertTrue({1, 2, 3}.issubset(v.canvas.cards))
        for compact in (True, False):
            v.canvas.compact = compact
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
        self.assertIn("10000–10001 / 10001", display)
        self.assertTrue(display.splitlines()[bar.row].endswith("━━"))
        self.assertEqual(v.node, 10006)
        self.assertEqual(v.canvas.origin[0], bar.limit)
        self.assertLess(len(v.canvas.routes), 12)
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
