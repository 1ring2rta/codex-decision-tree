"""Check evidence, scopes, turn boundaries and atomic board writes without a model."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugin"))
import intent
from board import Board

QUOTE = "保留原始大小写"
SOURCE = ("Private preamble. " + QUOTE + "。Unrelated postscript.", "Keep files local.")
SCOPED = dict(quote=QUOTE, nodes=[2, 1])
PROJECT = dict(quote="Keep files local.", project=True)
CHOICE = dict(decision="Store as CSV", reason="Simple", impact="Easy to inspect")


class Intent(unittest.TestCase):
    def setUp(self):
        home = TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.home = Path(home.name)
        self.board = Board(self.home, str(uuid4()))
        self.board.toggle(True)
        self.board.record(
            dict(decisions=[CHOICE, dict(CHOICE, decision="Preserve field order")])
        )

    def save(self, *items, turn="a", texts=SOURCE):
        return self.board.record(
            dict(decisions=[], intents=list(items)), turn=turn, texts=texts
        )["saved_intents"]

    def withdraw(self, ref, text, *, turn="a", **scope):
        return self.save(
            dict(ref, retire=True, release_quote=text, **scope),
            turn=turn,
            texts=(text,),
        )

    def read(self, after=0):
        return self.board.record(dict(decisions=[], after_intent_id=after))

    def test_selected_text_only_and_repeat_saves(self):
        self.assertEqual(self.read(), dict(intents=[], intent_total=0))
        with closing(sqlite3.connect(self.board.db)) as db:
            self.assertFalse(
                db.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='intents'"
                ).fetchone()
            )
        refs = self.save(SCOPED, PROJECT)
        version = self.board.intent_version
        self.assertEqual(refs, [dict(id=1, revision=1), dict(id=2, revision=1)])
        self.assertEqual(
            self.save(dict(SCOPED, nodes=[1, 2]), dict(PROJECT, **refs[1])), refs
        )
        self.assertEqual(self.board.intent_version, version)
        latest = Board(self.home, self.board.thread)
        self.assertEqual(latest.intents[1], dict(quote=QUOTE, nodes=[1, 2], **refs[0]))
        self.assertEqual(latest.intents[2], dict(PROJECT, **refs[1]))
        self.assertNotIn(b"Private preamble", self.board.db.read_bytes())
        self.assertNotIn(b"Unrelated postscript", self.board.db.read_bytes())

    def test_no_inferred_assembled_older_or_client_supplied_evidence(self):
        self.save(PROJECT)
        for proposal, texts in [
            ("Keep files local.", ("New text only",)),
            ("Keep files local.", ("Keep files ", "local.")),
            ("Keep files local.", ("keep files local.",)),
            ("Use local storage.", SOURCE),
            (
                "Keep files local.",
                ({"kind": "untrusted", "value": "Keep files local."},),
            ),
            ("Copied from a tool", ()),
            ("  ", SOURCE),
            ("a" * 241, ("a" * 241,)),
        ]:
            with self.subTest(proposal=proposal, texts=texts), self.assertRaises(
                ValueError
            ):
                self.save(dict(quote=proposal, project=True), turn="b", texts=texts)
        with self.assertRaises(ValueError):
            self.save(dict(SCOPED, turn="a", texts=list(SOURCE)))
        with self.assertRaises(ValueError):
            self.save(SCOPED, turn=None)
        with self.assertRaises(ValueError):
            self.save(dict(id=1, revision=1, retire=True), turn="b", texts=())
        self.assertEqual(self.read()["intent_total"], 1)

    def test_no_scope_promotion_or_cross_map_updates(self):
        a, b = self.save(SCOPED, PROJECT)
        self.board.change(self.board.rows[2], retired=True)
        self.assertEqual(self.board.intents[1]["nodes"], [1])
        self.board.change(self.board.rows[1], retired=True)
        self.assertEqual(list(self.board.intents), [2])
        self.board.clear(self.board.seq)
        self.assertFalse(self.read()["intents"])
        with self.assertRaises(ValueError):
            self.save(dict(b, retire=True))
        self.board.undo_clear()
        self.board.change(self.board.rows[2], retired=False)
        self.assertEqual(self.board.intents[1], dict(a, quote=QUOTE, nodes=[2]))

    def test_revise_retire_and_reject_stale_writes(self):
        (old,) = self.save(SCOPED)
        (changed,) = self.save(
            dict(old, **PROJECT), turn="next", texts=("Now: Keep files local.",)
        )
        self.assertEqual(changed, dict(id=1, revision=2))
        self.assertEqual(self.board.intents[1], dict(PROJECT, **changed))
        with closing(sqlite3.connect(self.board.db)) as db:
            self.assertEqual(
                db.execute("SELECT turn FROM intents").fetchone(), ("next",)
            )
        for invalid in (
            dict(old, retire=True),
            dict(PROJECT, id=1),
            dict(PROJECT, revision=2),
            dict(changed, retire=False),
            dict(changed, retire=True, **PROJECT),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.save(invalid)
        (retired,) = self.withdraw(changed, "Drop that constraint.", turn="third")
        self.assertEqual(retired, dict(id=1, revision=3))
        self.assertFalse(self.read()["intents"])
        with self.assertRaises(ValueError):
            self.save(dict(retired, **PROJECT))
        self.assertEqual(self.save(PROJECT), [dict(id=2, revision=1)])

    def test_partial_replacement_preserves_evidence_and_rejects_stale_writes(self):
        (original,) = self.save(SCOPED)
        replacement = dict(quote="Normalize case for the preview.", nodes=[1])
        result = self.save(
            dict(original, **replacement), turn="b", texts=(replacement["quote"],)
        )
        self.assertEqual(
            result, [dict(id=2, revision=1, retained=dict(id=1, revision=2, nodes=[2]))]
        )
        self.assertEqual(
            self.read()["intents"],
            [
                dict(id=1, revision=2, quote=QUOTE, nodes=[2]),
                dict(id=2, revision=1, **replacement),
            ],
        )
        with closing(sqlite3.connect(self.board.db)) as db:
            self.assertEqual(
                list(db.execute("SELECT id,turn FROM intents ORDER BY id")),
                [(1, "a"), (2, "b")],
            )
        with self.assertRaisesRegex(ValueError, "Stale"):
            self.save(dict(original, retire=True))
        self.assertEqual(self.read()["intent_total"], 2)

    def test_release_one_target_only_and_validate_scope(self):
        (original,) = self.save(SCOPED)
        self.board.record(dict(decisions=[dict(CHOICE, decision="Build a preview")]))
        for nodes in ([], [1, 1], [True], [3], [1, 3]):
            with self.subTest(nodes=nodes), self.assertRaises(ValueError):
                self.withdraw(
                    original, "Remove it on the preview.", turn="b", nodes=nodes
                )
        release = dict(
            original, nodes=[1], retire=True, release_quote="Remove it on the preview."
        )
        with self.assertRaises(ValueError):
            self.save(release, turn="b", texts=())
        self.assertEqual(
            self.save(release, turn="b", texts=("Remove it on the preview.",)),
            [dict(id=1, revision=2, nodes=[2])],
        )
        self.assertEqual(
            self.read()["intents"], [dict(id=1, revision=2, quote=QUOTE, nodes=[2])]
        )
        self.withdraw(
            dict(id=1, revision=2), "Drop the other part.", turn="c", nodes=[2]
        )
        self.assertEqual(self.read()["intents"], [])

    def test_unsubstantiated_withdrawals_roll_back_the_whole_batch(self):
        shared, project = self.save(SCOPED, PROJECT)
        version = self.board.intent_version
        before = self.read()
        message = "Use the default labels. …。\u200b"
        for ref in (project, shared, dict(shared, nodes=[1])):
            for evidence in (
                {},
                dict(release_quote="."),
                dict(release_quote="…。\u200b"),
            ):
                with (
                    self.subTest(ref=ref, evidence=evidence),
                    self.assertRaisesRegex(ValueError, "requires release_quote"),
                ):
                    self.board.record(
                        dict(
                            decisions=[dict(CHOICE, decision="Use default labels")],
                            intents=[
                                dict(quote=message, nodes=[2]),
                                dict(ref, retire=True, **evidence),
                            ],
                        ),
                        turn="edit",
                        texts=(message,),
                    )
        with self.assertRaisesRegex(ValueError, "replacement"):
            self.save(dict(project, quote=".", project=True), texts=(message,))
        self.assertEqual(self.read(), before)
        self.assertEqual(self.board.intent_version, version)
        fresh = Board(self.home, self.board.thread)
        self.assertFalse(fresh.intent_releases)
        self.assertEqual(len(fresh.rows), 2)
        self.assertEqual(fresh.intents, self.board.intents)
        self.withdraw(shared, "撤销第一项的大小写要求。", nodes=[1])
        self.assertEqual(self.board.intents[1]["nodes"], [2])

    def test_release_uses_only_the_selected_words_of_the_current_input(self):
        (original,) = self.save(SCOPED)
        change = "Drop the case requirement."
        source = ("Private context. " + change, "Unrelated postscript.")
        release = dict(original, nodes=[1], retire=True, release_quote=change)
        for bad in (
            None,
            True,
            "",
            " ",
            "Drop it.",
            QUOTE,
            change + source[1],
            "x" * 241,
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.save(
                    dict(release, release_quote=bad),
                    turn="release",
                    texts=(*source, QUOTE, "x" * 241),
                )
        for bad in (
            dict(release, source="history"),
            dict(release, quote=change),
            dict(SCOPED, release_quote=change),
            dict(original, quote=change, release_quote=change, nodes=[1]),
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.save(bad, turn="release", texts=(*source, QUOTE))
        with self.assertRaises(ValueError):
            self.save(release, dict(quote="Invented.", project=True), texts=source)
        self.assertFalse(self.board.intent_releases)
        self.assertNotIn(change.encode(), self.board.db.read_bytes())
        self.save(release, turn="release", texts=source)
        fresh = Board(self.home, self.board.thread)
        self.assertEqual(set(fresh.intent_releases), {1})
        self.assertEqual(fresh.intent_releases[1].quote, change)
        self.assertEqual(fresh.intents[1]["nodes"], [2])
        self.assertNotIn(change, str(self.read()))
        for private in ("Private context.", "Unrelated postscript."):
            self.assertNotIn(private.encode(), self.board.db.read_bytes())
        self.board.revert_turns({"release"})
        fresh.refresh()
        self.assertFalse(fresh.intent_releases)
        self.assertEqual(fresh.intents[1]["nodes"], [1, 2])

    def test_split_is_atomic_with_decisions_and_other_constraints(self):
        (original,) = self.save(SCOPED)
        revision = self.board.intent_version
        with self.assertRaises(ValueError):
            self.board.record(
                dict(
                    decisions=[dict(CHOICE, decision="Add a third format")],
                    intents=[
                        dict(original, quote=PROJECT["quote"], nodes=[1]),
                        dict(quote="Invented", nodes=[2]),
                    ],
                ),
                turn="b",
                texts=SOURCE,
            )
        self.assertEqual(
            self.read()["intents"], [dict(original, quote=QUOTE, nodes=[1, 2])]
        )
        self.assertEqual(self.board.intent_version, revision)
        self.assertEqual(len(self.board.rows), 2)

    def test_rewinding_a_split_restores_both_paths_and_preserves_the_source(self):
        from compose import Composer

        (old,) = self.save(SCOPED)
        before = Composer(self.board).decision_index().path_versions
        self.save(dict(old, quote=PROJECT["quote"], nodes=[1]), turn="change")
        narrowed = Composer(self.board).decision_index().path_versions
        self.assertEqual(before[2], narrowed[2])
        self.assertNotEqual(before[1], narrowed[1])
        self.board.revert_turns({"change"})
        fresh = Board(self.home, self.board.thread)
        self.assertEqual(before, Composer(fresh).decision_index().path_versions)
        self.assertEqual(
            fresh.intents, {1: dict(id=1, revision=3, quote=QUOTE, nodes=[1, 2])}
        )
        with closing(sqlite3.connect(fresh.db)) as db:
            self.assertEqual(
                db.execute("SELECT turn FROM intents WHERE id=1").fetchone(), ("a",)
            )
        for revision in (1, 2):
            with self.assertRaisesRegex(ValueError, "Stale"):
                self.save(dict(id=1, revision=revision, retire=True), turn="later")
        self.board.revert_turns({"change"})
        self.assertEqual(self.board.intents, fresh.intents)

    def test_repeated_rewinds_across_retirement_replacement_fork_and_another_edit(self):
        (old,) = self.save(SCOPED)
        self.save(dict(old, **PROJECT), turn="replace")
        self.withdraw(
            dict(id=1, revision=2), "Withdraw the file rule.", turn="withdraw"
        )
        child = str(uuid4())
        Board.fork(self.home, self.board.thread, child)
        other = Board(self.home, child)
        other.revert_turns({"replace", "withdraw"})
        self.assertEqual(
            other.intents[1], dict(id=1, revision=4, quote=QUOTE, nodes=[1, 2])
        )
        self.assertFalse(self.board.intents)
        self.board.revert_turns({"withdraw"})
        self.assertEqual(self.board.intents[1], dict(id=1, revision=4, **PROJECT))
        self.assertEqual(self.board.intent_text_versions, {1: 2})
        self.save(
            dict(id=1, revision=4, quote="New rule", project=True),
            turn="another",
            texts=("New rule",),
        )
        self.board.revert_turns({"another"})
        self.assertEqual(self.board.intent_text_versions, {1: 2})
        self.board.revert_turns({"replace"})
        self.assertEqual(
            self.board.intents[1], dict(id=1, revision=7, quote=QUOTE, nodes=[1, 2])
        )
        self.assertEqual(self.board.intent_text_versions, {1: 1})
        self.board.revert_turns({"a"})
        self.assertFalse(self.board.intents)
        self.assertEqual(other.intents[1]["quote"], QUOTE)

    def test_rewind_respects_the_clear_boundary_and_omits_withdrawn_sources(self):
        (original,) = self.save(SCOPED)
        self.withdraw(
            original, "Remove the constraint for D02.", turn="restrict", nodes=[2]
        )
        self.board.clear(self.board.seq)
        self.board.revert_turns({"restrict"})
        self.assertFalse(self.board.intents)
        self.board.undo_clear()
        self.assertEqual(self.board.intents[1]["nodes"], [1, 2])
        self.save(dict(id=1, revision=3, **PROJECT), turn="move")
        self.board.revert_turns({"a", "move"})
        self.assertFalse(self.board.intents)
        self.assertEqual(self.save(SCOPED, turn="new"), [dict(id=2, revision=1)])

    def test_unsuccessful_and_repeated_writes_do_not_supersede_the_original_rule(self):
        (old,) = self.save(SCOPED)
        self.save(dict(old, **SCOPED), turn="repeat")
        with self.assertRaises(ValueError):
            self.save(
                dict(old, **PROJECT), dict(quote="Missing", project=True), turn="failed"
            )
        self.save(dict(old, **PROJECT), turn="real")
        self.board.revert_turns({"repeat", "failed"})
        self.assertEqual(self.board.intents[1]["quote"], PROJECT["quote"])
        self.board.revert_turns({"real"})
        self.assertEqual(self.board.intents[1]["quote"], QUOTE)

    def test_scope_changes_require_an_explicit_retirement(self):
        (old,) = self.save(PROJECT)
        drop = "Withdraw that requirement."
        release = dict(old, retire=True, release_quote=drop)
        for item in (dict(old, **SCOPED), dict(release, nodes=[1])):
            with self.subTest(item=item), self.assertRaisesRegex(
                ValueError, "direct targets"
            ):
                self.save(item, texts=(*SOURCE, drop))
        self.assertEqual(self.board.intents[1], dict(old, **PROJECT))
        self.save(release, SCOPED, texts=(*SOURCE, drop))
        self.assertEqual(list(self.board.intents), [2])
        self.assertEqual(self.board.intents[2]["nodes"], [1, 2])

    def test_narrowing_after_a_full_revision_keeps_the_latest_text_version(self):
        self.board.record(dict(decisions=[dict(CHOICE, decision="Build a preview")]))
        (old,) = self.save(dict(SCOPED, nodes=[1, 2, 3]))
        self.withdraw(old, "Remove the constraint for D01.", nodes=[1])
        self.save(
            dict(id=1, revision=2, quote="New quote", nodes=[2, 3]),
            texts=("New quote",),
        )
        self.assertFalse(self.board.intent_text_versions)
        self.withdraw(
            dict(id=1, revision=3), "Remove the constraint for D03.", nodes=[3]
        )
        fresh = Board(self.home, self.board.thread)
        self.assertEqual(fresh.intent_text_versions, {1: 3})
        self.assertEqual(
            fresh.intents[1], dict(id=1, revision=4, nodes=[2], quote="New quote")
        )

    def test_multiple_splits_fork_clear_and_full_replacement(self):
        self.board.record(dict(decisions=[dict(CHOICE, decision="Build a preview")]))
        (old,) = self.save(dict(SCOPED, nodes=[1, 2, 3]))
        self.withdraw(old, "Remove the constraint for D02.", nodes=[2])
        self.save(dict(id=1, revision=2, nodes=[1], quote=PROJECT["quote"]))
        fresh = Board(self.home, self.board.thread)
        self.assertEqual(fresh.intent_text_versions, {1: 1})
        self.assertEqual(
            fresh.intents[1], dict(id=1, revision=3, nodes=[3], quote=QUOTE)
        )
        child_id = str(uuid4())
        Board.fork(self.home, self.board.thread, child_id)
        child = Board(self.home, child_id)
        self.assertEqual(child.intent_text_versions, {1: 1})
        self.assertEqual(child.intents, fresh.intents)
        self.save(
            dict(id=1, revision=3, quote="New quote", nodes=[3]), texts=("New quote",)
        )
        self.assertEqual(self.board.intent_text_versions, {})
        self.assertEqual(self.board.intents[1]["revision"], 4)
        child.clear(child.seq)
        self.assertFalse(child.intent_text_versions)
        child.undo_clear()
        self.assertEqual(child.intent_text_versions, {1: 1})
        self.assertEqual(child.intents[1]["quote"], QUOTE)

    def test_equivalent_remainder_is_reused_and_a_repeated_quote_is_a_noop(self):
        old, existing = self.save(SCOPED, dict(SCOPED, nodes=[2]))
        self.assertEqual(self.save(dict(old, quote=QUOTE, nodes=[1])), [old])
        self.assertEqual(self.board.intents[1]["nodes"], [1, 2])
        (replacement,) = self.save(
            dict(old, quote=PROJECT["quote"], nodes=[1]), turn="new"
        )
        self.assertEqual(replacement["retained"], dict(existing, nodes=[2]))
        self.assertEqual(set(self.board.intents), {2, 3})
        self.assertEqual(self.board.intents[2], dict(existing, nodes=[2], quote=QUOTE))

    def test_invalid_decision_ids_and_ambiguous_scopes(self):
        self.board.change(self.board.rows[2], retired=True)
        for nodes in ([], [1, 1], [False], [True], [0], [-1], [2], [999], ["1"], 1):
            with self.subTest(nodes=nodes), self.assertRaises(ValueError):
                self.save(dict(quote=QUOTE, nodes=nodes))
        for item in (
            dict(quote=QUOTE),
            dict(PROJECT, project=1),
            dict(PROJECT, project=False),
            dict(PROJECT, nodes=[1]),
            dict(SCOPED, id=True, revision=1),
            {},
        ):
            with self.subTest(item=item), self.assertRaises(ValueError):
                self.save(item)
        with self.assertRaises(ValueError):
            self.save(*[PROJECT] * 9)
        with self.board.write() as db, self.assertRaises(ValueError):
            intent.save(
                db,
                0,
                {n: {} for n in range(1, 10)},
                [dict(quote=QUOTE, nodes=list(range(1, 10)))],
                turn="one",
                texts=SOURCE,
            )

    def test_board_and_quotes_share_one_transaction(self):
        b = self.board
        proposal = dict(CHOICE, decision="Store JSON")
        with self.assertRaises(ValueError):
            b.record(
                dict(
                    decisions=[proposal],
                    intents=[PROJECT, dict(SCOPED, quote="Fabricated")],
                ),
                turn="one",
                texts=SOURCE,
            )
        b.refresh()
        self.assertEqual(list(b.rows), [1, 2])
        self.assertFalse(b.intents)
        result = b.record(
            dict(decisions=[proposal], intents=[dict(quote=QUOTE, nodes=[3])]),
            turn="one",
            texts=SOURCE,
        )
        self.assertEqual(
            result,
            dict(
                saved=[dict(id=3, revision=1)], saved_intents=[dict(id=1, revision=1)]
            ),
        )
        with closing(sqlite3.connect(b.db)) as db:
            db.execute("BEGIN IMMEDIATE")
            intent.save(db, b.cutoff, b.rows, [PROJECT], turn="a", texts=SOURCE)
            self.assertTrue(db.in_transaction)
            db.rollback()
        self.assertEqual(self.read()["intent_total"], 1)

    def test_whole_map_pages_preserve_long_quotes_and_direct_scopes(self):
        text = [f"{i:02} " + "📌" * 237 for i in range(16)]
        for offset in (0, 8):
            chunk = text[offset : offset + 8]
            self.save(
                *(dict(quote=s, nodes=[1, 2]) for s in chunk),
                texts=tuple(chunk),
            )
        self.withdraw(dict(id=5, revision=1), "Remove rule 5.")
        found = []
        after = 0
        while True:
            page = self.read(after)
            self.assertEqual(page["intent_total"], 15)
            self.assertLessEqual(
                len(json.dumps(page, ensure_ascii=False).encode()), 4096
            )
            found.extend(page["intents"])
            if "next_after_intent_id" not in page:
                break
            self.assertGreater(page["next_after_intent_id"], after)
            after = page["next_after_intent_id"]
            self.assertEqual(after, found[-1]["id"])
        self.assertEqual(
            found,
            [
                dict(id=i, revision=1, quote=s, nodes=[1, 2])
                for i, s in enumerate(text, 1)
                if i != 5
            ],
        )

    def test_pagination_across_retired_ids(self):
        for n in range(26):
            text = f"Rule {n}"
            self.save(dict(quote=text, project=True), texts=(text,))
        self.withdraw(dict(id=12, revision=1), "Remove rule 12.")
        first = self.read()
        second = self.read(first["next_after_intent_id"])
        third = self.read(second["next_after_intent_id"])
        self.assertEqual(
            [len(p["intents"]) for p in [first, second, third]], [12, 12, 1]
        )
        self.assertNotIn("next_after_intent_id", third)
        self.assertEqual(
            [r["id"] for p in [first, second, third] for r in p["intents"]],
            [n for n in range(1, 27) if n != 12],
        )
        for after in (-1, True, "1"):
            with self.assertRaises(ValueError):
                self.read(after)

    def test_isolated_mcp_lists_only_intent_fields(self):
        reply = subprocess.check_output(
            [sys.executable, "-IS", str(ROOT / "plugin/mcp.py")],
            input=b'{"id":1,"method":"tools/list"}\n',
        )
        (tool,) = json.loads(reply)["result"]["tools"]
        self.assertIn('work_cursor="current"', tool["description"])
        properties = tool["inputSchema"]["properties"]
        self.assertEqual(properties["after_intent_id"]["minimum"], 0)
        self.assertEqual(properties["intent_cursor"]["type"], "string")
        self.assertEqual(properties["decision_cursor"]["type"], "string")
        self.assertEqual(properties["work_cursor"]["type"], "string")
        self.assertEqual(properties["material_cursor"]["type"], "string")
        shape = properties["intents"]["items"]["properties"]
        self.assertEqual(
            set(shape),
            {
                "id",
                "revision",
                "quote",
                "nodes",
                "project",
                "retire",
                "release_quote",
                "retire_nodes",
                "source",
            },
        )
        self.assertEqual(
            properties["candidate_page"]["properties"]["former_id"], shape["id"]
        )
        self.assertEqual(shape["retire_nodes"]["maxItems"], 8)
        self.assertTrue(shape["retire_nodes"]["uniqueItems"])
        self.assertIn(
            dict(required=["id", "revision", "nodes", "retire_nodes"], maxProperties=4),
            properties["intents"]["items"]["anyOf"],
        )
        self.assertEqual(shape["source"]["enum"], ["history"])
        self.assertEqual(shape["quote"]["maxLength"], 240)
        self.assertEqual(shape["release_quote"]["maxLength"], 240)
        for suffix in ([], ["nodes"]):
            fields = ["id", "revision", "retire", *suffix, "release_quote"]
            self.assertIn(
                dict(required=fields, maxProperties=len(fields)),
                properties["intents"]["items"]["anyOf"],
            )
        self.assertEqual(shape["nodes"]["maxItems"], 8)
        self.assertIn(
            dict(required=["id", "revision", "retire", "nodes"], maxProperties=4),
            properties["intents"]["items"]["anyOf"],
        )


if __name__ == "__main__":
    unittest.main()
