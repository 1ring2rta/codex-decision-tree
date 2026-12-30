"""Only verified patch locations from the selected work reach Main."""

from contextlib import closing
import asyncio
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / p) for p in ("plugin", "dist/deps")]

from board import Board
from bridge import Bridge, encode
from compose import Composer
from context_pages import REPAIR_BYTES, projected_bytes
from patch_paths import (
    MAX_BYTES,
    MAX_HISTORY,
    MAX_ITEM,
    MAX_OWNERS,
    MAX_PATHS,
    MAX_TURN,
    PathIndex,
    entry,
    locations,
    relative_path,
)
from reconcile import sources


def choice(text, *parents):
    return dict(
        decision=text, reason="Why", impact="Consequence", depends_on=list(parents)
    )


def changed(path, kind="update", **fields):
    return dict(
        path=str(path), kind=dict(type=kind, **fields), diff="private diff sentinel"
    )


class FileProject(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cwd = self.root / "project"
        self.thread = str(uuid4())
        self.b = Bridge(self.root, Mock(workspace=False, project=None))
        self.b.cwd = self.cwd
        self.b.native = self.b.experimental = True
        self.b.writer = Mock()
        self.b.writer.is_closing.return_value = False
        Board(self.root, self.thread).toggle(True)
        self.b.select(self.thread)
        self.c = self.b.composer
        self.board = self.b.board
        self.board.record(
            dict(
                decisions=[
                    choice("Split"),
                    choice("Score", 1),
                    choice("Exporter"),
                    choice("Compare", 2, 3),
                ]
            )
        )

    def notify(self, method, **params):
        params.setdefault("threadId", self.thread)
        raw = encode(dict(method=method, params=params))
        self.assertTrue(self.b.server(raw))

    def begin(self, turn="first", nodes=(1,), *, project=True):
        self.c.use(nodes)
        self.notify("turn/started", turn=dict(id=turn))
        if project:
            self.request()

    def request(self, epoch=0):
        async def send():
            reader = asyncio.StreamReader()
            req = dict(
                protocol=1,
                thread=self.thread,
                turn=self.b.turn,
                window=128000,
                epoch=epoch,
                assistant_turns=[],
            )
            reader.feed_data(encode(req) + b"\n")
            reader.feed_eof()
            writer = Mock(drain=AsyncMock())
            await self.b.projection(reader, writer)
            return json.loads(writer.write.call_args.args[0])

        return asyncio.run(send())

    def item(self, *, start=False, key="edit", status=None, edits=None, **fields):
        if not status:
            status = "inProgress" if start else "completed"
        fields.setdefault("turnId", self.b.turn)
        self.notify(
            "item/started" if start else "item/completed",
            item=dict(
                type="fileChange",
                id=key,
                status=status,
                changes=(
                    edits if edits is not None else [changed(self.cwd / "split.py")]
                ),
            ),
            **fields,
        )

    def finish(self, status="completed"):
        self.notify("turn/completed", turn=dict(id=self.b.turn, status=status))

    def save(self, name, turn="first", nodes=(1,), kind="update", **fields):
        self.begin(turn, nodes)
        self.item(start=True)
        self.item(edits=[changed(self.cwd / name, kind, **fields)])
        self.finish()

    def view(self, *nodes):
        self.board.refresh()
        return self.c.portable_selection(nodes)[0].get("past_patches", [])

    def paths(self, *nodes):
        return [p["path"] for p in self.view(*nodes)]

    def patch_file(self, key, path="settings.py", kind="update", **fields):
        self.item(start=True, key=key)
        self.item(key=key, edits=[changed(path, kind, **fields)])

    def steer(self, *nodes):
        self.c.start(self.b.turn, nodes)
        self.request()

    def add_choice(self, text, *parents):
        before = self.board.rows.copy()
        result = self.board.record(
            dict(decisions=[choice(text, *parents)]), origins=self.c.focus
        )
        self.c.changed(before, result["saved"])
        return result["saved"][0]["id"]


class EarlierFiles(FileProject):
    def setUp(self):
        super().setUp()
        self.b.tracking = True

    def record(self, paths, *rows, **kwargs):
        args = dict(decisions=list(rows), patched_paths=paths, **kwargs)
        return asyncio.run(self.b.record(self.thread, args))

    def deliver(self):
        text = "Continue here."
        self.b.inputs.add("more", [text], None, self.b.turn)
        self.b.inputs.acknowledge("more", dict(turnId=self.b.turn))
        self.b.user_message(self.b.turn, dict(content=[dict(type="text", text=text)]))
        self.request()

    def test_named_files_match_the_scope_of_the_next_patch(self):
        self.begin(nodes=(3,))
        self.item(start=True)
        self.item(edits=[changed("old.md"), changed(self.cwd / "new.py", "add")])
        self.patch_file("update", "new.py")
        self.record(["new.py"], choice("Check for overlap", 1))
        self.assertNotIn("patched_paths", str(self.board.rows))
        self.patch_file("after", "after.py")
        self.finish()
        self.assertEqual(self.paths(3), ["old.md"])
        self.assertCountEqual(self.paths(5), ["new.py", "after.py"])
        self.assertFalse(self.paths(1))

    def test_direct_and_joint_sources_stay_required(self):
        self.begin(nodes=(1,))
        self.patch_file("score", "score.py")
        self.record(["score.py"], choice("Check overlap", 2))
        self.finish()
        self.assertEqual(self.view(5), [dict(path="score.py", nodes=["D01", "D05"])])
        self.assertFalse(self.paths(1))
        self.begin("joint", (1, 3))
        self.patch_file("shared")
        self.record(["settings.py"], choice("Audit"), choice("Publish"))
        self.finish()
        for nodes in ((6, 7), (1, 3), (1, 3, 6)):
            self.assertFalse(self.paths(*nodes))
        self.assertEqual(self.paths(1, 3, 6, 7), ["settings.py"])

    def test_note_remains_private_and_a_temporary_view_cannot_claim_it(self):
        note = self.c.parts.add(3, self.board.rows[3], "Private")
        self.begin(nodes=(note,))
        self.patch_file("note")
        self.record(["settings.py"], choice("Check private inputs"))
        self.finish()
        self.assertFalse(self.paths(5))
        self.assertEqual(self.paths(note, 5), ["settings.py"])
        self.begin("question", nodes=(1,))
        self.steer(3)
        self.patch_file("elsewhere")
        with self.assertRaisesRegex(ValueError, "patched_paths"):
            self.record(["settings.py"], choice("Other"))
        self.finish()
        self.assertEqual(self.paths(3), ["settings.py"])

    def test_only_verified_live_paths_in_the_same_input_can_be_named(self):
        self.save("old.py", "old")
        self.begin("next", (3,))
        self.patch_file("new", "new.py")
        self.patch_file("gone", "deleted.py", "delete")
        self.patch_file("private", ".env")
        self.item(start=True, key="rejected")
        self.item(key="rejected", edits=[changed("rejected.py")], status="failed")
        self.item(start=True, key="unfinished")
        self.item(key="unpaired", edits=[changed("unpaired.py")])
        for bad in (
            "old.py",
            "deleted.py",
            "rejected.py",
            "unpaired.py",
            "split.py",
            str(self.cwd / "new.py"),
            "./new.py",
            "../new.py",
            "new.py",
            "missing.py",
            ".env",
            {},
            None,
        ):
            with self.subTest(path=bad), self.assertRaisesRegex(
                ValueError, "patched_paths"
            ):
                self.record(["new.py", bad], choice("Check"))
        self.assertNotIn(5, self.board.rows)
        self.record(["new.py"], choice("Check"))
        self.item(key="unfinished")
        self.finish()
        self.assertEqual(self.paths(5), ["new.py"])
        self.assertEqual(self.paths(3), ["split.py"])

    def test_delivered_steer_expires_claims_including_patches_still_running(self):
        self.begin(nodes=(3,))
        self.patch_file("old", "before.md")
        self.item(start=True)
        self.deliver()
        self.item()
        for name in ("before.md", "split.py"):
            with self.assertRaisesRegex(ValueError, "patched_paths"):
                self.record([name], choice("Check"))
        self.patch_file("next", "after.py")
        self.record(["after.py"], choice("Check"))
        self.finish()
        self.assertCountEqual(self.paths(3), ["before.md", "split.py"])
        self.assertEqual(self.paths(5), ["after.py"])

    def test_two_inputs_editing_the_same_name_keep_separate_sources(self):
        self.begin(nodes=(3,))
        self.patch_file("early", kind="add")
        self.deliver()
        self.patch_file("late")
        self.patch_file("late-again")
        self.record(["settings.py"], choice("Report"))
        self.finish()
        for n in (3, 5):
            self.assertEqual(self.paths(n), ["settings.py"])
        self.assertEqual(
            self.view(3, 5),
            [dict(path="settings.py", nodes=["D03"], also_patched_by=[["D05"]])],
        )

    def test_only_a_first_batch_of_distinct_new_choices_can_bind(self):
        self.begin(nodes=(3,))
        self.patch_file("edit")
        for batch in (
            [],
            [choice("Split")],
            [choice("X"), choice("X")],
            [dict(id=1, revision=1, key=True)],
        ):
            with self.assertRaisesRegex(ValueError, "patched_paths"):
                self.record(["settings.py"], *batch)
        self.assertNotIn(5, self.board.rows)
        self.add_choice("Audit")
        with self.assertRaisesRegex(ValueError, "patched_paths"):
            self.record(["settings.py"], choice("Report"))
        self.finish()
        self.assertEqual(self.paths(3), ["settings.py"])
        self.assertFalse(self.paths(5))

    def test_stale_batch_and_interruption_never_publish_new_paths(self):
        self.save("settings.py", "old")
        self.begin("new", (3,))
        self.patch_file("update", kind="add")
        other = Board(self.root, self.thread)
        other.record(dict(decisions=[dict(id=3, revision=1, **choice("Revised"))]))
        failed = self.record(["settings.py"], choice("Check"))
        self.assertIn("Inputs changed", failed["error"])
        self.assertNotIn(5, self.board.rows)
        self.request()
        self.record(["settings.py"], choice("Reassessed"))
        self.finish("interrupted")
        self.assertFalse(self.paths(1, 3, 5))

    def test_local_preview_cannot_prove_the_patch_scope(self):
        self.begin(nodes=(1,), project=False)
        self.c.project(self.b.turn, 128000)
        self.patch_file("early")
        self.request()
        with self.assertRaisesRegex(ValueError, "patched_paths"):
            self.record(["settings.py"], choice("Report"))
        self.finish()

    def test_rename_claims_only_the_destination_and_rollback_restores_the_source(self):
        self.save("source.py", "before")
        self.begin("rename", (3,))
        self.patch_file("move", "source.py", movePath="new.py")
        with self.assertRaisesRegex(ValueError, "patched_paths"):
            self.record(["source.py"], choice("Report"))
        self.record(["new.py"], choice("Report"))
        self.finish()
        self.assertFalse(self.paths(1, 3))
        self.assertEqual(self.paths(5), ["new.py"])
        self.board.revert_turns({"rename"})
        self.assertEqual(self.paths(1), ["source.py"])
        self.assertFalse(self.paths(5))

    def test_overflow_invalid_claim_and_failed_commit_preserve_the_original_scope(self):
        self.begin(nodes=(3,))
        for i in range(MAX_TURN + 1):
            self.patch_file(str(i), f"{i}.py")
        last = f"{MAX_TURN}.py"
        for invalid in ([], last, ["0.py"], [last] * (MAX_TURN + 1)):
            with self.assertRaisesRegex(ValueError, "patched_paths"):
                self.record(invalid, choice("Report"))
        with self.assertRaisesRegex(ValueError, "patched_paths"):
            self.record([last], *(choice(f"Item {n}") for n in range(MAX_OWNERS + 1)))
        with patch.object(
            self.board, "append_batch", side_effect=sqlite3.OperationalError
        ):
            with self.assertRaises(sqlite3.OperationalError):
                self.record([last], choice("Report"))
        self.assertNotIn(5, self.board.rows)
        self.finish()
        self.assertEqual(len(self.paths(3)), MAX_PATHS)
        self.assertIn(last, self.paths(3))

    def test_full_conversation_cannot_reassign_history(self):
        self.save("settings.py", "before")
        self.begin("full", ())
        self.patch_file("replace", kind="add")
        with self.assertRaisesRegex(ValueError, "patched_paths"):
            self.record(["settings.py"], choice("Replace"))
        self.finish()
        self.assertFalse(self.paths(1))


class Files(FileProject):
    def test_added_paths_count_each_filename_once_across_edit_scopes(self):
        for i, (name, nodes) in enumerate(
            [
                ("shared.py", (1,)),
                ("shared.py", (1, 2)),
                ("either.py", (2,)),
                ("either.py", (3,)),
                ("both.py", (2, 1)),
                ("elsewhere.py", (2, 4)),
            ]
        ):
            self.save(name, f"edit-{i}", nodes)
        files = self.board.files
        for current, extra in [({1}, {2, 3}), ({2}, {1}), ({3}, {1, 2}), (set(), {4})]:
            for hidden in (set(), {"either.py"}, {"both.py", "shared.py"}):
                old = {p for p, _ in files.groups(current, hidden)}
                new = {p for p, _ in files.groups(current | extra, hidden)}
                self.assertEqual(files.added_paths(current, extra, hidden), new - old)
        self.assertEqual(
            files.added_paths({1}, {2, 3}, set()), {"either.py", "both.py"}
        )

    def test_only_paths_stored_and_replayed_within_their_scope(self):
        self.save("src/train.py")
        expected = [dict(path="src/train.py", nodes=["D01"])]
        self.assertEqual(self.view(1), expected)
        self.assertEqual(self.view(2), expected)
        self.assertEqual(self.view(3), [])
        self.assertEqual(self.view(4), expected)
        self.assertEqual(self.view(), [])
        self.c.use([2])
        self.assertEqual(
            self.c.project("check", 128000)["context"]["past_patches"], expected
        )
        with closing(sqlite3.connect(self.board.db)) as db:
            data = str(db.execute("SELECT * FROM patch_paths").fetchall())
            self.assertIn("src/train.py", data)
            self.assertNotIn("private diff sentinel", data)
            self.assertNotIn(str(self.root), data)
        self.assertFalse(self.cwd.exists())

    def test_shared_patch_is_never_split_across_individual_branches(self):
        self.save("joined.py", nodes=(2, 3))
        self.assertEqual(self.paths(2), [])
        self.assertEqual(self.paths(3), [])
        self.assertEqual(self.paths(1, 3), [])
        self.assertEqual(self.view(4), [dict(path="joined.py", nodes=["D02", "D03"])])
        self.assertEqual(self.view(3, 2), self.view(4))

    def test_unscoped_replacement_hides_both_sources_without_adding_a_claim(self):
        self.save("settings.py", "one", (1,), "add")
        self.save("settings.py", "two", (3,))
        self.save("settings.py", "edit", ())
        self.assertTrue(self.paths(1) and self.paths(3))
        self.begin("chat", ())
        self.patch_file("replace", kind="add")
        self.patch_file("new", "unrelated.py", "add")
        self.patch_file("update", "private.py")
        self.finish()
        self.assertFalse(self.paths(4))
        with closing(sqlite3.connect(self.board.db)) as db:
            rows = db.execute(
                "SELECT turn,path,nodes FROM patch_paths WHERE turn IN ('edit','chat')"
            ).fetchall()
        self.assertEqual(rows, [("chat", "settings.py", "[]")])
        self.board.revert_turns({"chat"})
        self.assertEqual(self.paths(1), ["settings.py"])
        self.assertEqual(self.paths(3), ["settings.py"])

    def test_unscoped_rename_cuts_both_known_names(self):
        self.save("old.py", "one", (1,))
        self.save("dest.py", "two", (3,))
        self.save("keep.py", "three", (1,))
        self.begin("chat", ())
        self.patch_file("move", "old.py", movePath="dest.py")
        self.patch_file("unknown", "other.py", move_path="unrelated.py")
        self.assertEqual(self.paths(4), ["keep.py"])
        self.finish()
        self.assertEqual(self.paths(4), ["keep.py"])
        with closing(sqlite3.connect(self.board.db)) as db:
            rows = db.execute(
                "SELECT path,nodes FROM patch_paths WHERE turn='chat'"
            ).fetchall()
        self.assertCountEqual(rows, [("old.py", "[]"), ("dest.py", "[]")])

    def test_replacement_updates_cached_requests_before_turn_completion(self):
        self.save("settings.py", "first", (1,))
        self.save("settings.py", "second", (3,))
        self.save("keep.py", "third", (3,))
        self.begin("replace", (4,))
        initial = self.c.project("replace", 128000)
        self.assertIn("settings.py", str(initial))
        self.item(start=True)
        self.item(status="failed", edits=[changed("settings.py", "delete")])
        self.patch_file("edit", "keep.py")
        self.patch_file("add", "new.py", "add")
        self.assertIs(initial, self.c.project("replace", 128000))
        self.patch_file("reuse", kind="add")
        updated = self.c.project("replace", 128000)
        self.assertEqual(
            updated["context"]["past_patches"], [dict(path="keep.py", nodes=["D03"])]
        )
        self.assertIn("settings.py", str(initial))
        self.assertEqual(self.paths(4), ["keep.py"])
        self.assertFalse(self.paths(1))
        self.patch_file("again", kind="add")
        self.assertIs(updated, self.c.project("replace", 128000))
        self.finish()
        self.assertCountEqual(self.paths(4), ["settings.py", "keep.py", "new.py"])
        self.assertFalse(self.paths(1))

    def test_new_branch_and_review_cannot_revive_a_deleted_name(self):
        self.save("split.py", "split", (1,))
        self.save("score.py", "score", (2,))
        self.begin("new", (3,))
        self.patch_file("delete", "score.py", "delete")
        self.add_choice("Check rates", 2)
        current = self.c.project("new", 128000)["context"]
        self.assertEqual(current["work"], ["D05"])
        self.assertEqual(
            current["past_patches"], [dict(path="split.py", nodes=["D01"])]
        )
        self.assertEqual(
            self.c.read_work()["decision_context"]["past_patches"],
            current["past_patches"],
        )
        self.b.correct(self.board.rows[1], "Use one fold per person")
        req = json.loads(self.b.writer.write.call_args.args[0])
        self.assertNotIn("score.py", str(req["params"]["additionalContext"]))

    def test_incomplete_ownership_retires_only_verified_replacements(self):
        self.save("settings.py", "one", (1,))
        self.begin("missed", (3,), project=False)
        self.assertEqual(self.c.patch_scope(), ())
        self.item(edits=[changed("settings.py", "delete")])
        for key in ("failed", "declined"):
            self.item(start=True, key=key)
            self.item(key=key, status=key, edits=[changed("settings.py", "delete")])
        self.item(start=True, key="elsewhere")
        self.item(
            key="elsewhere",
            edits=[changed("settings.py", "add")],
            threadId=str(uuid4()),
        )
        self.finish()
        self.assertEqual(self.paths(1), ["settings.py"])
        self.begin("lost", (3,), project=False)
        self.patch_file("gone", "settings.py", "delete")
        self.finish()
        self.assertFalse(self.paths(4))

    def test_split_and_unscoped_replacement_in_one_turn(self):
        self.save("settings.py", "one", (1,))
        self.begin("two", (3,))
        self.patch_file("edit")
        self.patch_file("create", "new.py", "add")
        self.steer()
        self.assertEqual(self.c.patch_scope(), ())
        self.patch_file("gone", "new.py", "delete")
        self.item(start=True, key="unscoped")
        self.steer(2)
        self.item(key="unscoped", edits=[changed("settings.py", "add")])
        self.patch_file("score")
        self.finish()
        self.assertEqual(self.view(4), [dict(path="settings.py", nodes=["D02"])])
        self.assertFalse(self.paths(1))
        self.assertFalse(self.paths(3))

    def test_successful_replacement_then_interruption_hides_only_old_names(self):
        self.save("settings.py", "one", (1,))
        self.save("keep.py", "two", (1,))
        for status in ("interrupted", "failed"):
            with self.subTest(status=status):
                self.begin(status, (3,))
                self.patch_file("edit", "keep.py")
                self.patch_file("replace", kind="add")
                self.patch_file("new", "private.py", "add")
                self.finish(status)
                self.assertEqual(self.paths(1), ["keep.py"])
                self.assertFalse(self.paths(3))
                with closing(sqlite3.connect(self.board.db)) as db:
                    rows = db.execute(
                        "SELECT path,nodes FROM patch_paths WHERE turn=?", (status,)
                    ).fetchall()
                self.assertEqual(rows, [("settings.py", "[]")])
                self.board.revert_turns({status})
                self.assertIn("settings.py", self.paths(1))

    def test_over_limit_owners_cannot_keep_or_acquire_a_reused_name(self):
        self.save("settings.py", "old", (1,))
        self.begin("many")
        self.c.patches.begin(
            dict(id="many", status="inProgress"), range(1, MAX_OWNERS + 2)
        )
        self.item(key="many", edits=[changed("settings.py", "add")])
        self.finish()
        self.assertFalse(self.paths(4))
        self.assertNotIn("settings.py", self.board.files.known)

    def test_completion_must_match_start_thread_transaction_and_turn(self):
        self.begin()
        self.item()
        self.item(start=True)
        self.item(status="failed")
        self.item()
        self.item(start=True, key="denied")
        self.item(status="declined", key="denied")
        self.item(start=True, key="sibling", threadId=str(uuid4()))
        self.item(key="sibling")
        self.item(start=True, key="other", turnId="old")
        self.item(key="other")
        self.item(start=True, key="ignored")
        self.item(key="ignored", threadId=str(uuid4()))
        self.item(start=True, key="another")
        self.item(key="another", turnId="old")
        self.item(start=True, key="late")
        self.finish()
        self.begin("second")
        self.item(key="late")
        self.finish()
        self.assertEqual(self.view(1), [])
        with closing(sqlite3.connect(self.board.db)) as db:
            self.assertFalse(
                db.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='patch_paths'"
                ).fetchone()
            )

    def test_interrupted_turn_and_undelivered_selection_cannot_claim_paths(self):
        self.begin()
        self.item(start=True)
        self.item()
        self.finish("interrupted")
        self.begin("miss", project=False)
        self.item(start=True)
        self.item()
        self.finish()
        self.begin("full", nodes=())
        self.item(start=True)
        self.item()
        self.finish()
        self.assertEqual(self.view(1), [])

    def test_patch_after_a_missing_request_has_no_owners(self):
        self.save("old.py", "known")
        self.begin("late", (3,))
        self.patch_file("start", "first.py")
        self.notify("thread/tokenUsage/updated", turnId="late")
        # This patch arrived without the graph projection for its request.
        self.patch_file("unrelated", "outside.py")
        self.patch_file("reuse", "old.py", kind="add")
        self.request()
        self.patch_file("end", "last.py")
        self.finish()
        self.assertFalse(self.paths(1))
        self.assertCountEqual(self.paths(3), ["first.py", "last.py"])

    def test_steer_does_not_relabel_a_patch_in_flight(self):
        self.begin()
        self.item(start=True)
        self.c.start("first", (3,))
        self.request()
        self.item()
        self.item(start=True, key="next")
        self.item(key="next", edits=[changed("export.py")])
        self.finish()
        self.assertEqual(self.paths(1), ["split.py"])
        self.assertEqual(self.paths(3), ["export.py"])

    def test_same_file_in_one_turn_matches_separate_turns(self):
        self.begin()
        self.patch_file("split", kind="add")
        self.steer(3)
        self.patch_file("export")
        self.finish()
        self.assertEqual(self.view(1), [dict(path="settings.py", nodes=["D01"])])
        self.assertEqual(self.view(3), [dict(path="settings.py", nodes=["D03"])])
        self.assertEqual(self.view(2), self.view(1))
        together = self.view(4)
        self.assertEqual(len(together), 1)
        self.assertEqual(
            {tuple(together[0]["nodes"]), *map(tuple, together[0]["also_patched_by"])},
            {("D01",), ("D03",)},
        )
        self.board.revert_turns({"first"})
        self.assertFalse(self.view(4))
        self.save("settings.py", "new", (1,), kind="add")
        self.save("settings.py", "follow-up", (3,))
        self.assertEqual(self.view(4), together)
        self.c.use([4])
        self.assertEqual(
            self.c.project("check", 128000)["context"]["past_patches"], together
        )
        self.board.revert_turns({"follow-up"})
        self.assertEqual(self.view(4), self.view(1))
        self.assertFalse(self.view(3))

    def test_joint_patch_stays_joint_alongside_independent_edits(self):
        self.begin()
        self.patch_file("split")
        self.steer(1, 3)
        self.patch_file("both")
        self.steer(3, 1)
        self.patch_file("both-again")
        self.finish()
        self.assertEqual(self.view(1), [dict(path="settings.py", nodes=["D01"])])
        self.assertFalse(self.view(3))
        (shared,) = self.view(4)
        groups = [shared["nodes"], *shared["also_patched_by"]]
        self.assertCountEqual(list(map(sorted, groups)), [["D01"], ["D01", "D03"]])
        self.assertNotIn("D03", str(self.view(2)))

    def test_same_path_keeps_the_scope_at_tool_start(self):
        self.begin()
        self.item(start=True)
        self.steer(3)
        self.item()
        self.patch_file("other", "split.py")
        self.steer(4)
        self.item(start=True, key="refused")
        self.item(key="refused", status="declined")
        self.finish()
        self.assertEqual(self.paths(1), ["split.py"])
        self.assertEqual(self.paths(3), ["split.py"])
        self.assertNotIn("D04", str(self.view(4)))

    def test_same_turn_reuse_cuts_only_the_earlier_file_history(self):
        self.save("settings.py", "previous", (4,))
        self.begin()
        self.patch_file("old")
        self.steer(3)
        self.patch_file("replace", kind="add")
        self.steer(2)
        self.patch_file("current")
        self.steer(3)
        self.patch_file("again")
        self.finish()
        self.assertFalse(self.view(1))
        self.assertEqual(self.view(2), [dict(path="settings.py", nodes=["D02"])])
        self.assertEqual(self.view(3), [dict(path="settings.py", nodes=["D03"])])
        self.assertNotIn("D04", str(self.view(4)))
        self.board.revert_turns({"first"})
        self.assertEqual(self.view(4), [dict(path="settings.py", nodes=["D04"])])

    def test_rename_delete_and_reuse_in_a_single_turn(self):
        self.save("new.py", "previous", (2,))
        self.begin()
        self.patch_file("split")
        self.steer(3)
        self.patch_file("move", movePath="new.py")
        self.steer(1)
        self.patch_file("current", "new.py")
        self.finish()
        self.assertEqual(self.paths(3), ["new.py"])
        self.assertEqual(self.paths(1), ["new.py"])
        self.assertNotIn("D02", str(self.view(4)))
        self.begin("remove")
        self.patch_file("update", "new.py")
        self.steer(3)
        self.patch_file("delete", "new.py", "delete")
        self.finish()
        self.assertFalse(self.view(4))
        self.begin("restore")
        self.patch_file("add", "new.py", "add")
        self.steer(3)
        self.patch_file("delete", "new.py", "delete")
        self.patch_file("update", "new.py")
        self.finish()
        self.assertFalse(self.view(1))
        self.assertEqual(self.view(4), [dict(path="new.py", nodes=["D03"])])

    def test_independent_note_and_decision_do_not_reveal_each_other(self):
        note = self.c.parts.add(3, self.board.rows[3], "Local note")
        self.begin()
        self.patch_file("split")
        self.steer(note)
        self.patch_file("note")
        self.finish()
        self.assertEqual(self.view(1), [dict(path="settings.py", nodes=["D01"])])
        self.assertEqual(self.view(note), [dict(path="settings.py", nodes=["C01"])])
        self.assertFalse(self.view(3))
        self.assertEqual(self.view(4), self.view(1))

    def test_multiple_sources_cannot_displace_paths_or_cross_budgets(self):
        name = "src/<shared>.py"
        self.save(name, "split", (1,))
        self.save("independent.py", "export", (3,))
        self.save(name, "joint", (1, 3))
        self.save(name, "update", (3,))
        packet = dict(choices=[dict(id=f"D{n:02}", decision="OK") for n in (1, 3)])
        initial = projected_bytes(packet)
        # Metadata may use the few bytes left when another path cannot
        # fit, but it cannot push a complete location out of a request.
        for room in range(360):
            data = packet.copy()
            self.board.files.attach(data, room)
            self.assertLessEqual(projected_bytes(data) - initial, room)
            paths = data.get("past_patches", ())
            names = [p["path"] for p in paths]
            self.assertEqual(len(set(names)), len(names))
            baseline = packet.copy()
            with patch.object(self.board.files, "shared", {}):
                self.board.files.attach(baseline, room)
            self.assertEqual(
                names, [p["path"] for p in baseline.get("past_patches", ())]
            )
        (merged,) = [p for p in paths if p["path"] == name]
        self.assertEqual(len(merged["also_patched_by"]), 2)

    def test_following_a_new_branch_does_not_require_its_starting_card(self):
        self.begin(nodes=(3,))
        self.item(start=True, key="in-flight")
        n = self.add_choice("Check overlap", 1)
        self.c.project("first", 128000)
        self.item(key="in-flight", edits=[changed("cohort.md")])
        self.patch_file("check", "overlap.py")
        self.finish()
        self.assertEqual(self.c.work, (n,))
        self.assertEqual(self.board.rows[n]["derived_from"], [3])
        self.assertEqual(self.view(n), [dict(path="overlap.py", nodes=["D05"])])
        self.assertEqual(self.paths(3), ["cohort.md"])
        self.assertFalse(self.view(1))
        self.assertEqual(Composer(self.board).work, (n,))

    def test_explicit_and_transitive_inputs_keep_their_attribution(self):
        self.begin(nodes=(1,))
        self.add_choice("Review per person", 2)
        self.assertEqual(self.c.patch_scope(), (1, 5))
        self.finish()
        self.begin("joint", nodes=(1, 3))
        self.add_choice("Separate audit")
        self.assertEqual(self.c.patch_scope(), (1, 3, 6))
        self.patch_file("both")
        self.finish()
        self.assertFalse(self.view(6))
        self.assertFalse(self.view(1, 6))
        self.assertEqual(self.paths(1, 3, 6), ["settings.py"])

    def test_new_branch_cannot_claim_a_note_or_a_temporary_selection(self):
        note = self.c.parts.add(3, self.board.rows[3], "Private")
        self.begin(nodes=(note,))
        n = self.add_choice("Private check", 1)
        self.assertEqual(self.c.patch_scope(), (note, n))
        self.patch_file("note")
        self.finish()
        self.assertFalse(self.view(n))
        self.assertEqual(self.paths(note, n), ["settings.py"])
        self.begin("repair", nodes=(3,))
        self.c.start("repair", (3,), repair=True)
        self.c.project("repair", 128000)
        other = self.add_choice("Temporary check", 1)
        self.assertEqual(self.c.patch_scope(), (3, other))

    def test_independent_batch_keeps_all_new_owners(self):
        self.begin(nodes=(3,))
        a = self.add_choice("First check", 1)
        b = self.add_choice("Other check", 1)
        self.assertEqual(self.c.patch_scope(), (a, b))
        self.patch_file("shared")
        self.finish()
        self.assertFalse(self.view(a))
        self.assertFalse(self.view(b))
        self.assertEqual(self.c.work, (a, b))
        self.assertEqual(self.paths(a, b), ["settings.py"])

    def test_late_edits_or_changed_selection_keep_the_original_scope(self):
        self.begin(nodes=(3,))
        n = self.add_choice("Check", 1)
        self.assertEqual(self.c.patch_scope(), (n,))
        self.c.use([2])
        self.assertEqual(self.c.patch_scope(), (3, n))
        self.finish()
        self.begin("changed", nodes=(3,))
        m = self.add_choice("Check other", 2)
        self.assertEqual(self.c.patch_scope(), (m,))
        self.board.correct(self.board.rows[m], "Keep separate")
        self.assertEqual(self.c.patch_scope(), (3, m))

    def test_a_rewritten_choice_stays_with_the_new_one(self):
        self.begin(nodes=(3,))
        n = self.add_choice("Overlap", 1)
        before = self.board.rows.copy()
        result = self.board.record(
            dict(decisions=[dict(id=3, revision=1, **choice("Use a different export"))])
        )
        self.c.changed(before, result["saved"])
        self.assertEqual(self.c.patch_scope(), (3, n))
        self.patch_file("mixed")
        self.finish()
        self.assertFalse(self.view(n))
        self.assertEqual(self.paths(3, n), ["settings.py"])

    def test_overflow_cannot_revive_a_deleted_or_replaced_location(self):
        self.save("removed.py", "old", (1,))
        self.save("reused.py", "older", (1,))
        self.begin(nodes=(3,))
        self.patch_file("delete", "removed.py", "delete")
        self.patch_file("replace", "reused.py", "add")
        for k in range(MAX_TURN + 2):
            self.patch_file(str(k), f"data/table-{k}.py", "add")
        self.patch_file("edit", "reused.py")
        self.finish()
        self.assertFalse(self.paths(1))
        self.assertIn("reused.py", self.paths(3))
        with closing(sqlite3.connect(self.board.db)) as db:
            rows = db.execute(
                "SELECT path,nodes FROM patch_paths WHERE turn='first'"
            ).fetchall()
        self.assertEqual(len(rows), MAX_TURN + 1)
        self.assertEqual([name for name, raw in rows if raw == "[]"], ["removed.py"])
        self.board.revert_turns({"first"})
        self.assertCountEqual(self.paths(1), ["removed.py", "reused.py"])
        self.assertFalse(self.paths(3))

    def test_review_sources_do_not_expand_through_a_shared_file(self):
        for i, nodes in enumerate(((1,), (2,), (3,), (4,), (2, 3), (2, 4))):
            self.save("pipeline.py", str(i), nodes)
        self.b.correct(self.board.rows[1], "Use one fold per person")
        req = json.loads(self.b.writer.write.call_args.args[0])
        data = json.loads(
            req["params"]["additionalContext"]["decision_continuity"]["value"]
        )
        self.assertLessEqual(projected_bytes(data), REPAIR_BYTES)
        (ref,) = data["past_patches"]
        self.assertEqual(ref["path"], "pipeline.py")
        self.assertCountEqual(
            [ref["nodes"], *ref["also_patched_by"]], [["D02"], ["D04"], ["D02", "D04"]]
        )
        self.assertEqual(self.view(1), [dict(path="pipeline.py", nodes=["D01"])])
        self.assertEqual(self.view(3), [dict(path="pipeline.py", nodes=["D03"])])

    def test_a_warm_shared_path_read_never_reencodes_the_index(self):
        self.save("data.py", "old", (1,))
        self.save("data.py", "new", (3,))
        self.board.refresh()
        packet = dict(choices=[dict(id=x, decision="OK") for x in ("D01", "D03")])
        with patch(
            "patch_paths.projected_bytes",
            side_effect=AssertionError("unexpected encode"),
        ):
            self.board.files.attach(packet, 1024)
        self.assertEqual(
            packet["past_patches"],
            [dict(path="data.py", nodes=["D01"], also_patched_by=[["D03"]])],
        )

    def test_review_gets_only_affected_locations(self):
        self.save("first.py")
        self.save("score.py", "score", (2,))
        self.save("unrelated.py", "other", (3,))
        self.save("comparison.py", "last", (4,))
        self.save("cross.py", "cross", (1, 3))
        self.save("joint.py", "joint", (1, 2))
        self.b.correct(self.board.rows[1], "By person")
        req = json.loads(self.b.writer.write.call_args.args[0])
        data = json.loads(
            req["params"]["additionalContext"]["decision_continuity"]["value"]
        )
        self.assertLessEqual(projected_bytes(data), REPAIR_BYTES)
        self.assertEqual(
            {r["path"] for r in data["past_patches"]},
            {"score.py", "comparison.py", "joint.py"},
        )
        self.assertNotIn("unrelated.py", str(req))
        self.assertNotIn("cross.py", str(req))
        self.assertEqual(self.paths(1), ["first.py"])
        self.assertNotIn("score.py", self.paths(2))

    def test_paths_on_private_material_never_rise_to_the_parent(self):
        note = self.c.parts.add(1, self.board.rows[1], "A draft")
        other = self.c.parts.add(1, self.board.rows[1], "Another draft")
        self.save("notes.py", nodes=(note,))
        self.assertEqual(self.view(note), [dict(path="notes.py", nodes=["C01"])])
        self.assertEqual(self.paths(1), [])
        self.assertEqual(self.paths(2), [])
        self.assertEqual(self.paths(other), [])

    def test_restore_another_directory_fork_rewind_and_clear(self):
        self.save("src/old.py")
        self.save("src/new.py", "second")

        def read(thread, cwd):
            b = Board(self.root, thread, cwd=cwd)
            return Composer(b).portable_selection((1,))[0].get("past_patches", [])

        self.assertEqual(read(self.thread, self.root / "unrelated"), [])
        self.assertEqual(read(self.thread, self.cwd), self.view(1))
        child = str(uuid4())
        self.board.copy_to(child, excluded={"second"})
        self.assertEqual([r["path"] for r in read(child, self.cwd)], ["src/old.py"])
        self.assertEqual(self.paths(1), ["src/new.py", "src/old.py"])
        Board(self.root, self.thread).revert_turns({"first"})
        self.assertEqual(self.paths(1), ["src/new.py"])
        self.board.clear(self.board.seq)
        self.assertFalse(self.view())
        self.board.undo_clear()
        self.assertEqual(self.paths(1), ["src/new.py"])
        self.board.clear(self.board.seq)
        self.board.record(dict(decisions=[choice("Different project")]))
        self.assertEqual(self.paths(5), [])

    def test_new_scope_after_rename_and_rewind_delete(self):
        self.save("src/split.py")
        self.save("src/split.py", "move", move_path=str(self.cwd / "src/test.py"))
        self.assertEqual(self.paths(1), ["src/test.py"])
        self.save("src/test.py", "delete", kind="delete")
        self.assertEqual(self.paths(1), [])
        self.board.revert_turns({"delete"})
        self.assertEqual(self.paths(1), ["src/test.py"])
        self.board.revert_turns({"move"})
        self.assertEqual(self.paths(1), ["src/split.py"])

    def test_reused_name_starts_a_new_history_even_after_an_update(self):
        self.save("old.py")
        self.begin("reuse", nodes=(3,))
        for action in ("add", "update"):
            self.item(start=True, key=action)
            self.item(key=action, edits=[changed("old.py", action)])
        self.finish()
        self.assertEqual(self.paths(1), [])
        self.assertEqual(self.paths(3), ["old.py"])
        self.board.revert_turns({"reuse"})
        self.assertEqual(self.paths(1), ["old.py"])
        self.assertEqual(self.paths(3), [])

    def test_unchanged_and_append_only_queries_do_not_reparse_history(self):
        index = self.board.files
        self.save("older.py")
        with self.board.write() as db:
            db.executemany(
                "INSERT INTO patch_paths(turn,workspace,path,nodes,fresh) VALUES(?,?,?,?,0)",
                (
                    (str(i), index.workspace, "same.py", '["D03"]')
                    for i in range(MAX_HISTORY)
                ),
            )
        self.assertEqual(len(index.rows), MAX_HISTORY)
        self.assertFalse(self.view(1))
        self.assertEqual(self.paths(3), ["same.py"])
        self.assertEqual(len(index.by_node["D03"]), 1)
        with patch("patch_paths.entry", wraps=entry) as decode:
            self.save("new.py", "new")
            self.assertEqual(self.paths(1), ["new.py"])
            self.assertEqual(decode.call_count, 1)
        self.board.revert_turns({"new", "1"})
        self.assertEqual(self.paths(1), ["older.py"])

    def test_invalid_optional_records_cannot_supply_or_break_the_selection(self):
        self.save("ok.py")
        with self.board.write() as db:
            db.executemany(
                "INSERT INTO patch_paths(turn,workspace,path,nodes,fresh) VALUES('bad',?,?,?,0)",
                (
                    (self.board.files.workspace, p, n)
                    for p, n in (
                        ("../outside.py", '["D01"]'),
                        ("nested.py", "[[]]"),
                        ("partial.py", '["D01", false]'),
                        ("unknown.py", '["D00"]'),
                        ("invalid.py", "{"),
                        ("many.py", "[" * 1500),
                    )
                ),
            )
        self.assertEqual(self.paths(1), ["ok.py"])
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE patch_paths(other TEXT)")
            index = PathIndex(self.cwd)
            index.refresh(db)
            self.assertFalse(index.by_node)

    def test_lost_note_or_full_conversation_does_not_claim_changes(self):
        note = self.c.parts.add(1, self.board.rows[1], "Private note")
        self.begin(nodes=(note,))
        self.c.parts.items.pop(note)
        self.assertFalse(self.c.patch_scope())
        self.finish()
        self.begin("chat", nodes=())
        new = self.board.record(dict(decisions=[choice("Other")]))
        self.c.changed({}, new["saved"])
        self.item(start=True)
        self.item()
        self.finish()
        self.assertEqual(self.paths(5), [])

    def test_old_board_and_path_only_turn_can_be_reconciled(self):
        self.board.clear(self.board.seq)
        self.begin(nodes=(), project=False)
        new = self.board.record(dict(decisions=[choice("New project")]))
        self.c.changed({}, new["saved"])
        self.item(start=True)
        self.item()
        self.finish()
        with closing(sqlite3.connect(self.board.db)) as db:
            self.assertEqual(sources(db), {"first"})
        self.assertEqual(self.paths(5), ["split.py"])
        self.board.revert_turns({"first"})
        self.assertFalse(self.paths(5))

    def test_only_complete_locations_fit_after_other_evidence(self):
        self.save("independent.py", "first", (3,))
        self.begin("second")
        self.item(start=True)
        self.item(edits=[changed(f"train/{n}/" + "<" * 35 + ".py") for n in range(20)])
        self.finish()
        self.assertIn("independent.py", self.paths(4))
        paths = self.view(4)
        self.assertLessEqual(projected_bytes(dict(past_patches=paths)), MAX_BYTES)
        self.assertLessEqual(len(paths), MAX_PATHS)
        self.assertTrue(all(r["path"].endswith(".py") for r in paths))
        packet = dict(
            choices=[dict(id="D01", decision="Split"), dict(id="D03", decision="Other")]
        )
        for room in range(1200):
            data = packet.copy()
            self.board.files.attach(data, room)
            self.assertLessEqual(projected_bytes(data) - projected_bytes(packet), room)
        self.c.use([4])
        for window in (9000, 12345, 19200, 48000, 100000):
            data = self.c.project("check", window)["context"]
            self.assertEqual(len(data["choices"]), 4)
            self.assertLessEqual(projected_bytes(data), max(1024, window // 12))

    def test_building_another_preview_does_not_read_the_database_or_open_files(self):
        self.save("config.py")
        self.board.refresh()
        with patch(
            "sqlite3.connect", side_effect=AssertionError("unexpected read")
        ), patch("builtins.open", side_effect=AssertionError("unexpected open")):
            for n in (1, 2, 3, 4):
                self.c.portable_selection([n])

    def test_ignore_tool_deltas_commands_large_diffs_and_unsupported_payloads(self):
        self.begin()
        params = dict(
            threadId=self.thread,
            turnId="first",
            item=dict(
                type="fileChange",
                status="completed",
                id="edit",
                changes=[changed("ok.py")],
            ),
        )
        params["item"]["id"] = "agentMessage"
        big = encode(dict(method="item/completed", params=params, body="x" * MAX_ITEM))
        with patch(
            "bridge.json.loads", side_effect=AssertionError("decoded tool stream")
        ):
            self.assertTrue(self.b.server(big))
            self.notify("item/fileChange/outputDelta", delta="fileChange")
            self.notify(
                "item/completed",
                item=dict(type="commandExecution", command="touch score.py"),
            )
        self.item(start=True)
        self.item(edits=[{}, "invalid", dict(kind="update", path="test.py")])
        self.finish()
        self.assertFalse(self.paths(1))

    def test_paths_are_lexically_bounded_and_local(self):
        for sample in (
            None,
            [],
            42,
            "",
            ".",
            "/other/score.py",
            "x/../score.py",
            "../out",
            "/tmp/a\u202e.py",
            "a\x1bb.py",
            "bad\npath",
            "\ud800",
            "x" * 257,
            ".env.local",
            "deploy/.env",
            "x/.git/config",
            ".codex/auth.json",
            ".ssh/id",
            "a/.gnupg/key",
        ):
            with self.subTest(path=repr(sample)):
                self.assertIsNone(relative_path(self.cwd, sample))
        self.assertEqual(
            relative_path(self.cwd, str(self.cwd / "计算 1.py")), "计算 1.py"
        )
        self.assertIsNone(relative_path(None, "src/1.py"))
        self.assertEqual(
            list(locations(self.cwd, [changed("x", movePath="y")])),
            [("x", "delete"), ("y", "add")],
        )
        self.assertEqual(list(locations(self.cwd, [changed("x", "unknown")])), [])
        self.assertEqual(list(locations(self.cwd, [changed("x")] * (MAX_TURN + 1))), [])


if __name__ == "__main__":
    unittest.main()
