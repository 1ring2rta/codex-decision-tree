"""Exercise local alternatives and real worktree integration without a provider."""

import asyncio
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock
from uuid import uuid4

BASE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(BASE / "plugin"), str(BASE / "dist/deps")]
from board import Board
from bridge import Bridge
from components import Components
from compose import Composer
from keys import ENTER, ESC, DOWN, END
from panel import Panel
from trial_view import Alternatives
from trials import Merge, Trial, alternatives, save, git, head


def choice(text, *parents):
    return dict(
        group=["Design"],
        decision=text,
        reason="Design",
        impact="Files",
        depends_on=list(parents),
    )


def commit(repo):
    git(repo, "add", "-A")
    git(
        repo,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.org",
        "commit",
        "-qm",
        "Trial test",
    )


class Trials(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.board = Board(self.home, str(uuid4()))
        self.board.toggle(True)
        self.board.record(
            dict(
                decisions=[
                    choice("Storage"),
                    choice("Connection", 1),
                    choice("Format"),
                    choice("Parser", 3),
                ]
            )
        )
        self.parts = Components(self.board)
        self.repo = self.home / "sample project"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        (self.repo / "data").write_text("base\n")
        commit(self.repo)

    def save(self, text="SQLite", nodes=(3,)):
        return save(self.board, self.board.rows[1], text, nodes, self.parts)

    def attach(self, trial):
        with trial.locked():
            trial.prepare(self.repo)
            trial.attach(str(uuid4()))
            trial.bind(trial.data["draft"])
        return Board(self.home, trial.data["thread"])

    def ui(self):
        panel = Panel(Mock())
        b = panel.bridge = Bridge(self.home, panel)
        b.experimental = True
        b.select(self.board.thread)
        b.writer = Mock()
        b.writer.is_closing.return_value = False
        panel.command("")
        panel.project.select(1)
        panel.dialog = Alternatives(panel, panel.board.rows[1])
        return panel

    def test_branch_snapshots_and_independence(self):
        note = self.parts.add(3, self.board.rows[3], "Selected note")
        self.parts.add(3, self.board.rows[3], "Unselected note")
        a = self.save(nodes=[note])
        b = self.save("PostgreSQL", [4])
        (self.repo / "data").write_text("dirty")
        self.board.record(dict(decisions=[choice("Later")]))
        one = self.attach(a)
        two = self.attach(b)
        self.assertEqual((a.tree / "data").read_text(), "base\n")
        (a.tree / "data").write_text("modified")
        self.assertEqual((b.tree / "data").read_text(), "base\n")
        self.assertEqual((self.repo / "data").read_text(), "dirty")
        self.assertEqual(one.rows[1]["value"]["decision"], "SQLite")
        self.assertTrue(one.rows[2]["needs_review"])
        self.assertEqual(two.rows[1]["value"]["decision"], "PostgreSQL")
        self.assertNotIn(5, two.rows)
        self.assertEqual(Composer(two).work, (1, 4))
        c = Composer(one)
        self.assertEqual(c.work, (1, note))
        self.assertEqual(list(c.parts.items), [note])
        self.assertEqual(self.board.rows[1]["value"]["decision"], "Storage")
        self.assertFalse(alternatives(one, 1))
        child = str(uuid4())
        Board.fork(self.home, self.board.thread, child)
        self.assertFalse(alternatives(Board(self.home, child), 1))
        a.archive()
        with self.assertRaisesRegex(ValueError, "closed"):
            Trial.find(self.home, a.token).prepare(self.repo)
        a.archive(restore=True)
        a.prepare(self.repo)
        self.assertEqual((a.tree / "data").read_text(), "modified")

    def test_choose_without_git_or_model_until_confirmed(self):
        ui = self.ui()
        ui.project.picks[4] = None
        for key in (ENTER, "PostgreSQL", ENTER, ENTER, DOWN, ENTER):
            ui.key(key)
        self.assertIn("Review impact", "".join(ui.project.render(15, 45)))
        self.assertEqual(alternatives(ui.board, 1)[0].data["nodes"], [1, 4])
        self.assertEqual(self.board.seq, 4)
        ui.bridge.writer.write.assert_not_called()
        ui.key(ESC)
        self.assertIn("Use decision only", "".join(ui.project.render(15, 45)))
        ui.key(ENTER)
        ui.key(ENTER)
        self.assertEqual(ui.board.rows[1]["correction"], "PostgreSQL")
        ui.bridge.writer.write.assert_called_once()

    def test_merge_review_and_id_collisions(self):
        t = self.save()
        child = self.attach(t)
        child.record(
            dict(
                decisions=[
                    dict(choice("Socket", 1), id=2, revision=2),
                    choice("Config", 2),
                    choice("Server", 5),
                ]
            )
        )
        self.board.record(dict(decisions=[choice("Independent", 1)]))
        (t.tree / "data").write_text("trial\n")
        (t.tree / "blob").write_bytes(b"\x00abc")
        commit(t.tree)
        original = head(self.repo)
        plan = Merge(t)
        with t.locked(), self.assertRaisesRegex(ValueError, "already open"):
            plan.apply()
        self.assertEqual((self.repo / "data").read_text(), "base\n")
        plan.apply()
        self.board.refresh()
        self.assertEqual(head(self.repo), original)
        self.assertEqual(git(self.repo, "show", ":data"), b"trial\n")
        self.assertEqual((self.repo / "blob").read_bytes(), b"\x00abc")
        self.assertTrue(t.tree.exists())
        self.assertEqual(self.board.rows[2]["value"]["decision"], "Socket")
        self.assertEqual(self.board.rows[5]["value"]["decision"], "Independent")
        self.assertTrue(self.board.rows[5]["needs_review"])
        self.assertEqual(self.board.rows[7]["value"]["depends_on"], [6])
        self.assertEqual(
            [r["id"] for r in self.board.review_before(1)], [1, 2, 5, 6, 7]
        )
        self.assertEqual(Trial.find(self.home, t.token).data["state"], "merged")

    def test_refuse_conflicts_and_stale_changes(self):
        t = self.save()
        self.attach(t)
        (t.tree / "data").write_text("new")
        with self.assertRaisesRegex(ValueError, "local edits"):
            Merge(t)
        commit(t.tree)
        preview = Merge(t)
        (self.repo / "data").write_text("parent")
        with self.assertRaisesRegex(ValueError, "local edits"):
            preview.apply()
        commit(self.repo)
        with self.assertRaisesRegex(ValueError, "HEAD changed"):
            preview.apply()
        with self.assertRaises(ValueError):
            Merge(t)
        self.assertEqual((self.repo / "data").read_text(), "parent")
        self.assertFalse(git(self.repo, "status", "--porcelain"))
        self.board.refresh()
        self.assertEqual(self.board.seq, 4)
        self.assertEqual(Trial.find(self.home, t.token).data["state"], "open")

    def test_merge_guards_decision_revisions(self):
        trial = self.save()
        child = self.attach(trial)
        (trial.tree / "data").write_text("new")
        commit(trial.tree)
        preview = Merge(trial)
        child.record(dict(decisions=[choice("Extra", 1)]))
        with self.assertRaisesRegex(ValueError, "map changed"):
            preview.apply()
        self.board.correct(self.board.rows[3], "Format changed")
        with self.assertRaisesRegex(ValueError, "D03 changed"):
            Merge(trial)
        self.assertFalse(git(self.repo, "status", "--porcelain"))

    def test_apply_failure_rolls_back_decisions_and_can_retry(self):
        t = self.save()
        self.attach(t)
        (t.tree / "data").write_text("trial")
        commit(t.tree)
        preview = Merge(t)
        preview.patch = b"invalid patch"
        with self.assertRaises(ValueError):
            preview.apply()
        self.board.refresh()
        self.assertEqual(self.board.seq, 4)
        self.assertEqual(self.board.rows[1]["value"]["decision"], "Storage")
        self.assertEqual(Trial.find(self.home, t.token).data["state"], "open")
        Merge(t).apply()
        self.assertEqual(git(self.repo, "show", ":data"), b"trial")

    def test_confirm_merge_through_menu(self):
        t = self.save()
        self.attach(t)
        (t.tree / "data").write_text("trial")
        commit(t.tree)
        ui = self.ui()

        async def run():
            for key in (END, ENTER, DOWN, DOWN, ENTER):
                ui.key(key)
            await ui.dialog.task
            self.assertIn("Stage files", "".join(ui.project.render(32, 75)))
            ui.key(ENTER)
            await ui.dialog.task

        asyncio.run(run())
        self.assertIn("Review changes", "".join(ui.project.render(32, 75)))
        outgoing = json.loads(ui.bridge.writer.write.call_args.args[0])
        self.assertIn("Review D01", outgoing["params"]["input"][0]["text"])
        self.assertEqual(ui.board.rows[1]["value"]["decision"], "SQLite")
        self.assertTrue(ui.board.rows[1]["needs_review"])


if __name__ == "__main__":
    unittest.main()
