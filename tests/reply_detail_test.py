"""Examples that exercise the transcript boundary without a live provider."""

import asyncio
from contextlib import closing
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
from components import plain
from compose import Composer
from context_pages import projected_bytes
from panel import Panel
from reply_detail import GAP, LIMIT, ends, excerpt, matching_lines, section


MEASURE = dict(decision="Group by subject", reason="Validation", impact="Recall")
TEXT = (
    "Class recall by participant.\n"
    + "Fold description. " * 18
    + "38 errors in 45 windows"
    + "\nOne row per fold. " * 19
    + "\nTotal 901/986."
)
MESSAGE = dict(id="saved", type="agentMessage", phase="final_answer", text=TEXT)
READ = dict(decisions=[], reply_detail="score")


class Excerpts(unittest.TestCase):
    def test_literal_lines_include_both_ends_and_coalesce_overlaps(self):
        needle = "[.*] 甲"
        rows = [
            "",
            "  ",
            needle + " at the start",
            "row " * 120,
            needle + " twice " + needle,
            needle + " on the next line",
            "tail " * 120,
            "last " + needle,
            "",
        ]
        raw = "\r\n".join(rows)
        body, lines = matching_lines(raw, needle)
        self.assertEqual(lines, [3, 5, 6, 8])
        self.assertEqual(body.count(needle), 5)
        self.assertEqual(body.count(GAP), 2)
        self.assertIn(rows[4] + "\n" + rows[5], body)
        self.assertTrue(body.startswith(rows[2]))
        self.assertTrue(body.endswith(rows[7]))
        self.assertNotIn("\r", body)
        with self.assertRaisesRegex(ValueError, "match_line"):
            matching_lines(raw, "[.*] 乙")

    def test_matching_across_an_excerpt_cut_keeps_the_entire_line_once(self):
        row = "a" * 450 + " *here* " + "b" * 450
        for left, right in (("", "before\n" * 200), ("after\n" * 200, ""), ("", "")):
            raw = left + row + "\n" + right
            body, lines = matching_lines(raw, "*here*")
            self.assertEqual(body.count(row), 1)
            self.assertEqual(body.count("*here*"), 1)
            self.assertEqual(lines, [left.count("\n") + 1])

    def test_multiple_matches_inside_the_tail_appear_only_once(self):
        data = "\n" * 3000 + "Label\n" + "filler\n" * 90
        tail = "Test\t1\t4\nnotes\nTest\t2\t8\nlast"
        text, lines = matching_lines(data + tail, "Test\t")
        self.assertEqual(lines, [3092, 3094])
        self.assertEqual(text.count("Test"), 2)
        self.assertTrue(text.endswith(tail))
        self.assertEqual(text.count(GAP), 1)

    def test_sparse_search_never_truncates_the_matched_row(self):
        text = "miss\n" * 60000 + "row Δ\x1b 15\n" + "omit\n" * 50000
        body, lines = matching_lines(text, "row Δ")
        self.assertEqual(lines, [60001])
        self.assertIn("row Δ 15", body.splitlines())
        self.assertLess(len(body), 600)
        for text in ("a" * 20000 + "match", "match\n" * 3000):
            with self.assertRaisesRegex(ValueError, "8 KiB"):
                matching_lines(text, "match")

    def test_short_replies_keep_existing_sanitization(self):
        for t in ("", "a" * 400, "🧪" * 400, "a\tb\rc\nd\x1b\u202e"):
            self.assertEqual(excerpt(t), plain(t))
        self.assertEqual(excerpt("\x00" * 1000), "")

    def test_truncated_answers_keep_complete_results_on_both_sides(self):
        for n in (401, 402, 500, 16001, 1000000):
            text = "🚶" * 9 + "x" * (n - 20) + " z=0.123456"
            self.assertEqual(len(text), n)
            e = excerpt(text)
            self.assertLessEqual(len(e), LIMIT)
            head, tail = e.split(GAP)
            self.assertTrue(text.startswith(head) and text.endswith(tail))
            self.assertIn("z=0.123456", tail)
        self.assertIn("Total 901/986.", excerpt(TEXT))
        self.assertNotIn("38 errors", excerpt(TEXT))

    def test_do_not_splice_a_decimal_an_identifier_or_a_path(self):
        for word in ("-0.987654321", "model_11223344", "/tmp/metrics.csv"):
            for offset in range(1, len(word)):
                side = (LIMIT - len(GAP)) // 2
                left = "A" * (side - offset - 1) + " " + word + " B"
                right = "C " + word + " " + "D" * (side - (len(word) - offset) - 1)
                sample = excerpt(left + "x" * 400 + right)
                head, tail = sample.split(GAP)
                self.assertEqual(set(head), {"A"})
                self.assertEqual(set(tail), {"D"})

    def test_long_padding_does_not_hide_the_conclusion(self):
        padding = " \n" * 3000
        self.assertEqual(excerpt(padding + "901/986" + padding), "901/986")
        self.assertEqual(excerpt(padding + TEXT + padding), excerpt(TEXT))

    def test_rare_control_sequences_have_bounded_packing_cost(self):
        # Removing control bytes used to trigger thousands of attempts at
        # almost identical cuts when the escaped text was one byte too big.
        side = (LIMIT - len(GAP)) // 2
        head, tail = "A" * side, "Z" * side
        room = 7900 - projected_bytes(head + GAP + tail)
        middle = "<" * ((room + 1) // 6) + "a" * ((room + 1) % 6) + "\x00" * 30000
        with patch("reply_detail.projected_bytes", wraps=projected_bytes) as cost:
            text, offset = section(head + middle + tail, None, 7900)
        self.assertLessEqual(cost.call_count, 5)
        self.assertLessEqual(projected_bytes(text), 7900)
        self.assertGreater(offset, side)

    def test_expand_the_middle_within_escaped_byte_limit(self):
        for pattern in (
            "<",
            ">",
            "🧪",
            "分析结果。",
            "e\u0301",
            " \r\n",
            'a\tb"\\',
            "Fold 11\n",
        ):
            text = "First line.\n" + pattern * 18000 + "\nFinal result."
            left, right = ends(text)
            head = plain(text[:left], keep_tabs=True)
            tail = plain(text[right:], keep_tabs=True)
            at = None
            pieces = []
            while True:
                result, next_at = section(text, at, 7900)
                self.assertLessEqual(projected_bytes(result), 7900)
                start, stop = at or left, next_at or right
                self.assertGreater(stop, start)
                piece = plain(text[start:stop], keep_tabs=True)
                pieces.append(piece)
                self.assertEqual(
                    result,
                    head
                    + (GAP if at else "")
                    + piece
                    + (GAP if next_at else "")
                    + tail,
                )
                if not next_at:
                    break
                at = next_at
            self.assertEqual(
                head + "".join(pieces) + tail,
                "".join(
                    plain(text[n : n + 8000], keep_tabs=True)
                    for n in range(0, len(text), 8000)
                ),
            )


class Details(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.ui = Panel(Mock(), graph_native=True)
        self.ui.bridge = self.b = Bridge(self.home, self.ui)
        self.b.native = self.b.experimental = True
        self.b.writer = Mock()
        self.b.writer.is_closing.return_value = False
        self.thread = str(uuid4())
        self.b.select(self.thread)
        self.ui.command("on")
        self.b.tracking = True
        self.board = self.b.board
        self.board.record(
            dict(decisions=[MEASURE, dict(MEASURE, decision="Independent run")])
        )
        self.c = self.b.composer
        self.c.use([1])

    def event(self, method, **params):
        return self.b.server(
            encode(dict(method=method, params=dict(threadId=self.thread, **params)))
        )

    def save(self, turn="score", text=TEXT, *, item_id="saved", success=True):
        self.b.turn = turn
        self.c.project(turn, 128000, 1)
        self.event(
            "item/completed", turnId=turn, item=dict(MESSAGE, text=text, id=item_id)
        )
        self.event(
            "item/completed",
            turnId=turn,
            item=dict(MESSAGE, text="Skip", phase="commentary"),
        )
        self.event(
            "turn/completed",
            turn=dict(id=turn, status="completed" if success else "interrupted"),
        )

    def view(self, turn="compare", epoch=2, visible=()):
        self.b.turn = turn
        return self.c.project(turn, 128000, epoch, assistant_turns=visible)

    def respond(self, *items):
        def write(raw):
            data = json.loads(raw)
            self.assertFalse(
                self.b.server(encode(dict(id=data["id"], result=dict(data=items))))
            )

        self.b.writer.write.side_effect = write

    async def fetch(self, token="score", **extra):
        return await self.b.record(self.thread, dict(READ, reply_detail=token, **extra))

    def pair(self, first=TEXT, second=TEXT):
        self.save("first", first, item_id="item-one")
        self.c.use([2])
        self.save("second", second, item_id="item-two")
        self.c.use([1, 2])
        return self.view()

    def originals(self, first=TEXT, second=TEXT):
        data = dict(first=first, second=second)

        def answer(raw):
            call = json.loads(raw)
            params = call["params"]
            self.assertEqual(params["threadId"], self.thread)
            ref = params["turnId"]
            if call["method"] == "thread/items/read":
                item = dict(first="item-one", second="item-two")[ref]
                self.assertEqual(params["itemIds"], [item])
            else:
                self.assertEqual(call["method"], "thread/items/list")
                item = "historical"
            row = dict(turnId=ref, item=dict(MESSAGE, id=item, text=data[ref]))
            self.assertFalse(
                self.b.server(encode(dict(id=call["id"], result=dict(data=[row]))))
            )

        self.b.writer.write.side_effect = answer

    async def test_joint_read_replaces_just_the_text_and_does_not_persist_it(self):
        alternate = TEXT.replace("38 errors", "22 errors")
        initial = self.pair(second=alternate)
        self.originals(second=alternate)
        expected = {"first": TEXT, "second": alternate}
        receipt = await self.fetch(dict(turns=["first", "second"]))
        self.assertEqual(receipt, {"expanded_reply_count": 2})
        opened = self.view()
        self.assertEqual(
            opened,
            dict(initial, recalled=[[k, expected[k]] for k, _ in initial["recalled"]]),
        )
        self.assertEqual(opened["reply_nodes"], {"first": ["D01"], "second": ["D02"]})
        self.assertEqual(self.b.writer.write.call_count, 2)
        self.assertEqual(self.view("later"), initial)
        with closing(sqlite3.connect(self.board.db)) as db:
            self.assertNotIn(
                "errors in 45", str(db.execute("SELECT * FROM turn_sources").fetchall())
            )

    async def test_large_reports_share_one_escaped_budget_and_retain_line_numbers(self):
        original = (
            "Heading\n" + ("Other\n" * 8400) + "test * α <15>\nnext\n" + "X\n" * 2400
        )
        second = "Extra\n" + original.replace("<15>", "<17>")
        initial = self.pair(original, second)
        self.originals(original, second)
        args = dict(turns=["first", "second"])
        with self.assertRaisesRegex(ValueError, "8 KiB"):
            await self.fetch(args)
        self.assertIs(self.view(), initial)
        receipt = await self.fetch(dict(args, match_line="test * α"))
        self.assertEqual(receipt, {"expanded_reply_count": 2, "matched_line_count": 2})
        loaded = self.view()
        self.assertEqual(
            loaded["context"]["reply_lines"],
            [{"turn": "first", "lines": [8402]}, {"turn": "second", "lines": [8403]}],
        )
        self.assertLessEqual(projected_bytes(loaded) - projected_bytes(initial), 8192)
        for turn, text in loaded["recalled"]:
            self.assertIn(
                "test * α <15>" if turn == "first" else "test * α <17>",
                text.splitlines(),
            )
            self.assertEqual(text.count(GAP), 2)
        with self.assertRaisesRegex(ValueError, "match_line"):
            await self.fetch(dict(args, match_line="<15>"))
        self.assertIs(self.view(), loaded)
        await self.fetch("first")
        self.assertNotIn("reply_lines", self.view()["context"])
        self.assertNotIn("<17>", str(self.view()))

    async def test_budget_is_for_the_complete_group_after_escaping_and_metadata(self):
        # Each full answer fits separately, including its escaped brackets.
        text = "header\n" + ">" * 790 + "\nlast"
        initial = self.pair(text, text)
        self.originals(text, text)
        self.assertEqual(
            await self.fetch(dict(turns=["first"])), dict(expanded_reply_count=1)
        )
        opened = self.view()
        self.assertIn(["first", text], opened["recalled"])
        self.assertIn(
            ["second", dict(initial["recalled"])["second"]], opened["recalled"]
        )
        for options in ({}, dict(match_line=">")):
            with self.assertRaisesRegex(ValueError, "8 KiB"):
                await self.fetch(dict(turns=["first", "second"], **options))
            self.assertIs(self.view(), opened)

    async def test_all_visible_sources_checked_before_the_first_lookup(self):
        self.save("hidden")
        self.save("short", "Hello")
        self.save("other")
        self.save()
        initial = self.view()
        self.assertNotIn("hidden", initial["reply_nodes"])
        for bad in (
            {},
            dict(turns=[]),
            dict(turns="score"),
            dict(turns=[1]),
            dict(turns=["score"] * 2),
            dict(turns=["score", "short"]),
            dict(turns=["score", "hidden"]),
            dict(turns=["score", "not-a-turn"]),
            dict(turns=["0", "1", "2", "3", "4"]),
            dict(turns=["score"], pattern="x"),
            dict(match_line="x"),
            dict(turns=["score"], match_line="x" * 129),
            *(
                dict(turns=["score"], match_line=v)
                for v in [None, False, 2, [], {}, "", "  ", "a\nb", "\t", "x\r"]
            ),
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                await self.fetch(bad)
        self.assertIs(self.view(), initial)
        self.b.writer.write.assert_not_called()

    async def test_failed_second_verification_never_attaches_the_first_body(self):
        initial = self.pair()
        self.originals(second=TEXT.replace("38 errors", "27 errors"))
        with self.assertRaises(ValueError):
            await self.fetch(dict(turns=["first", "second"]))
        self.assertEqual(self.b.writer.write.call_count, 2)
        self.assertIs(self.view(), initial)
        self.assertNotIn("38 errors", str(initial))

    async def test_four_visible_reports_can_share_one_read_and_keep_tsv_columns(self):
        refs = ["a", "b", "c", "d"]
        reports = {
            key: TEXT.replace("38 errors", f"Person\t14\t{n}\t45")
            for n, key in enumerate(refs)
        }
        for key in refs:
            self.save(key, reports[key])
        first = self.view()
        self.c.read_replies(
            dict(decisions=[], reply_cursor=first["context"]["reply_cursor"])
        )
        joined = self.view()
        self.assertEqual(set(joined["reply_nodes"]), set(refs))
        read = AsyncMock(side_effect=lambda turn, item: reports[turn])
        for options in ({}, dict(match_line="14\t")):
            result = await self.c.read_detail(
                dict(decisions=[], reply_detail=dict(turns=refs, **options)), read
            )
            self.assertEqual(result["expanded_reply_count"], 4)
            seen = dict(self.view()["recalled"])
            for n, key in enumerate(refs):
                self.assertIn(f"Person\t14\t{n}\t45", seen[key])
        self.assertEqual(result["matched_line_count"], 4)
        self.assertEqual(read.await_count, 8)

    async def test_failure_or_timeout_in_second_read_keeps_last_expansion(self):
        self.pair()
        self.originals()
        await self.fetch("first")
        last = self.view()
        read = AsyncMock(side_effect=[TEXT, TimeoutError()])
        with self.assertRaisesRegex(ValueError, "timed out"):
            await self.c.read_detail(
                dict(decisions=[], reply_detail=dict(turns=["first", "second"])), read
            )
        self.assertIs(self.view(), last)

    async def test_rewind_between_group_reads_stops_before_reading_again(self):
        self.pair()

        async def withdraw(turn, item):
            self.assertEqual(turn, "first")
            Board(self.home, self.thread).revert_turns(["second"])
            return TEXT

        read = AsyncMock(side_effect=withdraw)
        with self.assertRaises(ValueError):
            await self.c.read_detail(
                dict(decisions=[], reply_detail=dict(turns=["first", "second"])), read
            )
        read.assert_awaited_once_with("first", "item-one")
        self.assertEqual(self.view()["recalled"], [["first", excerpt(TEXT)]])

    async def test_another_read_expires_group_and_single_page_continuations(self):
        original = "Header\n" + "record\n" * 5000 + "end\n"
        self.pair(original, TEXT)
        self.originals(original, TEXT)
        old = (await self.fetch("first"))["reply_detail"]
        self.view()
        await self.fetch(dict(turns=["second"]))
        new = self.view()
        self.assertIn(["second", TEXT], new["recalled"])
        with self.assertRaises(ValueError):
            await self.fetch(old)
        self.assertIs(self.view(), new)

    async def test_joint_read_refuses_mixed_writes_and_non_native_hosts(self):
        self.pair()
        args = dict(turns=["first", "second"])
        for extra in (
            dict(decisions=[MEASURE]),
            dict(reply_cursor="x"),
            dict(work_cursor="current"),
            dict(compare_replies=["first"]),
            dict(intents=[]),
        ):
            with self.assertRaises(ValueError):
                await self.fetch(args, **extra)
        self.b.native = False
        with self.assertRaises(ValueError):
            await self.fetch(args)
        self.b.native = True
        self.view(visible=None)
        with self.assertRaises(ValueError):
            await self.fetch(args)
        self.b.writer.write.assert_not_called()

    async def test_legacy_and_new_rows_use_their_own_integrity_checks(self):
        self.pair()
        with self.board.write() as db:
            db.execute(
                "UPDATE turn_sources SET reply_ref=NULL,excerpt=? WHERE turn='first'",
                (TEXT[:LIMIT],),
            )
        self.view()
        self.originals()
        self.assertEqual(
            await self.fetch(dict(turns=["first", "second"])),
            dict(verified_by="turn_and_prefix", expanded_reply_count=2),
        )
        self.assertEqual(dict(self.view()["recalled"]), {"first": TEXT, "second": TEXT})
        self.originals(first="BAD" + TEXT)
        with self.assertRaises(ValueError):
            await self.fetch(dict(turns=["first", "second"]))

    async def test_resume_verified_single_read_and_no_history_copy(self):
        self.save()
        self.b.composer = self.c = Composer(Board(self.home, self.thread))
        initial = self.view()
        self.assertEqual(initial["recalled"], [["score", excerpt(TEXT)]])
        self.b.writer.write.assert_not_called()
        self.respond(dict(turnId="score", item=MESSAGE))
        receipt = await self.fetch()
        self.assertEqual(receipt, {"reply_part": 1})
        call = json.loads(self.b.writer.write.call_args.args[0])
        self.assertEqual(call["method"], "thread/items/read")
        self.assertEqual(
            call["params"],
            dict(
                threadId=self.thread,
                turnId="score",
                itemIds=["saved"],
                deferImages=True,
            ),
        )
        expanded = self.view()
        self.assertEqual(expanded, dict(initial, recalled=[["score", TEXT]]))
        self.assertIs(self.view(), expanded)
        self.assertEqual(self.view("next"), initial)
        self.b.writer.write.assert_called_once()
        with closing(sqlite3.connect(self.board.db)) as db:
            row = db.execute("SELECT * FROM turn_sources").fetchone()
            self.assertNotIn("38 errors", str(row))
            self.assertIn("Total 901/986.", str(row))

    async def test_invalid_turn_type_item_phase_body_or_duplicate_cannot_replace_text(
        self,
    ):
        self.save()
        original = self.view()
        src = dict(turnId="score", item=MESSAGE)
        changed = TEXT.replace("38 errors", "28 errors")
        self.assertEqual(excerpt(TEXT), excerpt(changed))
        for rows in (
            [],
            [src, src],
            [None],
            [dict(src, turnId="elsewhere")],
            *[
                [dict(src, item=b)]
                for b in (
                    None,
                    dict(MESSAGE, id="other"),
                    dict(MESSAGE, type="userMessage"),
                    dict(MESSAGE, phase="commentary"),
                    dict(MESSAGE, text=changed),
                    dict(MESSAGE, text=None),
                    dict(MESSAGE, text=excerpt(TEXT)),
                )
            ],
        ):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                self.respond(*rows)
                await self.fetch()
            self.assertIs(self.view(), original)

    async def test_expansion_cannot_recover_unread_or_unrelated_turns(self):
        self.save()
        for n in range(4):
            self.save(f"later-{n}", f"ok {n}")
        self.save("stopped", success=False)
        self.c.use([2])
        self.save("unrelated")
        self.c.use([1])
        original = self.view()
        for token in (
            "unrelated",
            "stopped",
            "compare",
            "score",
            "later-3",
            "",
            [],
            54,
            None,
            "x" * 129,
        ):
            with self.subTest(token=token), self.assertRaises(ValueError):
                await self.fetch(token)
        self.b.writer.write.assert_not_called()
        self.respond(dict(turnId="score", item=MESSAGE))
        cursor = original["context"]["reply_cursor"]
        self.c.read_replies(dict(decisions=[], reply_cursor=cursor))
        # Even a guessed turn ID must wait for the page to reach a projection.
        with self.assertRaises(ValueError):
            await self.fetch()
        self.b.writer.write.assert_not_called()
        joined = self.view()
        await self.fetch()
        expanded = self.view()
        self.assertEqual(expanded["recalled"][:3], original["recalled"])
        self.assertIn(["score", TEXT], expanded["recalled"])
        self.c.read_replies(dict(decisions=[], reply_cursor=cursor))
        self.assertEqual(self.view(), joined)
        self.c.use([2])
        self.view("other")
        with self.assertRaises(ValueError):
            await self.fetch()
        self.b.writer.write.assert_called_once()

    async def test_compare_then_expand_only_a_delivered_excerpt(self):
        text = "<" * 190 + TEXT
        self.save(text=text)
        self.c.use([2])
        for n in range(5):
            self.save(f"other-{n}", "Small report")
        self.c.use([1, 2])
        # At this width the long answer will not fit with the cards.
        self.b.turn = "compare"

        def project():
            return self.c.project("compare", 8192, 2)

        first = project()
        self.assertNotIn("score", first.get("reply_nodes", {}))
        compare = dict(decisions=[], compare_replies=["D01", "D02"])
        result = await self.b.record(self.thread, compare)
        self.assertEqual(result, {"compared_reply_count": 2})
        with self.assertRaises(ValueError):
            await self.fetch()
        self.b.writer.write.assert_not_called()
        joined = project()
        self.assertEqual(joined["context"], first["context"])
        self.assertIn(["score", excerpt(text)], joined["recalled"])
        self.respond(dict(turnId="score", item=dict(MESSAGE, text=text)))
        self.assertEqual(await self.fetch(), {"reply_part": 1})
        opened = project()
        self.assertIn(["score", text], opened["recalled"])
        self.assertIn(["other-4", "Small report"], opened["recalled"])
        await self.b.record(self.thread, dict(decisions=[], compare_replies=["score"]))
        narrowed = project()
        self.assertIn(["score", excerpt(text)], narrowed["recalled"])
        self.assertNotIn("38 errors", str(narrowed))
        await self.b.record(self.thread, dict(decisions=[], compare_replies=["D02"]))
        self.assertEqual(project(), first)
        with self.assertRaises(ValueError):
            await self.fetch()
        self.b.writer.write.assert_called_once()

    async def test_comparison_cannot_be_used_across_threads_or_in_portable_mode(self):
        self.save()
        initial = self.view()
        args = dict(decisions=[], compare_replies=["D01"])
        with self.assertRaises(ValueError):
            await self.b.record("other-thread", args)
        self.b.native = False
        with self.assertRaisesRegex(ValueError, "compare_replies"):
            await self.b.record(self.thread, args)
        self.b.native = True
        with self.assertRaises(ValueError):
            await self.fetch(compare_replies=["D01"])
        self.assertIs(self.view(), initial)
        self.b.writer.write.assert_not_called()

    async def test_short_visible_legacy_host_and_portable_reads_never_query_history(
        self,
    ):
        self.save()
        for visible in (["score"], None):
            self.view(visible=visible)
            with self.assertRaises(ValueError):
                await self.fetch()
        self.view(epoch=1)
        with self.assertRaises(ValueError):
            await self.fetch()
        self.view()
        self.b.native = False
        with self.assertRaises(ValueError):
            await self.fetch()
        self.b.native = True
        with self.assertRaises(ValueError):
            await self.b.record("other", READ)
        for extra in (
            dict(decisions=[MEASURE]),
            dict(intents=[]),
            dict(reply_cursor="x"),
            dict(work_cursor="current"),
        ):
            with self.assertRaises(ValueError):
                await self.fetch(**extra)
        with self.assertRaises(ValueError):
            self.board.record(READ)
        self.b.writer.write.assert_not_called()

    async def test_old_prefix_requires_last_answer_in_same_turn(self):
        with self.board.write() as db:
            db.execute(
                "CREATE TABLE turn_sources(turn TEXT PRIMARY KEY, owners TEXT NOT NULL, excerpt TEXT NOT NULL, epoch INTEGER NOT NULL)"
            )
            db.execute(
                "INSERT INTO turn_sources VALUES(?,?,?,?)",
                (
                    "score",
                    json.dumps({"1": self.c.decision_index().path_versions[1]}),
                    TEXT[:LIMIT],
                    1,
                ),
            )
        self.assertEqual(self.view()["recalled"], [["score", TEXT[:LIMIT]]])
        self.respond(dict(turnId="score", item=dict(MESSAGE, text="Different" + TEXT)))
        with self.assertRaises(ValueError):
            await self.fetch()
        self.respond(dict(turnId="score", item=MESSAGE))
        self.assertEqual(
            await self.fetch(), dict(reply_part=1, verified_by="turn_and_prefix")
        )
        request = json.loads(self.b.writer.write.call_args.args[0])
        self.assertEqual(request["method"], "thread/items/list")
        self.assertEqual(request["params"]["turnId"], "score")
        self.assertEqual(request["params"]["limit"], 1)
        self.assertEqual(request["params"]["sortDirection"], "desc")
        self.assertEqual(self.view()["recalled"], [["score", TEXT]])
        self.save("new")
        with closing(sqlite3.connect(self.board.db)) as db:
            self.assertEqual(
                db.execute(
                    "SELECT excerpt,reply_ref FROM turn_sources WHERE turn='score'"
                ).fetchone(),
                (TEXT[:LIMIT], None),
            )

    async def test_missing_original_item_id_still_requires_exact_body(self):
        self.save(item_id=None)
        self.view()
        self.respond(
            dict(
                turnId="score",
                item=dict(MESSAGE, text=TEXT.replace("38 errors", "48 errors")),
            )
        )
        with self.assertRaises(ValueError):
            await self.fetch()
        self.respond(dict(turnId="score", item=MESSAGE))
        self.assertEqual(await self.fetch(), dict(reply_part=1))
        self.assertEqual(
            json.loads(self.b.writer.write.call_args.args[0])["method"],
            "thread/items/list",
        )

    async def test_long_answer_keeps_conclusion_and_expires_continuations(self):
        text = "Details\n" + "<>🌡" * 5000 + "\nConclusion."
        self.save(text=text)
        base = self.view()
        self.respond(dict(turnId="score", item=dict(MESSAGE, text=text)))
        token = "score"
        part = 0
        while token:
            receipt = await self.fetch(token)
            part += 1
            self.assertEqual(receipt["reply_part"], part)
            token = receipt.get("reply_detail")
            if part == 1:
                old = token
                with self.assertRaises(ValueError):
                    await self.fetch(token)
            current = self.view()
            self.assertEqual(
                current["context"]["reply_part"],
                dict(turn="score", index=part, more=bool(token)),
            )
            self.assertTrue(current["recalled"][0][1].endswith("Conclusion."))
            self.assertLessEqual(projected_bytes(current) - projected_bytes(base), 8192)
        self.assertGreater(part, 3)
        with self.assertRaises(ValueError):
            await self.fetch(old)
        self.view("next")
        with self.assertRaises(ValueError):
            await self.fetch(old)

    async def test_page_in_flight_cannot_overwrite_a_newer_read(self):
        self.save()
        self.save("second", item_id="saved2")
        original = self.view()
        start = asyncio.Event()
        release = asyncio.Event()

        async def wait(turn, item):
            start.set()
            await release.wait()
            return TEXT

        job = asyncio.create_task(self.c.read_detail(READ, wait))
        await asyncio.wait_for(start.wait(), 1)
        await self.c.read_detail(
            dict(decisions=[], reply_detail="second"), AsyncMock(return_value=TEXT)
        )
        release.set()
        with self.assertRaises(ValueError):
            await job
        self.assertEqual(
            dict(self.view()["recalled"]),
            {**dict(original["recalled"]), "second": TEXT},
        )

    async def test_rewind_during_transcript_read_drops_result(self):
        self.save()
        self.view()

        async def withdraw(turn, item):
            Board(self.home, self.thread).revert_turns([turn])
            return TEXT

        with self.assertRaises(ValueError):
            await self.c.read_detail(READ, withdraw)
        self.assertFalse(self.view()["recalled"])

    async def test_selection_changes_and_disconnects_during_lookup(self):
        self.save()
        self.view()
        started = asyncio.Event()
        self.b.writer.write.side_effect = lambda data: started.set()
        job = asyncio.create_task(self.fetch())
        await asyncio.wait_for(started.wait(), 1)
        request = json.loads(self.b.writer.write.call_args.args[0])
        self.c.use([2])
        self.assertFalse(
            self.b.server(
                encode(
                    dict(
                        id=request["id"],
                        result=dict(data=[dict(turnId="score", item=MESSAGE)]),
                    )
                )
            )
        )
        with self.assertRaises(ValueError):
            await job
        self.view("other")
        self.c.use([1])
        self.view("again")
        started.clear()
        job = asyncio.create_task(self.fetch())
        await asyncio.wait_for(started.wait(), 1)
        self.b.history.close()
        with self.assertRaises(ValueError):
            await job
        self.assertFalse(self.b.history.pending)
        self.assertNotIn("38 errors", str(self.view("again")))


if __name__ == "__main__":
    unittest.main()
