"""Check discovery independently of message projection, history and the TUI."""

import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugin"))
from board import Board
from branch_pages import BranchPages
from compose import Composer


def choice(text, *parents, **fields):
    return dict(
        decision=text, reason="Why", impact="Effect", depends_on=list(parents), **fields
    )


def lookup(c, cursor="current"):
    return c.read_branches(dict(decisions=[], branch_cursor=cursor))


class Branches(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.b = b = Board(Path(tmp.name), str(uuid4()))
        b.toggle(True)
        b.record(
            dict(
                decisions=[
                    choice("Split by participant"),
                    choice("Use original labels", links=[1]),
                    choice("Retain a validation set", 1),
                ]
            )
        )
        self.c = Composer(b)
        self.c.use([1])

    def test_interrupted_writes_survive_retry_without_claiming_the_reply(self):
        b, c = self.b, self.c
        b.record(dict(decisions=[choice("Publish the fold counts", 2)]), origins=(1,))
        c.project("first", 128000)
        args = dict(
            decisions=[
                choice("Weight people equally", 1),
                choice("Plot only group averages", 2),
                choice("Round the average after pooling", 5),
            ]
        )

        def write():
            before = b.rows.copy()
            saved = b.record(args, origins=c.focus, turn=c.turn)["saved"]
            c.changed(before, saved)

        write()
        self.assertEqual(c.project("first", 128000)["context"]["work"], ["D06", "D07"])
        c.finish("first", False)
        b = Board(b.home, b.thread)
        c = Composer(b)
        before = c.project("retry", 128000)["context"]
        write()
        self.assertEqual(c.created, {})
        with patch.object(
            b, "write", side_effect=AssertionError("A lookup wrote to disk")
        ):
            page = lookup(c)
        self.assertEqual(page["from_work"], ["D01"])
        self.assertTrue(page["navigation_only"])
        # One older sibling has the same origin. A later step can depend on
        # another child. Neither fact proves that these form a single turn.
        self.assertEqual(
            [x["id"] for x in page["branches"]], ["D07", "D06", "D05", "D04"]
        )
        self.assertEqual(set(page["branches"][0]), {"id", "revision", "decision"})
        self.assertEqual(c.project("retry", 128000)["context"], before)
        self.assertFalse(c.owned)
        c.finish("retry", True)
        self.assertEqual(Composer(b).work, (1,))

    def test_note_and_joint_origins_do_not_collapse_to_the_root(self):
        b, c = self.b, self.c
        note = c.parts.add(1, b.rows[1], "Original instruction")
        for origin in ((note,), (1, note), (1, 2), (1,)):
            b.record(dict(decisions=[choice(f"Report from {origin}")]), origins=origin)
        b.record(dict(decisions=[choice("A grandchild")]), origins=(7,))
        for expected, work in ((4, (note,)), (5, (note, 1)), (6, (2, 1)), (7, (1,))):
            c.use(work)
            c.start(str(expected))
            page = lookup(c)
            self.assertEqual([x["id"] for x in page["branches"]], [f"D0{expected}"])
            self.assertNotIn("Original instruction", str(page))
            c.finish(str(expected), True)
        c.use([3])
        c.start("empty")
        self.assertEqual(
            lookup(c),
            dict(navigation_only=True, from_work=["D03"], branch_count=0, branches=[]),
        )

    def test_branch_text_keeps_the_origin_of_the_current_wording(self):
        b, c = self.b, self.c
        b.record(dict(decisions=[choice("Report"), choice("Format")]), origins=(1,))
        b.change(b.rows[4], aligned=True, processed=True)
        b.correct(b.rows[5], "Use percentages")
        b.record(
            dict(decisions=[dict(id=5, revision=2, decision="Report percentages")])
        )
        c.start("inspect")
        edited, accepted = lookup(c)["branches"]
        self.assertEqual(edited["edit"], "reworded")
        self.assertNotIn("aligned", edited)
        self.assertTrue(accepted["aligned"])
        self.assertNotIn("edit", accepted)

    def test_pending_retired_and_held_rows(self):
        b, c = self.b, self.c
        b.record(
            dict(
                decisions=[
                    choice("Old report", 2),
                    choice("Retire me", 2),
                    choice("Old format"),
                ]
            ),
            origins=(1,),
        )
        b.correct(b.rows[2], "Collect new labels")
        b.record(
            dict(
                decisions=[dict(id=5, revision=b.rows[5]["revision"], review="retire")]
            )
        )
        b.correct(b.rows[6], "Use percentages")
        c.start("check")
        page = lookup(c)
        self.assertEqual(
            page["branches"],
            [
                dict(
                    id="D06", revision=2, decision="Use percentages", status="user_edit"
                ),
                dict(id="D04", revision=2, status="needs_review"),
            ],
        )
        rows = {**b.rows, 4: dict(b.rows[4], result_hold="other_workspace")}
        held = BranchPages(None, (1,), rows).page(rows, "current")
        self.assertEqual(
            held["branches"][-1], dict(id="D04", revision=2, status="unavailable")
        )

    def wide(self):
        b, c = self.b, self.c
        b.record(
            dict(decisions=[choice(str(i) + '報"\\' * 78) for i in range(32)]),
            origins=(1,),
        )
        b.correct(b.rows[35], '文"\\' * 400)
        c.start("wide")
        return lookup(c)

    def test_large_join_is_matched_in_full_even_when_the_header_is_short(self):
        work = tuple(range(1, 2001))
        data = dict(revision=1, value=dict(decision="Compare all"))
        rows = {
            2001: dict(data, derived_from=work),
            2002: dict(data, derived_from=work[:8]),
        }
        result = BranchPages(None, work, rows).page(rows, "current")
        self.assertEqual(result["omitted_work_count"], 1992)
        self.assertEqual(
            result["branches"], [dict(id="D2001", revision=1, decision="Compare all")]
        )
        self.assertLess(len(json.dumps(result)), 8192)

    def test_bounded_repeatable_pages_and_snapshot(self):
        page = self.wide()
        c = self.c
        self.assertEqual(page, lookup(c))
        seen = []
        while True:
            quoted = json.dumps(
                json.dumps(page, ensure_ascii=False), ensure_ascii=False
            )
            self.assertLessEqual(len(quoted.encode()), 8192)
            self.assertLessEqual(len(page["branches"]), 12)
            self.assertEqual(page["branch_count"], 32)
            seen.extend(x["id"] for x in page["branches"])
            if "branch_cursor" not in page:
                break
            cursor = page["branch_cursor"]
            page = lookup(c, cursor)
            self.assertEqual(lookup(c, cursor), page)
        self.assertEqual(seen, [f"D{n:02}" for n in range(35, 3, -1)])
        other = Board(self.b.home, self.b.thread)
        other.correct(other.rows[5], "Updated summary")
        with self.assertRaisesRegex(ValueError, "changed"):
            lookup(c, cursor)
        latest = lookup(c)["branch_cursor"]
        self.assertNotEqual(latest, cursor)
        c.start("new")
        with self.assertRaises(ValueError):
            lookup(c, latest)
        Composer(other).use([3])
        with self.assertRaisesRegex(ValueError, "changed"):
            lookup(c)

    def test_requires_a_live_work_selection_and_rejects_mixed_requests(self):
        b, c = self.b, self.c
        with self.assertRaises(ValueError):
            lookup(c)
        c.start("question", once=[1])
        with self.assertRaises(ValueError):
            lookup(c)
        c.start("normal")
        for bad in (None, 0, False, [], "", "current:0", "9" * 57, "a:٣"):
            with self.assertRaises(ValueError):
                lookup(c, bad)
        for extra in (
            dict(decisions=[choice("New choice")]),
            dict(after_id=1),
            dict(work_cursor="current"),
            dict(intents=[]),
        ):
            args = {**dict(decisions=[], branch_cursor="current"), **extra}
            with self.assertRaises(ValueError):
                c.read_branches(args)
            with self.assertRaises(ValueError):
                b.record(args)
        self.assertEqual(len(b.rows), 3)
        c.use([1])
        with self.assertRaises(ValueError):
            lookup(c)


if __name__ == "__main__":
    unittest.main()
