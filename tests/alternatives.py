"""Exercise local alternatives and real worktree integration without a provider."""

import asyncio
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock
from uuid import uuid4

BASE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(BASE / "plugin"), str(BASE / "dist/deps")]
from board import Board
from bridge import Bridge, encode
from components import Components
from compose import Composer
from keys import ENTER, ESC, DOWN, END
from panel import Panel
from trial_view import Alternatives, MergePage
from trials import Merge, Trial, alternatives, save, git, head
from reconcile import sources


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

    def test_trial_cannot_adopt_a_result_from_another_checkout(self):
        import agent_results

        b = Board(self.home, self.board.thread, cwd=self.repo)
        base = Composer(b).decision_index().path_versions[3]
        item = dict(text="Reviewed", packet_sha256="a" * 64, basis=base)
        with b.write() as db:
            agent_results.append(db, b.cutoff, b.files.workspace, 3, item)
        b.record(
            dict(
                decisions=[
                    dict(choice("Parser", 3), id=4, revision=1, uses_results=[3])
                ]
            ),
            received_results={3: agent_results.identity(item)},
        )
        trial = self.save(nodes=(4,))
        child = self.attach(trial)
        self.assertEqual(child.reviews.pending(1), [2])
        self.assertEqual(child.reviews.pending(4), [4])
        data = Composer(child).context([4], 128000)[1]
        self.assertNotIn("Reviewed", str(data))
        self.assertNotIn("Parser", str(data))
        self.assertFalse(b.reviews.pending(4))
        self.assertIn("Reviewed", str(Composer(b).context([4], 128000)[1]))

        # A new trial child has no old record to protect. Check the actual
        # mapped edges in the original before accepting a merge.
        child.record(dict(decisions=[choice("Plot the counts", 4)]))
        trial.board = Board(self.home, b.thread, cwd=trial.tree)
        with self.assertRaisesRegex(ValueError, "cannot depend on unavailable D04"):
            Merge(trial)
        self.assertNotIn(5, Board(self.home, b.thread, cwd=self.repo).rows)
        trial.board = b
        self.assertEqual(Merge(trial).updates[5]["value"]["depends_on"], [4])

        # Editing the trial is independent. The merge still targets the
        # original citation and must check the invoking working directory.
        child.record(
            dict(
                decisions=[
                    dict(
                        choice("New parser", 3),
                        id=4,
                        revision=child.rows[4]["revision"],
                    )
                ]
            )
        )
        trial.board = Board(self.home, b.thread, cwd=trial.tree)
        with self.assertRaisesRegex(ValueError, "original working directory"):
            Merge(trial)
        trial.board = b
        self.assertEqual(Merge(trial).updates[4]["value"]["decision"], "New parser")

    def attach(self, trial):
        with trial.locked():
            trial.prepare(self.repo)
            trial.attach(str(uuid4()))
            trial.bind(trial.data["draft"])
        return Board(self.home, trial.data["thread"])

    def quote(self, text, *nodes, board=None, turn="source", **update):
        scope = dict(nodes=list(nodes)) if nodes else dict(project=True)
        return (board or self.board).record(
            dict(decisions=[], intents=[dict(quote=text, **scope, **update)]),
            turn=turn,
            texts=("Private prompt. " + text,),
        )["saved_intents"][0]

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

    def test_a_trial_replaces_only_the_source_of_its_own_wording(self):
        b = self.board
        for n, text in ((1, "Use local files"), (3, "Stream rows")):
            b.correct(b.rows[n], text)
            b.record(dict(decisions=[dict(id=n, revision=2, decision=text)]))
            b.record(dict(decisions=[dict(id=n + 1, revision=2, review="keep")]))
        # Simulate a snapshot from before edits carried an explicit marker.
        with b.write() as db:
            db.execute(
                "UPDATE events SET payload=json_remove(payload,'$.edit') WHERE id IN (1,3)"
            )
        self.board = Board(self.home, b.thread)
        trial = self.save()
        self.assertEqual(trial.snapshot(), self.board.rows)
        child = self.attach(trial)
        self.assertNotIn("edit", child.rows[1])
        self.assertEqual(child.rows[3]["edit"], "as_submitted")
        self.assertNotIn("edit", Merge(trial).updates[1])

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
        self.assertEqual(ui.board.rows[1]["edit_source"], "saved_trial")
        ui.bridge.writer.write.assert_called_once()

    def test_trial_preserves_notes_and_rechecks_answers_against_the_alternative(self):
        b, parts = self.board, self.parts
        versions = Composer(b).decision_index().path_versions
        selected = []
        for n in (1, 3):
            node = parts.add(
                n, b.rows[n], f"Question {n}", "sent", sources={n: versions[n]}
            )
            parts.finish(node, "done", f"Answer {n}", turn=f"ask-{n}")
            selected.append(node)
        parts.add(3, b.rows[3], "Unrelated note")
        child = self.attach(self.save(nodes=selected))
        c = Composer(child)
        data = c.project("work", 128000)["context"]
        self.assertNotIn("Unrelated note", str(data))
        old, live = data["material"]
        self.assertEqual(old["question"], "Question 1")
        self.assertEqual(old["reply_status"], "outdated")
        self.assertNotIn("Answer 1", str(data))
        self.assertEqual(live["reply"], "Answer 3")
        self.assertEqual(c.parts.items[selected[0]]["answer"], "Answer 1")

    def joint_answer(self, *, finish=True, explained=False):
        b = self.board
        index = Composer(b).decision_index()
        versions = index.answer_versions if explained else index.path_versions
        node = self.parts.add(
            3,
            b.rows[3],
            "Which column?",
            "sent",
            [(4, b.rows[4])],
            sources={n: versions[n] for n in (3, 4)},
        )
        if finish:
            self.parts.finish(node, "done", "Use the date.", turn="both")
        return node

    def test_trial_checks_the_recorded_explanation_before_clipping_outside_rules(self):
        self.quote("Sort by timestamp.", 4)
        node = self.joint_answer(explained=True)
        current = self.save(nodes=[node])
        self.assertIn(
            "Use the date.", str(Composer(self.attach(current)).project("x", 128000))
        )
        later = self.save(nodes=[node])
        self.board.record(
            dict(
                decisions=[
                    dict(
                        choice("Parser", 3),
                        id=4,
                        revision=1,
                        reason="Timezone handling",
                    )
                ]
            )
        )
        updated = Composer(self.attach(later)).project("y", 128000)["context"]
        self.assertEqual(updated["material"][0]["reply_status"], "outdated")
        self.assertNotIn("Use the date.", str(updated))
        self.assertNotIn("Timezone handling", str(updated))

    def test_trial_and_full_fork_only_reconcile_their_own_sources(self):
        self.quote("Preserve this rule.", 3)
        node = self.joint_answer()
        child = self.attach(self.save(nodes=[node]))
        self.quote(
            "Use the alternative.", 3, board=child, turn="child", id=1, revision=1
        )
        with closing(sqlite3.connect(child.db)) as db:
            self.assertEqual(sources(db, trial=True), {"child"})
        target = str(uuid4())
        child.copy_to(target)
        fork = Board(self.home, target)
        with closing(sqlite3.connect(fork.db)) as db:
            self.assertEqual(sources(db), {"child"})
        fork.revert_turns({"child"})
        self.assertEqual(fork.intents[1]["quote"], "Preserve this rule.")
        parts = Components(fork)
        parts.refresh()
        self.assertEqual(parts.items[node]["state"], "done")
        self.assertEqual(child.intents[1]["quote"], "Use the alternative.")

    def test_legacy_trial_leaves_imports_alone_and_tracks_new_local_rules(self):
        self.quote("Keep the labels.", 3)
        node = self.joint_answer()
        child = self.attach(self.save(nodes=[node]))
        with closing(sqlite3.connect(child.db)) as db:
            db.execute("DROP TABLE trial_origins")
            self.assertFalse(sources(db, trial=True))
        self.quote("Verify the headings.", 3, board=child, turn="new")
        with closing(sqlite3.connect(child.db)) as db:
            self.assertEqual(sources(db, trial=True), {"new"})
        child.revert_turns({"new"})
        self.assertEqual(child.intents, {1: self.board.intents[1]})

    def test_trial_clips_outside_rules_without_changing_answer_validity(self):
        ref = self.quote("Sort by timestamp.", 4)
        node = self.joint_answer()
        tip = self.parts.add(node, self.board.rows[3], "Use ISO dates.")
        trial = self.save(nodes=[tip])
        child = self.attach(trial)
        self.assertNotIn(b"Sort by timestamp.", child.db.read_bytes())
        self.assertFalse(child.intents)
        c = Composer(child)
        packet = c.project("trial", 128000)["context"]
        self.assertEqual(packet["work"], ["D01", "C02"])
        self.assertEqual([r["id"] for r in packet["choices"]], ["D01", "D03"])
        self.assertEqual(packet["material"][1]["reply"], "Use the date.")
        self.assertEqual(c.parts.items[node]["also"], [])
        self.assertEqual(set(c.parts.links[node].sources), {3, 4})

        # Parent updates cannot invalidate an existing trial, but changes
        # to the same source in that trial must still invalidate its copy.
        self.quote("Use date order.", 4, **ref)
        restarted = Composer(Board(self.home, child.thread))
        self.assertIn("Use the date.", str(restarted.project("again", 128000)))
        self.quote("Sort by author.", 4, board=child)
        updated = Composer(child).project("changed", 128000)["context"]
        self.assertEqual(updated["material"][1]["reply_status"], "outdated")
        self.assertNotIn("Use the date.", str(updated))
        self.assertNotIn("Sort by author.", str(updated))

    def test_trial_never_revives_an_answer_by_clipping_a_new_constraint(self):
        b = self.board
        node = self.joint_answer()
        trial = self.save(nodes=[node])
        hidden = self.quote("Sort by timestamp.", 4)
        child = self.attach(trial)
        c = Composer(Board(self.home, child.thread))
        packet = c.project("again", 128000)["context"]
        self.assertEqual(packet["material"][0]["reply_status"], "outdated")
        self.assertNotIn("Use the date.", str(packet))
        self.assertEqual(c.parts.items[node]["answer"], "Use the date.")
        self.assertNotIn(b"Sort by timestamp.", child.db.read_bytes())

        # Dropping the rule is a new instruction. Only rewinding both inputs
        # recovers the earlier answer in the original project.
        b.record(
            dict(
                decisions=[],
                intents=[dict(**hidden, retire=True, release_quote="Drop the rule.")],
            ),
            texts=("Drop the rule.",),
            turn="drop",
        )
        self.assertEqual(Merge(trial).outdated, (node,))
        b.revert_turns({"source", "drop"})
        self.assertNotIn("Use the date.", str(c.project("retry", 128000)))
        self.assertFalse(Merge(trial).outdated)

    def test_trial_translates_only_answers_written_after_the_last_release(self):
        early = self.joint_answer()
        ref = self.quote("Use only the year.", 4)
        self.board.record(
            dict(
                decisions=[],
                intents=[dict(**ref, retire=True, release_quote="Drop the rule.")],
            ),
            texts=("Drop the rule.",),
            turn="drop",
        )
        current = self.joint_answer()
        trial = self.save(nodes=[early, current])
        child = self.attach(trial)
        packet = Composer(child).project("trial", 128000)["context"]
        stale, valid = packet["material"]
        self.assertEqual(stale["reply_status"], "outdated")
        self.assertNotIn("reply", stale)
        self.assertEqual(valid["reply"], "Use the date.")
        self.assertNotIn(b"Use only the year.", child.db.read_bytes())
        self.assertEqual(Merge(trial).outdated, (early,))

    def test_trial_cannot_reuse_an_answer_across_clear(self):
        b = self.board
        node = self.joint_answer()
        trial = self.save(nodes=[node])
        b.clear(b.seq)
        packet = Composer(self.attach(trial)).project("trial", 128000)["context"]
        self.assertEqual(packet["material"][0]["reply_status"], "outdated")
        self.assertNotIn("Use the date.", str(packet))

    def test_trial_checks_a_source_decision_that_changed_after_saving(self):
        node = self.joint_answer()
        trial = self.save(nodes=[node])
        self.board.record(
            dict(decisions=[dict(choice("New parser", 3), id=4, revision=1)])
        )
        child = self.attach(trial)
        self.assertEqual(child.rows[4]["value"]["decision"], "Parser")
        card = Composer(child).project("trial", 128000)["context"]["material"][0]
        self.assertEqual(card["reply_status"], "outdated")
        self.assertNotIn("reply", card)

    def test_trial_keeps_only_shared_note_origins_even_when_ids_collide(self):
        b = self.board
        shared = self.parts.add(3, b.rows[3], "Shared note")
        hidden = self.parts.add(3, b.rows[3], "Original only")
        b.record(dict(decisions=[choice("Earlier")]), origins=[shared, hidden])
        trial = self.save(nodes=[shared])
        child = self.attach(trial)
        parts = Composer(child).parts
        local = parts.add(3, child.rows[3], "Trial only")
        self.assertEqual(local, hidden)
        self.assertEqual(child.rows[5]["derived_from"], [shared])
        child.record(dict(decisions=[choice("Later")]), origins=[local, shared, 3])
        Merge(trial).apply()
        b.refresh()
        self.assertEqual(b.rows[5]["derived_from"], [shared, hidden])
        self.assertEqual(b.rows[6]["derived_from"], [shared, 3])
        self.assertNotIn(b"Trial only", b.db.read_bytes())

    def test_merge_checks_reply_validity_without_importing_its_other_sources(self):
        node = self.joint_answer()
        trial = self.save(nodes=[node])
        self.attach(trial)
        preview = Merge(trial)
        self.assertFalse(preview.outdated)
        self.quote("Use only the year.", 4)
        with self.assertRaisesRegex(ValueError, "Selected material changed"):
            preview.apply()
        self.assertEqual(Trial.find(self.home, trial.token).data["state"], "open")
        preview = Merge(trial)
        self.assertEqual(preview.outdated, (node,))
        text = "\n".join(line for _, line in MergePage(None, preview).content(None))
        self.assertIn("Review from   D01 + C01", text)
        self.assertIn("Outdated replies   C01", text)
        self.assertNotIn("Use only the year.", text)
        self.assertFalse(list(preview.constraint_changes()))
        preview.apply()

    def test_trial_snapshots_an_interrupted_question_and_review_checks_completion(self):
        node = self.joint_answer(finish=False)
        trial = self.save(nodes=[node])
        child = self.attach(trial)
        preview = Merge(trial)
        self.parts.finish(node, "done", "Late answer", turn="both")
        with self.assertRaisesRegex(ValueError, "Selected material changed"):
            preview.apply()
        packet = Composer(child).project("trial", 128000)["context"]
        self.assertEqual(packet["material"][0]["reply_status"], "interrupted")
        self.assertNotIn("Late answer", str(packet))
        Merge(trial).apply()

    def test_merge_review_retry_waits_for_delivery_and_restores_work(self):
        node = self.joint_answer()
        trial = self.save(nodes=[node])
        self.attach(trial)
        Composer(self.board).use([4])
        Merge(trial).apply()
        first = self.ui().bridge
        first.writer.write.side_effect = OSError()
        with self.assertRaisesRegex(ValueError, "Send failed"):
            first.review(1, [first.board.rows[1]])
        b = self.ui().bridge
        self.assertEqual(b.board.rows[1]["merge_inputs"], [1, node])
        c = b.composer
        b.turn = "in-progress"
        c.start(b.turn)
        b.review(1, [b.board.rows[1]])
        request = json.loads(b.writer.write.call_args.args[0])
        self.assertEqual(request["method"], "turn/steer")
        b.server(encode(dict(id=request["id"], result=dict(turnId=b.turn))))
        self.assertEqual(c.focus, (4,))
        b.server(
            encode(
                dict(
                    method="item/completed",
                    params=dict(
                        threadId=b.board.thread,
                        turnId=b.turn,
                        item=dict(
                            type="userMessage", content=request["params"]["input"]
                        ),
                    ),
                )
            )
        )
        self.assertEqual(c.focus, (1, node))
        self.assertTrue(c.repair)
        data = c.project(b.turn, 128000)["context"]
        self.assertEqual(data["work"], ["D01", "C01"])
        self.assertEqual(data["material"][0]["reply"], "Use the date.")
        c.finish(b.turn, True)
        self.assertEqual(Composer(b.board).work, (4,))
        b.board.correct(b.board.rows[1], "A new direction")
        self.assertNotIn("merge_inputs", b.board.rows[1])
        self.assertNotIn("merge_roots", b.board.rows[1])

    def test_older_merge_receipts_use_the_original_decision_owners(self):
        trial = self.save(nodes=[self.joint_answer()])
        self.attach(trial)
        merge = Merge(trial)
        del merge.updates[1]["merge_inputs"]
        merge.apply()
        b = self.ui().bridge
        b.review(1, [b.board.rows[1]])
        request = json.loads(b.writer.write.call_args.args[0])
        b.server(encode(dict(id=request["id"], result=dict(turn=dict(id="retry")))))
        self.assertEqual(b.composer.focus, (1, 3))
        packet = b.composer.project("retry", 128000)["context"]
        self.assertNotIn("material", packet)
        self.assertNotIn("Use the date.", str(packet))

    def test_selected_quotes_use_the_saved_path_and_live_constraints_at_launch(self):
        b = self.board
        global_rule = self.quote("Always keep the raw files.")
        header = self.quote("Allow empty column names.", 2, 3)
        obsolete = self.quote("Remove missing values.", 4)
        self.quote("Test only on the remote server.", 2)
        note = self.parts.add(4, b.rows[4], "Selected parser")
        trial = self.save(nodes=(note,))
        self.assertNotIn("Allow empty", str(trial.data))
        self.quote("Keep the field names.", 2, 3, turn="updated", **header)
        self.quote("Read the file as UTF-8.", 1, turn="later")
        b.record(
            dict(
                decisions=[dict(id=4, revision=1, depends_on=[2])],
                intents=[
                    dict(
                        **obsolete,
                        retire=True,
                        release_quote="Undo the rule about missing values.",
                    )
                ],
            ),
            turn="update",
            texts=("Undo the rule about missing values.",),
        )
        child = self.attach(trial)
        c = Composer(child)
        self.assertEqual(trial.roots(), (1, 4))
        self.assertEqual(c.work, (1, note))
        self.assertEqual(
            child.intents[1],
            dict(quote="Always keep the raw files.", project=True, **global_rule),
        )
        self.assertEqual(child.intents[2]["nodes"], [3])
        self.assertEqual(child.intents[2]["revision"], 2)
        self.assertEqual(c.intent_refs([2]), (1, 5))
        packet = c.project("trial", 128000)["context"]
        self.assertEqual(
            {item["quote"] for item in packet["user_intent"]},
            {
                "Always keep the raw files.",
                "Keep the field names.",
                "Read the file as UTF-8.",
            },
        )
        self.assertNotIn("Private prompt", str(packet))
        with closing(sqlite3.connect(child.db)) as db:
            self.assertEqual(
                db.execute("SELECT id,turn FROM intents ORDER BY id").fetchall(),
                [(1, "source"), (2, "updated"), (5, "later")],
            )
            self.assertNotIn(
                "turn_sources",
                {r[0] for r in db.execute("SELECT name FROM sqlite_master")},
            )
        for value in (
            "remote server",
            "Allow empty",
            "Remove missing",
            "Private prompt",
        ):
            self.assertNotIn(value.encode(), child.db.read_bytes())
        self.quote("Keep only filenames.", 1, **dict(id=5, revision=1))
        self.assertEqual(
            Board(self.home, child.thread).intents[5]["quote"],
            "Read the file as UTF-8.",
        )

    def test_overlapping_scopes_collapse_without_copying_outside_nodes(self):
        self.quote("Preserve row order.", 1, 2)
        self.quote("Preserve row order.", 1)
        self.quote("Preserve row order.", 2)
        trial = self.save(nodes=())
        child = self.attach(trial)
        self.assertEqual(
            child.intents,
            {1: dict(id=1, revision=1, nodes=[1], quote="Preserve row order.")},
        )
        self.assertNotIn("user_intent", Composer(child).context([3], 128000)[1])
        self.assertEqual(len(self.board.intents), 3)

    def test_trial_merge_only_sees_changes_on_the_selected_nodes(self):
        ref = self.quote("Report participant-macro F1.", 1, 3)
        trial = self.save(nodes=())
        child = self.attach(trial)
        self.assertEqual(child.intents[1]["nodes"], [1])
        plan = Merge(trial)
        self.quote("Use window-level F1 for the parser.", 3, **ref)
        self.assertEqual(self.board.intents[1]["revision"], 2)
        self.assertEqual(self.board.intents[1]["nodes"], [1])
        self.assertEqual(plan.read_constraints(), plan.constraints)
        self.assertFalse(list(Merge(trial).constraint_changes()))
        plan.apply()
        self.board.refresh()
        self.assertEqual(self.board.intents[2]["nodes"], [3])
        self.assertNotIn(b"window-level", child.db.read_bytes())

    def test_trial_inherits_a_previously_split_constraint_and_checks_further_changes(
        self,
    ):
        ref = self.quote("Use group validation.", 1, 2, 3)
        self.quote("Use a separate split for D03.", 3, **ref)
        trial = self.save(nodes=(2,))
        child = self.attach(trial)
        self.assertEqual(child.intents[1]["revision"], 2)
        self.assertEqual(child.intent_text_versions, {1: 1})
        self.assertFalse(list(Merge(trial).constraint_changes()))
        plan = Merge(trial)
        self.quote("Use all inputs for D02.", 2, board=child, id=1, revision=2)
        with self.assertRaisesRegex(ValueError, "User constraints changed"):
            plan.apply()
        delta = list(Merge(trial).constraint_changes())
        self.assertEqual(
            [(s, n, label) for s, n, label, item in delta],
            [("Trial", 1, "changed"), ("Trial", 2, "only")],
        )
        self.assertEqual(self.board.intents[1]["nodes"], [1, 2])

    def test_user_intent_never_crosses_a_clear_boundary(self):
        self.quote("Old rule.")
        trial = self.save(nodes=())
        self.board.clear(self.board.seq)
        self.quote("New project.")
        child = self.attach(trial)
        self.assertFalse(child.intents)
        self.assertFalse(child.has_intent_history)

    def test_retired_trial_path_can_reattach_without_mutating_original(self):
        ref = self.quote("Keep the raw identifiers.", 2)
        trial = self.save(nodes=(2,))
        child = self.attach(trial)
        before = child.review_before(1)
        self.assertEqual([r["id"] for r in before], [1, 2])
        self.assertEqual(before[0]["value"]["decision"], "Storage")
        child.record(
            dict(decisions=[dict(id=2, revision=2, review="retire")]), turn="one"
        )
        self.assertTrue(child.pending_intents(1))
        owner = child.rows[1]["review_span"][0]
        child.record(
            dict(decisions=[], intents=[dict(**ref, nodes=[1])]),
            review=(1, owner),
            turn="two",
        )
        self.assertEqual(child.intents[1]["nodes"], [1])
        self.board.refresh()
        self.assertEqual(self.board.intents[1]["nodes"], [2])
        merged = Merge(trial)
        merged.apply()
        self.board.refresh()
        self.assertFalse(self.board.intents)
        self.assertEqual(
            self.board.rows[2]["retired_in"], self.board.rows[1]["review_span"][0]
        )
        pending = self.board.pending_intents(1)
        self.assertEqual(pending[1]["nodes"], [2])
        self.assertEqual(pending[1]["revision"], 1)

    def test_merge_revalidates_each_scope_and_keeps_trial_edits_private(self):
        ref = self.quote("Keep the file intact.", 3)
        trial = self.save(nodes=(4,))
        child = self.attach(trial)
        (trial.tree / "report.md").write_text("Evaluation")
        commit(trial.tree)
        plan = Merge(trial)
        self.assertFalse(list(plan.constraint_changes()))
        self.quote("Keep the first line intact.", 3, **ref)
        with self.assertRaisesRegex(ValueError, "User constraints changed"):
            plan.apply()
        self.assertFalse((self.repo / "report.md").exists())
        plan = Merge(trial)
        self.quote("Trial preference.", 3, board=child, **ref)
        with self.assertRaisesRegex(ValueError, "User constraints changed"):
            plan.apply()
        self.assertFalse((self.repo / "report.md").exists())
        self.quote("Trial-only instructions.\033[2J", 1, board=child)
        plan = Merge(trial)
        display = "\n".join(text for _, text in MergePage(None, plan).content(None))
        self.assertIn("Keep the first line intact.", display)
        self.assertIn("Trial preference.", display)
        self.assertNotIn("\033", display)
        plan.apply()
        self.board.refresh()
        self.assertEqual(len(self.board.intents), 1)
        self.assertNotIn(b"Trial preference.", self.board.db.read_bytes())
        self.assertNotIn(b"Trial-only instructions.", self.board.db.read_bytes())
        self.assertEqual(git(self.repo, "show", ":report.md"), b"Evaluation")
        ui = self.ui()
        ui.bridge.review(
            1, [row for row in ui.board.rows.values() if row.get("needs_review")]
        )
        message = json.loads(ui.bridge.writer.write.call_args.args[0])
        fields = message["params"]["additionalContext"]
        event = json.loads(fields["decision_event"]["value"])
        self.assertEqual(event["trial_inputs"], [1, 4])
        data = json.loads(fields["decision_continuity"]["value"])
        self.assertEqual(
            [i["quote"] for i in data["user_intent"]], ["Keep the first line intact."]
        )
        self.assertNotIn("Trial preference.", str(message))
        self.assertNotIn("Trial-only instructions.", str(message))

    def test_unrelated_quote_writes_do_not_invalidate_preview(self):
        t = self.save(nodes=())
        child = self.attach(t)
        plan = Merge(t)
        self.quote("Unrelated format requirement.", 3)
        self.quote("Another independent condition.", 4, board=child)
        plan.apply()
        self.board.refresh()
        self.assertEqual(
            self.board.intents[1]["quote"], "Unrelated format requirement."
        )
        self.assertEqual(self.board.rows[1]["value"]["decision"], "SQLite")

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
