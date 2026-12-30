"""Cell geometry and the saved versus prospective context on the live map."""

import re
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / p) for p in ("plugin", "dist/deps")]
from bridge import Bridge
from keys import END, HOME, PGDN, PGUP, UP
from panel import Panel, LEFT, RIGHT, DOWN, ESC, ENTER, cell_width

ANSI = re.compile(r"\x1b\[[\d;]*m")


class WorkspaceLayout(unittest.TestCase):
    def setUp(self):
        home = TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.ui = ui = Panel(Mock(), graph_native=True)
        ui.bridge = bridge = Bridge(Path(home.name), ui)
        bridge.experimental = bridge.native = True
        bridge.select(str(uuid4()))
        ui.command("on")
        self.view, self.board, self.composer = ui.project, ui.board, ui.composer
        self.board.organize = False

    def screen(self, rows, cols):
        lines = self.view.workspace_lines(rows, cols)
        self.assertEqual(len(lines), rows)
        plain = [ANSI.sub("", s) for s in lines]
        for s in plain:
            self.assertEqual(cell_width(s), cols, s)
        return "\n".join(plain)

    def fork(self):
        self.board.record(
            dict(
                decisions=[
                    dict(
                        decision=text,
                        title=title,
                        reason="Why",
                        impact="Result",
                        depends_on=parents,
                        links=[5] if n == 2 else [],
                    )
                    for n, (text, title, parents) in enumerate(
                        [
                            ("Split by participant.", "Validation", []),
                            ("Fit a classifier.", "Model", [1]),
                            ("Report accuracy by subject.", "Metrics", [2]),
                            ("Share validation predictions.", "Export", [2]),
                            ("Use the original labels.", "Labels", []),
                        ],
                        1,
                    )
                ]
            )
        )
        self.composer.use([3, 4])

    def test_saved_fork_and_browsing_use_distinct_contexts(self):
        self.fork()
        v, c = self.view, self.composer
        with patch.object(c, "history", wraps=c.history) as read:
            # The graph gets twelve lines above the prompt at 80 × 24,
            # with the last column reserved against terminal auto-wrap.
            screen = self.screen(12, 79)
            self.assertIn("5 decisions", screen)
            self.assertNotIn("pending", screen)
            self.assertIn("Working · D03 + D04", screen.splitlines()[0])
            self.assertIn("Context   D03 D04 D02 D01", screen)
            self.assertIn("Report accuracy by subject.", screen)
            self.assertIn("Share validation predictions.", screen)
            self.assertEqual(v.node, 3)
            v.key(LEFT)
            preview = self.screen(27, 148)
            self.assertIn("Preview", preview)
            self.assertIn("Working · D03 + D04", preview)
            self.assertRegex(preview, r"Depends on +D01")
            self.assertRegex(preview, r"Feeds +D03 D04")
            self.assertRegex(preview, r"Related +D05")
            self.assertRegex(preview, r"Preview   D02 +− D03 D04")
            self.assertEqual(v.context_preview.summary.order, (2, 1))
            self.assertEqual(c.work, (3, 4))
            self.assertEqual(read.call_count, 1)
        self.assertFalse(self.ui.bridge.writer)

    def test_request_shows_the_origin_of_wording_without_changing_the_edit(self):
        self.fork()
        v, b, c = self.view, self.board, self.composer
        b.change(b.rows[1], aligned=True, processed=True)
        b.change(b.rows[2], key_override=True, processed=True)
        b.correct(b.rows[3], "By subject")
        b.record(
            dict(
                decisions=[
                    dict(id=3, revision=2, decision="Write one row per subject."),
                ]
            )
        )
        b.correct(b.rows[4], "Retain the predictions.")
        b.record(
            dict(
                decisions=[
                    dict(id=4, revision=2, decision="Retain the predictions."),
                ]
            )
        )
        sequence = b.seq
        self.screen(12, 79)
        self.ui.command("D03+D04")
        v.act("details")
        for width in (79, 119, 179):
            frame = self.screen(24, width)
            self.assertIn("D01 · You agreed", frame)
            self.assertIn("D02  Fit a classifier.", frame)
            self.assertIn("D03 · Main reworded", frame)
            self.assertIn("D04 · Edit as sent", frame)
            self.assertNotIn("By subject", frame)
            self.assertNotIn("D02 · You agreed", frame)
        v.mouse(0, *self.point("↳ D01", 24, 179), False)
        self.assertIn("Enter Edit D01", self.screen(24, 179))
        self.ui.key(ENTER)
        self.assertEqual(self.ui.target, 1)
        self.assertEqual(self.ui.text, "")
        self.ui.key(ESC)
        self.assertEqual(c.work, (3, 4))
        self.assertEqual(b.seq, sequence)
        self.assertFalse(self.ui.bridge.writer)

    def test_request_labels_picks_mixed_edits_and_saved_trials_in_place(self):
        self.fork()
        b = self.board
        for n, source in [
            (3, "picked_suggestion"),
            (4, "edited_suggestion"),
            (5, "saved_trial"),
        ]:
            text = f"Choice {n}"
            b.correct(b.rows[n], text, edit_source=source)
            b.record(dict(decisions=[dict(id=n, revision=2, decision=text)]))
        self.screen(12, 79)
        self.ui.command("D03+D04+D05")
        self.view.act("details")
        for width in (79, 119, 179):
            frame = self.screen(28, width)
            for label in (
                "D03 · You picked",
                "D04 · Edited suggestion",
                "D05 · Saved alternative",
            ):
                self.assertIn(label, frame)
            self.assertNotIn("You agreed", frame)
        self.assertFalse(self.ui.bridge.writer)

    def test_empty_or_pending_request_rows_never_borrow_agreement(self):
        self.fork()
        v, b, c = self.view, self.board, self.composer
        b.change(b.rows[1], aligned=True, processed=True)
        b.correct(b.rows[2], "Use a different model.")
        v.sync()
        v.act("details")
        self.assertIn("D02 · Edit pending", self.screen(18, 137))
        packet = c.project("working", 128000)["context"]
        self.assertTrue(any(item.get("aligned") for item in packet["choices"]))
        self.assertIn("D01 · You agreed", self.screen(18, 137))
        b.change(b.rows[1], needs_review=True)
        c.project("working", 128000)
        frame = self.screen(18, 137)
        self.assertIn("D01  Review", frame)
        self.assertNotIn("You agreed", frame)
        self.assertNotIn("Split by participant.", frame)

    def test_clear_and_undo_cover_a_project_release_before_the_first_card(self):
        b, c = self.board, self.composer

        def withdraw(ref):
            text = "Apply a cutoff."
            drop = "Drop the cutoff."
            b.record(
                dict(decisions=[], intents=[dict(quote=text, project=True)]),
                turn=f"start-{ref}",
                texts=(text,),
            )
            b.record(
                dict(
                    decisions=[],
                    intents=[dict(id=ref, revision=1, retire=True, release_quote=drop)],
                ),
                turn=f"drop-{ref}",
                texts=(drop,),
            )

        withdraw(1)
        initial = c.project_only(128000)
        self.assertEqual(initial["released_intent"]["id"], "I01")
        self.view.ask_clear()
        self.assertIn(
            "Clear project requirements and withdrawal notices",
            "".join(self.view.render(25, 148)),
        )
        self.view.key("y")
        self.assertFalse(c.project_only(128000))
        with self.assertRaisesRegex(ValueError, "Nothing to clear"):
            self.view.ask_clear()
        self.view.undo()
        self.assertEqual(c.project_only(128000), initial)
        self.view.ask_clear()
        self.view.key("y")
        self.assertEqual(self.ui.message, "Map cleared")
        self.assertTrue(b.can_undo_clear)
        withdraw(2)
        self.assertFalse(b.can_undo_clear)
        self.ui.message = ""
        self.ui.focus = True
        self.assertNotIn("Restore", self.screen(4, 79))
        self.assertNotIn("Restore", "".join(self.view.render(25, 148)))
        self.ui.key(ENTER)
        self.assertFalse(self.ui.focus)
        with self.assertRaisesRegex(ValueError, "freshly cleared"):
            self.view.undo()
        self.assertEqual(c.project_only(128000)["released_intent"]["id"], "I02")

    def test_change_to_requirements_while_clear_is_open_preserves_the_new_state(self):
        self.fork()
        self.view.ask_clear()
        text = "Keep the originals."
        self.board.record(
            dict(decisions=[], intents=[dict(quote=text, project=True)]),
            turn="update",
            texts=(text,),
        )
        with self.assertRaisesRegex(ValueError, "changed"):
            self.view.key("y")
        self.assertEqual(self.board.intents[1]["quote"], text)
        self.assertEqual(len(self.board.rows), 5)

    def test_split_rules_change_the_preview_with_no_extra_graph_rows(self):
        self.fork()
        v, c, board = self.view, self.composer, self.board
        old, new = "Use per-subject scores.", "Use per-window scores."
        original = self.screen(25, 148)
        board.record(
            dict(decisions=[], intents=[dict(quote=old, nodes=[3, 4])]),
            turn="start",
            texts=(old,),
        )
        self.assertIn("D03+D04  " + old, self.screen(25, 148))
        board.record(
            dict(decisions=[], intents=[dict(id=1, revision=1, quote=new, nodes=[3])]),
            turn="next",
            texts=(new,),
        )
        both = self.screen(25, 148)
        self.assertIn("D03  " + new, both)
        self.assertIn("D04  " + old, both)
        self.assertIn(old, both)
        self.assertIn(new, both)
        self.assertEqual(original.count("╭"), both.count("╭"))
        self.assertIn("I01→D04", self.screen(12, 79))
        v.select(4)
        other = self.screen(25, 148)
        self.assertIn(old, other)
        self.assertNotIn(new, other)
        self.assertEqual(c.work, (3, 4))

    def test_withdrawal_in_context_does_not_display_an_old_rule_on_that_path(self):
        self.fork()
        board = self.board
        old = "Use per-subject scores."
        drop = "Drop the metric rule on the report."
        board.record(
            dict(decisions=[], intents=[dict(quote=old, nodes=[3, 4])]),
            turn="start",
            texts=(old,),
        )
        board.record(
            dict(
                decisions=[],
                intents=[
                    dict(id=1, revision=1, retire=True, release_quote=drop, nodes=[3])
                ],
            ),
            turn="release",
            texts=(drop,),
        )
        joined = self.screen(25, 148)
        self.assertIn("Withdrawn  I01 · D03", joined)
        self.assertIn("D04  " + old, joined)
        self.assertNotIn(drop, joined)
        seq = board.seq
        self.ui.command("")
        self.view.act("details")
        for width in (79, 119, 179):
            frame = self.screen(32, width)
            self.assertIn("User rule  I01 · D04", frame)
            self.assertIn("Withdrawn  I01 · D03", frame)
            self.assertEqual(frame.count(old), 1)
            self.assertEqual(frame.count(drop), 1)
            self.assertLess(frame.index(old), frame.index(drop))
        self.ui.key(ESC)
        self.view.select(3)
        report = self.screen(25, 148)
        self.assertIn("Withdrawn  I01 · D03", report)
        self.assertNotIn(old, report)
        self.view.act("details")
        detail = self.screen(26, 148)
        self.assertIn(drop, detail)
        self.assertNotIn(old, detail)
        self.ui.key(ESC)
        self.view.select(4)
        self.assertNotIn("Withdrawn", self.screen(25, 148))
        self.view.act("details")
        other = self.screen(26, 148)
        self.assertNotIn(drop, other)
        self.assertIn(old, other)
        self.ui.key(ESC)
        self.assertEqual(self.composer.work, (3, 4))
        self.assertEqual(board.seq, seq)
        self.assertFalse(self.composer.native_pages or self.composer.input_pages)
        self.assertFalse(self.ui.bridge.writer)

    def test_details_keep_each_withdrawal_with_its_scope_and_follow_rewinds(self):
        self.fork()
        b, v = self.board, self.view
        original = "Include a score for each subject."
        project = "Round percentages."
        b.record(
            dict(
                decisions=[],
                intents=[
                    dict(quote=original, nodes=[3, 4]),
                    dict(quote=project, project=True),
                ],
            ),
            turn="start",
            texts=(original, project),
        )
        first = "Drop the breakdown for the export."
        second = "Stop rounding.\nKeep\tthe precision.\x1b[2J\u202e"
        for n, text in enumerate([first, second], 1):
            release = dict(id=n, revision=1, retire=True, release_quote=text)
            if n == 1:
                release["nodes"] = [4]
            b.record(
                dict(decisions=[], intents=[release]), turn=f"drop{n}", texts=(text,)
            )
        self.ui.command("")
        self.assertNotIn(first, self.screen(30, 148))
        v.act("details")
        frame = self.screen(30, 148)
        self.assertIn("User rule  I01 · D03", frame)
        self.assertIn("Withdrawn  I02 · Project", frame)
        self.assertIn("Withdrawn  I01 · D04", frame)
        self.assertNotIn(project, frame)
        self.assertLess(frame.index(original), frame.index("Stop rounding."))
        self.assertLess(frame.index("Stop rounding."), frame.index(first))
        self.assertNotIn("\x1b", frame)
        self.assertNotIn("\u202e", frame)
        self.assertRegex(frame, "Keep +the precision")
        b.revert_turns({"drop2"})
        reverted = self.screen(30, 148)
        self.assertNotIn("Stop rounding.", reverted)
        self.assertIn(project, reverted)
        self.assertIn(first, reverted)
        b.record(
            dict(decisions=[], intents=[dict(quote=original, nodes=[4])]),
            turn="again",
            texts=(original,),
        )
        restored = self.screen(30, 148)
        self.assertNotIn("Withdrawn", restored)
        self.assertNotIn(first, restored)
        self.assertIn("I03 · D04", restored)
        self.assertEqual(self.composer.work, (3, 4))
        self.assertFalse(self.ui.bridge.writer)

    def test_rule_counts_separate_hidden_text_from_off_request_pages(self):
        self.fork()
        texts = tuple(f"Use row {n}." + "字" * 135 for n in range(8))
        self.board.record(
            dict(decisions=[], intents=[dict(quote=t, project=True) for t in texts]),
            turn="seed",
            texts=texts,
        )
        self.composer.last_window = 32000
        compact = self.screen(12, 79)
        self.assertIn("Rules 1/8", compact)
        self.assertIn("I01→All", compact)
        full = self.screen(25, 148)
        self.assertIn("1/8 in context", full)
        self.assertIn("1 shown · 7 more on request", full)
        self.assertNotIn("Use row 1.", full)
        self.assertNotIn("intent_cursor", full)
        self.ui.command("")
        self.view.act("details")
        detail = self.screen(42, 148)
        self.assertIn("User rule  I01 · Project", detail)
        self.assertIn("7 more user rules on request", detail)
        self.assertEqual(detail.count("Use row "), 1)
        self.assertNotIn("Use row 1.", detail)
        self.ui.key(ESC)
        self.assertFalse(self.composer.native_pages or self.composer.input_pages)
        self.composer.last_window = 8192
        self.assertIn("Rules 0/8", self.screen(12, 79))
        self.assertNotIn("I01→All", self.screen(12, 79))
        self.view.act("details")
        detail = self.screen(42, 148)
        self.assertIn("8 more user rules on request", detail)
        self.assertNotIn("Use row ", detail)
        self.ui.key(ESC)
        request = self.composer.project("turn", 8192)["context"]
        self.assertEqual(request["omitted_intent_count"], 8)
        self.assertIn("intent_cursor", request)
        self.assertNotIn("user_intent", request)

    def test_review_footer_leaves_the_context_column_its_full_height(self):
        self.fork()
        b = self.board
        self.ui.bridge.native = False
        self.composer.use([3])
        quotes = [f"Report metric {n}." for n in range(4)]
        b.record(
            dict(decisions=[], intents=[dict(quote=q, nodes=[3]) for q in quotes]),
            turn="rules",
            texts=tuple(quotes),
        )
        b.correct(b.rows[1], "Use household splits.")
        b.record(
            dict(
                decisions=[
                    dict(id=1, revision=2, decision="Use household splits."),
                    *(dict(id=n, revision=2, review="keep") for n in (2, 3, 4)),
                ]
            )
        )
        self.view.select(1)
        self.assertIn("Review   3 kept", self.screen(18, 147))
        frame = self.view.canvas
        before = frame.viewport, frame.bands
        self.view.select(3)
        screen = self.screen(18, 147)
        self.assertEqual((frame.viewport, frame.bands), before)
        for quote in quotes:
            self.assertIn("D03  " + quote, screen)

    def test_review_and_offscreen_links(self):
        self.fork()
        self.board.correct(self.board.rows[1], "Use a new validation split.")
        self.view.select(2)
        text = self.screen(18, 80)
        self.assertIn("3 to review", text)
        self.assertIn("Review from D01", text)
        self.assertIn("Related D05", text)
        self.view.select(1)
        self.assertIn("Review   3 pending", self.screen(18, 80))

    def test_pending_note_opens_the_source_without_committing_its_preview(self):
        self.fork()
        b, ui, v = self.board, self.ui, self.view
        note = v.parts.add(3, b.rows[3], "Check coverage by age")
        b.correct(b.rows[1], "Keep households in a single fold")
        v.select(note)
        ui.focus = True
        for height, columns in [(12, 65), (18, 82), (27, 156)]:
            frame = self.screen(height, columns)
            self.assertIn("Review from D01", frame)
            self.assertNotIn("review_cursor", frame)
        before = (v.node, v.prompt_selection(), self.composer.work, b.seq)
        ui.key(ENTER)
        self.assertEqual(v.menu.picker.rows[1][1], "Review from D01")
        ui.key(DOWN)
        ui.key(ENTER)
        self.assertEqual(ui.dialog.number, 1)
        self.assertEqual({r["id"] for r in ui.dialog.pending(ui)}, {1, 2, 3, 4})
        ui.key(ESC)
        self.assertTrue(ui.focus)
        self.assertEqual(
            before, (v.node, v.prompt_selection(), self.composer.work, b.seq)
        )
        self.assertFalse(self.composer.native_pages or self.composer.input_pages)
        self.assertFalse(ui.bridge.writer)

    def choose_action(self, prefix):
        menu = self.view.menu
        for i, (_, name, _) in enumerate(menu.picker.rows):
            if name.startswith(prefix):
                menu.picker.index = i
                self.ui.key(ENTER)
                return
        self.fail(f"Missing {prefix}")

    def point(self, title, rows=18, cols=125):
        for y, line in enumerate(self.screen(rows, cols).splitlines()):
            if title in line:
                return cell_width(line[: line.index(title)]), y
        self.fail(f"Missing {title}")

    def test_click_through_connections_and_submenus_without_changing_work(self):
        self.fork()
        ui, v = self.ui, self.view
        ui.focus = True
        v.select(2)
        v.mouse(0, *self.point("Enter Connections"), False)
        ui.key(RIGHT)
        self.assertIn("› D03", self.screen(18, 125))
        x, y = self.point("More actions")
        v.mouse(0, x, y, False)
        # A repeat before the new frame must not act on the submenu.
        v.mouse(0, x, y, False)
        self.assertIn("‹ More actions", self.screen(18, 125))
        v.mouse(0, *self.point("‹ More"), False)
        v.mouse(0, *self.point("Explore project", 14, 55), False)
        v.mouse(0, *self.point("Esc Back", 14, 55), False)
        v.mouse(0, *self.point("Esc Map", 12, 79), False)
        self.assertFalse(v.modal)
        v.mouse(0, *self.point("Esc Chat"), False)
        self.assertFalse(ui.focus)
        self.assertEqual(v.prompt_selection(), (2,))
        self.assertEqual(self.composer.work, (3, 4))
        self.assertFalse(ui.bridge.writer)

    def test_numbered_action_click_never_confirms_an_edit_or_acceptance(self):
        self.fork()
        ui, v, b = self.ui, self.view, self.board
        ui.focus = True
        v.select(2)
        ui.key(ENTER)
        seq = b.seq
        x, y = self.point("Accept locally", 12, 79)
        for button, released in ((35, False), (0, True), (2, False)):
            v.mouse(button, x, y, released)
            self.assertEqual(v.menu.picker.index, 0)
        for _ in range(2):
            v.mouse(0, *self.point("Accept locally", 12, 79), False)
            v.mouse(0, *self.point("Enter Confirm", 12, 79), False)
            self.assertEqual(b.seq, seq)
        ui.key(RIGHT)
        self.assertIn("Enter Open", self.screen(12, 79))
        ui.key(LEFT)
        self.assertIn("Enter Confirm", self.screen(12, 79))
        ui.key(UP)
        ui.key(DOWN)
        v.mouse(0, *self.point("Enter Select", 12, 79), False)
        self.assertIn("Enter Confirm", self.screen(12, 79))
        self.assertEqual(b.seq, seq)
        v.mouse(0, *self.point("Edit decision", 12, 79), False)
        self.assertEqual(ui.editing["id"], 2)
        ui.key(ESC)
        ui.key(ENTER)
        v.mouse(0, *self.point("Accept locally"), False)
        ui.key(ENTER)
        self.assertTrue(b.rows[2]["processed"])
        self.assertFalse(ui.bridge.writer)

    def test_details_reader_and_timeline_offer_only_their_navigation_controls(self):
        self.fork()
        ui, v = self.ui, self.view
        ui.focus = True
        v.select(2)
        v.act("details")
        v.mouse(0, *self.point("Enter Actions"), False)
        self.assertTrue(v.menu)
        ui.key(ESC)
        x, y = self.point("Esc Back")
        ui.key(ESC)
        v.mouse(0, x, y, False)
        self.assertTrue(ui.focus)
        self.assertFalse(v.modal)
        for action, hint in (
            ("details", "Esc Back"),
            ("read", "Esc Back"),
            ("timeline", "Esc Map"),
        ):
            v.act(action)
            text = [ANSI.sub("", row) for row in v.render(26, 119)]
            self.assertIn(hint, text[-1])
            v.mouse(0, text[-1].index(hint), len(text) - 1, False)
            self.assertFalse(v.modal)
            self.assertTrue(ui.focus)
        self.assertEqual(v.prompt_selection(), (2,))
        self.assertEqual(self.composer.work, (3, 4))

    def test_reader_keeps_back_on_the_visible_row_after_a_resize(self):
        self.fork()
        ui, v = self.ui, self.view
        ui.focus = True
        v.select(2)
        for h, w in ((3, 11), (3, 79), (6, 17)):
            v.act("read")
            rows = [ANSI.sub("", line) for line in v.render(h, w)]
            self.assertIn("D01", rows[1 if h == 3 else 2])
            v.mouse(0, rows[-1].index("Esc Back"), h - 1, False)
            self.assertFalse(v.reading)
            self.assertTrue(ui.focus)
            self.assertEqual(v.prompt_selection(), (2,))

    def test_full_provenance_remains_in_details_and_link_actions(self):
        self.fork()
        ui, v, b = self.ui, self.view, self.board
        b.record(
            dict(
                decisions=[
                    dict(
                        decision="Compare branches",
                        reason="Why",
                        impact="Effect",
                        depends_on=[3],
                        links=[3, 4, 5],
                    )
                ]
            ),
            origins=(3, 4),
        )
        ui.focus = True
        v.select(6)
        text = self.screen(29, 154)
        self.assertRegex(text, r"Depends on +D03")
        self.assertRegex(text, r"Derived from +D04")
        self.assertRegex(text, r"Related +D05")
        self.assertNotIn("↗", text)
        ui.key(ENTER)
        self.assertEqual(v.neighbors.count, {-1: 2, 1: 1})
        self.choose_action("More actions")
        self.assertEqual(
            [
                name
                for _, name, _ in v.menu.picker.rows
                if name.startswith("Remove link")
            ],
            ["Remove link to D03", "Remove link to D04", "Remove link to D05"],
        )
        ui.key(ESC)
        ui.key(ESC)
        v.act("details")
        full = self.screen(28, 155)
        self.assertRegex(full, r"Derived from +D03 +D04")
        self.assertRegex(full, r"Related +D03 +D04 +D05")
        ui.key(ESC)
        for node, label in ((3, "Downstream"), (4, "Derived"), (5, "Related")):
            v.select(node)
            ui.key(ENTER)
            self.assertEqual(
                [
                    kind
                    for side in v.neighbors.lanes.values()
                    for kind, _, ids in side
                    if 6 in ids
                ],
                [label],
            )
            ui.key(ESC)
        self.assertEqual(v.graph.parents[6], [3])
        self.assertEqual(self.composer.work, (3, 4))

    def test_unfinished_and_reverted_answers_are_only_in_history_and_details(self):
        ui, v, b, c = self.ui, self.view, self.board, self.composer
        self.fork()
        ui.focus = True
        question = "How many folds?"
        for state in ("interrupted", "failed", "reverted", "unverified"):
            with self.subTest(state=state):
                answer = f"Old count for {state}"
                node = c.parts.add(
                    2,
                    b.rows[2],
                    question,
                    "sent",
                    sources={2: c.decision_index().answer_versions[2]},
                )
                c.parts.finish(node, state, answer)
                v.sync()
                v.select(node)
                self.assertEqual(v.canvas.body(v, node), question)
                v.key(ENTER)
                text = self.screen(20, 148)
                self.assertIn(question, text)
                self.assertIn(state.capitalize(), text)
                self.assertNotIn(answer, text)
                v.key(ESC)
                v.act("details")
                info = self.screen(25, 148)
                heading = "Local reply" if state == "unverified" else "Earlier answer"
                self.assertLess(info.index(heading), info.index(answer))
                self.assertIn(state.capitalize(), info)
                v.key(ESC)
                history = " ".join(v.reading_lines(120))
                self.assertIn(state.capitalize() + " · Earlier answer", history)
                self.assertIn(answer, history)

    def test_questions_waiting_for_a_reply_and_older_unverified_answers(self):
        ui, v, b, c = self.ui, self.view, self.board, self.composer
        self.fork()
        ui.focus = True
        node = c.parts.add(2, b.rows[2], "Which split?", "sent")
        for label, answer in (
            ("Awaiting answer", None),
            ("No answer", ""),
            ("Unverified", "By group"),
        ):
            if answer is not None:
                c.parts.finish(node, "done", answer)
            v.sync()
            v.select(node)
            v.key(ENTER)
            text = self.screen(20, 148)
            self.assertIn("Which split?", text)
            self.assertIn(label, text)
            if answer:
                self.assertIn(answer, text)
            v.key(ESC)

    def test_reask_names_extra_inputs_before_sending_and_keeps_preview_on_cancel(self):
        self.fork()
        ui, v, b, c = self.ui, self.view, self.board, self.composer
        index = c.decision_index()
        part = c.parts.add(2, b.rows[2], "Fold summary")
        node = c.parts.add(
            part,
            b.rows[2],
            "How should I label this fold?",
            "sent",
            sources={2: index.answer_versions[2], 5: index.path_versions[5]},
        )
        c.parts.finish(node, "done", "Use the old labels", turn="first")
        ui.focus = True
        v.sync()
        v.select(node)
        ui.key(ENTER)
        self.assertNotIn("Ask again", self.screen(12, 79))
        ui.key(ESC)

        def revise(revision, text):
            b.record(
                dict(
                    decisions=[
                        dict(
                            id=5,
                            revision=revision,
                            decision=text,
                            reason="Privacy",
                            impact="Anonymize the key",
                        )
                    ]
                )
            )

        revise(1, "Use subject IDs.")
        v.sync()
        v.picks[3] = None
        ui.key(ENTER)
        self.assertNotIn("Ask again", self.screen(12, 79))
        ui.key(ESC)
        v.picks.clear()
        ui.key(ENTER)
        self.assertIn("Ask again", self.screen(12, 79))
        option = next(
            i for i, row in enumerate(v.menu.picker.rows) if row[1] == "Ask again"
        )
        ui.key(option)
        self.assertTrue(v.fits_workspace(12, 79, fullscreen=False))
        self.assertFalse(v.fits_workspace(12, 79, fullscreen=True))
        for height, width in ((12, 79), (7, 32), (22, 155)):
            text = self.screen(height, width)
            self.assertIn("Ask again", text)
            self.assertIn("From      C01", text)
            self.assertIn("Also use  D05", text)
            self.assertIn("Changed   D05", text)
            if height >= 12:
                self.assertIn("Use subject IDs.", text)
            self.assertNotIn("Use the old labels", text)
            self.assertIn("Esc Cancel", text)
        ui.key(ESC)
        self.assertIsNone(ui.dialog)
        self.assertEqual(v.prompt_selection(), (node,))
        self.assertFalse(ui.bridge.writer)
        self.assertEqual(c.work, (3, 4))
        ui.key(ENTER)
        ui.key(str(option + 1))
        self.assertIsNotNone(ui.dialog)
        revise(2, "Use visit IDs.")
        with patch.object(ui.bridge, "writer") as writer:
            writer.is_closing.return_value = False
            ui.key(ENTER)
            writer.write.assert_not_called()
        self.assertIn("Inputs changed", self.screen(12, 79))
        ui.key(ESC)
        self.assertFalse(c.parts.earlier_answers(node))

    def test_long_reask_shows_every_input_in_the_scrollable_page(self):
        self.fork()
        ui, v, b, c = self.ui, self.view, self.board, self.composer
        n = c.parts.add(
            1,
            b.rows[1],
            "Which session? " * 72,
            "sent",
            sources={1: c.decision_index().answer_versions[1]},
        )
        c.parts.finish(n, "done", "Session A", turn="earlier")
        quote = "Keep sessions together."
        b.record(
            dict(decisions=[], intents=[dict(quote=quote, nodes=[1])]),
            texts=(quote,),
            turn="new",
        )
        ui.focus = True
        v.sync()
        v.select(n)
        ui.key(ENTER)
        ui.key(
            next(i for i, row in enumerate(v.menu.picker.rows) if row[1] == "Ask again")
        )
        self.assertFalse(v.fits_workspace(12, 79, fullscreen=False))
        self.assertIn("Changed   D01", self.screen(12, 79))
        ui.key(END)
        self.assertIn("Update C01 only", self.screen(12, 79))
        ui.key(ESC)
        self.assertFalse(ui.bridge.writer)

    def test_open_inspector_follows_a_rewind_without_rereading_every_frame(self):
        self.fork()
        ui, v, b, c = self.ui, self.view, self.board, self.composer
        p = c.parts
        versions = {1: c.decision_index().answer_versions[1]}
        n = p.add(1, b.rows[1], "Which fold?", "sent", sources=versions)
        p.finish(n, "done", "Old count", turn="first")
        p.finish(
            n, "done", "Latest count", previous="first", turn="second", sources=versions
        )
        ui.focus = True
        b.refresh()
        v.sync()
        v.select(n)
        v.act("details")
        with patch.object(p, "earlier_answers", wraps=p.earlier_answers) as read:
            for _ in range(3):
                self.assertIn("Old count", self.screen(28, 148))
            self.assertEqual(read.call_count, 1)
            b.revert_turns({"first"})
            b.refresh()
            p.refresh(if_changed=True)
            for _ in range(3):
                screen = self.screen(28, 148)
                self.assertIn("Latest count", screen)
                self.assertNotIn("Old count", screen)
            self.assertEqual(read.call_count, 2)

    def test_open_discussion_updates_after_a_rule_changes_on_another_path(self):
        ui, v, b, c = self.ui, self.view, self.board, self.composer
        b.record(
            dict(
                decisions=[
                    dict(decision=text, reason="Independent runs", impact="New table")
                    for text in ("Report accuracy by fold.", "Split by recording.")
                ]
            )
        )
        index = c.decision_index()
        question = "What does a row represent?"
        answer = "One row per recording."
        node = c.parts.add(
            1,
            b.rows[1],
            question,
            "sent",
            sources={1: index.answer_versions[1], 2: index.path_versions[2]},
        )
        c.parts.finish(node, "done", answer)
        c.use([node])
        ui.focus = True
        v.sync()
        v.select(node)
        self.assertIn(answer, self.screen(12, 79))
        layout = v.canvas.layout
        v.key(ENTER)
        for height, width in ((12, 79), (25, 125)):
            text = self.screen(height, width)
            self.assertIn(question, text)
            self.assertIn(answer, text)
            self.assertNotIn("Outdated", text)
        seq = b.seq
        quote = "Keep a session in a single fold."
        b.record(
            dict(decisions=[], intents=[dict(quote=quote, nodes=[2])]),
            texts=(quote,),
            turn="edit",
        )
        self.assertEqual(b.seq, seq)
        notice = "Outdated · D02 context changed"
        for height, width in ((12, 79), (25, 125)):
            text = self.screen(height, width)
            self.assertIn(question, text)
            self.assertIn(notice, text)
            self.assertNotIn(answer, text)
        for height, width in ((6, 25), (9, 48), (12, 65)):
            compact = self.screen(height, width)
            self.assertIn("Outdated · D02", compact)
            self.assertNotIn(answer, compact)
        v.key(ESC)
        text = self.screen(12, 79)
        self.assertIn(notice, text)
        self.assertNotIn(answer, text)
        self.assertIs(layout, v.canvas.layout)
        self.assertNotIn(answer, str(v.context_preview.summary))
        v.canvas.overview = True
        hover = str(v.context_preview.inspect_node(v, 12, 48))
        self.assertIn("Outdated", hover)
        self.assertNotIn(answer, hover)
        narrow = self.screen(12, 80)
        self.assertIn("Outdated · D02", narrow)
        self.assertIn(question, narrow)
        self.assertRegex(narrow, r"Attached to +D01")
        self.assertNotIn("Standalone decision", narrow)
        self.assertNotIn(answer, narrow)
        v.select(1)
        v.canvas.hover = node
        for width in (21, 26, 48):
            tip = "\n".join(v.context_preview.inspect_node(v, 9, width))
            self.assertIn("Hover", tip)
            self.assertIn("Outdated · D02", tip)
            self.assertNotIn(answer, tip)
        v.canvas.hover = None
        v.select(node)
        v.act("details")
        detail = self.screen(25, 125)
        self.assertIn(notice, detail)
        self.assertLess(detail.index("Earlier answer"), detail.index(answer))
        self.assertNotIn(quote, detail)
        self.assertEqual(c.work, (node,))
        self.assertEqual(b.rows[2]["revision"], 1)
        self.assertFalse(ui.review_count)
        lines = " ".join(v.reading_lines(120))
        self.assertIn(notice, lines)
        self.assertLess(lines.index("Earlier answer"), lines.index(answer))

    def test_zoom_shows_the_actual_parents_of_nested_and_shared_material(self):
        self.fork()
        self.ui.focus = True
        b, v, parts = self.board, self.view, self.composer.parts
        note = parts.add(2, b.rows[2], "First note")
        shared = parts.add(note, b.rows[2], "Shared note", also=[(3, b.rows[3])])
        v.sync()
        v.select(shared)
        v.canvas.overview = True
        text = self.screen(12, 80)
        self.assertRegex(text, r"Attached to +C01 D03")
        self.assertNotIn("Depends on", text)
        before = self.composer.work
        for y, line in enumerate(text.splitlines()):
            if "Attached to" in line:
                v.mouse(0, line.index("C01"), y, False)
                break
        self.assertEqual(v.node, note)
        self.assertEqual(self.composer.work, before)
        self.assertRegex(self.screen(12, 80), r"Attached to +D02")

    def test_shared_notes_keep_insertion_order_before_and_after_redraw(self):
        self.fork()
        ui, v, b = self.ui, self.view, self.board
        ui.focus = True
        v.select(2)
        ui.key(ENTER)
        shared = ui.parts.add(2, b.rows[2], "Compare outcomes", also=[(3, b.rows[3])])
        self.screen(20, 124)
        self.assertFalse(v.menu)
        ui.key(ENTER)
        self.assertIn("Attached", self.screen(20, 124))
        self.assertEqual(v.neighbors.lanes[1][-1][2], (shared,))
        ui.key(ESC)
        child = ui.parts.add(shared, b.rows[2], "Second value")
        v.select(shared)
        ui.key(ENTER)
        self.assertEqual(v.neighbors.lanes[-1][0][2], (2, 3))
        self.assertEqual(v.neighbors.lanes[1][0][2], (child,))
        v.open_neighbor(3)
        self.assertEqual(v.node, 3)
        self.assertIn("Attached", self.screen(20, 124))
        ui.key(ESC)
        other = ui.parts.add(3, b.rows[3], "Direct note")
        for i in range(12):
            ui.parts.add(5, b.rows[5], f"Unrelated note {i}")
        ui.key(ENTER)
        self.assertEqual(v.neighbors.lanes[1][-1][2], (shared, other))
        ui.key(ESC)
        self.screen(20, 124)

        class Indexed(dict):
            def items(self):
                raise AssertionError("Scanning every note on a drawn map")

        with patch.object(ui.parts, "items", Indexed(ui.parts.items)):
            ui.key(ENTER)
            self.assertEqual(v.neighbors.lanes[1][-1][2], (shared, other))
            v.open_neighbor(shared)
            self.assertEqual(v.neighbors.lanes[1][0][2], (child,))

    def test_menu_uses_the_visible_row_after_paging_and_rejects_stale_clicks(self):
        self.board.record(
            dict(
                decisions=[
                    dict(
                        decision=f"Input {i}",
                        reason="Why",
                        impact="Result",
                        depends_on=[i - 1] if i > 1 else [],
                    )
                    for i in range(1, 16)
                ]
            )
        )
        ui, v = self.ui, self.view
        ui.focus = True
        v.select(15)
        ui.key(ENTER)
        self.choose_action("Edit an input")
        ui.key(END)
        x, y = self.point("D03  Input 3", 12, 79)
        v.mouse(0, x, y, False)
        self.assertEqual(ui.editing["id"], 3)
        ui.key(ESC)
        ui.key(ENTER)
        x, y = self.point("Edit decision")
        self.board.change(self.board.rows[15], key_override=True)
        v.mouse(0, x, y, False)
        self.assertFalse(ui.editing)
        self.assertFalse(v.menu)
        self.assertIn("changed", ui.message)

    def test_nine_input_shortcuts_give_way_to_id_search_at_ten(self):
        b, v, ui = self.board, self.view, self.ui
        b.record(
            dict(
                decisions=[
                    dict(
                        decision=f"Stage {n}",
                        reason="Why",
                        impact="Result",
                        depends_on=[n - 1] if n > 1 else [],
                    )
                    for n in range(1, 12)
                ]
            )
        )
        ui.command("D10")
        ui.key(ENTER)
        self.choose_action("Edit an input")
        self.assertIn("9. D09", self.screen(18, 66))
        ui.key("9")
        self.assertEqual(ui.target, 9)
        ui.key(ESC)
        v.select(11)
        ui.key(ENTER)
        self.choose_action("Edit an input")
        ui.key("1")
        self.assertFalse(ui.editing)
        self.assertEqual(v.menu.picker.rows.nodes, [1, 10])
        ui.key("0")
        self.assertIn("› D10", self.screen(9, 66))
        ui.key(ENTER)
        self.assertEqual((ui.target, ui.edit_tip), (10, 11))

    def test_filter_only_editable_inputs_and_keep_selected_results(self):
        b, v, ui = self.board, self.view, self.ui
        b.record(
            dict(
                decisions=[
                    dict(
                        decision=(
                            "Make D05 the final stage."
                            if n == 7
                            else f"Use fixed labels for step {n}."
                            if n in (2, 11, 18)
                            else f"Step {n}"
                        ),
                        title="\u89c4\u5219" if n in (2, 18) else f"Card {n}",
                        key=n == 1,
                        reason="Why",
                        impact="Result",
                        depends_on=[n - 1] if 1 < n < 17 else [15] if n == 17 else [],
                        links=[18] if n == 16 else [],
                    )
                    for n in range(1, 19)
                ]
            )
        )
        ui.command("D16+D17")
        initial = v.prompt_selection(), self.composer.work, b.seq

        def inputs():
            ui.key(ENTER)
            self.choose_action("Edit a shared input")
            self.assertIn("Type an ID", self.screen(12, 79))
            self.assertEqual(v.menu.picker.rows.nodes[:2], [15, 1])

        inputs()
        for key in "d05":
            ui.key(key)
        self.assertEqual(v.menu.picker.rows.nodes, [5])
        self.assertNotIn("text", v.menu.picker.__dict__)
        ui.key("7")
        for key in (ENTER, DOWN, UP, HOME, END):
            ui.key(key)
            self.assertIn("No matching inputs", self.screen(10, 79))
            self.assertFalse(ui.editing)
        ui.key("\x7f")
        ui.key(ENTER)
        self.assertEqual((ui.target, ui.edit_tip, ui.edit_also), (5, 16, (17,)))
        ui.key(ESC)
        inputs()
        ui.key("FiXed LAB")
        self.assertEqual(v.menu.picker.rows.nodes, [11, 2])
        ui.key("\x15")
        ui.key("\u89c4\u5219")
        self.assertEqual(v.menu.picker.rows.nodes, [2])
        for h, w in ((6, 22), (12, 79), (8, 32), (22, 134)):
            self.assertIn("D02", self.screen(h, w))
        v.mouse(0, *self.point("D02  "), False)
        self.assertEqual((ui.target, ui.edit_tip, ui.edit_also), (2, 16, (17,)))
        ui.key(ESC)
        inputs()
        for key in "12":
            ui.key(key)
        self.assertEqual(v.menu.picker.rows.nodes, [12])
        ui.key(ESC)
        self.choose_action("Edit a shared input")
        self.assertEqual(len(v.menu.picker.rows), 15)
        self.assertEqual(initial, (v.prompt_selection(), self.composer.work, b.seq))
        ui.key("Step 8")
        b.change(b.rows[8], key_override=True)
        self.assertNotIn("Step 8", self.screen(12, 79))
        self.assertFalse(v.menu)
        self.assertFalse(ui.editing)
        self.assertIn("changed", ui.message)
        self.assertFalse(ui.bridge.writer)

    def test_card_click_previews_and_working_returns_to_the_latest_fork(self):
        self.fork()
        ui, v, c = self.ui, self.view, self.composer
        rows = self.screen(17, 125).splitlines()
        self.assertFalse(v.hits)
        ui.focus = True
        self.assertEqual(rows[:-1], self.screen(17, 125).splitlines()[:-1])
        y, x = next(
            (i, row.index("classifier"))
            for i, row in enumerate(rows)
            if "classifier" in row
        )
        for button, release in ((35, False), (0, True), (2, False)):
            v.mouse(button, x, y, release)
            self.assertIsNone(v.prompt_selection())
        v.mouse(0, x, y, False)
        self.assertEqual(v.prompt_selection(), (2,))
        v.act("pick")
        v.select(1)
        ui.key(ESC)
        self.assertIn("Next input · D01 + D02", self.screen(17, 125))
        self.assertEqual(c.work, (3, 4))
        ui.focus = True
        heading = self.screen(17, 125).splitlines()[0]
        self.assertIn("↩ Working · D03 + D04", heading)
        # A turn completed between drawing the heading and clicking it.
        c.use([5, 4, 3])
        v.mouse(0, heading.index("Working"), 0, False)
        self.assertFalse(ui.captured)
        self.assertIsNone(v.prompt_selection())
        self.assertIn("Working · D05 + D04 + D03", self.screen(17, 125))
        self.assertEqual(v.node, 5)
        self.assertEqual(c.work, (5, 4, 3))
        self.assertFalse(ui.bridge.writer)

    def test_working_addresses_replace_the_preview_and_preserve_the_join(self):
        self.fork()
        ui, v, c = self.ui, self.view, self.composer
        self.screen(12, 79)
        v.open_address("D05+D02", focus=True)
        with patch.object(c, "history", wraps=c.history) as read:
            for n in (3, 4):
                title = self.screen(12, 79).splitlines()[0]
                x = title.index(f"D{n:02}")
                v.mouse(0, x + 2, 0, False)
                self.assertEqual(v.prompt_selection(), (n,))
                self.assertEqual(v.action_nodes, (n,))
                self.assertTrue(ui.focus)
                self.assertEqual(c.work, (3, 4))
                self.screen(12, 79)
                self.assertEqual(v.context_preview.summary.order, (n, 2, 1))
                # A second click must not bury the previous path in the trail.
                v.mouse(0, x, 0, False)
            self.assertLessEqual(read.call_count, 1)
        v.act("return")
        self.assertEqual(v.prompt_selection(), (3,))
        v.act("return")
        self.assertEqual(v.prompt_selection(), (5, 2))
        v.open_address("D03", focus=True)
        v.act("pick")
        title = self.screen(12, 79).splitlines()[0]
        v.mouse(0, title.index("D03"), 0, False)
        v.select(4)
        self.assertEqual(v.prompt_selection(), (4,))
        self.assertFalse(ui.bridge.writer)

    def test_compact_working_title_only_accepts_visible_current_addresses(self):
        self.fork()
        ui, v, c = self.ui, self.view, self.composer
        note = ui.parts.add(4, self.board.rows[4], "Inspect the export")
        c.use((3, 4, note))
        self.screen(12, 35)
        ui.focus = True
        title = self.screen(12, 35).splitlines()[0]
        self.assertIn("D03+D04 +1", title)
        v.mouse(0, title.index("D04"), 0, False)
        self.assertEqual(v.prompt_selection(), (4,))
        title = self.screen(12, 35).splitlines()[0]
        for x in (title.index("+"), title.index("+1"), title.index("+1") + 1):
            v.mouse(0, x, 0, False)
            self.assertEqual(v.prompt_selection(), (4,))
        c.use((note, 3))
        v.mouse(0, title.index("D03"), 0, False)
        self.assertEqual(v.prompt_selection(), (4,))
        v.act("scale")
        title = self.screen(18, 110).splitlines()[0]
        v.mouse(0, title.index("C01"), 0, False)
        self.assertEqual(v.prompt_selection(), (note,))
        self.assertTrue(v.canvas.overview)
        title = self.screen(18, 110).splitlines()[0]
        v.mouse(0, title.index("Working"), 0, False)
        self.assertFalse(ui.focus)
        self.assertIsNone(v.prompt_selection())
        self.assertEqual(c.work, (note, 3))

    def test_follow_a_source_and_restore_an_explicit_join_in_one_click(self):
        self.fork()
        ui, v, c = self.ui, self.view, self.composer
        ui.command("D04+D03")
        for size in ((12, 79), (24, 151)):
            before = self.screen(*size)
            x, y = self.point("From D02", *size)
            for button, release in ((35, False), (0, True), (2, False)):
                v.mouse(button, x + 6, y, release)
                self.assertEqual(v.prompt_selection(), (4, 3))
            v.mouse(0, x + 6, y, False)
            self.assertEqual(v.prompt_selection(), (2,))
            # A second press before repaint must not select the old card.
            v.mouse(0, x + 6, y, False)
            self.assertEqual(v.prompt_selection(), (2,))
            self.assertFalse(v.menu)
            self.assertIn("‹ Back", self.screen(*size))
            self.assertEqual(v.context_preview.nodes, (2,))
            v.mouse(0, *self.point("‹ Back", *size), False)
            self.assertEqual(v.prompt_selection(), (4, 3))
            self.assertEqual(self.screen(*size), before)
            self.assertEqual(c.work, (3, 4))
        self.assertFalse(ui.bridge.writer)

    def test_return_restores_the_viewport_after_a_source_scrolled_off_screen(self):
        chain = [
            dict(
                decision=f"Choice {n}",
                reason="Why",
                impact="What",
                depends_on=[n - 1] if n > 1 else [],
            )
            for n in range(1, 10)
        ]
        self.board.record(dict(decisions=chain))
        self.composer.use([9])
        self.ui.command("D09")
        v = self.view
        x, y = self.point("From D08", 12, 79)
        v.mouse(0, x + 5, y, False)
        before = self.screen(12, 79)
        self.assertIn("8–9 / 9", before)
        x, y = self.point("From D07", 12, 79)
        v.mouse(0, x + 5, y, False)
        self.assertIn("7–8 / 9", self.screen(12, 79))
        v.mouse(0, *self.point("‹ Back", 12, 79), False)
        self.assertEqual(self.screen(12, 79), before)

    def test_source_count_and_separators_keep_the_selection(self):
        self.fork()
        result = dict(
            decision="Report", reason="Why", impact="What", depends_on=[1, 2, 3, 4, 5]
        )
        self.board.record(dict(decisions=[result]))
        self.ui.command("D06+D04")
        v = self.view
        x, y = self.point("From D01 D02 D03 +2", 17, 61)
        for offset in (8, 17, 18):
            v.mouse(0, x + offset, y, False)
            self.assertEqual(v.prompt_selection(), (6, 4))
        v.mouse(0, x + 15, y, False)
        self.assertEqual(v.prompt_selection(), (3,))

    def test_compact_and_wide_generated_ids_open_the_same_card(self):
        self.fork()
        ui, v, c = self.ui, self.view, self.composer
        self.screen(12, 79)
        ui.focus = True
        for rows, cols, part, target in (
            (12, 79, "Context   D03 D04 D02 D01", 1),
            (12, 79, "Related D05", 5),
            (26, 148, "↳ D02", 2),
            (26, 148, "Depends on", 1),
            (26, 148, "Feeds", 4),
            (26, 148, "Related", 5),
        ):
            if part in ("Related D05", "Depends on", "Feeds", "Related"):
                v.select(2)
            elif part == "↳ D02":
                v.select(3)
            lines = self.screen(rows, cols).splitlines()
            y = next(i for i, row in enumerate(lines) if part in row)
            x = lines[y].rindex(f"D{target:02}")
            v.mouse(0, cell_width(lines[y][:x]) + 2, y, False)
            self.assertEqual(v.prompt_selection(), (target,), (part, lines[y]))
            self.assertTrue(ui.focus)
        self.assertEqual(c.work, (3, 4))
        self.assertFalse(ui.bridge.writer)

    def test_click_only_generated_ids_and_never_the_contents_of_a_row(self):
        self.fork()
        ui, v, b = self.ui, self.view, self.board
        b.record(
            dict(
                decisions=[
                    dict(
                        decision="Inspect output D05 and keep the original JSON.",
                        title="Read D04.json",
                        depends_on=[3],
                        reason="Check D02.",
                        impact="D01 in the text.",
                    )
                ]
            ),
            origins=(4,),
        )
        ui.focus = True
        v.select(6)
        rows, cols = 30, 168
        text = self.screen(rows, cols)
        row = next(s for s in text.splitlines() if "● D06" in s)
        x = cell_width(row[: row.rindex("D04.json")])
        v.mouse(0, x, text.splitlines().index(row), False)
        self.assertEqual(v.prompt_selection(), (6,))
        v.mouse(0, *self.point("D05 and", rows, cols), False)
        self.assertEqual(v.prompt_selection(), (6,))
        v.act("scale")
        line = next(
            s for s in self.screen(rows, cols).splitlines() if "Derived from" in s
        )
        y = self.point("Derived from", rows, cols)[1]
        x = cell_width(line[: line.rindex("D04")])
        v.mouse(0, x + 1, y, False)
        self.assertEqual(v.prompt_selection(), (4,))
        self.assertTrue(v.canvas.overview)
        v.mouse(0, *self.point("‹ Back", rows, cols), False)
        self.assertEqual(v.prompt_selection(), (6,))
        v.canvas.hover = 2
        x, y = self.point("Related", rows, cols)
        v.mouse(0, cols - 2, y, False)
        self.assertEqual(v.prompt_selection(), (6,))
        v.canvas.hover = None
        y = self.point("Derived from", rows, cols)[1]
        b.change(b.rows[4], key_override=True)
        v.mouse(0, cols - 2, y, False)
        self.assertEqual(v.prompt_selection(), (6,))

    def test_cancel_preview_from_more_actions_leaves_no_temporary_selection(self):
        self.fork()
        ui, v = self.ui, self.view
        self.screen(24, 157)
        ui.focus = True
        ui.key(ENTER)
        self.choose_action("More actions")
        self.assertNotIn("Cancel preview", self.screen(24, 157))
        ui.key(ESC)
        ui.key(ESC)
        v.select(2)
        v.act("pick")
        v.select(5)
        v.act("details")
        ui.key(ENTER)
        self.choose_action("More actions")
        self.choose_action("Cancel preview")
        self.assertFalse(ui.captured)
        self.assertFalse(v.modal)
        self.assertFalse(v.picks)
        self.assertIsNone(v.prompt_selection())
        self.screen(24, 157)
        self.assertEqual(v.node, 3)
        self.assertEqual(self.composer.work, (3, 4))

    def test_overview_working_hit_cannot_survive_a_modal_or_tiny_resize(self):
        self.fork()
        ui, v = self.ui, self.view
        self.screen(18, 110)
        ui.focus = True
        v.act("scale")
        v.select(2)
        x = self.screen(18, 110).splitlines()[0].index("Working")
        ui.key(ENTER)
        self.screen(18, 110)
        v.mouse(0, x, 0, False)
        self.assertIsNotNone(v.menu)
        ui.key(ESC)
        self.screen(2, 110)
        v.mouse(0, x, 0, False)
        self.assertEqual(v.prompt_selection(), (2,))
        self.screen(18, 110)
        v.mouse(0, x, 0, False)
        self.assertFalse(ui.focus)
        self.assertIsNone(v.prompt_selection())
        self.assertTrue(v.canvas.overview)

    def test_edit_input_keeps_the_target_and_does_not_consume_picks_on_cancel(self):
        self.fork()
        b, ui, v = self.board, self.ui, self.view
        b.change(b.rows[2], key_override=True)
        v.select(3)
        v.picks = {4: None, 5: None}
        ui.focus = True
        self.screen(17, 91)
        before = v.node, v.prompt_selection(), self.composer.work, b.seq
        ui.key(ENTER)
        self.choose_action("Edit an input")
        # Key choices first. Neither the link to D05 nor the D04 pick is a prerequisite.
        self.assertEqual(v.menu.picker.rows.nodes, [2, 1])
        self.assertIn("D02  ★ Model", "".join(v.render(22, 110)))
        ui.key("2")
        self.assertEqual((ui.target, ui.edit_tip, v.node), (1, 3, 3))
        self.assertIn("> D01 Split by participant.", "".join(v.render(22, 110)))
        ui.key("Use separate sessions")
        ui.key(ENTER)
        self.assertIn("2 to review · 1 left for later", "".join(v.render(22, 110)))
        self.assertNotIn("Share validation predictions", "".join(v.render(22, 110)))
        ui.key(ESC)
        self.assertEqual(ui.text, "Use separate sessions")
        ui.key(ESC)
        self.assertEqual(
            before, (v.node, v.prompt_selection(), self.composer.work, b.seq)
        )
        self.assertFalse(ui.bridge.writer)
        ui.key(ENTER)
        self.choose_action("Edit decision")
        self.assertIsNone(ui.edit_tip)
        self.assertEqual(ui.target, 3)

    def test_long_review_has_a_fixed_reader_and_one_immutable_submission_scope(self):
        b, ui, v = self.board, self.ui, self.view
        b.record(
            dict(
                decisions=[
                    dict(
                        title=f"Choice {n}",
                        reason="Why",
                        impact="Result",
                        decision=(
                            "Keep the same holdout across all runs. " * 4
                            if n == 3
                            else "\u6570\u636e" * 112 + " complete."
                            if n == 6
                            else f"Retain baseline {n}."
                        ),
                        depends_on=[n - 1]
                        if n > 1 and n < 24
                        else [1]
                        if n == 24
                        else [],
                    )
                    for n in range(1, 25)
                ]
            )
        )
        self.composer.use((24,))
        ui.command("D23")
        ui.key(ENTER)
        self.choose_action("Edit an input")
        ui.key("1")
        ui.key(ENTER)
        self.assertEqual((ui.target, ui.edit_tip), (1, 23))
        ui.key("Switch to a group holdout.")
        ui.key(ENTER)
        dialog = ui.dialog
        path = dialog.path
        self.assertEqual(path.nodes, tuple(range(23, 1, -1)))
        self.assertEqual(path.outside, 1)
        seq, work, selection = b.seq, self.composer.work, v.prompt_selection()

        def frame(height=22, cols=90):
            lines = [ANSI.sub("", s) for s in v.render(height, cols)]
            self.assertEqual(len(lines), height)
            self.assertTrue(all(cell_width(line) == cols for line in lines))
            self.assertIn("Enter Apply", lines[-1])
            self.assertNotIn("baseline 24", "".join(lines))
            return lines

        # On a tall screen the reader follows the last row of the list.
        tall = frame(60)
        last = next(i for i, line in enumerate(tall) if "D02   Choice 2" in line)
        self.assertIn("D23 · indirect", tall[last + 1])
        ui.key(DOWN)
        self.assertIn("D22 · indirect", frame(60)[last + 1])
        ui.key(UP)
        lines = frame()
        self.assertIn("22 to review · 1 left for later", lines[0])
        self.assertIn("› D23", "".join(lines))
        reader = next(i for i, s in enumerate(lines) if "D23 · indirect" in s) + 1
        self.assertIn("Retain baseline 23.", lines[reader])
        with patch.object(dialog, "content", side_effect=AssertionError("new layout")):
            ui.key(DOWN)
            moved = frame()
            self.assertIn("Retain baseline 22.", moved[reader])
            self.assertIn("› D22", "".join(moved))
            for i, line in enumerate(lines):
                if "Choice " in line:
                    self.assertEqual(
                        line.partition("Choice ")[2], moved[i].partition("Choice ")[2]
                    )
            seen = []
            for _ in range(45):
                seen.append("".join("".join(frame()).split()))
                ui.key(DOWN)
            self.assertTrue(any("\u6570\u636e" * 112 + "complete." in s for s in seen))
            self.assertTrue(any("Retainbaseline2." in s for s in seen))
            self.assertTrue(
                any("Keepthesameholdoutacrossallruns." * 4 in s for s in seen)
            )
            self.assertIn("22 to review · 1 left for later", frame()[0])
        for h, w in ((24, 80), (38, 144), (20, 71)):
            self.assertIn("› D02", "".join(frame(h, w)))
        for h, w in ((10, 44), (15, 75), (21, 49), (35, 147)):
            for key in (HOME, PGDN, END, UP, PGUP):
                ui.key(key)
                frame(h, w)
        self.assertEqual(
            (b.seq, self.composer.work, v.prompt_selection()), (seq, work, selection)
        )
        with patch.object(ui, "send_edit") as send:
            ui.key(ENTER)
            send.assert_called_once_with(
                dialog.before, "Switch to a group holdout.", dialog.origin, path=path
            )
        ui.key(ESC)
        self.assertEqual(ui.text, "Switch to a group holdout.")
        self.assertFalse(ui.bridge.writer)

    def test_more_offers_only_distinct_possible_selection_changes(self):
        self.fork()
        v = self.view
        self.ui.focus = True
        v.select(2)

        def actions(picks):
            v.picks = dict.fromkeys(picks)
            self.ui.key(ENTER)
            self.choose_action("More actions")
            found = [
                title
                for action, title, _ in v.menu.picker.rows
                if action in ("pick", "unpick_all")
            ]
            self.ui.key(ESC)
            self.ui.key(ESC)
            return found

        self.assertEqual(actions((2,)), ["Clear selection"])
        self.assertEqual(actions((2, 4)), ["Remove from selection", "Clear selection"])
        self.assertEqual(actions((4,)), ["Select to combine", "Clear selection"])
        with patch("actions.MAX_WORK", 3):
            self.assertEqual(actions((3, 4)), ["Clear selection"])

    def test_only_input_opens_directly_for_one_or_both_selected_results(self):
        self.fork()
        ui, v = self.ui, self.view
        ui.command("D02+D03")
        before = v.prompt_selection(), self.composer.work, self.board.seq
        for shared in (True, False):
            ui.key(ENTER)
            caption = "Edit shared input D01" if shared else "Edit input D01 for D02"
            text = self.screen(18, 125)
            self.assertIn(caption, text)
            self.assertNotIn(caption + " ›", text)
            if shared:
                v.mouse(0, *self.point(caption), False)
            else:
                self.choose_action(caption)
            self.assertFalse(v.menu)
            self.assertEqual((ui.target, ui.edit_tip), (1, 2))
            self.assertEqual(ui.edit_also, (3,) if shared else ())
            text = self.screen(10, 66)
            scope = "paths to D02 + D03" if shared else "path to D02"
            self.assertIn(f"Edit D01   Review {scope}", text)
            self.assertIn("> D01 Split by participant.", text)
            self.assertNotIn("Fit a classifier", text)
            self.assertFalse(v.hits or v.pointing)
            self.assertEqual([key for *_, key in v.controls], [ESC])
            self.assertEqual(text, "\n".join(ANSI.sub("", r) for r in v.render(10, 66)))
            self.assertEqual(v.node, 2)
            ui.key(ESC)
            self.assertEqual(
                before, (v.prompt_selection(), self.composer.work, self.board.seq)
            )
            self.assertFalse(ui.bridge.writer)

    def test_editor_clicks_only_fill_or_cancel_a_draft(self):
        self.fork()
        ui, v, b = self.ui, self.view, self.board
        options = ["Keep one fold", "Move the boundary", "Use all folds"]
        b.record(dict(decisions=[dict(id=1, revision=1, options=options)]))
        ui.command("D01")
        seq = b.seq
        for pick, draft in ((options[2], options[2]), ("Other", "")):
            v.act("edit")
            title = self.screen(14, 125).splitlines()[0]
            self.assertIn("Edit D01   Affects 3", title)
            self.assertIn("Validation", title)
            self.assertNotIn("D02", title)
            ui.key(END)
            x, y = self.point(pick, rows=5, cols=50)
            v.mouse(0, x, y, False)
            v.mouse(0, x, y, False)
            self.assertIsNone(ui.options)
            self.assertEqual(ui.text, draft)
            v.mouse(0, *self.point("Enter review impact"), False)
            self.assertFalse(ui.dialog)
            v.mouse(0, *self.point("Esc cancel"), False)
            self.assertIsNone(ui.editing)
            self.assertEqual(b.seq, seq)
            self.assertFalse(ui.bridge.writer)

    def test_edit_draft_keeps_the_cursor_and_the_error_visible(self):
        self.fork()
        ui, v = self.ui, self.view
        ui.command("D02")
        v.act("edit")
        ui.key(ENTER)
        self.assertTrue(ui.message)
        self.assertIn(ui.message, self.screen(10, 99))
        ui.key(chr(0x4E2D) * 600)
        for h, w in ((3, 11), (4, 18), (10, 66), (13, 100), (41, 206)):
            text = self.screen(h, w)
            y, x = ui.caret
            self.assertLess(y, h - 1)
            self.assertLess(x, w)
            self.assertEqual(text.splitlines()[y][0], " ")
            self.assertIn("> D02", text)
        self.assertFalse(ui.dialog or ui.bridge.writer)

    def test_only_input_rechecks_the_selection_before_opening(self):
        self.fork()
        ui, v = self.ui, self.view
        ui.command("D02+D03")
        ui.key(ENTER)
        v.picks.clear()
        self.choose_action("Edit shared input D01")
        self.assertIn("Inputs changed", ui.message)
        self.assertIsNone(ui.editing)
        self.assertFalse(ui.bridge.writer)

    def test_old_menu_cannot_edit_a_different_prerequisite(self):
        self.fork()
        b, ui, v = self.board, self.ui, self.view
        v.select(3)
        ui.focus = True
        ui.key(ENTER)
        self.choose_action("Edit an input")
        b.change(b.rows[1], key_override=True)
        ui.key(ENTER)
        self.assertIn("Inputs changed", ui.message)
        self.assertIsNone(ui.editing)
        self.assertFalse(ui.bridge.writer)
        v.select(1)
        ui.key(ENTER)
        self.assertNotIn("Edit an input", [name for _, name, _ in v.menu.picker.rows])

    def test_saved_outputs_share_inputs_until_a_card_is_explicitly_selected(self):
        self.fork()
        b, ui, v, c = self.board, self.ui, self.view, self.composer
        self.screen(12, 79)
        ui.command("")
        before = b.seq, c.work, v.preview_revision
        ui.key(ENTER)
        text = self.screen(12, 79)
        self.assertIn("Work from D03 only", text)
        self.assertIn("Edit an input for D03", text)
        self.assertIn("Edit a shared input", text)
        self.choose_action("Edit a shared input")
        self.assertEqual(v.menu.picker.rows.nodes, [1, 2])
        ui.key(ENTER)
        self.assertEqual((ui.target, ui.edit_tip, ui.edit_also), (1, 3, (4,)))
        ui.key("Use a new split")
        ui.key(ENTER)
        self.assertEqual(ui.dialog.path.targets, (3, 4))
        ui.key(ESC)
        ui.key(ESC)
        self.assertIsNone(v.prompt_selection())
        self.assertEqual(before, (b.seq, c.work, v.preview_revision))
        ui.key(ENTER)
        self.choose_action("Edit an input for D03")
        ui.key(ENTER)
        self.assertEqual((ui.target, ui.edit_tip, ui.edit_also), (1, 3, ()))
        ui.key(ESC)
        ui.command("D03")
        ui.key(ENTER)
        self.assertNotIn("shared input", self.screen(12, 79))
        self.assertEqual(v.prompt_selection(), (3,))
        self.assertEqual(c.work, (3, 4))
        self.assertFalse(ui.bridge.writer)

    def test_saved_group_rechecks_work_and_never_substitutes_a_partial_group(self):
        self.fork()
        b, ui, v, c = self.board, self.ui, self.view, self.composer
        self.screen(12, 79)
        ui.command("")
        ui.key(ENTER)
        self.choose_action("Edit a shared input")
        other = type(c)(b)
        other.use((3, 5))
        ui.key(ENTER)
        self.assertIn("Working selection changed", ui.message)
        self.assertIsNone(ui.editing)
        self.assertIsNone(v.prompt_selection())
        c.use((3, 4))
        b.correct(b.rows[1], "Change the split")
        ui.key(ENTER)
        other.use((3,))
        self.choose_action("Review selected paths")
        self.assertIn("Working selection changed", ui.message)
        self.assertFalse(ui.dialog)
        self.assertFalse(ui.bridge.writer)
        self.assertEqual(type(c)(b).work, (3,))

    def test_group_change_keeps_the_draft_at_each_confirmation(self):
        self.fork()
        b, ui, c = self.board, self.ui, self.composer
        other = type(c)(b)
        self.screen(12, 79)
        ui.command("")
        ui.key(ENTER)
        self.choose_action("Edit a shared input")
        ui.key(ENTER)
        ui.key("Keep each subject together")
        other.use((3, 5))
        ui.key(ENTER)
        self.assertIn("Working selection changed", ui.message)
        self.assertEqual(ui.text, "Keep each subject together")
        self.assertIsNone(ui.dialog)
        other.use((3, 4))
        ui.key(ENTER)
        dialog = ui.dialog
        self.assertEqual(dialog.path.targets, (3, 4))
        other.use((3, 5))
        ui.key(ENTER)
        self.assertIn("Working selection changed", ui.message)
        self.assertIs(ui.dialog, dialog)
        self.assertFalse(ui.bridge.writer)
        self.assertEqual(b.rows[1]["revision"], 1)
        self.assertEqual(type(c)(b).work, (3, 5))

    def test_review_stops_if_the_saved_group_changes_during_confirmation(self):
        self.fork()
        b, ui, c = self.board, self.ui, self.composer
        b.correct(b.rows[1], "Change the split")
        self.screen(12, 79)
        ui.command("")
        ui.key(ENTER)
        self.choose_action("Review selected paths")
        before = b.seq
        type(c)(b).use((3, 5))
        ui.key(ENTER)
        self.assertIn("Working selection changed", ui.message)
        self.assertEqual(ui.dialog.path.targets, (3, 4))
        self.assertEqual(b.seq, before)
        self.assertFalse(ui.bridge.writer)

    def test_shared_inputs_are_bound_to_one_selection_and_one_graph_revision(self):
        self.fork()
        b, ui, v, c = self.board, self.ui, self.view, self.composer
        self.screen(12, 79)
        ui.command("")
        with patch("project.MAX_WORK", 1):
            self.assertFalse(v.review_picks)
        ui.key(ENTER)
        ui.key(ESC)
        ui.key(ENTER)
        self.assertEqual(b.shared_inputs.cache_info().hits, 1)
        ui.key(ESC)
        note = ui.parts.add(3, b.rows[3], "Original labels")
        for work in [(3, note, 4), (3, 4, 5), (4, 3)]:
            c.use(work)
            ui.key(ENTER)
            self.assertNotIn("shared input", self.screen(16, 90))
            ui.key(ESC)
        self.assertEqual(b.shared_inputs.cache_info().currsize, 1)
        c.use((3, 4))
        b.record({"decisions": [{"id": 4, "revision": 1, "depends_on": [5]}]})
        ui.key(ENTER)
        self.assertNotIn("shared input", self.screen(16, 90))
        self.assertEqual(b.shared_inputs.cache_info().hits, 0)
        self.assertIsNone(v.prompt_selection())
        self.assertFalse(ui.bridge.writer)

    def test_review_multiple_results_respects_an_explicit_preview_and_cancel(self):
        self.fork()
        b, ui, v = self.board, self.ui, self.view
        v.sync()
        ui.focus = True
        v.select(3)
        ui.key(ENTER)
        self.assertNotIn("Edit a shared input", [r[1] for r in v.menu.picker.rows])
        ui.key(ESC)
        ui.command("D03+D04")
        self.assertEqual(v.prompt_selection(), (3, 4))
        ui.command("D03+D99")
        self.assertEqual(v.prompt_selection(), (3, 4))
        self.assertIn("D99 unavailable", ui.message)
        ui.command("D03+D04")
        before = v.prompt_selection(), self.composer.work, b.seq
        ui.key(ENTER)
        self.choose_action("Edit a shared input")
        self.assertEqual(v.menu.picker.rows.nodes, [1, 2])
        self.assertIn("D03 + D04", v.menu.title)
        heading = self.screen(14, 96).splitlines()[0].split("Working")[0]
        self.assertEqual(heading.strip(), "‹ Edit a shared input · D03 + D04")
        ui.key(ENTER)
        self.assertEqual((ui.target, ui.edit_tip, ui.edit_also), (1, 3, (4,)))
        self.assertIn("Review paths to D03 + D04", "".join(v.render(20, 80)))
        ui.key("Change the split")
        ui.key(ENTER)
        self.assertEqual(ui.dialog.path.nodes, (3, 4, 2))
        self.assertIn("3 to review", "".join(v.render(20, 80)))
        ui.key(ESC)
        self.assertEqual(ui.text, "Change the split")
        ui.key(ESC)
        self.assertEqual(before, (v.prompt_selection(), self.composer.work, b.seq))
        self.assertFalse(ui.bridge.writer)
        b.correct(b.rows[1], "New split")
        v.sync()
        v.act("scale")
        before = v.prompt_selection(), self.composer.work, b.seq
        text = self.screen(15, 80)
        self.assertIn("2 results · D01", text)
        self.assertIn("4 to review", text)
        self.assertEqual(v.canvas.review_nodes, {1, 2, 3, 4})
        ui.key(ENTER)
        self.choose_action("Review selected paths")
        self.assertEqual(ui.dialog.path, v.canvas.review)
        self.assertIn("Enter Review selected paths", "".join(v.render(20, 80)))
        ui.key(ESC)
        self.assertEqual(before, (v.prompt_selection(), self.composer.work, b.seq))
        v.act("unpick_all")
        self.assertNotIn("2 results", self.screen(15, 80))
        self.assertEqual(v.canvas.review_nodes, {1, 2, 3})
        self.assertFalse(ui.bridge.writer)

    def test_map_review_count_preserves_the_selection_and_returns_to_the_same_view(
        self,
    ):
        self.fork()
        b, ui, v, c = self.board, self.ui, self.view, self.composer
        b.correct(b.rows[1], "Keep each person together")
        self.screen(18, 125)
        for command, targets, count in [
            ("", (3, 4), 4),
            ("D04+D03", (4, 3), 4),
            ("D03", (3,), 3),
        ]:
            ui.command(command)
            for zoom, h, w in [(False, 12, 79), (True, 18, 125)]:
                v.canvas.overview = zoom
                original = self.screen(h, w)
                before = b.seq, c.work, v.prompt_selection(), v.canvas.origin
                x, y = self.point(f"› {count} to review", h, w)
                self.assertNotEqual(y, 0)
                v.mouse(0, x, y, False)
                self.assertEqual(ui.dialog.path.targets, targets)
                self.assertEqual(len(ui.dialog.path.nodes), count)
                self.assertEqual(ui.dialog.path.outside, 4 - count)
                ui.key(ESC)
                self.assertEqual(original, self.screen(h, w))
                self.assertEqual(
                    before, (b.seq, c.work, v.prompt_selection(), v.canvas.origin)
                )
                self.assertFalse(ui.bridge.writer)
                v.canvas.overview = False

    def test_joined_review_menu_keeps_other_scopes_under_more(self):
        self.fork()
        b, ui, v = self.board, self.ui, self.view
        b.correct(b.rows[1], "Keep each person together")
        ui.command("D04+D03")
        self.screen(18, 125)
        for title in ("Review D04 only", "Review from D01"):
            ui.key(ENTER)
            names = [name for _, name, _ in v.menu.picker.rows]
            self.assertEqual(names[:2], ["Work from 2 cards", "Review selected paths"])
            self.assertEqual([s for s in names if s.startswith("Review")], names[1:2])
            self.choose_action("More actions")
            self.choose_action(title)
            if title.endswith("only"):
                self.assertEqual(ui.dialog.path.targets, (4,))
            else:
                self.assertIsNone(ui.dialog.path)
                self.assertEqual(ui.dialog.number, 1)
            ui.key(ESC)
            self.assertEqual(v.prompt_selection(), (4, 3))
        self.assertFalse(ui.bridge.writer)

    def test_only_the_visible_count_opens_its_exact_revision(self):
        self.fork()
        b, ui, v = self.board, self.ui, self.view
        note = v.parts.add(3, b.rows[3], "Read the footnote")
        b.correct(b.rows[1], "Keep each person together")
        ui.command("D03")
        v.picks[note] = None
        for zoom in (True, False):
            v.canvas.overview = zoom
            self.assertNotIn("for later", self.screen(18, 125))
        v.picks.clear()
        for caption in ("3 to review + 1 edit", "1 for later"):
            v.mouse(0, *self.point(caption), False)
            self.assertIsNone(ui.dialog)
        # A second client resolves an input between paint and click.
        other = type(b)(b.home, b.thread)
        x, y = self.point("› 3 to review")
        other.record(dict(decisions=[dict(id=2, revision=2, review="keep")]))
        v.mouse(0, x, y, False)
        self.assertIsNone(ui.dialog)
        self.assertIn("Review changed", ui.message)
        v.mouse(0, *self.point("› 2 to review"), False)
        self.assertIsNotNone(ui.dialog)
        other.record(dict(decisions=[dict(id=3, revision=2, review="keep")]))
        ui.key(ENTER)
        self.assertIn("Review changed", ui.message)
        self.assertFalse(ui.bridge.writer)

    def test_review_count_rechecks_saved_work_on_open_and_before_send(self):
        self.fork()
        b, ui, v, c = self.board, self.ui, self.view, self.composer
        b.correct(b.rows[1], "Keep each person together")
        self.screen(18, 125)
        ui.command("")
        other = type(c)(b)
        x, y = self.point("› 4 to review")
        other.use((4, 3))
        v.mouse(0, x, y, False)
        self.assertIn("Working selection changed", ui.message)
        self.assertIsNone(ui.dialog)
        c.use((3, 4))
        v.mouse(0, *self.point("› 4 to review"), False)
        self.assertEqual(ui.dialog.path.targets, (3, 4))
        other.use((3,))
        ui.message = ""
        ui.key(ENTER)
        self.assertIn("Working selection changed", ui.message)
        self.assertFalse(ui.bridge.writer)
        self.assertEqual(type(c)(b).work, (3,))

    def test_two_common_changes_still_require_an_explicit_source(self):
        self.fork()
        b, ui, v = self.board, self.ui, self.view
        b.record(
            dict(decisions=[dict(id=n, revision=1, depends_on=[2, 5]) for n in (3, 4)])
        )
        b.correct(b.rows[1], "First change")
        b.correct(b.rows[5], "Second change")
        v.sync()
        ui.focus = True
        ui.command("D03+D04")
        v.act("scale")
        before = b.seq, v.prompt_selection(), self.composer.work
        self.assertNotIn("to review ·", self.screen(15, 80))
        self.assertFalse(v.canvas.review_nodes)
        self.assertFalse(v.canvas.review_trace)
        ui.key(ENTER)
        self.choose_action("Review selected paths")
        self.assertEqual({r[0].source for r in v.menu.picker.rows}, {1, 5})
        self.choose_action("D05")
        self.assertEqual(ui.dialog.path.targets, (3, 4))
        self.assertEqual(ui.dialog.path.nodes, (5,))
        self.assertEqual(ui.dialog.path.references, (3, 4))
        lines = "".join(v.render(16, 44))
        self.assertIn("Review 2 paths", lines)
        self.assertIn("D03 + D04", lines)
        self.assertIn("1 to review", lines)
        ui.key(ESC)
        self.assertEqual(before, (b.seq, v.prompt_selection(), self.composer.work))
        self.assertFalse(ui.bridge.writer)

    def test_joined_actions_require_all_cards_and_the_exact_preview(self):
        self.fork()
        b, ui, v = self.board, self.ui, self.view
        ui.focus = True
        v.sync()
        v.select(3)
        note = ui.parts.add(2, b.rows[2], "A note")
        for extra in [(4, 5), (4, note), (3,)]:
            v.picks = dict.fromkeys(extra)
            ui.key(ENTER)
            self.assertNotIn("Edit a shared input", [r[1] for r in v.menu.picker.rows])
            ui.key(ESC)
        v.picks = {4: None}
        ui.key(ENTER)
        self.choose_action("Edit a shared input")
        v.picks.clear()
        ui.key(ENTER)
        self.assertIn("Inputs changed", ui.message)
        self.assertFalse(ui.editing)
        self.assertFalse(ui.bridge.writer)

    def test_zoom_and_hover_never_consume_an_input(self):
        self.fork()
        b, ui, v, c = self.board, self.ui, self.view, self.composer
        self.screen(15, 99)
        v.select(3)
        v.picks = {4: None}
        ui.focus = True
        frame = v.canvas
        initial = (v.node, v.preview_revision, v.prompt_selection(), c.work, b.seq)
        ui.key(ENTER)
        self.choose_action("Zoom out")
        self.assertTrue(frame.overview)
        self.assertIn("Report accuracy by subject.", self.screen(15, 99))
        x, y = frame.cards[2]
        v.mouse(35, x, frame.offset + y, False)
        screen = self.screen(15, 99)
        self.assertIn("Hover", screen)
        self.assertIn("Fit a classifier.", screen)
        self.assertNotIn("Report accuracy by subject.", screen)
        self.assertEqual(
            (v.node, v.preview_revision, v.prompt_selection(), c.work, b.seq), initial
        )
        v.mouse(35, 99, 0, False)
        self.assertIn("Report accuracy by subject.", self.screen(15, 99))
        v.mouse(0, x, frame.offset + y, False)
        v.mouse(0, x, frame.offset + y, True)
        self.assertEqual(v.prompt_selection(), (2, 4))
        self.assertIn("Fit a classifier.", self.screen(15, 99))
        self.assertEqual(c.work, (3, 4))
        ui.key(ESC)
        self.assertFalse(ui.captured)
        self.assertIn("Next input · D02 + D04", self.screen(15, 99))
        ui.command("")
        ui.key(ENTER)
        self.choose_action("Zoom in")
        self.assertFalse(frame.overview)
        self.assertIn("Fit a classifier.", self.screen(15, 99))
        self.assertEqual(v.prompt_selection(), (2, 4))
        self.assertEqual(b.seq, initial[-1])
        self.assertFalse(ui.bridge.writer)

    def test_connections_preview_then_recenter_without_moving_work_or_picks(self):
        self.fork()
        v, ui = self.view, self.ui
        ui.focus = True
        v.sync()
        v.select(2)
        v.picks = {4: None}
        v.act("scale")
        overview = self.screen(20, 124)
        frame = v.canvas
        before = frame.viewport, frame.cards.copy()
        version = v.preview_revision, self.board.seq
        self.assertNotRegex(overview, r"[\u2800-\u28ff▶▷╌]")
        self.assertNotIn("spans", vars(frame.layout))
        self.assertNotIn("branches", vars(v.graph))
        self.assertIsNone(ui.cache_key)
        ui.key(ENTER)
        menu = self.screen(20, 124)
        for name in ("Inputs", "D02   Actions", "Downstream", "Related"):
            self.assertIn(name, menu)
        for name in (
            "Follow link",
            "Use full conversation",
            "Ask once",
            "View details",
        ):
            self.assertNotIn(name, menu)
        ui.key(RIGHT)
        self.assertIn("› D03", self.screen(20, 124))
        ui.key(RIGHT)
        self.assertIn("› D05", self.screen(20, 124))
        self.assertEqual((v.preview_revision, self.board.seq), version)
        self.assertEqual(v.prompt_selection(), (2, 4))
        ui.key(ENTER)
        self.assertIn("D05   Actions", self.screen(20, 124))
        self.assertEqual(v.prompt_selection(), (5, 4))
        # The incoming link is reachable by mouse too. Hover leaves a
        # pending keyboard selection and the next prompt untouched.
        x, y = next(
            (x, y)
            for y, cells in v.neighbors.hits.items()
            for x, _, (_, _, node) in cells
            if node == 2
        )
        v.mouse(35, x, y, False)
        self.assertIn("› D02", self.screen(20, 124))
        self.assertEqual(v.prompt_selection(), (5, 4))
        v.mouse(0, x, y, False)
        self.assertEqual(v.node, 2)
        ui.key(ESC)
        self.assertEqual(self.screen(20, 124), overview)
        self.assertEqual((frame.viewport, frame.cards), before)
        self.assertEqual(self.composer.work, (3, 4))
        self.assertEqual(version[1], self.board.seq)
        self.assertFalse(ui.bridge.writer)

    def test_enter_shows_the_decision_and_basis_without_moving_targets_on_preview(self):
        self.fork()
        ui, v, b = self.ui, self.view, self.board
        b.change(
            b.rows[1],
            value=dict(
                b.rows[1]["value"],
                decision="Keep participants apart. " * 7,
                reason="Each person appears in several sessions. " * 4,
                impact="Score unseen people.",
            ),
        )
        b.change(
            b.rows[2],
            value=dict(
                b.rows[2]["value"],
                reason="The labels are known.",
                impact="Predict activity.",
            ),
        )
        ui.focus = True
        v.sync()
        v.select(2)
        for overview in (False, True):
            v.canvas.overview = overview
            original = self.screen(30, 155)
            before = b.seq, self.composer.work, v.prompt_selection()
            ui.key(ENTER)
            for height, width in ((30, 155), (18, 92), (22, 60), (13, 121), (12, 79)):
                with self.subTest(overview=overview, height=height, width=width):

                    def show():
                        return self.screen(height, width)

                    initial = show()
                    for text in (
                        "Fit a classifier.",
                        "Why",
                        "The labels are known.",
                        "Impact",
                        "Predict activity.",
                        "D02   Actions",
                        "Work from here",
                        "Explore project",
                        "Working · D03 + D04",
                    ):
                        self.assertIn(text, initial)
                    controls = list(v.controls)
                    hits = v.neighbors.hits.copy()
                    x, y = next(
                        (x, y)
                        for y, cells in hits.items()
                        for x, _, (_, _, node) in cells
                        if node == 1
                    )
                    v.mouse(35, x, y, False)
                    preview = show()
                    self.assertIn("Keep participants apart.", preview)
                    self.assertIn("Score unseen people.", preview)
                    self.assertNotIn("Predict activity.", preview)
                    self.assertEqual(v.neighbors.hits, hits)
                    self.assertEqual(v.controls, controls)
                    v.mouse(35, 0, 0, False)
                    self.assertEqual(show(), initial)
                    ui.key(LEFT)
                    self.assertIn("Score unseen people.", show())
                    ui.key(RIGHT)
                    self.assertEqual(show(), initial)
                    self.assertEqual(
                        (b.seq, self.composer.work, v.prompt_selection()), before
                    )
            ui.key(ESC)
            self.assertEqual(self.screen(30, 155), original)
        self.assertFalse(ui.bridge.writer)

    def test_inline_detail_can_shrink_and_return_to_the_full_scrollable_card(self):
        self.fork()
        ui, v, b = self.ui, self.view, self.board
        b.change(
            b.rows[2],
            value=dict(
                b.rows[2]["value"],
                decision="保留每位参与者的时间顺序。" * 8 + "Final choice.",
                reason="Check each participant separately. " * 5 + "Last reason.",
                impact="Keep original dates. " * 6 + "Last effect.",
            ),
        )
        ui.focus = True
        v.sync()
        v.select(2)
        ui.key(ENTER)
        large = self.screen(30, 155)
        for word in ("Final choice.", "Last reason.", "Last effect."):
            self.assertIn(word, " ".join(large.split()))
        small = self.screen(14, 81)
        for word in ("…", "Why", "Impact", "1. Work from here", "Explore project"):
            self.assertIn(word, small)
        self.assertEqual(self.screen(30, 155), large)
        self.choose_action("Explore project")
        self.choose_action("View details")
        self.assertTrue(v.inspect)
        shown = self.screen(14, 81)
        for _ in range(6):
            if "Last effect." in shown:
                break
            ui.key(PGDN)
            shown += self.screen(14, 81)
        self.assertIn("Last effect.", " ".join(shown.split()))
        ui.key(ESC)
        self.assertEqual(v.prompt_selection(), (2,))
        self.assertEqual(self.composer.work, (3, 4))

    def test_connections_in_short_or_narrow_views_keep_related_reachable(self):
        self.fork()
        v, ui = self.view, self.ui
        self.board.record(
            dict(
                decisions=[
                    dict(
                        decision="\u7d50\u679c " + str(i),
                        reason="Why",
                        impact="Chart",
                        depends_on=[2],
                    )
                    for i in range(16)
                ]
            )
        )
        ui.focus = True
        v.select(2)
        ui.key(ENTER)
        self.assertIn("D05", self.screen(12, 79))
        self.assertIn("Related", self.screen(23, 55))
        ui.key(RIGHT)
        ui.key(RIGHT)
        for rows, cols in ((12, 79), (16, 40), (8, 28), (14, 66), (20, 124)):
            self.assertIn("› D05", self.screen(rows, cols))
        ui.key(LEFT)
        self.assertIn("› 1. Work", self.screen(16, 40))
        ui.key(LEFT)
        self.assertIn("› D01", self.screen(16, 40))
        ui.key(ESC)
        self.assertEqual(v.node, 2)
        self.assertFalse(v.menu)
        self.assertFalse(ui.bridge.writer)

    def test_work_hint_names_the_actual_cards_without_walking_the_graph(self):
        self.fork()
        v, ui, b = self.view, self.ui, self.board
        note = ui.parts.add(2, b.rows[2], "Use the approved model")
        ui.focus = True
        v.sync()
        v.select(note)
        v.picks = {3: None, note: None}
        # No pending reviews. Opening the menu should not consume the iterator.
        path = iter((3, 2, 1))
        with patch("actions.dependency_order", return_value=path):
            ui.key(ENTER)
            self.assertIn("Chat and /goal follow C01 + D03.", self.screen(23, 127))
            self.assertEqual(next(path), 3)
            self.assertNotIn("frontier_path", vars(v.graph))
        ui.key(ENTER)
        self.assertEqual(self.composer.work, (note, 3))

    def test_small_workspace_keeps_the_last_action_and_saved_work_in_view(self):
        self.fork()
        v, ui = self.view, self.ui
        ui.focus = True
        v.select(2)
        v.act("scale")
        self.assertNotIn("0 key", self.screen(12, 79))
        ui.key(ENTER)
        text = self.screen(12, 79)
        title = text.splitlines()[0]
        self.assertIn("Connections", title)
        self.assertNotIn("D02", title)
        self.assertNotIn("Connections", text.splitlines()[-1])
        self.assertIn("Fit a classifier.", title)
        self.assertIn("Working · D03 + D04", title)
        self.assertIn("Why", text.splitlines()[1])
        self.assertIn("Impact", text.splitlines()[2])
        self.assertIn("Chat and /goal follow D02.", text.splitlines()[-1])
        self.assertIn("7. Explore project", text)
        self.assertIn("7. Explore project", self.screen(10, 79))
        self.assertIn("1/7", self.screen(9, 79))
        ui.key(DOWN)
        self.assertIn("2/7", self.screen(9, 79))
        ui.key(RIGHT)
        self.assertIn("D03", self.screen(12, 79).splitlines()[0])
        self.assertEqual(self.composer.work, (3, 4))

    def test_one_sided_connections_use_the_space_for_names_and_clicks(self):
        self.fork()
        ui, v, b = self.ui, self.view, self.board
        title = "Participant classification"
        b.record(
            dict(decisions=[dict(b.rows[2]["value"], id=2, revision=1, title=title)])
        )
        ui.focus = True
        for node in (1, 3):
            v.select(node)
            ui.key(ENTER)
            text = self.screen(12, 79)
            self.assertIn(title, text)
            if node == 1:
                self.assertIn("Chat and /goal follow D01.", text)
            lines = text.splitlines()
            y = next(i for i, line in enumerate(lines) if title in line)
            x = lines[y].index(title) + len(title) - 1
            v.mouse(35, x, y, False)
            self.assertIn("› D02", self.screen(12, 79))
            v.mouse(0, x, y, False)
            self.assertEqual(v.node, 2)
            ui.key(ESC)
        self.assertEqual(self.composer.work, (3, 4))

    def test_connections_only_visit_visible_rows_and_keep_original_revisions(self):
        self.fork()
        v, ui, b = self.view, self.ui, self.board
        ui.focus = True
        v.select(2)
        v.sync()

        class IndexedChildren(list):
            def __iter__(self):
                raise AssertionError("Copied all downstream cards")

        v.graph.children[2] = IndexedChildren([3, 4])
        with patch.object(ui, "card_text", wraps=ui.card_text) as text:
            ui.key(ENTER)
            text.assert_not_called()
            self.assertIn("D03", self.screen(12, 79))
            self.choose_action("More actions")
        before = b.rows[5]["revision"]
        b.change(b.rows[5], key_override=True)
        self.assertNotEqual(b.rows[5]["revision"], before)
        self.assertEqual(v.menu.picker.rows[-1][0].target_revision, before)
        self.choose_action("Remove link to D05")
        self.assertIn("Decision changed", ui.message)
        self.assertEqual(v.graph.related(2), [5])

    def test_overview_previews_only_the_single_actionable_path(self):
        self.fork()
        b, v = self.board, self.view
        self.ui.focus = True
        v.sync()
        v.select(3)
        v.act("scale")
        self.screen(19, 148)
        points = v.canvas.cards.copy()
        self.assertFalse(v.canvas.review_nodes)
        b.record(
            dict(
                decisions=[
                    dict(
                        id=1,
                        revision=1,
                        decision="Use a held-out group.",
                        reason="Why",
                        impact="Result",
                    )
                ]
            ),
            turn="change",
        )
        before = v.prompt_selection(), self.composer.work, b.seq
        self.assertIn("2 to review · 1 for later", self.screen(19, 148))
        self.assertEqual(v.canvas.review, b.path_review(1, 3))
        self.assertEqual(v.canvas.review_nodes, {1, 2, 3})
        self.assertEqual(points, v.canvas.cards)
        x, y = v.canvas.cards[4]
        v.mouse(35, x, v.canvas.offset + y, False)
        self.assertNotIn("for later", self.screen(19, 148))
        self.assertFalse(v.canvas.review_nodes)
        v.mouse(35, 146, 0, False)
        self.assertIn("2 to review", self.screen(19, 148))
        self.assertEqual(before, (v.prompt_selection(), self.composer.work, b.seq))
        self.assertFalse(self.ui.bridge.writer)
        b.record(dict(decisions=[dict(id=3, revision=2, review="keep")]))
        self.assertNotIn("for later", self.screen(19, 148))
        self.assertFalse(v.canvas.review_nodes)

    def test_no_cursor_dependent_columns_lanes_or_ports(self):
        self.fork()
        b, v = self.board, self.view
        b.record(
            dict(
                decisions=[
                    dict(
                        decision="Join the branches",
                        reason="Why",
                        impact="Result",
                        depends_on=[1, 3, 4],
                    ),
                    dict(
                        decision="Export",
                        reason="Why",
                        impact="Result",
                        depends_on=[6, 2],
                    ),
                ]
            ),
            origins=[5],
        )
        self.ui.parts.add(2, b.rows[2], "Question about training")
        self.ui.focus = True
        for overview in (False, True):
            v.canvas.overview = overview
            v.select(2)
            self.screen(38, 267)
            layout = v.canvas.layout
            self.assertEqual(set(layout.pos), set(v.canvas.cards))
            original = (layout.pos.copy(), v.canvas.viewport, v.canvas.cards.copy())
            for n in layout.pos:
                v.select(n)
                text = self.screen(38, 267)
                self.assertIs(layout, v.canvas.layout)
                self.assertEqual(
                    original, (layout.pos, v.canvas.viewport, v.canvas.cards)
                )
                self.assertNotRegex(text, r"[▶▷◀◁╎╌\u2800-\u28ff]")
                if overview:
                    diagram = "".join(
                        x.split(" │ ")[0] for x in text.splitlines()[2:-1]
                    )
                    self.assertFalse(any(ch.isalnum() for ch in diagram))
                    self.assertIn(v.canvas.body(v, n), text)
                    self.assertEqual(diagram.count("◉"), 1)
                    v.canvas.pixels = True
                    self.screen(38, 267)
                    self.assertEqual(original[2], v.canvas.cards)
                    v.canvas.pixels = False

    def test_editor_and_zoom_roundtrip_do_not_pan_the_map(self):
        v, ui = self.view, self.ui
        self.board.record(
            dict(
                decisions=[
                    dict(decision=f"Choice {n}", reason="why", impact="effect")
                    for n in range(1, 31)
                ]
            )
        )
        ui.focus = True
        self.screen(12, 99)
        v.select(18)
        self.screen(12, 99)
        v.act("scale")
        self.screen(12, 99)
        frame = v.canvas
        first = frame.viewport, frame.cards.copy()
        v.select(min(frame.cards))
        self.screen(12, 99)
        self.assertEqual((frame.viewport, frame.cards), first)
        ui.key(ENTER)
        self.choose_action("Edit decision")
        self.assertTrue(ui.editing)
        v.render(50, 100)
        ui.key(ESC)
        self.screen(12, 99)
        self.assertEqual((frame.viewport, frame.cards), first)
        v.act("scale")
        self.screen(12, 99)
        v.act("scale")
        self.screen(12, 99)
        self.assertEqual((frame.viewport, frame.cards), first)
        self.screen(2, 99)
        self.assertFalse(v.pointing)
        self.screen(12, 99)
        self.assertTrue(v.pointing)
        self.assertEqual((frame.viewport, frame.cards), first)

    def test_overview_handles_narrow_resizes_and_pan_at_edges_only(self):
        v, b = self.view, self.board
        b.record(
            dict(
                decisions=[
                    dict(
                        decision=f"Step {n}",
                        reason="why",
                        impact="effect",
                        depends_on=[n - 1] if n > 1 else [],
                    )
                    for n in range(1, 31)
                ]
            )
        )
        self.ui.focus = True
        self.screen(16, 71)
        v.act("scale")
        for h, w in [(3, 1), (8, 8), (5, 12), (9, 32), (12, 79), (20, 148)]:
            for n in (1, 16, 30):
                v.select(n)
                self.screen(h, w)
                self.assertIn(n, v.canvas.cards)
                self.assertEqual(len(v.canvas.points), len(v.canvas.cards))
        for overview in (False, True):
            v.canvas.overview = overview
            v.select(1)
            self.screen(16, 71)
            columns = v.canvas.viewport[2]
            self.assertLess(columns, 30)
            self.assertGreaterEqual(columns, 2)
            for n in range(1, 31):
                v.select(n)
                self.screen(16, 71)
                self.assertEqual(v.canvas.origin[0], max(0, n - columns))
                self.assertIn(n, v.canvas.cards)

    def test_pan_translates_the_same_cells_even_across_a_long_shortcut(self):
        v, b = self.view, self.board
        decisions = [
            dict(
                decision=f"Step {n}" if n != 3 else "A longer decision " * 6,
                reason="Why",
                impact="Effect",
                depends_on=[n - 1] if n > 1 else [],
            )
            for n in range(1, 25)
        ]
        decisions[-1]["depends_on"].append(1)
        b.record(dict(decisions=decisions))
        self.ui.focus = True
        for overview in (False, True):
            frame = v.canvas
            frame.overview = overview
            v.select(1)
            self.screen(19, 62)
            cols = frame.viewport[2]
            self.assertGreaterEqual(cols, 2)
            self.assertLess(cols + 1, 24)
            old = frame.cards.copy()
            if not overview:
                bands = frame.bands.copy()
            v.select(cols + 1)
            self.screen(19, 62)
            self.assertNotIn(1, frame.cards)
            self.assertNotIn(24, frame.cards)
            self.assertEqual(frame.origin, (1, 0))
            if overview:
                self.assertEqual(
                    {old[n][0] - frame.cards[n][0] for n in range(2, cols + 1)}, {2}
                )
            else:
                self.assertEqual(frame.bands, bands)
            layout = frame.layout
            visible = layout.visible_routes(frame.cards, frame.viewport)
            self.assertIn((1, 24, "dependency"), [layout.edges[i] for i in visible])

    def test_branch_preview_restores_the_whole_join_and_never_commits_it(self):
        self.fork()
        b, ui, v, c = self.board, self.ui, self.view, self.composer
        child = dict(
            decision="Plot each person", reason="Why", impact="Chart", depends_on=[2]
        )
        b.record(dict(decisions=[child]), origins=[4, 3])
        b.record(dict(decisions=[dict(child, decision="Separate report")]), origins=[3])
        c.use([3, 4])
        self.screen(20, 100)
        ui.focus = True
        ui.key(ENTER)
        self.assertIn("Preview branch D06", self.screen(12, 79))
        self.choose_action("Preview branch D06")
        self.assertEqual(v.prompt_selection(), (6,))
        ui.key(ENTER)
        self.choose_action("Explore project")
        self.choose_action("Return from branch")
        self.assertIsNone(v.prompt_selection())
        b.record({"decisions": [dict(child, decision="Second plot")]}, origins=[3, 4])
        ui.key(ENTER)
        self.choose_action("Branches from D03 + D04")
        self.assertEqual(len(v.menu.picker.rows), 2)
        heading = self.screen(14, 96).splitlines()[0].split("Working")[0]
        self.assertEqual(heading.strip(), "‹ Branches from D03 + D04 · 2")
        self.assertIn("D06", v.menu.picker.rows[1][1])
        ui.key(ESC)
        ui.key(ESC)
        self.assertIsNone(v.prompt_selection())
        v.select(4)
        v.picks = {3: None}
        ui.key(ENTER)
        self.choose_action("Branches from D04 + D03")
        self.choose_action("D06")
        self.assertEqual(v.prompt_selection(), (6,))
        self.assertEqual(c.work, (3, 4))
        ui.key(ENTER)
        self.choose_action("Explore project")
        self.choose_action("Return from branch")
        self.assertEqual(v.prompt_selection(), (4, 3))
        self.assertEqual(c.work, (3, 4))
        self.assertFalse(ui.bridge.writer)

    def origin_cards(self):
        from patch_paths import PathIndex, TurnPatches

        self.fork()
        b = self.board
        b.files = PathIndex(b.home)
        paths = TurnPatches()
        for name, sources in (
            ("scores.py", [4, 3]),
            ("print.py", [3]),
            ("other.py", [3, 4, 5]),
        ):
            paths.begin(dict(id=name, status="inProgress"), sources)
            paths.complete(
                b.home,
                dict(
                    id=name,
                    status="completed",
                    changes=[dict(path=name, kind=dict(type="update"))],
                ),
            )
        with b.write() as db:
            paths.store(db, "edit", b.files.workspace)
        for text, start in (("Table", [3, 4]), ("Chart", [4, 3]), ("Other", [3])):
            b.record(
                dict(
                    decisions=[
                        dict(
                            decision=text, reason="Why", impact="Report", depends_on=[2]
                        )
                    ]
                ),
                origins=start,
            )
        self.composer.use((6, 7))
        self.screen(15, 99)
        self.ui.focus = True

    def test_origin_preview_is_lazy_reversible_and_keeps_the_original_join(self):
        self.origin_cards()
        b, c, ui, v = self.board, self.composer, self.ui, self.view
        before = c.work, v.prompt_selection(), b.seq
        self.assertEqual(before[:2], ((6, 7), None))
        with patch.object(b.files, "groups", wraps=b.files.groups) as lookup:
            ui.key(ENTER)
            self.assertNotIn("Preview with", self.screen(15, 99))
            lookup.assert_not_called()
            self.choose_action("More actions")
            self.assertTrue(lookup.called)
        ui.key(END)
        text = self.screen(13, 79)
        self.assertIn("Preview with D03 + D04", text)
        self.assertIn("+2 decisions · +2 file hints · scores.py", text)
        self.assertNotIn("other.py", text)
        ui.key(ESC)
        ui.key(ESC)
        self.assertEqual((c.work, v.prompt_selection(), b.seq), before)
        ui.key(ENTER)
        self.choose_action("More actions")
        v.mouse(0, *self.point("Preview with D03"), False)
        self.assertEqual(v.prompt_selection(), (6, 7, 3, 4))
        self.assertIn("D06 + D07 + D03 + D04", self.screen(13, 79))
        self.assertFalse(c.native_pages or c.input_pages or ui.bridge.writer)
        data = c.portable_selection(v.prompt_selection())[0]
        files = {p["path"]: p["nodes"] for p in data["past_patches"]}
        self.assertEqual(files, {"scores.py": ["D04", "D03"], "print.py": ["D03"]})
        ui.key(ENTER)
        self.choose_action("Explore project")
        self.choose_action("Return from branch")
        self.assertEqual((c.work, v.prompt_selection(), b.seq), before)
        self.assertNotIn("past_patches", c.portable_selection(c.work)[0])

    def test_changed_or_ambiguous_origins_cannot_expand_a_preview(self):
        from actions import OriginTarget
        from branch_pages import origin_preview

        self.origin_cards()
        b, c, ui, v = self.board, self.composer, self.ui, self.view
        self.assertIsNone(origin_preview(b, (6, 7), (), 3))
        self.assertIsNone(origin_preview(b, (6, 8), (), 8))
        self.assertIsNone(origin_preview(b, (6, -1), (), 8))
        self.assertIsNone(origin_preview(b, (6,), {"scores.py"}, 8))
        ui.bridge.native = False
        self.assertIsNotNone(OriginTarget.option(v))
        self.assertIn("Chat only", self.screen(13, 79))
        ui.bridge.native = True
        stale = OriginTarget.option(v)[0]
        v.select(7)
        v.picks = {6: None}
        with self.assertRaisesRegex(ValueError, "changed"):
            stale.open(v)
        fresh = OriginTarget.option(v)[0]
        c.patches.replaced.add("scores.py")
        with self.assertRaisesRegex(ValueError, "changed"):
            fresh.open(v)
        c.patches.replaced.clear()
        self.assertEqual(fresh, OriginTarget.option(v)[0])
        b.correct(b.rows[3], "Change the metric.")
        self.assertIsNone(OriginTarget.option(v))
        with self.assertRaisesRegex(ValueError, "changed"):
            fresh.open(v)
        self.assertEqual((v.prompt_selection(), c.work), ((7, 6), (6, 7)))
        self.assertFalse(v.trail or ui.bridge.writer)

    def test_wide_fork_renders_visible_cards_and_rejects_a_changed_target(self):
        from board import Board

        self.fork()
        b, ui, v = self.board, self.ui, self.view
        b.record(
            dict(
                decisions=[
                    dict(
                        decision=f"Plot {i} participants", reason="Why", impact="Chart"
                    )
                    for i in range(28)
                ]
            ),
            origins=[2],
        )
        ui.focus = True
        v.select(2)
        ui.key(ENTER)
        ui.key(RIGHT)
        self.assertEqual(v.neighbors.current[0], "Downstream")
        ui.key(RIGHT)
        self.assertEqual(v.neighbors.current[0], "Derived")
        for _ in range(20):
            ui.key(DOWN)
        self.assertEqual(v.neighbors.current[2], 26)
        for height in (9, 12, 31, 48):
            self.assertIn("D26", " ".join(v.render(height, 55)))
        other = Board(b.home, b.thread)
        other.correct(other.rows[26], "Replace the chart")
        ui.key(ENTER)
        self.assertIn("Connections changed", ui.message)
        self.assertEqual(v.prompt_selection(), (2,))
        self.assertFalse(v.trail)

    def test_join_offers_distinct_reviews_and_rejects_a_stale_menu(self):
        self.fork()
        b, ui, v = self.board, self.ui, self.view
        b.record(
            dict(
                decisions=[
                    dict(id=3, revision=1, depends_on=[2, 5]),
                    dict(
                        decision="Average across folds",
                        reason="Compare reports",
                        impact="Joint result",
                        depends_on=[3, 4],
                    ),
                ]
            )
        )
        # D01 retains the join. The new edit at D05 is reachable on its
        # own even though every downstream choice already belongs to D01.
        b.correct(b.rows[1], "First change")
        b.correct(b.rows[5], "Second change")
        ui.focus = True
        v.select(6)
        v.act("scale")
        self.assertNotIn("for later", self.screen(19, 148))
        self.assertEqual(len(list(b.path_reviews(6))), 2)
        self.assertFalse(v.canvas.review_nodes)
        v.act("scale")
        ui.key(ENTER)
        ui.key(DOWN)
        ui.key(ENTER)
        options = v.menu.picker.rows
        self.assertEqual(
            [r[1] for r in options], ["Review from D01", "Review from D05"]
        )
        ui.key(DOWN)
        ui.key(ENTER)
        self.assertEqual(ui.dialog.number, 5)
        self.assertEqual([r["id"] for r in ui.dialog.pending(ui)], [5])
        ui.key(ESC)
        self.assertEqual(v.node, 6)
        ui.key(ENTER)
        ui.key(DOWN)
        ui.key(ENTER)
        ui.key(DOWN)
        # A different process can replace the edit while actions are open.
        from board import Board

        other = Board(b.home, b.thread)
        other.correct(other.rows[5], "Third change")
        ui.key(ENTER)
        self.assertFalse(ui.dialog)
        self.assertIn("review changed", ui.message.lower())
        self.assertFalse(ui.bridge.writer)

    def test_rule_labels_stay_whole_and_quotes_cannot_control_the_terminal(self):
        self.fork()
        quote = "按人汇总。\n\x1b[2J\u202e" + "指标" * 70
        texts = (quote, *[f"Limit {i}." for i in range(7)])
        self.board.record(
            dict(decisions=[], intents=[dict(quote=q, nodes=[3, 4]) for q in texts]),
            turn="start",
            texts=texts,
        )
        wide = self.screen(27, 148)
        self.assertIn("D03+D04  按人汇总。", wide)
        self.assertNotIn("\x1b", wide)
        self.assertNotIn("\u202e", wide)
        self.assertEqual(self.board.intents[1]["quote"], quote)
        for cols in range(32, 81):
            with self.subTest(cols=cols):
                text = self.screen(12, cols)
                line = next(s.strip() for s in text.splitlines() if "Rules" in s)
                self.assertRegex(line, r"^Rules(?:  I\d\d→D03\+D04)+ \+\d+$")
                shown, hidden = line.count("→"), int(line.rsplit("+", 1)[-1])
                self.assertEqual(shown + hidden, len(texts))

    def test_bumping_a_graph_edge_keeps_all_working_tips(self):
        self.fork()
        self.screen(12, 79)
        self.ui.command("")
        self.ui.key(RIGHT)
        self.assertEqual(self.view.node, 3)
        self.assertFalse(self.view.browsed)
        self.assertIn("Context   D03 D04 D02 D01", self.screen(12, 79))
        self.assertIsNone(self.view.prompt_selection())
        self.assertEqual(self.composer.work, (3, 4))

    def test_short_split_still_shows_focus_and_escape(self):
        self.fork()
        self.screen(1, 12)
        self.ui.command("")
        self.assertIn("Esc  D03", self.screen(1, 12))
        self.ui.key(DOWN)
        for h in (1, 2):
            screen = self.screen(h, 45)
            self.assertIn("Esc Chat", screen)
            self.assertIn("D04  Share validation", screen)
        self.ui.key(ESC)
        self.assertIn("Next input · D04", self.screen(2, 45))
        self.assertEqual(self.composer.work, (3, 4))

    def test_narrow_resize_and_text_in_unused_rows(self):
        self.fork()
        text = "Include a stratified estimate of performance on each held-out subject."
        self.board.record(
            dict(
                decisions=[
                    dict(
                        id=2,
                        revision=1,
                        decision=text,
                        title="Metrics",
                        reason="Why",
                        impact="Result",
                    )
                ]
            )
        )
        self.view.select(2)
        screen = self.screen(20, 40)
        self.assertIn("subject.", screen)
        self.assertEqual(screen, self.screen(20, 40))
        self.assertEqual(self.view.canvas.viewport[3], 1)
        self.ui.parts.add(2, self.board.rows[2], chr(0x4E2D) * 80)
        self.view.select(-1)
        for rows, cols in (
            (3, 1),
            (12, 2),
            (5, 12),
            (9, 32),
            (15, 53),
            (25, 80),
            (32, 148),
        ):
            self.screen(rows, cols)
            self.assertIn(self.view.node, self.view.canvas.cards)

    def test_empty_map_then_scroll_with_keyboard_and_mouse(self):
        self.assertIn("No active decisions", self.screen(10, 38))
        v = self.view
        self.board.record(
            dict(
                decisions=[
                    dict(
                        decision=f"Step {n}",
                        reason="Why",
                        impact="Result",
                        depends_on=[n - 1] if n > 1 else [],
                    )
                    for n in range(1, 31)
                ]
            )
        )
        screen = self.screen(16, 80)
        bar = v.bar
        self.assertIn("29–30 / 30", screen.splitlines()[bar.row])
        v.mouse(0, 0, bar.row, False)
        self.screen(16, 80)
        self.assertEqual(v.canvas.origin[0], 0)
        v.mouse(0, 0, bar.row, True)
        for key in (RIGHT, RIGHT, LEFT):
            v.key(key)
            self.screen(14, 38)
            self.assertIn(v.node, v.canvas.cards)
        self.assertEqual(self.composer.work, ())

    def test_first_turn_shows_delivered_tips_before_the_position_is_saved(self):
        c = self.composer
        c.project("new", 128000)
        c.received_prompt = True
        first = dict(decision="Split by person", reason="Why", impact="Effect")
        batch = [first, dict(first, decision="Audit folds", depends_on=[1])]
        result = self.board.record(dict(decisions=batch))
        c.changed({}, result["saved"])
        self.assertNotIn("D02", self.screen(16, 83).splitlines()[0])
        c.project("new", 128000)
        for width in (37, 79, 148):
            title = self.screen(18, width).splitlines()[0]
            self.assertIn("This turn · D02", title)
            self.assertNotIn("Working", title)
        self.assertFalse(c.work)
        c.finish("new", True)
        self.assertIn("Working · D02", self.screen(18, 79).splitlines()[0])

    def test_empty_workspace_reserves_only_visible_rows(self):
        v, ui, b = self.view, self.ui, self.board
        height = v.context_preview.workspace_height
        b.organize = True
        self.assertEqual(height(v, 24, 79), 3)
        self.assertNotIn("earlier choices", self.screen(3, 79))
        ui.bridge.has_history = True
        for width in (38, 79, 147):
            h = height(v, 24, width)
            self.assertLessEqual(h, 5)
            text = self.screen(h, width)
            self.assertIn("No active decisions", text)
            self.assertIn("earlier choices", " ".join(text.split()))
            self.assertTrue(all(row.strip() for row in text.splitlines()))
            ui.focus = True
            self.assertEqual(height(v, 24, width), h)
            self.assertIn("Esc Chat", self.screen(h, width))
            ui.key(ESC)
        self.assertFalse(ui.bridge.writer)

    def test_compact_reply_counts_keep_omissions_and_recall(self):
        self.fork()
        c, v = self.composer, self.view
        for node in (3, 5):
            c.use([node])
            c.project(str(node), 128000, 1)
            c.reply = "Private answer"
            c.finish(str(node), True)
        c.use([3, 5])
        c.project("both", 128000, 1)
        text = self.screen(12, 96)
        self.assertIn("Index ≈ 2", text)
        self.assertNotIn("2 in", text)
        self.assertNotIn("0 out", text)
        self.assertNotIn("0 recall", text)
        v.select(3)
        text = self.screen(12, 96)
        self.assertIn("Index ≈ 2 · 1 out", text)
        self.assertNotIn("Private answer", text)
        self.assertEqual(c.work, (3, 5))

    def test_narrow_long_path_shows_the_selection_and_reply_change(self):
        self.board.record(
            dict(
                decisions=[
                    dict(
                        decision=f"Measure split {i}.",
                        reason="Why",
                        impact="Result",
                        depends_on=[i - 1] if 1 < i <= 14 else [],
                    )
                    for i in range(1, 16)
                ]
            )
        )
        c, v = self.composer, self.view
        for n in (1, 15):
            c.use([n])
            c.project(str(n), 128000)
            c.reply = "Private answer"
            c.finish(str(n), True)
        c.project("active", 128000, assistant_turns=["1", "15"], complete_window=True)
        self.screen(10, 67)
        self.ui.focus = True
        v.select(14)
        small = self.screen(10, 67)
        self.assertIn("Preview   D14   14 decisions", small)
        self.assertIn("+14 −1", small)
        self.assertIn("Replies  1 in · 1 out", small)
        self.assertNotIn("D13 D12 D11", small)
        self.assertNotIn("pending", small)
        self.assertIn("14 added · 1 removed", self.screen(25, 147))
        # On a short path the list of all six IDs must yield to the
        # change and reply counts before those disappear.
        v.select(6)
        compact = self.screen(10, 61)
        self.assertIn("Preview   D06", compact)
        self.assertIn("+6 −1", compact)
        self.assertIn("Replies  1 in · 1 out", compact)
        v.select(14)
        self.ui.key(ENTER)
        self.assertIn("D13", self.screen(10, 67))
        self.assertEqual(c.work, (15,))

    def test_empty_workspace_shows_restore_and_read_only_reason(self):
        v, ui, b = self.view, self.ui, self.board
        height = v.context_preview.workspace_height
        self.fork()
        v.sync()
        v.act("scale")
        ui.command("clear")
        ui.key("y")
        ui.message = ""
        ui.focus = True
        text = self.screen(height(v, 24, 79), 79)
        self.assertIn("/decisions undo", text)
        self.assertIn("Enter Restore", text)
        self.assertNotIn("Nodes only", text)
        ui.key(ENTER)
        v.sync()
        self.assertEqual(len(v.graph.timeline), 5)
        ui.command("clear")
        ui.key("y")
        b.read_only = "Cannot verify MCP settings. Resume to retry."
        text = self.screen(height(v, 24, 38), 38)
        self.assertIn(b.read_only, " ".join(text.split()))
        self.assertNotIn("Restore", text)

    def test_hidden_context_does_not_consult_history_or_plan_the_selection(self):
        self.fork()
        self.ui.focus = True
        self.view.select(2)
        with (
            patch.object(
                self.composer, "request_history", wraps=self.composer.request_history
            ) as history,
            patch.object(self.composer, "plan", wraps=self.composer.plan) as plan,
        ):
            self.screen(7, 80)
            self.view.act("pick")
            self.view.select(3)
            self.assertIn("Preview   D03 + D02", self.screen(8, 80))
            history.assert_not_called()
            plan.assert_not_called()
            self.assertIn("Preview", self.screen(13, 80))
            history.assert_called_once()
            plan.assert_called_once()
            self.assertEqual(plan.call_args.args[0], (3, 2))

    def test_zoom_clicks_preserve_chat_work_selection_and_keyboard_navigation(self):
        self.fork()
        ui, v = self.ui, self.view
        v.select(2)
        ui.focus = True
        state = v.prompt_selection(), self.composer.work, self.board.seq
        x, y = self.point("Zoom out", 12, 79)
        v.mouse(0, x + 7, y, False)
        # A repeated click before the next frame cannot undo the change.
        v.mouse(0, x + 7, y, False)
        self.assertTrue(v.canvas.overview)
        v.mouse(0, *self.point("Nodes only", 12, 79), False)
        self.assertIs(ui.dialog.canvas, v.canvas)
        self.assertFalse(v.canvas.tmux_images)
        ui.key(ESC)
        self.assertEqual(self.point("Zoom in", 12, 79), (x, y))
        v.mouse(0, x, y, False)
        self.assertFalse(v.canvas.overview)
        self.assertEqual(
            state, (v.prompt_selection(), self.composer.work, self.board.seq)
        )
        self.assertFalse(ui.bridge.writer)
        self.assertNotIn("Zoom", self.screen(12, 40))
        self.assertNotIn("scale", {c[-1] for c in v.controls})
        ui.key(ENTER)
        self.choose_action("Zoom out")
        self.assertTrue(v.canvas.overview)
        ui.key(ESC)
        self.assertFalse(ui.captured)
        self.assertNotIn("Zoom", self.screen(12, 79))
        self.assertFalse(v.controls)
        self.assertEqual(
            state, (v.prompt_selection(), self.composer.work, self.board.seq)
        )

    def test_zoom_targets_only_cover_complete_visible_labels(self):
        self.fork()
        ui, v = self.ui, self.view
        ui.focus = True
        v.select(2)
        for _ in range(2):
            for h in (1, 2, 3, 12):
                for w in (12, 31, 47, 48, 50, 55, 56, 60, 79):
                    lines = self.screen(h, w).splitlines()
                    labels = {k: lines[r][a:b] for r, a, b, k in v.controls}
                    self.assertEqual("scale" in labels, v.zoom_label in lines[-1])
                    self.assertEqual("pixels" in labels, v.canvas.map_mode in lines[0])
                    if "scale" in labels:
                        self.assertEqual(labels["scale"], v.zoom_label)
                    if "pixels" in labels:
                        self.assertEqual(labels["pixels"], v.canvas.map_mode)
            v.act("scale")
        ui.message = "Zoom out is unavailable"
        self.screen(12, 79)
        self.assertNotIn("scale", {c[-1] for c in v.controls})

    def test_connections_hint_is_the_same_on_cards_and_maps(self):
        self.fork()
        ui, v = self.ui, self.view
        ui.focus = True
        for _ in range(2):
            hint = self.screen(12, 79).splitlines()[-1]
            self.assertIn("Enter Connections", hint)
            self.assertNotIn("Pixel map", hint)
            ui.key(ENTER)
            self.assertIn("Connections", self.screen(12, 79).splitlines()[0])
            ui.key(ESC)
            v.act("scale")

    def long_path(self):
        self.board.record(
            dict(
                decisions=[
                    dict(
                        decision=f"Choice {n} for the report.",
                        reason="Compare reports",
                        impact="Scoring",
                        depends_on=list(range(1, 11)) if n == 11 else [],
                    )
                    for n in range(1, 12)
                ]
            )
        )
        self.composer.use([11])
        self.screen(12, 79)
        self.ui.focus = True

    def test_a_saved_group_is_listed_once_until_the_input_changes(self):
        self.long_path()
        v, c = self.view, self.composer
        c.use([11, 7])
        for rows, cols in ((12, 79), (27, 148)):
            text = self.screen(rows, cols)
            self.assertIn("Working · D11 + D07", text.splitlines()[0])
            self.assertRegex(text, r"Context +11 decisions")
            self.assertNotIn("Main input", text)
            self.assertEqual(text.count("D11 + D07"), 1)
        # During a turn Main can already be using a new group, with
        # the original cards still listed in the working position.
        with patch.object(type(c), "context_nodes", (11, 6)):
            self.assertIn("Context   D11 + D06", self.screen(12, 79))
            self.assertIn("Main input", self.screen(27, 148))
        v.select(11)
        self.assertIn("Preview   D11", self.screen(12, 79))
        self.assertEqual(c.work, (11, 7))

    def test_long_path_highlights_changes_but_details_follow_the_request(self):
        self.long_path()
        v, b, c = self.view, self.board, self.composer
        text = "Keep a separate row for each reporting period."
        b.record(
            dict(decisions=[], intents=[dict(quote=text, nodes=[1])]),
            turn="seed",
            texts=(text,),
        )
        # D10 is the last prerequisite in the packet, newly visible here.
        c.use(range(1, 9))
        v.select(11)
        state = (c.work, v.prompt_selection(), b.seq, c.basis)
        column = self.screen(40, 168)
        self.assertIn("11 decisions", column)
        self.assertIn("● D11", column)
        self.assertIn("↳ D10", column)
        self.assertIn("+5 more · View details", column)
        self.assertNotIn("↳ D08", column)
        self.assertIn("reporting period.", column)
        self.ui.key(ENTER)
        self.choose_action("Explore project")
        self.choose_action("View details")
        detail = ANSI.sub("", "\n".join(v.render(64, 86)))
        self.assertEqual(
            re.findall(r"[●↳] (D\d+)", detail),
            ["D11", *(f"D{i:02d}" for i in range(1, 11))],
        )
        self.assertEqual(detail.count(text), 1)
        self.ui.key(ESC)
        x, y = self.point("View details", 40, 168)
        v.mouse(0, x, y, False)
        self.assertTrue(v.inspect)
        v.mouse(0, *self.point("Esc Back", 40, 168), False)
        self.assertFalse(v.inspect)
        self.assertEqual(self.screen(40, 168), column)
        self.assertEqual((c.work, v.prompt_selection(), b.seq, c.basis), state)
        self.assertFalse(self.ui.bridge.writer)

    def test_context_and_preview_open_the_same_details_from_either_layout(self):
        self.fork()
        ui, v, c = self.ui, self.view, self.composer
        for size in ((12, 79), (24, 149)):
            v.browsed = ui.focus = False
            self.screen(*size)
            self.assertFalse(any(hit[-1] == "details" for hit in v.controls))
            ui.focus = True
            for title in ("Context", "Preview"):
                if title == "Preview":
                    v.select(2)
                frame = self.screen(*size)
                x, y = self.point(title, *size)
                before = v.node, v.prompt_selection(), c.work, self.board.seq
                v.mouse(0, x + len(title), y, False)
                v.mouse(35, x, y, False)
                v.mouse(0, x, y, True)
                self.assertFalse(v.inspect)
                with patch.object(c, "plan", side_effect=AssertionError):
                    v.mouse(0, x + len(title) - 1, y, False)
                    self.assertTrue(v.inspect)
                    self.assertIn("Esc Back", self.screen(*size))
                    ui.key(ESC)
                    self.assertEqual(self.screen(*size), frame)
                self.assertEqual(
                    (v.node, v.prompt_selection(), c.work, self.board.seq), before
                )
        self.assertFalse(ui.bridge.writer)

    def test_context_hit_follows_a_selection_and_disappears_with_the_label(self):
        self.fork()
        ui, v = self.ui, self.view
        ui.focus = True
        v.select(2)
        v.act("pick")
        v.select(3)
        x, y = self.point("Preview", 14, 79)
        text = self.screen(14, 79)
        self.assertNotIn("Selected", text)
        self.assertIn("D03 + D02", text.splitlines()[y])
        v.mouse(0, x, y, False)
        self.assertTrue(v.inspect)
        ui.key(ESC)
        self.assertEqual(v.prompt_selection(), (3, 2))
        v.mouse(0, *self.point("Preview", 8, 79), False)
        self.assertTrue(v.inspect)
        ui.key(ESC)
        self.assertNotIn("Preview", self.screen(7, 79))
        self.assertFalse(any(hit[-1] == "details" for hit in v.controls))

    def test_context_click_lands_on_the_list_in_a_stacked_inspector(self):
        self.long_path()
        v, ui = self.view, self.ui
        for width in (67, 99, 100, 157):
            frame = self.screen(10, width)
            v.mouse(0, *self.point("Context", 10, width), False)
            opened = self.screen(10, width)
            self.assertIn("Main input", opened.splitlines()[0])
            self.assertIn("● D11", opened)
            self.assertEqual("Compare reports" in opened, width >= 100)
            ui.key(HOME)
            top = self.screen(10, width)
            self.assertIn("Choice 11 for the report.", top)
            ui.key(ESC)
            self.assertEqual(self.screen(10, width), frame)
            v.act("details")
            self.assertEqual(self.screen(10, width), top)
            ui.key(ESC)

    def test_details_read_the_projected_choices_in_place_across_resizes(self):
        ui, v, b, c = self.ui, self.view, self.board, self.composer
        bodies = (
            "Keep the test set locked.",
            "Compare the same subjects across folds. " * 3,
            "\u6570\u636e" * 32 + " complete.",
            "Report all results together.",
        )
        b.record(
            dict(
                decisions=[
                    dict(
                        title=f"Setting {n}",
                        decision=body,
                        reason="Why",
                        impact="Result",
                        depends_on=[1, 2, 3] if n == 4 else [],
                    )
                    for n, body in enumerate(bodies, 1)
                ]
            )
        )
        c.use([4])
        c.project("report", 128000, assistant_turns=[], complete_window=True)
        self.screen(19, 139)
        ui.focus = True
        original = self.screen(19, 139)
        state = b.seq, c.work, c.basis, v.prompt_selection()
        request, pages = c.cache, c.native_pages
        with patch.object(c, "plan", side_effect=AssertionError):
            v.mouse(0, *self.point("Context", 19, 139), False)
            start = self.screen(19, 139)
            self.assertIn("↳ D01  Keep the test set locked.", start)
            self.assertNotIn("Setting 1", start)
            self.assertIn("↳ D02  Setting 2", start)
            with patch.object(v, "card_info", side_effect=AssertionError):
                for number in (1, 2, 3):
                    ui.key(DOWN)
                    frame = self.screen(19, 139)
                    if number > 1:
                        self.assertIn(f"── D0{number}", frame)
                        self.assertIn(
                            "".join(bodies[number - 1].split()),
                            "".join(
                                line.split("│")[-1].strip().replace(" ", "")
                                for line in frame.splitlines()
                            ),
                        )
            for width in (79, 147, 99, 100):
                self.assertIn("── D03", self.screen(19, width))
                x, y = self.point("Setting 2", 19, width)
                v.mouse(0, width - 1, y, False)
                v.mouse(35, x, y, False)
                self.assertIn("── D03", self.screen(19, width))
                v.mouse(0, x, y, False)
                self.assertIn("── D02", self.screen(19, width))
                v.mouse(0, *self.point("── D02", 19, width), False)
                self.assertIn("── D02", self.screen(19, width))
                ui.key(DOWN)
            ui.key(ESC)
            self.assertEqual(self.screen(19, 139), original)
            self.assertIsNone(v.inspection)
        self.assertEqual((b.seq, c.work, c.basis, v.prompt_selection()), state)
        self.assertIs(request, c.cache)
        self.assertIs(pages, c.native_pages)
        self.assertFalse(ui.bridge.writer)

        v.act("details")
        point = self.point("Setting 2", 19, 139)
        previous = v.page
        b.change(b.rows[2], needs_review=True)
        v.mouse(0, *point, False)
        self.assertEqual(v.page, previous)
        self.assertIn("↳ D02  Review", self.screen(19, 139))

    def test_edit_the_displayed_input_for_just_the_results_using_it(self):
        self.fork()
        ui, v, b, c = self.ui, self.view, self.board, self.composer
        self.screen(12, 79)
        ui.command("D05+D04+D03")
        before = v.prompt_selection(), c.work, b.seq
        v.mouse(0, *self.point("Preview"), False)
        start = self.screen(18, 125)
        v.mouse(0, *self.point("↳ D01"), False)
        selected = self.screen(18, 125)
        self.assertIn("Review D04 + D03", selected)
        self.assertFalse(ui.editing)
        v.mouse(0, *self.point("Enter Edit D01"), False)
        self.assertEqual(ui.target, 1)
        self.assertIn("Review paths to D04 + D03", self.screen(12, 79))
        ui.key("Split by household")
        ui.key(ENTER)
        self.assertEqual(ui.dialog.path.nodes, (4, 3, 2))
        ui.key(ESC)
        self.assertEqual(ui.text, "Split by household")
        ui.key(ESC)
        self.assertEqual(self.screen(18, 125), selected)
        ui.key(HOME)
        self.assertEqual(self.screen(18, 125), start)
        # Multiple keystrokes can arrive between frames.
        for key in (DOWN, DOWN, DOWN, ENTER):
            ui.key(key)
        self.assertEqual((ui.target, ui.edit_tip, ui.edit_also), (2, 4, (3,)))
        ui.key(ESC)
        for key in (END, ENTER):
            ui.key(key)
        self.assertEqual(ui.target, 1)
        ui.key(ESC)
        ui.key(ESC)
        self.assertEqual((v.prompt_selection(), c.work, b.seq), before)
        self.assertFalse(ui.bridge.writer)

    def test_review_the_displayed_row_for_only_the_results_that_use_it(self):
        self.fork()
        ui, v, b, c = self.ui, self.view, self.board, self.composer
        b.correct(b.rows[1], "Split by site.")
        ui.command("D05+D04+D03")
        before = v.prompt_selection(), c.work, b.seq
        v.act("details")
        for width in (79, 125):
            v.mouse(0, *self.point("↳ D02", 18, width), False)
            selected = self.screen(18, width)
            self.assertIn("For D04 + D03", selected)
            self.assertIn("Enter Review D01", selected)
            v.mouse(0, *self.point("Enter Review D01", 18, width), False)
            self.assertEqual(ui.dialog.path.targets, (4, 3))
            self.assertEqual(ui.dialog.path.nodes, (4, 3, 2, 1))
            self.assertNotIn("D05", "".join(v.render(18, width)))
            self.assertFalse(ui.bridge.writer)
            ui.key(ESC)
            self.assertEqual(self.screen(18, width), selected)
            # The same edit reaches both reports, but this row reaches just one.
            ui.key(UP)
            ui.key(ENTER)
            self.assertEqual(ui.dialog.path.targets, (3,))
            self.assertEqual(ui.dialog.path.nodes, (3, 2, 1))
            self.assertEqual(ui.dialog.path.outside, 1)
            ui.key(ESC)
        self.assertEqual((v.prompt_selection(), c.work, b.seq), before)
        with patch.object(ui.bridge, "review") as send:
            ui.key(ENTER)
            path = ui.dialog.path
            send.assert_not_called()
            ui.key(ENTER)
            send.assert_called_once()
            self.assertEqual(send.call_args.kwargs["path"], path)
            self.assertEqual([r["id"] for r in send.call_args.args[1]], [3, 2, 1])

    def test_a_review_and_a_join_share_two_rows_above_chat(self):
        self.fork()
        ui, v, b, c = self.ui, self.view, self.board, self.composer
        b.correct(b.rows[1], "Split by site.")
        for name, group in [("Preview", "D04+D03"), ("Context", "D03+D04")]:
            ui.command(group)
            with patch.object(c, "plan", side_effect=AssertionError("hidden request")):
                frame = self.screen(12, 79)
                self.assertIn("Review from D01", frame)
                self.assertIn(name + "   " + group.replace("+", " + "), frame)
                v.mouse(0, *self.point(name, 12, 79), False)
                self.assertTrue(v.inspect)
            self.assertIn("Enter Review D01", self.screen(12, 79))
            ui.key(ESC)
            self.assertEqual(self.screen(12, 79), frame)

    def test_review_from_details_rechecks_the_full_selection_and_origin(self):
        self.fork()
        ui, v, b, c = self.ui, self.view, self.board, self.composer
        b.correct(b.rows[1], "Split by site.")
        c.use((5, 3))
        self.screen(12, 79)
        ui.command("")
        v.act("details")
        v.mouse(0, *self.point("↳ D02"), False)
        ui.key(ENTER)
        self.assertEqual(ui.dialog.path.targets, (3,))
        other = type(c)(b)
        other.use((3, 4))
        with patch.object(ui.bridge, "review") as send:
            ui.key(ENTER)
            self.assertIn("Working selection changed", ui.message)
            other.use((5, 3))
            b.record(dict(decisions=[dict(id=2, revision=2, review="keep")]))
            ui.key(ENTER)
            self.assertIn("Inputs changed", ui.message)
            send.assert_not_called()
        ui.key(ESC)
        self.assertIn("Enter Edit D02", self.screen(18, 125))

    def test_detail_draft_rechecks_the_whole_saved_group_at_every_step(self):
        self.fork()
        ui, v, b, c = self.ui, self.view, self.board, self.composer
        other = type(c)(b)
        c.use((5, 3))
        self.screen(12, 79)
        ui.command("")
        v.mouse(0, *self.point("Context"), False)
        v.mouse(0, *self.point("↳ D02"), False)
        self.assertIn("Enter Edit D02", self.screen(18, 125))
        before = b.seq
        for step in ("open", "preview", "apply"):
            other.use((4, 3))
            ui.key(ENTER)
            self.assertIn("Working selection changed", ui.message)
            self.assertIn("Working selection changed", "".join(v.render(18, 125)))
            self.assertEqual(bool(ui.editing), step != "open")
            self.assertEqual(bool(ui.dialog), step == "apply")
            if step == "apply":
                break
            c.use((5, 3))
            ui.key(ENTER)
            if step == "open":
                self.assertEqual((ui.edit_tip, ui.edit_also), (3, ()))
                ui.key("Fit a smaller classifier")
        self.assertEqual(ui.dialog.path.nodes, (3,))
        self.assertEqual(ui.dialog.path.outside, 1)
        self.assertEqual(ui.text, "Fit a smaller classifier")
        self.assertEqual(b.seq, before)
        self.assertFalse(ui.bridge.writer)

    def test_detail_draft_survives_an_unrelated_change_but_cannot_gain_a_result(self):
        self.fork()
        ui, v, b = self.ui, self.view, self.board
        ui.command("D05+D04+D03")
        v.act("details")
        v.mouse(0, *self.point("↳ D02"), False)
        ui.key(ENTER)
        ui.key("Try a smaller classifier")
        b.change(b.rows[5], key_override=True)
        ui.key(ENTER)
        self.assertEqual(ui.dialog.path.targets, (4, 3))
        b.record(dict(decisions=[dict(id=5, revision=2, depends_on=[2])]))
        ui.key(ENTER)
        self.assertIn("Inputs changed", ui.message)
        self.assertEqual(ui.dialog.path.targets, (4, 3))
        self.assertFalse(ui.bridge.writer)
        ui.key(ESC)
        self.assertEqual(ui.text, "Try a smaller classifier")

    def test_card_and_oversized_inputs_are_readable_to_the_last_line(self):
        ui, v, b, c = self.ui, self.view, self.board, self.composer
        b.record(
            dict(
                decisions=[
                    dict(
                        title="Limits",
                        decision="Bound each group. " * 11 + "Input end.",
                        reason="Why",
                        impact="Result",
                    ),
                    dict(
                        title="Method",
                        decision="Group the same subjects. " * 4,
                        reason="Why",
                        impact="Result",
                    ),
                    dict(
                        title="Report",
                        decision="Show the groups.",
                        depends_on=[1, 2],
                        reason="\u6570\u636e" * 196,
                        impact="Card end.",
                    ),
                ]
            )
        )
        c.use([3])
        self.screen(12, 119)
        ui.focus = True
        v.act("details")
        start = self.screen(12, 119)
        self.assertIn("D03  Report", start.splitlines()[0])
        seen = []
        for _ in range(64):
            seen.append(self.screen(12, 119))
            ui.key(DOWN)
        for text in ("Input end.", "── D02", "Card end."):
            self.assertTrue(any(text in screen for screen in seen), text)
        ui.key(END)
        self.assertIn("Card end.", self.screen(12, 119))
        v.mouse(0, *self.point("Input end.", 12, 119), False)
        ui.key(ENTER)
        self.assertEqual(ui.target, 1)
        ui.key(ESC)
        self.assertIn("Input end.", self.screen(12, 119))
        ui.key(HOME)
        self.assertEqual(start.splitlines()[0], self.screen(12, 119).splitlines()[0])

    def test_open_input_list_follows_a_changed_packet_without_loading_pages(self):
        self.long_path()
        v, b, c = self.view, self.board, self.composer
        c.project("work", 128000)
        v.act("details")
        self.assertIn("↳ D10  Choice 10 for the report.", self.screen(25, 147))
        v.mouse(0, *self.point("↳ D10", 25, 147), False)
        self.assertIn("Enter Edit D10", self.screen(25, 147))
        packet = c.project("work", 8192)["context"]
        self.assertGreater(packet["omitted_count"], 0)
        self.assertTrue(
            any(item.get("status") == "read_details" for item in packet["choices"])
        )
        with patch.object(c, "plan", side_effect=AssertionError):
            self.ui.key(ENTER)
            self.assertFalse(self.ui.editing)
            self.assertIn("Inputs changed", self.ui.message)
            frame = self.screen(25, 147)
            self.assertIn("ID only · budget", frame)
            self.assertNotIn("Choice 10 for the report.", frame)
            self.assertNotIn("D10", v.inspection.targets)
            for item in packet["choices"]:
                n = int(item["id"][1:])
                if "decision" not in item:
                    self.assertNotIn(f"Choice {n} for the report.", frame)
        b.change(b.rows[10], needs_review=True)
        c.project("work", 128000)
        frame = self.screen(25, 147)
        self.assertNotIn("Choice 10 for the report.", frame)
        self.assertIn("↳ D10  Review", frame)
        self.assertNotIn("D10", v.inspection.targets)
        self.assertNotIn("ID only · budget", frame)
        v.mouse(0, *self.point("↳ D10", 25, 147), False)
        self.assertNotIn("Enter", self.screen(25, 147).splitlines()[-1])
        self.ui.key(ENTER)
        self.assertFalse(v.menu or self.ui.dialog or self.ui.editing)

    def test_details_reuse_the_split_and_scroll_both_columns_to_the_end(self):
        self.long_path()
        v = self.view
        for cols in (67, 99, 100, 164):
            for overview in (False, True):
                if v.canvas.overview != overview:
                    v.act("scale")
                before = self.screen(10, cols)
                v.act("details")
                with patch.object(v.canvas, "arrange", side_effect=AssertionError):
                    top = self.screen(10, cols)
                    self.assertIn("Choice 11 for the report.", top)
                    self.assertIn("↑↓ Scroll", top)
                    self.assertNotIn("PENDING", top)
                    self.assertEqual("● D11" in top, cols >= 100)
                    self.assertIsNone(v.bar)
                    self.ui.key(END)
                    end = self.screen(10, cols)
                    self.assertIn("↳ D10", end)
                    self.ui.key(HOME)
                    self.assertEqual(self.screen(10, cols), top)
                self.ui.key(ESC)
                self.assertEqual(self.screen(10, cols), before)
        v.act("timeline")
        v.act("details")
        self.ui.key(ESC)
        self.assertTrue(v.timeline)

    def test_clear_drops_a_selected_note_even_when_the_request_refreshes_first(self):
        self.fork()
        v, b, c = self.view, self.board, self.composer
        note = self.ui.parts.add(2, b.rows[2], "Read the earlier report.")
        c.use([note])
        v.select(3)
        v.picks = {note: None}
        self.ui.focus = True
        self.screen(21, 150)
        v.act("details")
        b.clear(b.seq)
        b.refresh()
        c.parts.refresh()
        empty = self.screen(21, 150)
        self.assertIn("No active decisions", empty)
        self.assertFalse(v.picks or v.inspect or v.prompt_selection())
        v.undo()
        self.screen(21, 150)
        self.assertTrue(v.available(note))
        self.assertFalse(v.picks)

    def test_repeated_frames_avoid_rewrapping_and_forget_replaced_cards(self):
        self.fork()
        v, b = self.view, self.board
        first = self.screen(36, 185)
        with patch("canvas.card_lines", side_effect=AssertionError):
            self.assertEqual(first, self.screen(36, 185))
            v.select(2)
            self.assertIn("┏◇ D02", self.screen(36, 185))
        v.select(3)
        v.picks = {2: None}
        self.assertIn("◆ D02", self.screen(36, 185))
        v.picks.clear()
        self.assertNotIn("◆ D02", self.screen(36, 185))
        b.correct(b.rows[2], "Fit a ranker instead.")
        changed = self.screen(36, 185)
        self.assertIn("Fit a ranker instead.", changed)
        self.assertNotIn("Fit a classifier.", changed)
        for h, w in ((12, 79), (36, 185)):
            expected = self.screen(h, w)
            v.canvas.measure_key = None
            self.assertEqual(self.screen(h, w), expected)

    def test_only_entering_cards_need_wrapping_during_a_pan(self):
        import canvas

        self.board.record(
            dict(
                decisions=[
                    dict(
                        decision=f"Choice {n}",
                        reason="Why",
                        impact="Effect",
                        depends_on=[n - 1] if n > 1 else [],
                    )
                    for n in range(1, 10)
                ]
            )
        )
        self.ui.focus = True
        v = self.view
        v.select(9)
        self.screen(12, 79)
        with patch("canvas.preview", wraps=canvas.preview) as wrap:
            v.select(7)
            warm = self.screen(12, 79)
            self.assertEqual(set(v.canvas.cards), {7, 8})
            self.assertEqual(
                [call.args[0] for call in wrap.call_args_list], ["Choice 7"]
            )
        v.canvas.measure_key = None
        self.assertEqual(warm, self.screen(12, 79))

    def test_connection_header_separates_work_from_a_full_line_of_text(self):
        self.fork()
        v = self.view
        self.ui.focus = True
        v.select(2)
        self.ui.key(ENTER)
        v.menu.text = "汉" * 200
        for cols in (74, 121, 184, 207):
            head = self.screen(24, cols).splitlines()[0]
            self.assertIn("  Working · D03 + D04", head)

    def test_review_and_selection_outrank_ordinary_prerequisites(self):
        self.long_path()
        v, b = self.view, self.board
        b.change(b.rows[10], needs_review=True)
        v.select(11)
        v.picks = {8: None}
        panel = self.screen(34, 164)
        self.assertIn("● D11", panel)
        self.assertIn("● D08", panel)
        self.assertIn("↳ D10  Review", panel)
        self.assertNotIn("↳ D07", panel)
        self.assertIn("10 of 11 decisions", panel)
        self.assertIn("1 decision on request", panel)
        self.assertNotIn("↳ D10  Choice 10", panel)
        v.act("details")
        rows = ANSI.sub("", "\n".join(v.render(70, 84)))
        self.assertIn("↳ D10  Review", rows)
        self.assertNotIn("Choice 10", rows)

    def test_details_keep_unseen_material_and_omitted_decisions_out(self):
        self.long_path()
        v, c, ui = self.view, self.composer, self.ui
        note = ui.parts.add(11, self.board.rows[11], "Check the final report.")
        c.use([note])
        v.select(note)
        active = c.project("work", 8192, assistant_turns=[], complete_window=True)
        plan = active["context"]
        visible = [r["id"] for r in plan["choices"]]
        self.assertGreater(plan["omitted_count"], 0)
        request, pages = c.cache, c.native_pages
        v.act("details")
        with patch.object(c, "plan", side_effect=AssertionError):
            detail = ANSI.sub("", "\n".join(v.render(64, 86)))
        self.assertEqual(re.findall(r"[●↳] (D\d+)", detail), visible)
        self.assertIn(f"{plan['omitted_count']} more on request", detail)
        self.assertNotIn("cursor", detail)
        self.assertFalse(v.inspection.targets)
        self.assertIs(c.cache, request)
        self.assertIs(c.native_pages, pages)
        self.assertEqual(v.prompt_selection(), (note,))

    def test_isolated_card_offers_actions_until_an_attachment_connects_it(self):
        b, ui, v = self.board, self.ui, self.view
        b.record(
            dict(
                decisions=[
                    dict(
                        decision="Separate tests.",
                        reason="Why",
                        impact="Reproducibility",
                    )
                ]
            )
        )
        ui.focus = True
        height = v.context_preview.workspace_height
        self.assertEqual(height(v, 24, 79), 10)
        screen = self.screen(10, 79)
        self.assertIn("Enter Actions", screen)
        self.assertNotIn("Move", screen)
        self.assertNotIn("Standalone decision", screen)
        self.assertNotIn("1 decision", screen)
        ui.key(ENTER)
        menu = self.screen(10, 79)
        self.assertNotIn("Connections", menu)
        self.assertIn("D01   Actions", menu.splitlines()[1])
        self.assertIn("Separate tests.", menu.splitlines()[1])
        self.assertIn("Why", menu)
        self.assertIn("Impact    Reproducibility", menu)
        self.assertIn("5. View details", menu)
        self.assertNotIn("Explore project", menu)
        self.assertNotIn("Zoom out", menu)
        self.assertFalse(menu.splitlines()[-3].strip(" │"))
        self.assertIn("Chat and /goal follow D01.", menu)
        v.menu.text = "按参与者划分\n" * 20
        narrow = self.screen(10, 67)
        self.assertIn("按参与者划分", narrow.splitlines()[1])
        self.assertTrue(narrow.splitlines()[1].rstrip().endswith("…"))
        self.choose_action("More actions")
        actions = {cmd for cmd, _, _ in v.menu.picker.rows}
        self.assertNotIn("pick", actions)
        self.assertTrue({"note", "ask", "mark"} <= actions)
        ui.key(ESC)
        self.choose_action("View details")
        self.assertTrue(v.inspect)
        self.assertIn("Reproducibility", self.screen(10, 79))
        ui.key(ENTER)
        self.choose_action("Close details")
        self.assertFalse(v.inspect)
        ui.parts.add(1, b.rows[1], "Keep the first set.")
        self.assertEqual(height(v, 24, 79), 12)
        self.assertIn("↑↓←→ Move", self.screen(12, 79))
        self.assertIn("Enter Connections", self.screen(12, 79))
        ui.key(ENTER)
        self.assertIn("Attached", self.screen(12, 79))
        self.assertIn("Zoom out", self.screen(12, 79))
        self.choose_action("More actions")
        self.assertIn("pick", [cmd for cmd, _, _ in v.menu.picker.rows])
        ui.key(ESC)
        self.choose_action("Explore project")
        self.assertEqual(
            [cmd for cmd, _, _ in v.menu.picker.rows],
            ["read", "details", "timeline"],
        )
        ui.key(ESC)
        ui.key(ESC)
        v.select(-1)
        ui.key(ENTER)
        self.choose_action("Explore project")
        self.assertEqual(
            [cmd for cmd, _, _ in v.menu.picker.rows],
            ["read", "details", "timeline", "next"],
        )
        self.assertEqual(v.menu.picker.rows[-1][2], "Open · Frontier")

    def test_explore_only_offers_jumps_to_another_decision(self):
        b, ui, v = self.board, self.ui, self.view
        b.record(
            dict(
                decisions=[
                    dict(decision="Split by year", reason="Time", impact="Data"),
                    dict(
                        decision="Report error",
                        reason="Why",
                        impact="Table",
                        depends_on=[1],
                        key=True,
                    ),
                ]
            )
        )
        ui.focus = True
        v.select(1)
        ui.key(ENTER)
        self.choose_action("Accept locally")
        for n in (2, 1):
            v.select(n)
            ui.key(ENTER)
            self.assertNotIn("frontier_path", vars(v.graph))
            self.choose_action("Explore project")
            actions = [cmd for cmd, _, _ in v.menu.picker.rows]
            self.assertEqual(actions[3:], [] if n == 2 else ["next_key"])
            if n == 1:
                _, title, hint = v.menu.picker.rows[-1]
                self.assertIn("D02", title)
                self.assertEqual(hint, "Open · Key · Frontier")
                self.choose_action("Next key decision")
                self.assertEqual(v.node, 2)
                self.assertIsNone(v.menu)
                continue
            ui.key(ESC)
            ui.key(ESC)

    def test_last_card_can_still_leave_each_open_view(self):
        self.board.record(
            dict(
                decisions=[
                    dict(decision="Split by subject.", reason="Sampling", impact="Test")
                ]
            )
        )
        self.ui.focus = True
        v = self.view
        self.screen(10, 79)
        for command, title in (
            ("scale", "Zoom in"),
            ("timeline", "Show map"),
        ):
            v.act(command)
            self.ui.key(ENTER)
            if command != "scale":
                self.choose_action("Explore project")
            self.choose_action(title)
            self.assertFalse(v.timeline or v.canvas.overview)

    def test_tall_terminal_preserves_chat_space_and_stable_split(self):
        v = self.view
        height = v.context_preview.workspace_height
        self.assertEqual(height(v, 110, 245), 3)
        self.fork()
        self.assertEqual(height(v, 24, 79), 12)
        self.assertEqual(height(v, 38, 147), 18)
        top = height(v, 110, 245)
        self.assertLessEqual(top, 30)
        for n in (1, 2, 4, 5):
            v.select(n)
            self.assertEqual(height(v, 110, 245), top)
            self.screen(top, 245)
            self.assertIn(n, v.canvas.cards)
        # Another step along a path does not consume more rows.
        self.board.record(
            dict(
                decisions=[
                    dict(
                        decision="Archive results.",
                        reason="Why",
                        impact="Result",
                        depends_on=[3],
                    )
                ]
            )
        )
        self.assertEqual(height(v, 110, 245), top)
        self.board.record(
            dict(
                decisions=[
                    dict(decision=f"Choice {i}", reason="Why", impact="Result")
                    for i in range(20)
                ]
            )
        )
        self.assertEqual(height(v, 110, 245), 55)

    def test_sparse_map_spends_only_its_own_column_space_on_long_cards(self):
        v, ui = self.view, self.ui
        text = (
            "Set exact precision before calculating the validation metric on a sample. "
            * 2
        )
        # Eight branches at the start, followed by a long single lane.
        self.board.record(
            dict(
                decisions=[
                    dict(
                        title=f"Step {i}",
                        decision=text + "Finished." if i == 15 else f"Inputs {i}.",
                        reason="Why",
                        impact="Effect",
                        depends_on=[1] if i > 20 else [i - 1] if i > 1 else [],
                    )
                    for i in range(1, 29)
                ]
            )
        )
        self.composer.use([15])
        height = v.context_preview.workspace_height
        self.assertEqual(height(v, 81, 206), 30)
        self.screen(19, 147)
        ui.focus = True
        v.select(14)
        lines = self.screen(19, 147).splitlines()
        y = next(i for i, line in enumerate(lines) if "Finished." in line)
        x = lines[y].index("Finished.")
        self.assertNotIn("Inputs 14", lines[y])
        hits = v.hits.copy()
        v.mouse(0, x, y, False)
        self.assertEqual(v.node, 15)
        self.screen(19, 147)
        self.assertEqual(v.hits, hits)
        self.assertEqual(height(v, 81, 206), 30)
        v.act("scale")
        self.assertEqual(height(v, 81, 206), 30)
        self.screen(30, 206)
        self.assertEqual(v.canvas.viewport[3], v.canvas.layout.height)
        self.assertEqual(self.composer.work, (15,))

    def test_card_hits_require_the_displayed_graph_and_restore_full_chat(self):
        self.fork()
        ui, v, c = self.ui, self.view, self.composer
        self.screen(18, 110)
        ui.focus = True
        v.act("unfocus")
        ui.focus = True
        v.select(1)
        rows = self.screen(18, 110).splitlines()
        x = rows[0].index("Full conversation")
        self.board.change(self.board.rows[2], key_override=True)
        v.mouse(0, x, 0, False)
        self.assertEqual(v.prompt_selection(), (1,))
        self.screen(18, 110)
        v.mouse(0, x, 0, False)
        self.assertIsNone(v.prompt_selection())
        self.assertTrue(c.full)
        self.assertEqual(c.work, ())
        self.assertFalse(ui.captured)
        with patch.object(c, "plan", side_effect=AssertionError):
            for h, w in ((12, 79), (24, 147)):
                text = self.screen(h, w)
                self.assertIn("Full conversation", text)
                self.assertNotIn("Preview", text)
                self.assertNotIn("Main input", text)
        ui.focus = True
        v.select(3)
        self.assertIn("Preview", self.screen(24, 147))
        self.assertTrue(c.full)


if __name__ == "__main__":
    unittest.main()
