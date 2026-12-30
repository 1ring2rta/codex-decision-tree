"""Graph ownership of input, terminal coordinates, and thread-local opt-in."""

import asyncio
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / p) for p in ("plugin", "dist/deps")]
from board import Board
from bridge import Bridge, SelectionChanged, encode
from completion import Completion
from compose import Composer, snapshot_tag
from context_pages import packed
from handoff import change_result, select
from keys import ESC, HOME, END, LEFT, RIGHT, ENTER, UP, DOWN, PGUP, PGDN, TRANSCRIPT
from panel import wording_note
from questions import reask_plan
from terminal import Terminal
from viewport import Viewport
from wording import quote_spans


class Screen(unittest.TestCase):
    def test_composer_rule_and_cursor_split_at_every_byte(self):
        for fill in ("─", " "):
            edge = ("\033[22m\033[38;5;244;49m" + fill * 80).encode()
            frame = b"\033[8;1H" + edge + b"\033[9;3H\033[?25h"
            for cut in range(len(frame) + 1):
                menu = Completion(workspace=True)
                start, tail = Viewport.split(frame[:cut])
                for data in (start, tail + frame[cut:]):
                    menu.observe(data, 12, False)
                self.assertIn(b"/decision ", menu.draw("/dec", 80))
                self.assertIn(b"\033[8;1H\033[0m" + edge, menu.draw("", 80), cut)
                self.assertFalse(menu.prefix)

    def test_split_empty_prompt_after_queue(self):
        for paint in (
            "\033[16;3H\033[2mPlaceholder",
            "\033[15;1H\033[2mQueue\033[16;3HPlaceholder",
            "\033[16;1H\033[1m\033[39;49m›\033[22m \033[2mPlaceholder",
            "\033[16;1H» \033[2mPlaceholder",
        ):
            frame = (paint + "\033[17;1H\033[22m────\033[16;3H\033[?25h").encode()
            for split in range(len(frame) + 1):
                menu = Completion()
                first, tail = Viewport.split(frame[:split])
                result = menu.empty_prompt(first)
                self.assertTrue(result or menu.empty_prompt(tail + frame[split:]))
                self.assertFalse(menu.empty_prompt(b"\033[16;3H\033[?25h"))

    def test_home_in_recalled_input_and_other_dim_rows_are_not_empty(self):
        for paint in (
            "\033[16;3H",
            "\033[16;1H› a draft",
            "\033[15;3H\033[2mQueue\033[16;3H\033[22ma draft",
            "\033[16;1H\033[2m• A message",
            "\033[16;1H› \033[2mPlaceholder\033[16;3H\033[0ma draft",
        ):
            menu = Completion()
            self.assertFalse(
                menu.empty_prompt((paint + "\033[16;3H\033[?25h").encode()), paint
            )

    def test_coordinate_round_trip(self):
        v = Viewport()
        self.assertIn(b"\033[14;24r", v.resize(13, 11))
        self.assertEqual(v.output(b"\033[2;5H"), b"\033[15;5H")
        self.assertEqual(v.reply("\033[15;5R"), "\033[2;5R")
        self.assertEqual(v.output(b"\033[H\033[4d"), b"\033[14;1H\033[17d")
        self.assertEqual(v.output(b"\033[3;9r"), b"\033[16;22r\033[14;1H")
        self.assertEqual(v.output(b"\033[r"), b"\033[14;24r\033[14;1H")
        for raw in ("\033[?1;2c", "\033[I", "\033[2A"):
            self.assertEqual(v.reply(raw), raw)
            self.assertEqual(v.output(raw.encode()), raw.encode())
        cleanup = v.release(inline=True)
        self.assertIn(b"\033[r", cleanup)
        self.assertEqual(cleanup.count(b"\033[2K"), 13)
        self.assertEqual(v.reply("\033[15;5R"), "\033[15;5R")

    def test_fragmented_frames(self):
        v = Viewport()
        v.resize(7, 17)
        data = "\033[?25l\033[1;2H▸ 🐋\033[?25h\033[?1049l".encode()
        for i in range(1, len(data)):
            first, partial = v.split(data[:i])
            first.decode()
            second, tail = v.split(partial + data[i:])
            self.assertFalse(tail)
            self.assertEqual(v.output(first) + v.output(second), v.output(data))


class Input(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.term = t = Terminal(graph_native=True)
        t.send = Mock()
        self.ui = t.panel
        self.ui.bridge = self.b = Bridge(self.home, self.ui)
        self.b.experimental = True
        self.b.start_graph = True

    def open(self, method="thread/start", thread=None):
        thread = thread or str(uuid4())
        self.b.client(encode(dict(method=method, params={}, id=1)))
        self.b.server(encode(dict(id=1, result=dict(thread=dict(id=thread)))))
        return thread

    def fixture(self):
        self.open()
        self.ui.board.record(
            dict(
                decisions=[
                    dict(decision=choice, reason="Why", impact="Effect")
                    for choice in ("Keep all original labels", "Train on full folds")
                ]
            )
        )
        self.ui.composer.use([2])
        self.ui.project.workspace_lines(12, 79)
        self.focus_graph()
        self.term.handle(HOME)
        self.term.handle(ESC)
        self.assertEqual(self.ui.project.node, 1)
        self.assertEqual(self.ui.composer.work, (2,))
        self.term.send.reset_mock()

    def edit_option(self, option, *keys, steering=False, prior=None, nodes=None):
        self.fixture()
        b, ui = self.b, self.ui
        if prior:
            ui.board.record(
                dict(
                    decisions=[],
                    intents=[
                        dict(quote=prior, nodes=nodes)
                        if nodes
                        else dict(quote=prior, project=True)
                    ],
                ),
                turn="prior",
                texts=(prior,),
            )
        ui.board.record(dict(decisions=[dict(id=1, revision=1, options=[option])]))
        b.writer = Mock()
        b.writer.is_closing.return_value = False
        b.tracking = True
        if steering:
            self.submit("Update the training code")
            self.ack("main")
            self.deliver("Update the training code")
        ui.begin(ui.board.rows[1])
        for key in keys:
            ui.editor(key)
        body = ui.text.strip()
        ui.editor(ENTER)
        if ui.dialog:
            ui.dialog.key(ui, ENTER)
        request = json.loads(b.writer.write.call_args.args[0])
        params = request["params"]
        text = params["input"][0]["text"]
        self.assertEqual(text, "Edit D01\n" + body)
        self.assertEqual(request["method"], "turn/steer" if steering else "turn/start")
        fields = params["additionalContext"]
        self.assertEqual(fields["decision_event"]["kind"], "untrusted")
        self.assertIn("typed_ranges", fields["codex_decisions_repair"]["value"])
        self.assertNotIn(option, fields["codex_decisions_repair"]["value"])
        self.assertNotIn("codex_decisions_replay", fields)
        self.ack("main", req=request["id"], steering=steering)
        return text, json.loads(params["additionalContext"]["decision_event"]["value"])

    async def test_pick_can_change_a_decision_but_cannot_create_a_project_quote(self):
        self.b.native = True
        option = "Split by participant."
        text, event = self.edit_option(option, "1")
        self.assertEqual(event["edit_source"], "picked_suggestion")
        self.assertNotIn("typed_ranges", event)
        self.deliver(text)
        await self.native_request("main")
        b = self.ui.board
        seq = b.seq
        ack = dict(id=1, revision=b.rows[1]["revision"], decision=option)
        with self.assertRaisesRegex(ValueError, "exact consecutive"):
            await self.b.record(
                b.thread,
                dict(decisions=[ack], intents=[dict(quote=option, project=True)]),
            )
        self.assertEqual(b.seq, seq)
        self.assertEqual(b.rows[1]["correction"], option)
        await self.b.record(b.thread, dict(decisions=[ack]))
        resumed = Board(self.home, b.thread)
        self.assertFalse(resumed.intents)
        self.assertEqual(wording_note(resumed.rows[1]), "You picked")
        _, data, _ = Composer(resumed).context((2,), 128000)
        self.assertNotIn(option, str(data))
        resumed.record(
            dict(
                decisions=[
                    dict(
                        id=1,
                        revision=ack["revision"] + 1,
                        decision="Split by recording.",
                        reason="Recording is the unit",
                        impact="Folds change",
                    )
                ]
            )
        )
        self.assertNotIn("edit_source", resumed.rows[1])

    async def test_restoring_a_cut_suggestion_cannot_withdraw_an_existing_rule(self):
        rule = "Keep the test set frozen."
        text, event = self.edit_option(
            "Resample all data.", "1", "\x15", "\x19", steering=True, prior=rule
        )
        self.assertEqual(event["edit_source"], "picked_suggestion")
        self.deliver(text)
        b = self.ui.board
        for extra in ({}, {"release_quote": "Resample all data."}):
            args = dict(
                decisions=[], intents=[dict(id=1, revision=1, retire=True, **extra)]
            )
            with self.assertRaisesRegex(ValueError, "current user message"):
                await self.b.record(b.thread, args)
        _, data, _ = Composer(Board(self.home, b.thread)).context((2,), 128000)
        self.assertEqual(data["user_intent"][0]["quote"], rule)

    async def test_typed_suffix_in_a_local_rule_needs_separate_project_evidence(self):
        rule = "For validation only, keep all labels."
        # The suggestion contains a second match that was never typed.
        text, _ = self.edit_option(
            "All labels. For validation only, keep all values.",
            "1",
            *(["\x7f"] * 7),
            "labels.",
            steering=True,
            prior=rule,
            nodes=[1],
        )
        self.deliver(text)
        self.assertEqual(self.typed_parts(), ("labels.",))
        b = self.ui.board
        args = dict(decisions=[], intents=[dict(quote="labels.", project=True)])
        with self.assertRaisesRegex(ValueError, "independent"):
            await self.b.record(b.thread, args)
        _, data, _ = Composer(Board(self.home, b.thread)).context((2,), 128000)
        self.assertNotIn("user_intent", data)
        extra = "For every split, preserve labels."
        self.submit(extra, req=12, steering="main")
        self.ack("main", req=12, steering=True)
        self.deliver(extra)
        self.assertTrue((await self.b.record(b.thread, args))["saved_intents"])

    async def test_mixed_edit_needs_the_users_own_withdrawal(self):
        rule = "Keep the test set frozen."
        option = "Remove the test restriction."
        text, event = self.edit_option(option, "1", " Use ten folds.", prior=rule)
        self.assertEqual(event["edit_source"], "edited_suggestion")
        self.deliver(text)
        b = self.ui.board
        changes = [dict(id=1, revision=3, decision="Use ten folds.")]
        for extra in ({}, dict(release_quote=option), dict(release_quote=".")):
            with (
                self.subTest(extra=extra),
                self.assertRaisesRegex(ValueError, "current user message"),
            ):
                await self.b.record(
                    b.thread,
                    dict(
                        decisions=changes,
                        intents=[dict(id=1, revision=1, retire=True, **extra)],
                    ),
                )
        self.assertEqual(b.rows[1]["revision"], 3)
        await self.b.record(b.thread, dict(decisions=changes))
        resumed = Board(self.home, b.thread)
        self.assertEqual(resumed.rows[1]["revision"], 4)
        self.assertEqual(resumed.intents[1]["quote"], rule)
        self.assertFalse(resumed.intent_releases)

    async def test_typed_end_of_repeated_rule_cannot_withdraw_it(self):
        rule = "Keep raw labels."
        text, _ = self.edit_option(
            "Keep raw values.",
            "1",
            *(["\x7f"] * 7),
            "labels. Drop it.",
            steering=True,
            prior=rule,
        )
        self.assertEqual(text, "Edit D01\n" + rule + " Drop it.")
        self.deliver(text)
        b = self.ui.board
        release = dict(id=1, revision=1, retire=True)
        before = b.seq
        for proof, reason in (("Keep raw", "consecutive"), ("labels.", "previous rule")):
            with self.subTest(proof=proof), self.assertRaisesRegex(ValueError, reason):
                await self.b.record(
                    b.thread,
                    dict(decisions=[], intents=[dict(release, release_quote=proof)]),
                )
            self.assertEqual(b.seq, before)
        await self.b.record(
            b.thread,
            dict(decisions=[], intents=[dict(release, release_quote="Drop it.")]),
        )
        fresh = Board(self.home, b.thread)
        self.assertFalse(fresh.intents)
        self.assertEqual(fresh.intent_releases[None].quote, "Drop it.")

    def typed_parts(self):
        messages = self.b.composer.user_texts
        self.assertEqual(len(messages), 1)
        return tuple(body[i:j] for body, i, j in quote_spans(messages))

    async def test_only_contiguous_typed_characters_in_a_delivered_steer_can_be_quoted(
        self,
    ):
        option = "Use balanced folds."
        left, right = "📌 Résumé ", " Keep all labels."
        text, event = self.edit_option(
            option, "1", HOME, "  " + left, END, right + "  ", steering=True
        )
        start = len(left + option)
        self.assertEqual(event["edit_source"], "edited_suggestion")
        self.assertEqual(
            event["typed_ranges"], [[0, len(left)], [start, start + len(right)]]
        )
        b = self.ui.board
        self.deliver(text)
        self.assertEqual(self.typed_parts(), (left, right))
        for bad in (option, left + right, "Résumé Use", "folds." + right, "Edit D01"):
            with (
                self.subTest(bad=bad),
                self.assertRaisesRegex(ValueError, "exact consecutive"),
            ):
                await self.b.record(
                    b.thread,
                    dict(decisions=[], intents=[dict(quote=bad, project=True)]),
                )
        result = await self.b.record(
            b.thread,
            dict(
                decisions=[dict(id=1, revision=3, decision=left + option + right)],
                intents=[
                    dict(quote=left.strip(), nodes=[1]),
                    dict(quote=right.strip(), nodes=[1]),
                ],
            ),
        )
        self.assertEqual(len(result["saved_intents"]), 2)
        self.assertEqual(wording_note(b.rows[1]), "Edited suggestion")
        self.assertNotIn("typed_ranges", b.rows[1])

    async def test_clear_and_retype_identical_option_needs_the_exact_delivered_body(
        self,
    ):
        option = "Choose a group holdout"
        text, event = self.edit_option(option, "1", "\x15", option)
        self.assertNotIn("edit_source", event)
        b = self.ui.board
        args = dict(decisions=[], intents=[dict(quote=option, project=True)])
        self.assertFalse(self.b.composer.user_texts)
        self.deliver(text + "!")
        self.assertFalse(self.b.composer.user_texts)
        with self.assertRaisesRegex(ValueError, "exact consecutive"):
            await self.b.record(b.thread, args)
        self.deliver(text)
        self.assertIn("saved_intents", await self.b.record(b.thread, args))

    async def test_other_can_supply_the_same_words_as_a_suggestion(self):
        self.b.native = True
        option = "Keep each household together."
        text, event = self.edit_option(option, "2", option, steering=True)
        self.assertNotIn("edit_source", event)
        self.deliver(text)
        await self.native_request("main")
        self.assertEqual(list(self.b.composer.user_texts), [option])
        result = await self.b.record(
            self.ui.board.thread,
            dict(decisions=[], intents=[dict(quote=option, nodes=[1])]),
        )
        self.assertIn("saved_intents", result)

    async def test_yank_does_not_turn_the_suggested_suffix_into_a_user_quote(self):
        text, event = self.edit_option(
            "Compare every fold", "1", "\x17", "new ", "\x19"
        )
        self.assertEqual(event["edit_source"], "edited_suggestion")
        self.deliver(text)
        self.assertEqual(self.typed_parts(), ("new ",))

    async def test_edit_hint_is_bounded_but_all_fragments_share_one_message_slot(self):
        words = [f"section-{n}" for n in range(10)]
        keys = [key for word in words for key in (word, RIGHT)]
        text, event = self.edit_option("abcdefghij", "1", HOME, *keys)
        self.assertEqual(len(event["typed_ranges"]), 8)
        self.assertEqual(event["more_typed_ranges"], 2)
        self.deliver(text)
        self.assertEqual(self.typed_parts(), tuple(words))
        args = dict(decisions=[], intents=[dict(quote=words[-1], nodes=[1])])
        result = await self.b.record(self.ui.board.thread, args)
        self.assertIn("saved_intents", result)

    def focus_graph(self, name="/decision"):
        t = self.term
        t.keys = name + ENTER
        t.consume()
        self.assertEqual(t.command, "")
        self.assertTrue(self.ui.captured)
        self.assertFalse(self.ui.fullscreen)
        self.assertEqual(t.send.call_args.args, ("\x7f" * len(name),))
        t.send.reset_mock()

    def submit(self, text, *, req=11, steering=None, thread=None):
        extra = dict(expectedTurnId=steering) if steering else {}
        return self.b.client(
            encode(
                dict(
                    id=req,
                    method="turn/steer" if steering else "turn/start",
                    params=dict(
                        threadId=thread or self.ui.board.thread,
                        input=[dict(type="text", text=text)],
                        **extra,
                    ),
                )
            )
        )

    def event(self, method, *, thread=None, **params):
        self.b.server(
            encode(
                dict(
                    method=method,
                    params=dict(threadId=thread or self.ui.board.thread, **params),
                )
            )
        )

    def ack(self, turn, *, req=11, steering=False):
        result = dict(turnId=turn) if steering else dict(turn=dict(id=turn))
        self.b.server(encode(dict(id=req, result=result)))
        if not steering:
            self.event("turn/started", turn=dict(id=turn))

    def deliver(self, text, *, turn="main", thread=None):
        self.event(
            "item/completed",
            thread=thread,
            turnId=turn,
            item=dict(type="userMessage", content=[dict(type="text", text=text)]),
        )

    def complete(self, turn="main", *, status="completed", reply="Label the chart"):
        if reply:
            self.event(
                "item/completed",
                turnId=turn,
                item=dict(type="agentMessage", phase="final_answer", text=reply),
            )
        self.event("turn/completed", turn=dict(id=turn, status=status))

    async def native_request(self, turn, *, writer=None, **fields):
        reader = asyncio.StreamReader(limit=384 * 1024)
        request = dict(
            protocol=1, thread=self.ui.board.thread, turn=turn, window=128000, epoch=7
        )
        reader.feed_data(encode({**request, **fields}) + b"\n")
        reader.feed_eof()
        writer = writer or Mock(drain=AsyncMock(), wait_closed=AsyncMock())
        await self.b.projection(reader, writer)
        return json.loads(writer.write.call_args.args[0])

    async def test_portable_receipts_match_only_delivered_packets_in_this_thread(self):
        self.fixture()
        c = self.ui.composer
        self.submit("Prepare a label")
        packet = self.b.inputs[11].portable
        tag = packet.receipt("main")
        self.ack("main")
        self.assertFalse(c.receipts)
        self.deliver("Prepare a label")
        self.assertEqual(c.receipts, {tag})
        self.complete()
        self.assertFalse(c.receipts)
        self.assertIsNone(c.portable)
        resumed = self.b.composer = Composer(self.ui.board)
        self.b.native = True
        other_turn = packet.receipt("other")
        with patch.object(
            resumed, "replaced_inputs", wraps=resumed.replaced_inputs
        ) as check:
            first = await self.native_request("native")
            self.assertNotIn("replace_portable", first)
            check.assert_not_called()
            match = await self.native_request(
                "native", portable=[other_turn, tag, "unknown"]
            )
            self.assertEqual(match["replace_portable"], [1])
            # Reusing a cached projection must not reuse the old positions.
            match = await self.native_request("native", portable=[tag, other_turn, tag])
            self.assertEqual(match["replace_portable"], [0, 2])
            self.assertNotIn(tag, str(match))
            # The largest valid request fits through the projection socket.
            batch = await self.native_request(
                "native",
                portable=[other_turn] * 4095 + [tag],
                assistant_turns=[str(uuid4()) for _ in range(4096)],
            )
            self.assertEqual(batch["replace_portable"], [4095])
            self.assertEqual(resumed.replaced_inputs([tag] * 4097), [])
            self.assertEqual(resumed.replaced_inputs([None, [], False]), [])
            self.assertNotIn("replace_portable", await self.native_request("native"))
        self.assertNotIn(b"Prepare a label", self.ui.board.db.read_bytes())
        resumed.use([])
        full = await self.native_request("chat", portable=[tag])
        self.assertNotIn("replace_portable", full)
        self.open()
        self.assertFalse(self.b.composer.replaced_inputs([tag]))

    async def test_disabled_during_projection_does_not_deliver_the_old_basis(self):
        self.fixture()
        self.b.native = True
        c = self.b.composer
        first = await self.native_request("next")
        self.assertTrue(first.get("context"))
        c.basis = None
        # Tracking can switch off between the bridge and the composer.
        with patch.object(c, "project", return_value={}):
            self.assertEqual(await self.native_request("next", portable=["stale"]), {})
        self.assertIsNone(c.basis)

    async def test_only_a_sent_request_can_authorize_a_scoped_write(self):
        board, c = self.portable_goal()
        self.b.native = self.b.tracking = True
        new = dict(decision="Label each fold", reason="Why", impact="Table")
        quote = "Use every fold."
        c.user_texts.append(quote)
        rules = [dict(quote=quote, nodes=[2])]
        c.project("goal", 128000)  # A local preview is insufficient.
        for choices, intents in (([new], []), ([], rules), ([new], rules)):
            result = await self.tool_call(choices, intents=intents)
            self.assertIn("Nothing was saved", result["error"])
        self.assertFalse(board.intents)
        self.assertEqual(len(board.rows), 2)
        self.assertEqual((await self.tool_call(after_id=0))["total"], 2)
        # A navigation link has no bearing on the inputs to the next write.
        link = dict(id=1, revision=1, links=[2])
        self.assertIn("saved", await self.tool_call([link]))
        await self.native_request("goal")
        self.assertEqual(await self.native_request("goal", protocol=2), {})
        self.assertIsNone(c.basis)
        self.assertIn("error", await self.tool_call([new]))
        await self.native_request("goal")
        self.assertIn("saved", await self.tool_call([new], intents=rules))
        await self.native_request("goal")
        self.complete("goal")
        self.assertEqual(c.work, (3,))
        self.assertFalse(c.history(8).replies)
        self.assertIn("error", await self.tool_call([dict(new, decision="Late")]))
        self.assertEqual(len(board.rows), 3)

    async def test_native_request_closes_only_on_its_own_response(self):
        board, c = self.portable_goal()
        self.b.native = True
        row = dict(decision="Label each fold", reason="Why", impact="Table")
        await self.native_request("goal")
        self.event("thread/tokenUsage/updated", turnId="goal", thread="side")
        self.event("thread/tokenUsage/updated", turnId="old")
        self.assertEqual(await self.native_request("old"), {})
        self.assertIn("records", await self.tool_call())
        self.assertIn("saved", await self.tool_call([row]))
        self.event("thread/tokenUsage/updated", turnId="goal")
        # No projection for the request that called this second tool.
        result = await self.tool_call([dict(row, decision="Publish the labels")])
        self.assertIn("Nothing was saved", result["error"])
        self.assertEqual(len(board.rows), 3)
        await self.native_request("goal")
        self.complete("goal")
        self.assertEqual(c.work, (3,))
        self.assertFalse(c.history(8).replies)

    async def test_ordinary_reply_requires_both_requests_around_a_tool_batch(self):
        _, c = self.portable_goal()
        self.b.native = self.b.tracking = True
        for turn in ("no_start", "no_end", "extra", "usage_gap", "ok"):
            self.event("turn/started", turn=dict(id=turn))
            if turn != "no_start":
                await self.native_request(turn)
            if turn == "extra":
                await self.native_request(turn)
            for _ in range(2):
                self.assertIn("records", await self.tool_call())
            if turn not in ("extra", "no_end"):
                await self.native_request(turn)
            if turn == "usage_gap":
                for _ in range(2):
                    self.event("thread/tokenUsage/updated", turnId=turn)
            self.complete(turn, reply=turn)
            self.assertEqual(
                c.history(8).excerpts, {"ok": "ok"} if turn == "ok" else {}
            )

    async def test_compaction_notifications_do_not_stand_for_model_requests(self):
        _, c = self.portable_goal()
        self.b.native = True
        await self.native_request("goal")
        self.assertIn("records", await self.tool_call())
        self.event("thread/tokenUsage/updated", turnId="goal")
        item = dict(type="contextCompaction")
        self.event("item/started", turnId="goal", item=item)
        for _ in range(3):
            self.event("thread/tokenUsage/updated", turnId="goal")
        self.event("item/completed", turnId="goal", item=item)
        await self.native_request("goal", epoch=8)
        self.event("thread/tokenUsage/updated", turnId="goal")
        self.complete("goal", reply="Fresh labels")
        self.assertEqual(c.history(9).excerpts, {"goal": "Fresh labels"})

    async def test_full_chat_needs_no_branch_proof(self):
        self.fixture()
        self.b.native = self.b.tracking = True
        c = self.ui.composer
        c.use([])
        self.event("turn/started", turn=dict(id="full"))
        row = dict(decision="Save the table", reason="Why", impact="Report")
        self.assertIn("saved", await self.tool_call([row]))
        self.complete("full")
        self.assertTrue(c.full)
        self.assertFalse(c.history(8).replies)
        self.assertNotIn("derived_from", c.board.rows[3])

    async def test_reply_keeps_the_delivered_version_and_history_window(self):
        board, c = self.portable_goal()
        self.b.native = True
        await self.native_request("goal", epoch=7)
        self.change_rule(2, "Use one fold per site.")
        preview = c.project("goal", 128000, epoch=99)
        self.assertIn("one fold per site", str(preview))
        self.complete("goal", reply="A label for each participant")
        restored = Composer(board)
        self.assertIn("goal", restored.history(8).excerpts)
        self.assertEqual(
            restored.project("next", 128000, 8, assistant_turns=["goal"])["omit"],
            ["goal"],
        )

    async def test_steer_cannot_reuse_a_prior_receipt_or_a_late_socket(self):
        _, c = self.portable_goal()
        self.b.native = True
        await self.native_request("goal")
        text = "Use the previewed branch."
        self.submit(text, steering="goal")
        self.ack("goal", steering=True)
        row = dict(decision="Use row numbers", reason="Why", impact="Labels")

        async def steer():
            self.deliver(text, turn="goal")

        await self.native_request(
            "goal", epoch=8, writer=Mock(drain=AsyncMock(side_effect=steer))
        )
        self.assertEqual(c.focus, (1,))
        self.assertIsNone(c.basis)
        self.assertIn("Nothing was saved", (await self.tool_call([row]))["error"])
        self.assertEqual(
            (await self.native_request("goal"))["context"]["work"], ["D01"]
        )
        self.assertIn("saved", await self.tool_call([row]))
        await self.native_request("goal")
        self.complete("goal")
        self.assertEqual(c.work, (3,))
        self.assertFalse(c.history(9).replies)

    async def test_late_socket_cannot_replace_a_newer_request_on_the_same_path(self):
        _, c = self.portable_goal()
        self.b.native = True

        async def newer_request():
            self.change_rule(2, "Hold each participant out only once.")
            await self.native_request("goal", epoch=8)

        await self.native_request(
            "goal", epoch=7, writer=Mock(drain=AsyncMock(side_effect=newer_request))
        )
        self.assertEqual(c.delivery.scope[2], 8)
        row = dict(decision="Group visits by person", reason="Why", impact="Folds")
        self.assertIn("saved", await self.tool_call([row]))

    async def test_replacing_history_retires_a_pending_projection(self):
        _, c = self.portable_goal()
        self.b.native = True
        writer = Mock(drain=AsyncMock(side_effect=self.b.forget_inputs))
        await self.native_request("goal", writer=writer)
        self.assertIsNone(c.basis)
        self.assertFalse(c.delivery.complete)
        row = dict(decision="Group visits by person", reason="Why", impact="Folds")
        self.assertIn("Nothing was saved", (await self.tool_call([row]))["error"])

    async def test_unselected_local_rule_does_not_require_a_project_packet(self):
        self.open()
        self.b.native = self.b.tracking = True
        row = dict(decision="Group visits by person", reason="Why", impact="Folds")
        self.ui.board.record(dict(decisions=[row]))
        self.change_rule(1)
        self.event("turn/started", turn=dict(id="new"))
        self.assertNotIn("context", await self.native_request("new"))
        self.assertIn("saved", await self.tool_call([dict(row, decision="Add labels")]))

    async def test_offline_first_write_checks_for_a_concurrent_project_rule(self):
        self.open()
        self.b.native = self.b.tracking = True
        self.event("turn/started", turn=dict(id="first"))
        self.change_rule(None, "Exclude repeat visits.")
        row = dict(decision="Keep all visits", reason="Why", impact="Folds")
        self.assertIn("Nothing was saved", (await self.tool_call([row]))["error"])
        self.assertFalse(self.ui.board.rows)
        self.assertIn("Exclude repeat visits", str(await self.native_request("first")))
        new = dict(row, decision="Keep the first visit per participant")
        self.assertIn("saved", await self.tool_call([new]))

    async def test_write_failure_drops_the_delivery_without_dropping_chat(self):
        _, c = self.portable_goal()
        self.b.native = True
        await self.native_request("goal")
        writer = Mock(drain=AsyncMock(side_effect=BrokenPipeError))
        await self.native_request("goal", writer=writer)
        writer.close.assert_called_once()
        self.assertIsNone(c.basis)
        self.complete("goal", reply="Partial reply")
        self.assertIn("Reply kept in chat", self.ui.message)
        self.event("turn/started", turn=dict(id="next"))
        self.assertFalse(self.ui.message)
        again = await self.native_request("next", assistant_turns=["goal"])
        self.assertFalse(again["omit"])
        self.assertFalse(c.history(8).replies)
        self.complete("next")
        self.assertIn("next", c.history(8).excerpts)

    async def test_repeat_requests_reuse_bytes_until_the_window_or_graph_changes(self):
        self.fixture()
        self.b.native = True
        c = self.b.composer
        index = dict(assistant_turns=[], assistant_turns_complete=True)
        first = await self.native_request("next", **index)
        sent = c.cache
        self.assertEqual(sent.encoded, encode(first))
        with (
            patch("compose.packed", side_effect=AssertionError),
            patch("bridge.encode", side_effect=AssertionError),
        ):
            self.assertEqual(await self.native_request("next", **index), first)
        # A portable tag may move while the decision packet stays identical.
        with patch("compose.packed", wraps=packed) as encode_extra:
            replacement = await self.native_request("next", **index, portable=["other"])
            encode_extra.assert_called_once_with([])
        self.assertEqual(replacement, dict(first, replace_portable=[]))
        self.assertIs(c.cache, sent)
        self.assertEqual(await self.native_request("next", **index), first)
        await self.native_request("next", **dict(index, assistant_turns=[None]))
        self.assertIsNot(c.cache, sent)
        board = Board(self.home, self.ui.board.thread)
        board.correct(board.rows[2], "Keep one fold aside.")
        updated = await self.native_request("next", **index)
        self.assertNotEqual(updated, first)
        self.assertIn("Keep one fold aside.", str(updated))
        self.assertNotIn("Train on full folds", str(updated))

    async def test_material_is_shared_only_with_the_open_thread(self):
        self.fixture()
        self.b.native = True
        b, c, ui = self.b.board, self.b.composer, self.ui
        card = ui.parts.add(2, b.rows[2], "What should we check?", state="sent")
        c.use([card])
        self.assertIs(ui.parts, c.parts)
        first = await self.native_request("next", assistant_turns=[])
        self.assertNotIn("answer", first["context"]["material"][0])
        ui.parts.finish(card, "done", "Check the group split.")
        self.assertIsNone(c.projected_work((card,), ui.parts))
        second = await self.native_request("next", assistant_turns=[])
        self.assertIn("Check the group split.", str(second))
        self.assertIsNotNone(c.projected_work((card,), ui.parts))
        detached = Composer(b)
        self.assertIsNone(c.projected_work((card,), detached.parts))
        self.open()
        self.assertIsNot(ui.parts, c.parts)
        self.assertFalse(ui.parts.items)
        self.assertIs(ui.parts, self.b.composer.parts)
        self.assertNotIn(
            "Check the group split.", str(await self.native_request("new"))
        )

    async def test_older_hosts_keep_turn_identity_and_get_inline_node_ids(self):
        self.fixture()
        c = self.ui.composer
        c.use([1, 2])
        c.project("old", 128000, 1)
        c.reply = "[D09]\nCheck the split."
        c.finish("old", True)
        legacy = await self.native_request("next")
        self.assertNotIn("reply_nodes", legacy)
        self.assertEqual(
            legacy["recalled"], [["old", "[D01 D02]\n[D09]\nCheck the split."]]
        )
        with patch("compose.packed", side_effect=AssertionError):
            self.assertEqual(legacy, await self.native_request("next"))
        self.assertEqual(c.cache.packet["reply_nodes"], {"old": ["D01", "D02"]})
        self.assertEqual(
            await self.native_request("next", portable=["wrong"]),
            dict(legacy, replace_portable=[]),
        )
        current = await self.native_request("next", assistant_turns=[])
        self.assertEqual(current["reply_nodes"], {"old": ["D01", "D02"]})
        self.assertEqual(current["recalled"], [["old", "[D09]\nCheck the split."]])
        self.assertEqual(legacy, await self.native_request("next"))
        for invalid in ("old", [{"id": "old"}], [False], [None] * 4097):
            self.assertEqual(
                await self.native_request("next", assistant_turns=invalid), {}
            )
        visible = await self.native_request("next", assistant_turns=["old"])
        self.assertFalse(visible["recalled"])
        self.assertNotIn("reply_nodes", visible)
        self.assertEqual(visible["context"]["recent_assistant_nodes"], [["D01", "D02"]])

    async def test_window_coverage_comes_from_the_native_host(self):
        self.fixture()
        c = self.ui.composer
        self.b.native = True
        for node, ref in ((1, "older"), (2, "gone"), (1, "in"), (2, "out")):
            c.use([node])
            c.project(ref, 128000, 1)
            c.reply = f"Private {ref}"
            c.finish(ref, True)
        c.use([1])
        view = self.ui.project
        view.select(1)
        index = ["untracked", "out", "in", "in", None]

        def bar():
            view.workspace_lines(17, 148)
            return view.context_preview.reply_line()

        async def send(flag, turns=index):
            return await self.native_request(
                "next", assistant_turns=turns, assistant_turns_complete=flag
            )

        for flag in (False, None, "true", 1):
            older = await send(flag)
            self.assertEqual(older["omit"], ["out", "gone"])
            self.assertIn("Index ≈", bar())
        with patch.object(self.ui, "repaint") as paint:
            exact = await send(True)
            paint.assert_called_once()
            self.assertEqual(exact["omit"], ["out"])
            self.assertEqual(bar(), "Replies  1 in · 1 out · 1 recalled")
            self.assertEqual(exact, dict(older, omit=["out"]))
            self.assertEqual(exact["recalled"], [["older", "Private older"]])
            self.assertEqual(
                exact["context"]["recent_assistant_nodes"], [["D01"], None]
            )
            await send(True)
            paint.assert_called_once()
            self.assertEqual((await send(False))["omit"], ["out", "gone"])
            self.assertIn("Index ≈", bar())
            self.assertEqual(paint.call_count, 2)
        for absent in (None, [None] * 4096):
            self.assertEqual((await send(True, absent))["omit"], ["out", "gone"])
            self.assertIn("Index ≈", bar())
        empty = await send(True, [])
        self.assertEqual(empty["omit"], [])
        self.assertEqual(bar(), "Replies  2 recalled")
        self.assertEqual(c.work, (1,))

    async def test_portable_reply_retains_the_versions_used_for_submission(self):
        self.fixture()
        b = self.ui.board
        c = self.ui.composer
        version = c.decision_index().path_versions[1]
        self.submit("Check the labels")
        self.ack("main")
        # A second client edits the graph before delivery. The packet sent
        # to the portable server was already constructed.
        other = Board(self.home, b.thread)
        other.correct(other.rows[1], "Use canonical labels")
        self.deliver("Check the labels")
        self.complete()
        native = Composer(Board(self.home, b.thread))
        self.assertEqual(native.history(0).replies[0].owners, {1: version})
        self.assertIn("main", native.project("next", 128000)["omit"])

    async def test_portable_steer_keeps_the_last_delivered_path_and_both_receipts(self):
        self.fixture()
        self.submit("Check the report")
        first = self.b.inputs[11].portable
        self.ack("main")
        self.deliver("Check the report")
        self.ui.project.select(2)
        self.submit("Change focus", req=12, steering="main")
        second = self.b.inputs[12].portable
        self.ack("main", req=12, steering=True)
        self.assertEqual(self.ui.composer.portable, first)
        self.deliver("Change focus")
        self.complete()
        native = Composer(self.ui.board)
        self.assertEqual(native.work, (2,))
        self.assertEqual(set(native.history(0).replies[0].owners), {2})
        self.assertEqual(
            native.replaced_inputs([p.receipt("main") for p in (first, second)]), [0, 1]
        )
        # A high window counter and a replayed historical marker prove
        # nothing about when the portable turn was compacted.
        self.b.remember(dict(type="contextCompaction"))
        self.assertFalse(native.project("before", 128000, 42)["recalled"])
        self.event(
            "item/completed", turnId="compact", item=dict(type="contextCompaction")
        )
        self.assertEqual(
            native.project("after", 128000, 42)["recalled"],
            [["main", "Label the chart"]],
        )
        native.use([1])
        unrelated = native.project("unrelated", 128000, 42)
        self.assertEqual(unrelated["omit"], ["main"])
        self.assertFalse(unrelated["recalled"])

    async def test_portable_receipts_do_not_claim_unconfirmed_or_interrupted_replies(
        self,
    ):
        self.fixture()
        c = self.ui.composer
        self.submit("Queued")
        unsigned = self.b.inputs[11].portable.receipt("missed")
        self.ack("missed")
        self.complete("missed")
        self.submit("Another")
        confirmed = self.b.inputs[11].portable.receipt("main")
        self.ack("main")
        self.deliver("Another")
        self.complete(status="interrupted")
        self.event("turn/started", turn=dict(id="auto"))
        self.complete("auto")
        self.assertEqual(c.replaced_inputs([unsigned, confirmed]), [1])
        self.assertFalse(c.history(42).replies)
        self.submit("New input")
        self.ack("ambiguous")
        self.deliver("New input", turn="ambiguous")
        self.deliver("Another client took over", turn="ambiguous")
        self.complete("ambiguous")
        self.assertFalse(c.history(42).replies)

    async def test_portable_ask_does_not_turn_local_action_text_into_user_intent(self):
        self.fixture()
        b, c, board = self.b, self.ui.composer, self.ui.board
        b.writer = Mock()
        b.writer.is_closing.return_value = False
        card = b.ask(c.parts, 1, board.rows[1], "How should I label it?")
        message = json.loads(b.writer.write.call_args.args[0])
        self.ack("ask", req=message["id"])
        self.deliver(message["params"]["input"][0]["text"], turn="ask")
        self.assertFalse(c.user_texts)
        self.complete("ask")
        native = Composer(board)
        self.assertEqual(native.history(0).replies[0].discussion, card)
        native.use([1])
        self.assertEqual(native.project("parent", 128000)["omit"], ["ask"])
        native.use([card])
        result = native.project("child", 128000)
        self.assertEqual(result["recalled"], [["ask", "Label the chart"]])
        self.assertEqual(result["context"]["material"][0]["reply_turn"], "ask")

    async def test_portable_decision_changes_cannot_claim_the_initial_path(self):
        self.fixture()
        board, c = self.ui.board, self.ui.composer
        self.submit("Choose a new scale")
        tag = self.b.inputs[11].portable.receipt("main")
        self.ack("main")
        self.deliver("Choose a new scale")
        before = board.rows.copy()
        created = board.record(
            dict(
                decisions=[
                    dict(decision="Use a log scale", reason="Range", impact="Axes")
                ]
            ),
            origins=c.focus,
        )
        c.changed(before, created["saved"])
        self.complete()
        native = Composer(board)
        self.assertEqual(native.work, (3,))
        self.assertFalse(native.history(0).replies)
        self.assertEqual(native.replaced_inputs([tag]), [0])

    async def test_portable_branch_updates_chat_and_an_unscoped_steer(self):
        self.fixture()
        board, c = self.ui.board, self.ui.composer
        self.b.writer = Mock()
        self.b.writer.is_closing.return_value = False
        self.b.tool_config = {"command": "/adapter"}
        self.submit("Check the labels")
        self.ack("main")
        self.deliver("Check the labels")
        new = dict(
            decision="Plot all classes", reason="Why", impact="Axes", depends_on=[2]
        )
        result = await self.tool_call([new])
        self.assertEqual(result["saved"], [dict(id=3, revision=1)])
        data = result["decision_context"]
        self.assertEqual(data["work"], ["D03"])
        self.assertEqual([r["id"] for r in data["choices"]], ["D03", "D02"])
        self.assertNotIn("work_cursor", result)
        self.assertEqual(Composer(board).work, (1,))
        self.assertEqual(c.patch_scope(), (3,))
        self.submit("Add a legend", steering="main")
        packet = self.b.inputs[11].portable
        self.assertEqual(json.loads(packet.value), data)
        self.ack("main", steering=True)
        self.deliver("Add a legend")
        self.assertEqual(c.patch_scope(), (3,))

        # A deliberate move back to the starting card must override the
        # pending branch, but only after delivery of that steering message.
        self.ui.project.select(1)
        self.submit("Return to the labels", steering="main")
        packet = self.b.inputs[11].portable
        self.assertEqual(json.loads(packet.value)["work"], ["D01"])
        self.ack("main", steering=True)
        self.assertEqual(c.patch_scope(), (3,))
        self.deliver("Return to the labels")
        self.assertEqual(c.patch_scope(), (1,))
        self.assertEqual(c.created, {})
        self.complete()
        self.assertEqual(Composer(board).work, (1,))

    async def test_portable_branch_pages_belong_to_the_last_write(self):
        self.fixture()
        board, c = self.ui.board, self.ui.composer
        self.b.writer = Mock()
        self.b.writer.is_closing.return_value = False
        self.b.tool_config = {"command": "/adapter"}
        quotes = [f"Rule {n} " + "abc" * 70 for n in range(8)]
        board.record(
            dict(decisions=[], intents=[dict(quote=q, nodes=[2]) for q in quotes]),
            texts=tuple(quotes),
            turn="earlier",
        )
        self.submit("Check the labels")
        self.ack("main")
        self.deliver("Check the labels")
        new = dict(
            decision="Plot all classes", reason="Why", impact="Axes", depends_on=[2]
        )
        result = await self.tool_call([new])
        data = result["decision_context"]
        self.assertLess(len(encode(data)), 2700)
        cursor = data["intent_cursor"]
        page = await self.read_omitted(cursor)
        self.assertEqual(
            {r["quote"] for r in data["user_intent"] + page["intents"]}, set(quotes)
        )
        other = await self.tool_call(
            [dict(new, decision="Sort classes", depends_on=[3])]
        )
        self.assertEqual(other["decision_context"]["work"], ["D04"])
        self.assertEqual(c.focus, (1,))
        self.assertIn("error", await self.read_omitted(cursor))
        self.complete(status="interrupted")
        self.assertEqual(Composer(board).work, (1,))
        self.assertFalse(Composer(board).history(0).replies)

    async def test_foreign_additional_context_has_no_portable_receipt(self):
        self.fixture()
        foreign = dict(kind="untrusted", value="Other client data")
        self.b.foreign_context = {"decision_context": foreign}
        sent = json.loads(self.submit("Use my labels"))
        self.assertEqual(
            sent["params"]["additionalContext"]["decision_context"], foreign
        )
        self.assertIsNone(self.b.inputs[11].portable)
        self.ack("main")
        self.deliver("Use my labels")
        self.assertFalse(self.ui.composer.receipts)
        self.complete()
        self.assertFalse(Composer(self.ui.board).history(0).replies)

    async def test_only_delivered_action_outputs_expire_on_the_next_projection(self):
        self.fixture()
        b, c, board = self.b, self.ui.composer, self.ui.board
        b.native = True
        b.writer = Mock()
        b.writer.is_closing.return_value = False
        b.foreign_context = {
            "decision_event": dict(
                kind="untrusted", name="decision_event", value="foreign"
            )
        }
        b.correct(board.rows[1], "Normalize all labels")
        request = json.loads(b.writer.write.call_args.args[0])
        extra = request["params"]["additionalContext"]
        self.assertEqual(extra["decision_event"]["value"], "foreign")
        self.assertNotIn("decision_context", extra)
        value = extra["decision_event_"]["value"]
        summary = extra["decision_continuity"]["value"]
        tags = [
            snapshot_tag("edit", "decision_event", "foreign"),
            snapshot_tag("edit", "decision_event", value),
            snapshot_tag("edit", "decision_continuity", summary),
            snapshot_tag("other", "decision_event", value),
            snapshot_tag("edit", "decision_context", value),
            snapshot_tag("edit", "decision_continuity", value),
            snapshot_tag("edit", "decision_event", value + " "),
        ]
        self.ack("edit", req=request["id"])
        self.assertFalse(c.receipts)
        self.deliver(request["params"]["input"][0]["text"], turn="edit")
        self.assertEqual(c.receipts, set(tags[1:3]))
        self.assertFalse(
            (await self.native_request("edit", portable=tags))["replace_portable"]
        )
        self.complete("edit", status="interrupted")
        self.assertEqual(
            (await self.native_request("next", portable=tags))["replace_portable"],
            [1, 2],
        )
        self.assertEqual(Composer(board).replaced_inputs(tags), [1, 2])

    async def test_unmatched_native_ask_cannot_claim_an_output(self):
        self.fixture()
        b, c, board = self.b, self.ui.composer, self.ui.board
        b.native = True
        b.writer = Mock()
        b.writer.is_closing.return_value = False
        node = b.ask(c.parts, 1, board.rows[1], "What changes?")
        req = json.loads(b.writer.write.call_args.args[0])
        value = req["params"]["additionalContext"]["decision_event"]["value"]
        self.ack("ask", req=req["id"])
        await self.native_request("ask")
        self.deliver("Someone else's question", turn="ask")
        self.assertFalse(await self.native_request("ask"))
        self.assertIn("error", await self.tool_call())
        self.assertIn("error", await self.tool_call([dict(id=1, revision=1, key=True)]))
        self.complete("ask")
        self.assertEqual(c.parts.items[node]["state"], "interrupted")
        self.assertEqual(c.parts.items[node]["answer"], "")
        self.assertFalse(b.inputs)
        self.assertFalse(
            Composer(board).replaced_inputs(
                [snapshot_tag("ask", "decision_event", value)]
            )
        )

    async def test_first_question_needs_both_the_prompt_and_the_graph(self):
        self.fixture()
        b, c, board = self.b, self.ui.composer, self.ui.board
        b.writer = Mock()
        b.writer.is_closing.return_value = False
        for native, case in [
            (True, "no_prompt"),
            (False, "no_prompt"),
            (True, "no_request"),
            (True, "fallback"),
            (False, "no_packet"),
        ]:
            with self.subTest(native=native, case=case):
                b.native = native
                turn = f"{case}-{native}"
                prompt, answer = "Which score?", f"Unconfirmed result for {turn}"
                with patch.dict(
                    b.foreign_context,
                    {"decision_context": {}} if case == "no_packet" else {},
                ):
                    node = b.ask(
                        c.parts, 1, board.rows[1], prompt, [(2, board.rows[2])]
                    )
                msg = json.loads(b.writer.write.call_args.args[0])
                self.ack(turn, req=msg["id"])
                matched = case != "no_prompt"
                if matched:
                    self.deliver(msg["params"]["input"][0]["text"], turn=turn)
                if native and case != "no_request":
                    self.assertTrue(await self.native_request(turn))
                    if case == "fallback":
                        self.assertFalse(await self.native_request(turn, protocol=2))
                        # A later successful projection cannot undo a gap.
                        self.assertTrue(await self.native_request(turn))
                self.complete(turn, reply=answer)
                self.assertEqual(c.work, (2,))
                restored = Composer(self.another_client())
                restored.parts.refresh()
                item = restored.parts.items[node]
                self.assertEqual(item["state"], "unverified")
                self.assertEqual(item["answer"], answer if matched else "")
                self.assertEqual(item["reply_meta"], {"turn": turn} if matched else {})
                self.assertFalse(restored.parts.links[node].sources)
                self.assertIsNone(
                    reask_plan(restored.parts, restored.decision_index(), node)
                )
                self.assertNotIn(turn, restored.history(9).excerpts)
                for target in (node, 1, 2):
                    restored.use([target])
                    plan = restored.project(
                        "next",
                        128000,
                        9,
                        assistant_turns=[turn, "unclassified"],
                        complete_window=True,
                    )
                    self.assertEqual(plan["omit"], [turn] if matched else [])
                    self.assertNotIn(answer, str(plan))
                    if target == node:
                        (card,) = plan["context"]["material"]
                        self.assertEqual(card["question"], prompt)
                        self.assertEqual(card["reply_status"], "unverified")
                        self.assertFalse(card.keys() & {"reply", "reply_turn"})
                    restored.finish("next", False)

    async def test_first_question_distinguishes_mixed_and_later_changes(self):
        self.fixture()
        b, c, board = self.b, self.ui.composer, self.ui.board
        b.writer = Mock()
        b.writer.is_closing.return_value = False
        b.tool_config = {"command": "/adapter"}
        for native in (False, True):
            b.native = native
            for case in (
                "later",
                "unrelated",
                "read",
                "second_request" if native else "refused_write",
            ):
                with self.subTest(native=native, case=case):
                    turn = f"{case}-{native}"
                    node = b.ask(c.parts, 1, board.rows[1], "Which groups?")
                    msg = json.loads(b.writer.write.call_args.args[0])
                    self.ack(turn, req=msg["id"])
                    self.deliver(msg["params"]["input"][0]["text"], turn=turn)
                    if native:
                        await self.native_request(turn)
                    self.change_rule(
                        2 if case == "unrelated" else 1, f"Group by {turn}."
                    )
                    if case in ("read", "unrelated"):
                        self.assertEqual((await self.tool_call(after_id=0))["total"], 1)
                        if native:
                            await self.native_request(turn)
                    elif case == "second_request":
                        self.assertIn(
                            f"Group by {turn}.", str(await self.native_request(turn))
                        )
                    elif case == "refused_write":
                        self.assertIn(
                            "Inputs changed",
                            (await self.tool_call([dict(decision="Replace")]))["error"],
                        )
                    self.complete(turn, reply="Use groups.")
                    c.parts.refresh()
                    row = c.parts.items[node]
                    self.assertEqual(row["answer"], "Use groups.")
                    self.assertEqual(
                        row["state"],
                        "done" if case in ("later", "unrelated") else "unverified",
                    )
                    c.use([node])
                    plan = c.project("check", 128000, 8, assistant_turns=[turn])
                    card = plan["context"]["material"][0]
                    self.assertEqual(
                        card.get("reply_status"),
                        {"unrelated": None, "later": "outdated"}.get(
                            case, "unverified"
                        ),
                    )
                    self.assertEqual(turn in plan["omit"], case != "unrelated")
                    c.finish("check", False)

    async def test_first_question_checks_only_its_selected_discussion(self):
        self.fixture()
        b, c, board = self.b, self.ui.composer, self.ui.board
        b.native = True
        b.writer = Mock()
        b.writer.is_closing.return_value = False
        p = c.parts
        sources = {1: c.decision_index().answer_versions[1]}
        parent = p.add(1, board.rows[1], "Which field?", "sent", sources=sources)
        p.finish(parent, "done", "User ID", turn="parent")
        for turn in ("new-parent", "other-note"):
            node = b.ask(p, parent, board.rows[1], "Which label?")
            msg = json.loads(b.writer.write.call_args.args[0])
            self.ack(turn, req=msg["id"])
            self.deliver(msg["params"]["input"][0]["text"], turn=turn)
            other = Composer(self.another_client()).parts
            other.refresh()
            if turn == "new-parent":
                other.finish(
                    parent,
                    "done",
                    "Device ID",
                    turn="replacement",
                    previous="parent",
                    sources=sources,
                )
            else:
                other.add(1, board.rows[1], "Independent note")
            request = await self.native_request(turn)
            self.assertIn("Device ID", str(request["context"]["material"]))
            self.complete(turn, reply="Device")
            p.refresh()
            self.assertEqual(
                p.items[node]["state"], "unverified" if turn == "new-parent" else "done"
            )

    async def test_a_missed_completion_does_not_freeze_the_next_turn(self):
        self.fixture()
        b, c, board = self.b, self.ui.composer, self.ui.board
        b.native = True
        b.writer = Mock()
        b.writer.is_closing.return_value = False
        node = b.ask(c.parts, 1, board.rows[1], "Which chart?")
        req = json.loads(b.writer.write.call_args.args[0])
        self.ack("ask", req=req["id"])
        self.deliver(req["params"]["input"][0]["text"], turn="ask")
        await self.native_request("ask")
        self.event("turn/started", thread="side", turn=dict(id="other"))
        self.assertEqual((await self.tool_call())["total"], 1)
        self.event("turn/started", turn=dict(id="later"))
        plan = await self.native_request("later")
        self.assertEqual(plan["context"]["work"], ["D02"])
        self.assertNotIn("codex_explanation", str(plan))
        self.assertEqual(c.parts.items[node]["state"], "interrupted")
        self.assertIn("saved", await self.tool_call([dict(id=2, revision=1, key=True)]))
        self.complete("ask")
        self.assertEqual(c.parts.items[node]["answer"], "")
        self.assertEqual(c.turn, "later")
        self.complete("later")

    async def tool_call(self, decisions=(), *, thread=None, **extra):
        reader = asyncio.StreamReader()
        reader.feed_data(
            encode([thread or self.ui.board.thread, {"decisions": decisions, **extra}])
            + b"\n"
        )
        reader.feed_eof()
        out = Mock(drain=AsyncMock())
        await self.b.tool(reader, out)
        return json.loads(out.write.call_args.args[0])

    async def read_omitted(self, token, *, field="intent_cursor", **extra):
        return await self.tool_call(**{field: token, **extra})

    def portable_goal(self):
        self.fixture()
        self.b.writer = Mock()
        self.b.writer.is_closing.return_value = False
        self.b.tool_config = {"command": "/adapter"}
        self.event("turn/started", turn=dict(id="goal"))
        return self.ui.board, self.ui.composer

    def another_client(self):
        return Board(self.home, self.ui.board.thread)

    def change_rule(self, node, text="Treat households as separate groups."):
        rule = (
            dict(quote=text, nodes=[node]) if node else dict(quote=text, project=True)
        )
        self.another_client().record(
            dict(decisions=[], intents=[rule]), texts=(text,), turn="other"
        )

    def result_for_work(self, text):
        plan = dict(thread=self.ui.board.thread, work=["D02"])
        with patch.dict(os.environ, CODEX_HOME=str(self.home)):
            change_result(plan, select(plan)["handoff"], text)
        return dict(
            decision="Scale the chart",
            reason="Measured range",
            impact="Axis limits",
            depends_on=[2],
            uses_results=[2],
        )

    async def test_native_citation_requires_the_actual_result_page(self):
        board, c = self.portable_goal()
        self.b.native = True
        choice = self.result_for_work("測定" * 295)
        first = (await self.native_request("goal", window=8192))["context"]
        self.assertEqual(first["omitted_result_count"], 1)
        self.assertFalse(c.basis.results)
        self.assertIn("received", (await self.tool_call([choice]))["error"])
        page = await self.tool_call(
            decisions=[], decision_cursor=first["decision_cursor"]
        )
        self.assertEqual(page["agent_results"][0]["node"], "D02")
        # The next projection has a new cursor after an unrelated edit.
        # The result that Main read in this turn is still current.
        self.another_client().record(
            dict(decisions=[dict(id=1, revision=1, links=[2])])
        )
        await self.native_request("goal", window=8192, assistant_turns=[])
        self.assertEqual(
            (await self.tool_call([choice]))["saved"], [dict(id=3, revision=1)]
        )
        self.assertEqual(board.citing, {3})
        self.complete("goal")
        self.event("turn/started", turn=dict(id="next"))
        await self.native_request("next", window=8192)
        self.assertIn(
            "received",
            (await self.tool_call([dict(choice, decision="Adjust legend")]))["error"],
        )

    async def test_local_projection_and_map_lookup_cannot_authorize_citations(self):
        board, c = self.portable_goal()
        self.b.native = self.b.tracking = True
        choice = self.result_for_work("Only on D02")
        preview = c.project("goal", 128000)
        self.assertIn("Only on D02", str(preview))
        self.assertEqual((await self.tool_call(after_id=0))["total"], 2)
        branches = await self.tool_call(branch_cursor="current")
        self.assertEqual(branches["from_work"], ["D02"])
        self.assertNotIn("Only on D02", str(branches))
        self.assertIn("received", (await self.tool_call([choice]))["error"])
        self.assertEqual(board.seq, 2)
        await self.native_request("goal")
        self.result_for_work("Different result")
        self.assertIn("Inputs changed", (await self.tool_call([choice]))["error"])
        self.assertEqual(board.seq, 2)
        self.assertFalse(c.created)

    async def test_goal_branch_lookup_preserves_preview_and_work_receipts(self):
        board, c = self.portable_goal()
        preview = self.ui.project.prompt_selection()
        self.assertEqual(preview, (1,))
        sibling = dict(decision="Use a chart", reason="Why", impact="Output")
        board.record(dict(decisions=[sibling]), origins=[2])
        choice = self.result_for_work("Reviewed result")
        page = await self.tool_call(branch_cursor="current")
        self.assertEqual(page["from_work"], ["D02"])
        self.assertEqual(
            page["branches"], [dict(id="D03", revision=1, decision="Use a chart")]
        )
        self.assertNotIn("Reviewed result", str(page))
        self.assertIsNone(c.work_read)
        self.assertIn("received", (await self.tool_call([choice]))["error"])
        read = await self.tool_call(work_cursor="current")
        self.assertEqual(await self.tool_call(branch_cursor="current"), page)
        for extra in (
            dict(work_cursor=read["work_cursor"]),
            dict(decisions=[choice]),
            dict(thread=str(uuid4())),
        ):
            self.assertIn(
                "error", await self.tool_call(branch_cursor="current", **extra)
            )
        self.assertFalse(c.created)
        self.assertEqual(self.ui.project.prompt_selection(), preview)
        self.assertEqual(board.seq, 3)
        result = await self.tool_call([choice], work_cursor=read["work_cursor"])
        self.assertEqual(result["saved"], [dict(id=4, revision=1)])
        self.complete("goal")
        self.assertEqual(c.work, (4,))
        self.assertEqual(self.ui.project.prompt_selection(), preview)
        self.assertIn("error", await self.tool_call(branch_cursor="current"))

    async def test_portable_goal_citations_follow_work_lookup_and_reread(self):
        board, c = self.portable_goal()
        choice = self.result_for_work("Reviewed result")
        self.assertIn("received", (await self.tool_call([choice]))["error"])
        lookup = await self.tool_call(work_cursor="current")
        self.assertIn("Reviewed result", str(lookup))
        self.result_for_work(None)
        stale = await self.tool_call([choice], work_cursor=lookup["work_cursor"])
        self.assertIn("Inputs changed", stale["error"])
        self.assertNotIn("Reviewed result", str(stale))
        self.assertIn(
            "received",
            (await self.tool_call([choice], work_cursor=stale["work_cursor"]))["error"],
        )
        self.assertEqual(board.seq, 2)
        self.assertFalse(c.created)
        self.result_for_work("Updated result")
        lookup = await self.tool_call(work_cursor="current")
        result = await self.tool_call([choice], work_cursor=lookup["work_cursor"])
        self.assertEqual(result["saved"], [dict(id=3, revision=1)])
        self.assertEqual(
            result["decision_context"]["choices"][0]["uses_results"], ["D02"]
        )

    async def test_portable_goal_cannot_borrow_a_page_from_another_turn(self):
        board, c = self.portable_goal()
        with patch("compose.PORTABLE_WINDOW", 8192):
            choice = self.result_for_work("測定" * 295)
            lookup = await self.tool_call(work_cursor="current")
            token = lookup["decision_context"]["decision_cursor"]
            page = await self.tool_call(decision_cursor=token)
            self.assertEqual(page["agent_results"][0]["node"], "D02")
            self.assertTrue(c.work_read.basis.results)
            self.complete("goal")
            self.event("turn/started", turn=dict(id="next"))
            lookup = await self.tool_call(work_cursor="current")
            self.assertIn("error", await self.tool_call(decision_cursor=token))
            self.assertIn(
                "received",
                (await self.tool_call([choice], work_cursor=lookup["work_cursor"]))[
                    "error"
                ],
            )
            page = await self.tool_call(
                decision_cursor=lookup["decision_context"]["decision_cursor"]
            )
            self.assertEqual(page["agent_results"][0]["node"], "D02")
            saved = await self.tool_call([choice], work_cursor=lookup["work_cursor"])
            self.assertEqual(saved["saved"], [dict(id=3, revision=1)])
            self.assertEqual(board.citing, {3})

    async def test_native_batch_checks_the_locked_inputs_after_the_last_read(self):
        board, c = self.portable_goal()
        self.b.native = True
        await self.native_request("goal")
        quote = "Do not include names."
        c.user_texts.append(quote)
        new = dict(decision="Use a summary", reason="Why", impact="Report")
        edits = [dict(id=1, revision=1, key=True), new]
        write = board.write

        def race(**kwargs):
            # Change a rule after dispatch and just before BEGIN IMMEDIATE.
            self.change_rule(2)
            return write(**kwargs)

        with patch.object(board, "write", side_effect=race):
            result = await self.tool_call(edits, intents=[dict(quote=quote, nodes=[2])])
        self.assertIn("Inputs changed", result["error"])
        self.assertNotIn("decision_context", result)
        self.assertEqual(board.seq, 2)
        self.assertFalse(board.rows[1]["value"].get("key"))
        self.assertEqual(list(board.intents), [1])
        self.assertFalse(c.created)
        self.assertEqual(c.work, (2,))
        # Reading the map or preparing a projection locally is not delivery.
        self.assertEqual((await self.tool_call(after_id=0))["total"], 2)
        c.project("goal", 128000, 7)
        self.assertIn("error", await self.tool_call(edits))
        current = (await self.native_request("goal"))["context"]
        self.assertEqual(current["user_intent"][0]["nodes"], ["D02"])
        self.assertEqual((await self.tool_call([new]))["saved"][0]["id"], 3)

    async def test_portable_submission_binds_before_delivery_and_retries_with_cursor(
        self,
    ):
        self.fixture()
        self.b.writer = Mock()
        self.b.writer.is_closing.return_value = False
        self.b.tool_config = {"command": "/adapter"}
        self.submit("Draw the chart")
        self.change_rule(1)
        self.ack("main")
        self.deliver("Draw the chart")
        old = dict(decision="Plot each example", reason="Why", impact="Axes")
        rejected = await self.tool_call([old])
        self.assertIn("Inputs changed", rejected["error"])
        self.assertEqual(rejected["decision_context"]["work"], ["D01"])
        self.assertIn("error", await self.tool_call([old]))
        self.assertEqual(len(self.ui.board.rows), 2)
        fresh = dict(old, decision="Plot each group", depends_on=[1])
        accepted = await self.tool_call([fresh], work_cursor=rejected["work_cursor"])
        self.assertEqual(accepted["decision_context"]["work"], ["D03"])
        self.complete()
        self.assertEqual(Composer(self.ui.board).work, (3,))

    async def test_portable_own_edit_cannot_adopt_an_intervening_commit(self):
        self.fixture()
        self.b.writer = Mock()
        self.b.writer.is_closing.return_value = False
        self.b.tool_config = {"command": "/adapter"}
        self.submit("Draw the chart")
        self.ack("main")
        self.deliver("Draw the chart")
        board = self.ui.board
        edit = dict(
            id=1, revision=1, decision="Group all labels", reason="Why", impact="Table"
        )
        self.assertEqual(
            await self.tool_call([edit]), dict(saved=[dict(id=1, revision=2)])
        )
        load = board.load
        reads = 0

        def race(db):
            nonlocal reads
            reads += 1
            if reads == 2:
                # After our own commit, before observing the resulting board.
                self.change_rule(1)
            load(db)

        with patch.object(board, "load", side_effect=race):
            result = await self.tool_call(
                [dict(edit, revision=2, decision="Show each label")]
            )
        self.assertEqual(result, dict(saved=[dict(id=1, revision=3)]))
        self.assertEqual(reads, 2)
        plot = dict(decision="Chart each label", reason="Why", impact="Table")
        conflict = await self.tool_call([plot])
        self.assertIn("Inputs changed", conflict["error"])
        self.assertEqual(
            conflict["decision_context"]["user_intent"][0]["nodes"], ["D01"]
        )
        self.assertEqual(len(board.rows), 2)

    async def test_work_conflict_never_replays_a_batch_without_a_new_cursor(self):
        board, c = self.portable_goal()
        read = await self.tool_call(work_cursor="current")
        self.change_rule(2)
        edit = dict(decision="Chart each label", reason="Why", impact="Table")
        conflict = await self.tool_call([edit], work_cursor=read["work_cursor"])
        self.assertNotEqual(read["work_cursor"], conflict["work_cursor"])
        for extra in ({}, dict(work_cursor=read["work_cursor"])):
            self.assertIn("error", await self.tool_call([edit], **extra))
        self.assertEqual(len(board.rows), 2)
        self.assertEqual(c.work, (2,))
        accepted = await self.tool_call(
            [dict(edit, decision="Chart each group")],
            work_cursor=conflict["work_cursor"],
        )
        self.assertEqual(accepted["saved"], [dict(id=3, revision=1)])

    async def test_portable_discussion_own_edits_preserve_the_explanation_check(self):
        self.fixture()
        b, c, board = self.b, self.ui.composer, self.ui.board
        b.writer = Mock()
        b.writer.is_closing.return_value = False
        b.tool_config = {"command": "/adapter"}
        sources = {1: c.decision_index().answer_versions[1]}
        node = c.parts.add(1, board.rows[1], "Why?", "running", sources=sources)
        c.parts.finish(node, "done", "For consistency.")
        c.use([node])
        self.ui.project.act("cancel_preview")
        self.submit("Update the rationale and prepare a chart.")
        self.ack("main")
        self.deliver("Update the rationale and prepare a chart.")
        self.assertEqual(c.focus, (node,))
        self.assertEqual(c.basis.paths, sources)
        update = dict(
            id=1,
            revision=1,
            decision="Keep all original labels",
            reason="Longitudinal study",
            impact="Effect",
        )
        self.assertIn("saved", await self.tool_call([update]))
        # A change by Main can be acknowledged, even after an unrelated
        # commit. A later edit by another client still needs fresh context.
        self.change_rule(2)
        self.assertIn(
            "saved", await self.tool_call([dict(update, revision=2, reason="Audit")])
        )
        self.another_client().record(
            dict(decisions=[dict(update, revision=3, reason="Pre-registration")])
        )
        chart = dict(decision="Plot all labels", reason="Compare", impact="Chart")
        self.assertIn("Inputs changed", (await self.tool_call([chart]))["error"])
        self.assertEqual(len(board.rows), 2)
        self.complete()

    async def test_portable_question_reloads_only_its_own_inputs(self):
        self.fixture()
        b, c, board = self.b, self.ui.composer, self.ui.board
        b.writer = Mock()
        b.writer.is_closing.return_value = False
        b.tool_config = {"command": "/adapter"}
        self.change_rule(2, "Private report rule.")
        b.ask(c.parts, 1, board.rows[1], "Which format?")
        message = json.loads(b.writer.write.call_args.args[0])
        self.ack("ask", req=message["id"])
        self.deliver(message["params"]["input"][0]["text"], turn="ask")
        self.change_rule(1)
        edit = dict(decision="One row per class", reason="Why", impact="Table")
        conflict = await self.tool_call([edit])
        self.assertIn("Inputs changed", conflict["error"])
        self.assertNotIn("work_cursor", conflict)
        self.assertEqual(conflict["decision_context"]["work"], ["D01"])
        self.assertIn("codex_explanation", conflict["decision_context"]["choices"][0])
        self.assertNotIn("Private report rule.", str(conflict))
        self.assertEqual(c.work, (2,))
        self.assertIn("error", await self.tool_call(work_cursor="current"))
        self.assertFalse(c.created)

    async def test_question_only_reads_its_owners_until_a_steer_arrives(self):
        self.fixture()
        b, c, board = self.b, self.ui.composer, self.ui.board
        b.writer = Mock()
        b.writer.is_closing.return_value = False
        b.tool_config = {"command": "/adapter"}
        self.change_rule(2, "Use different colors in the separate report.")
        board.record(dict(decisions=[dict(id=1, revision=1, links=[2])]))
        add = dict(decision="Create a table", reason="Density", impact="Layout")
        for native in (False, True):
            b.native = native
            seq = board.seq
            question = b.ask(c.parts, 1, board.rows[1], "What if we drop a label?")
            message = json.loads(b.writer.write.call_args.args[0])
            self.assertIn("error", await self.tool_call([add]))
            self.ack("ask", req=message["id"])
            self.deliver(message["params"]["input"][0]["text"], turn="ask")
            if native:
                await self.native_request("ask")
            self.assertEqual((await self.tool_call())["total"], 1)
            (info,) = (await self.tool_call(after_id=0))["records"]
            self.assertEqual(info["id"], 1)
            self.assertNotIn("links", info)
            self.assertEqual((await self.tool_call(after_id=1))["records"], [])
            self.assertIn("error", await self.tool_call(after_id=True))
            for attempt in (
                dict(decisions=[add]),
                dict(decisions=[dict(id=1, revision=2, key=True)]),
                dict(decisions=[dict(id=2, revision=1, review="keep")]),
                dict(intents=[dict(quote="drop a label", project=True)]),
                dict(after_intent_id=0),
                dict(work_cursor="current"),
                dict(branch_cursor="current"),
                dict(review_cursor="current"),
                dict(review_id=1),
                dict(decision_cursor="unknown", intents=[{"id": 1}]),
                dict(record_cursor="unknown"),
                dict(workspace_repair=dict(id=1, revision=2)),
            ):
                result = await self.tool_call(**attempt)
                self.assertIn("read-only", result["error"])
                self.assertNotIn("different colors", str(result))
            self.assertEqual((board.seq, c.work), (seq, (2,)))
            self.ui.project.select(2)
            self.submit("Switch to the report", req=12, steering="ask")
            self.ack("ask", req=12, steering=True)
            self.assertIn("read-only", (await self.tool_call([add]))["error"])
            self.deliver("Switch to the report", turn="ask")
            self.assertEqual(c.parts.items[question]["state"], "interrupted")
            self.assertEqual(c.focus, (2,))
            self.assertEqual((await self.tool_call(after_id=0))["total"], 2)
            self.complete("ask")

    async def test_unscoped_steer_continues_question_on_its_temporary_path(self):
        self.fixture()
        b, c, board = self.b, self.ui.composer, self.ui.board
        b.native = True
        b.writer = Mock()
        b.writer.is_closing.return_value = False
        node = b.ask(c.parts, 1, board.rows[1], "Which labels?")
        message = json.loads(b.writer.write.call_args.args[0])
        self.ack("ask", req=message["id"])
        self.deliver(message["params"]["input"][0]["text"], turn="ask")
        first = await self.native_request("ask")
        self.assertIn("codex_explanation", first["context"]["choices"][0])
        with patch.object(self.ui.project, "prompt_selection", return_value=None):
            self.submit("Now build it.", req=12, steering="ask")
        self.assertIsNone(b.inputs[12].path)
        self.ack("ask", req=12, steering=True)
        self.deliver("Now build it.", turn="ask")
        current = await self.native_request("ask")
        self.assertEqual(current["context"]["work"], ["D01"])
        self.assertNotIn("codex_explanation", str(current))
        add = dict(decision="Create a table", reason="Density", impact="Layout")
        self.assertIn("saved", await self.tool_call([add]))
        self.complete("ask")
        self.assertEqual(c.parts.items[node]["state"], "interrupted")
        self.assertEqual(board.rows[3]["derived_from"], [1])
        self.assertEqual(c.work, (2,))

    async def test_competing_move_does_not_retarget_a_conflict(self):
        board, c = self.portable_goal()
        read = await self.tool_call(work_cursor="current")
        self.change_rule(1, "Private report rule.")
        self.change_rule(2)
        Composer(self.another_client()).use([1])
        edit = dict(decision="One row per class", reason="Why", impact="Table")
        result = await self.tool_call([edit], work_cursor=read["work_cursor"])
        self.assertIn("changed", result["error"])
        self.assertNotIn("decision_context", result)
        self.assertNotIn("Private report rule.", str(result))
        self.assertFalse(c.created)
        self.assertEqual(Composer(board).work, (1,))

    async def test_link_only_write_cannot_bless_new_evidence(self):
        self.fixture()
        self.submit("Draw the chart")
        self.ack("main")
        self.deliver("Draw the chart")
        board, c = self.ui.board, self.ui.composer
        self.change_rule(1)
        add = dict(id=2, revision=1, links=[1])
        plot = dict(decision="Chart each label", reason="Why", impact="Report")
        self.assertIn("error", await self.tool_call([add, plot]))
        self.assertEqual(board.rows[2]["revision"], 1)
        self.assertIn("saved", await self.tool_call([add]))
        self.assertEqual(board.rows[2]["value"]["links"], [1])
        self.assertIn("Inputs changed", (await self.tool_call([plot]))["error"])
        self.assertFalse(c.created)
        self.assertEqual(len(board.rows), 2)

    async def test_work_lookup_allows_links_and_changes_on_an_independent_branch(self):
        board, c = self.portable_goal()
        read = await self.tool_call(work_cursor="current")
        self.another_client().record(
            dict(decisions=[dict(id=2, revision=1, links=[1])])
        )
        self.change_rule(1)
        new = dict(
            decision="Tag every fold", reason="Why", impact="Table", depends_on=[2]
        )
        accepted = await self.tool_call([new], work_cursor=read["work_cursor"])
        self.assertEqual(accepted["decision_context"]["work"], ["D03"])
        self.assertNotIn("user_intent", accepted["decision_context"])
        self.assertEqual(board.rows[2]["value"]["links"], [1])
        self.assertEqual(c.work, (2,))
        self.assertEqual(self.ui.project.prompt_selection(), (1,))

    async def start_empty_chat(self, *, native=False, full=False):
        self.open()
        self.b.native = native
        self.b.writer = Mock()
        self.b.writer.is_closing.return_value = False
        self.b.tool_config = {"command": "/adapter"}
        if full:
            self.ui.composer.use([])
        prompt = "Set up validation. Keep all labels."
        self.submit(prompt)
        self.ack("main")
        self.deliver(prompt)
        if native:
            self.assertFalse((await self.native_request("main")).get("context"))
        return self.ui.composer

    async def first_turn_conflict(self, *, native):
        c = await self.start_empty_chat(native=native)
        first = dict(decision="Group by person", reason="Why", impact="New folds")
        second = dict(first, decision="Summarize each fold", depends_on=[1])
        result = await self.tool_call(
            [first, second], intents=[dict(quote="Keep all labels.", nodes=[1])]
        )
        self.assertNotIn("work_cursor", result)
        if native:
            self.assertNotIn("decision_context", result)
            packet = (await self.native_request("main"))["context"]
        else:
            packet = result["decision_context"]
        self.assertEqual(packet["work"], ["D02"])
        self.assertEqual(packet["dependency_groups"], [["D01"], ["D02"]])
        self.assertEqual(packet["user_intent"][0]["quote"], "Keep all labels.")
        self.assertEqual(c.context_nodes, (2,))
        self.assertFalse(Composer(c.board).work)

        self.change_rule(1)
        report = dict(first, decision="Report the mean", depends_on=[2])
        stale = await self.tool_call([report, dict(first, decision="Add a chart")])
        self.assertIn("Inputs changed", stale["error"])
        self.assertEqual(len(c.board.rows), 2)
        if native:
            current = (await self.native_request("main"))["context"]
            retry = {}
        else:
            current = stale["decision_context"]
            self.assertIn("error", await self.tool_call([report]))
            retry = dict(work_cursor=stale["work_cursor"])
        self.assertEqual(len(current["user_intent"]), 2)
        self.assertIn("saved", await self.tool_call([report], **retry))
        self.assertNotIn("derived_from", c.board.rows[3])
        self.assertFalse(Composer(c.board).work)
        self.complete()
        self.assertEqual(Composer(c.board).work, (3,))

    async def test_native_first_request_protects_its_new_prerequisites(self):
        await self.first_turn_conflict(native=True)

    async def test_portable_first_receipt_protects_its_new_prerequisites(self):
        await self.first_turn_conflict(native=False)

    async def test_first_receipt_yields_to_full_conversation_in_another_client(self):
        c = await self.start_empty_chat()
        first = dict(decision="Group by person", reason="Why", impact="New folds")
        await self.tool_call([first])
        key = (await self.tool_call(work_cursor="current"))["work_cursor"]
        Composer(self.another_client()).use([])
        new = dict(first, decision="Publish a report", depends_on=[1])
        self.assertIn("error", await self.tool_call([new], work_cursor=key))
        self.assertIn("error", await self.tool_call(work_cursor="current"))
        self.complete()
        self.assertTrue(Composer(c.board).full)
        self.assertEqual(len(c.board.rows), 1)

    async def test_first_turn_keeps_parallel_tips_until_interrupted(self):
        c = await self.start_empty_chat(native=True)
        first = dict(decision="Group by person", reason="Why", impact="New folds")
        await self.tool_call([first, dict(first, decision="Check labels")])
        await self.native_request("main")
        self.assertEqual(c.context_nodes, (1, 2))
        await self.tool_call([dict(first, decision="Check folds", depends_on=[1])])
        packet = (await self.native_request("main"))["context"]
        self.assertEqual(packet["work"], ["D02", "D03"])
        self.assertFalse(Composer(c.board).work)
        self.complete(status="interrupted")
        self.assertFalse(Composer(c.board).work)
        self.assertFalse(c.history(8).replies)

    async def test_full_conversation_stays_unscoped_on_a_fresh_map(self):
        c = await self.start_empty_chat(full=True)
        first = dict(decision="Group by person", reason="Why", impact="New folds")
        result = await self.tool_call([first])
        self.assertNotIn("decision_context", result)
        self.assertIn("error", await self.tool_call(work_cursor="current"))
        self.assertFalse((await self.native_request("main")).get("context"))
        self.complete()
        self.assertTrue(Composer(c.board).full)

    async def test_native_next_request_uses_new_work_even_before_follow(self):
        board, c = self.portable_goal()
        self.b.native = True
        await self.native_request("goal")
        new = dict(
            decision="Separate report", reason="Why", impact="Table", depends_on=[1]
        )
        self.assertIn("saved", await self.tool_call([new]))
        self.assertEqual(
            (await self.native_request("goal"))["context"]["work"], ["D03"]
        )
        self.assertEqual(c.work, (2,))
        self.change_rule(2)
        next_step = dict(new, decision="Add a glossary", depends_on=[3])
        self.assertIn("saved", await self.tool_call([next_step]))
        self.change_rule(1)
        last = dict(new, decision="Plot the counts", depends_on=[3])
        self.assertIn("Inputs changed", (await self.tool_call([last]))["error"])
        self.assertEqual(len(board.rows), 4)

    async def test_discussion_protects_answer_sources_without_selecting_them(self):
        self.fixture()
        self.b.native = True
        c, b = self.ui.composer, self.ui.board
        sources = c.decision_index().path_versions
        ask = c.parts.add(1, b.rows[1], "Score?", "running", sources=sources)
        c.parts.finish(ask, "done", "93.79%")
        note = c.parts.add(ask, b.rows[1], "Plot this")
        c.use([note])
        self.event("turn/started", turn=dict(id="chart"))
        packet = (await self.native_request("chart"))["context"]
        self.assertEqual([r["id"] for r in packet["choices"]], ["D01"])
        self.assertIn("93.79%", str(packet))
        self.change_rule(2)
        new = dict(decision="Start at 93%", reason="Why", impact="Axes")
        self.assertIn("Inputs changed", (await self.tool_call([new]))["error"])
        self.assertNotIn("93.79%", str(await self.native_request("chart")))

    async def test_joint_history_requires_the_extra_version_only_while_present(self):
        self.fixture()
        self.b.native = True
        c = self.ui.composer
        c.use([1, 2])
        c.project("joint", 128000)
        c.reply = "Joint analysis"
        c.finish("joint", True)
        c.use([2])
        self.event("turn/started", turn=dict(id="single"))
        read = await self.native_request("single", assistant_turns=["joint"])
        self.assertFalse(read["omit"])
        self.assertEqual([r["id"] for r in read["context"]["choices"]], ["D02"])
        self.change_rule(1)
        new = dict(decision="Publish the analysis", reason="Why", impact="Report")
        self.assertIn("Inputs changed", (await self.tool_call([new]))["error"])
        read = await self.native_request("single", assistant_turns=["joint"])
        self.assertEqual(read["omit"], ["joint"])
        self.change_rule(1, "Verify the spelling.")
        self.assertIn("saved", await self.tool_call([new]))

    async def test_recalled_branch_reply_checks_the_starting_rule_on_write(self):
        self.fixture()
        self.b.native = True
        self.event("turn/started", turn=dict(id="branch"))
        await self.native_request("branch")
        new = dict(decision="Preview the labels", reason="Why", impact="Display")
        self.assertIn("saved", await self.tool_call([new]))
        branch = await self.native_request("branch")
        self.assertEqual(branch["context"]["work"], ["D03"])
        self.complete("branch", reply="Show the first ten labels.")

        self.event("turn/started", turn=dict(id="next"))
        read = await self.native_request("next", epoch=8, assistant_turns=[])
        self.assertEqual(read["reply_nodes"], {"branch": ["D03"]})
        self.assertNotIn("D02", str(read["context"]))
        self.change_rule(2)
        update = dict(new, decision="Save the label preview", depends_on=[3])
        self.assertIn("Inputs changed", (await self.tool_call([update]))["error"])
        self.assertNotIn(4, self.ui.board.rows)
        fresh = await self.native_request("next", epoch=8, assistant_turns=[])
        self.assertFalse(fresh["recalled"])
        self.assertIn("saved", await self.tool_call([update]))

    async def test_project_only_context_checks_project_rules(self):
        self.open()
        self.b.native = True
        self.change_rule(None)
        self.event("turn/started", turn=dict(id="first"))
        read = await self.native_request("first")
        self.assertTrue(read["context"]["user_intent"][0]["project"])
        self.change_rule(None, "Do not identify the participants.")
        new = dict(decision="Publish the analysis", reason="Why", impact="Report")
        self.assertIn("Inputs changed", (await self.tool_call([new]))["error"])
        self.assertFalse(self.ui.board.rows)

    async def test_portable_goal_restores_only_a_quote_read_from_its_work(self):
        board, c = self.portable_goal()
        quote = "Weight all folds equally."
        board.record(
            dict(
                decisions=[
                    dict(
                        decision="Combine fold results",
                        reason="Why",
                        impact="Effect",
                        depends_on=[2],
                    )
                ],
                intents=[dict(quote=quote, nodes=[3])],
            ),
            turn="seed",
            texts=(quote,),
        )
        board.record(
            dict(
                decisions=[
                    dict(
                        id=2,
                        revision=1,
                        decision="Hold out whole households",
                        reason="Why",
                        impact="Effect",
                    )
                ]
            ),
            turn="split",
        )
        board.record(
            dict(decisions=[dict(id=3, revision=2, review="retire")]), turn="drop"
        )
        first = await self.tool_call(work_cursor="current")
        data = first["decision_context"]
        self.assertEqual(data["work"], ["D02"])
        self.assertEqual(data["recoverable_count"], 1)
        self.assertNotIn(quote, str(data))
        self.assertFalse(c.received_prompt or c.portable)
        read = dict(recovery_cursor=data["recovery_cursor"])
        page = await self.tool_call(**read)
        self.assertEqual(
            page["recoverable"],
            [dict(id=1, revision=1, previous_quote=quote, candidates=[2])],
        )
        move = dict(
            restore_cursor=page["restore_cursor"],
            intents=[dict(id=1, revision=1, nodes=[2])],
        )
        self.assertIn("error", await self.tool_call(**move))
        self.assertIn("error", await self.tool_call(work_cursor="invalid", **move))
        self.assertFalse(board.intents)
        self.assertEqual(first, await self.tool_call(work_cursor="current"))
        result = await self.tool_call(work_cursor=first["work_cursor"], **move)
        self.assertEqual(result["saved_intents"], [dict(id=1, revision=2)])
        self.assertNotEqual(result["work_cursor"], first["work_cursor"])
        current = result["decision_context"]
        self.assertEqual(
            current["user_intent"],
            [dict(id="I01", revision=2, quote=quote, nodes=["D02"])],
        )
        self.assertNotIn("recovery_cursor", current)
        self.assertEqual(current["choices"], data["choices"])
        self.assertIn("error", await self.tool_call(**read))
        self.assertIn(
            "error", await self.tool_call(work_cursor=result["work_cursor"], **move)
        )
        self.assertEqual(self.ui.project.prompt_selection(), (1,))
        self.complete("goal")
        self.assertEqual(Composer(board).work, (2,))

    async def test_work_read_is_bounded_and_never_consumes_the_preview(self):
        board, c = self.portable_goal()
        quotes = [f"Rule {n} " + "abc" * 70 for n in range(8)]
        board.record(
            dict(decisions=[], intents=[dict(quote=q, nodes=[2]) for q in quotes]),
            texts=tuple(quotes),
            turn="earlier",
        )
        first = await self.tool_call(work_cursor="current")
        data = first["decision_context"]
        self.assertEqual(data["work"], ["D02"])
        self.assertLess(len(encode(data)), 2700)
        self.assertNotIn("Keep all original labels", str(data))
        self.assertEqual(first, await self.tool_call(work_cursor="current"))
        page = await self.read_omitted(data["intent_cursor"])
        self.assertEqual(
            {r["quote"] for r in data["user_intent"] + page["intents"]}, set(quotes)
        )
        self.assertFalse(c.portable)
        self.assertEqual(self.ui.project.prompt_selection(), (1,))
        self.assertFalse(c.user_texts)
        choice = dict(decision="Preserve class order", reason="Why", impact="Effect")
        await self.tool_call([choice])
        self.assertNotIn("derived_from", board.rows[3])
        self.assertIn("error", await self.read_omitted(data["intent_cursor"]))
        self.complete("goal")
        self.assertEqual(Composer(board).work, (2,))
        self.assertFalse(Composer(board).history(0).replies)
        self.assertEqual(self.ui.project.prompt_selection(), (1,))

    async def test_work_cursor_is_only_valid_for_its_own_write_snapshot(self):
        board, c = self.portable_goal()
        new = dict(
            decision="Keep class order", reason="Why", impact="Effect", depends_on=[2]
        )
        key = (await self.tool_call(work_cursor="current"))["work_cursor"]
        for args in (
            dict(work_cursor="current", decisions=[new]),
            dict(work_cursor="current", after_id=0),
            dict(work_cursor="current", review_cursor="unknown"),
            dict(work_cursor="current", intents=[]),
            dict(work_cursor=key),
            dict(work_cursor=key, decisions=[new], after_id=0),
            dict(work_cursor=key, decisions=[new], intent_cursor="bad"),
            dict(
                work_cursor=key,
                decisions=[new],
                intents=[dict(project=True, quote="Unseen user message")],
            ),
            dict(work_cursor=False, decisions=[new]),
            dict(work_cursor="old", decisions=[new]),
        ):
            self.assertIn("error", await self.tool_call(**args), args)
        self.assertEqual(len(board.rows), 2)
        first = await self.tool_call([new], work_cursor=key)
        self.assertEqual(first["saved"], [dict(id=3, revision=1)])
        self.assertEqual(first["decision_context"]["work"], ["D03"])
        self.assertEqual(c.work_read.nodes, (2,))
        self.assertNotEqual(key, first["work_cursor"])
        self.assertEqual(board.rows[3]["derived_from"], [2])
        self.assertIn("error", await self.tool_call([new], work_cursor=key))
        self.assertEqual(c.work, (2,))
        self.complete("goal")
        self.assertEqual(Composer(board).work, (3,))
        self.assertFalse(Composer(board).history(0).replies)
        self.event("turn/started", turn=dict(id="next"))
        self.assertIn(
            "error", await self.tool_call([new], work_cursor=first["work_cursor"])
        )
        self.assertEqual(
            (await self.tool_call(work_cursor="current"))["decision_context"]["work"],
            ["D03"],
        )
        self.assertEqual(len(board.rows), 3)

    async def test_unmatched_input_ends_a_portable_lookup(self):
        board, c = self.portable_goal()
        work = (await self.tool_call(work_cursor="current"))["work_cursor"]
        self.deliver("Input from a second client", turn="goal")
        self.assertIsNone(c.work_read)
        new = dict(decision="Keep order", reason="Why", impact="Effect")
        self.assertIn("error", await self.tool_call([new], work_cursor=work))
        self.assertEqual(len(board.rows), 2)

    async def test_portable_work_write_checks_competing_clients(self):
        board, c = self.portable_goal()
        other = Board(self.home, board.thread)
        new = dict(decision="Preserve class order", reason="Why", impact="Effect")
        key = (await self.tool_call(work_cursor="current"))["work_cursor"]
        other.record(dict(decisions=[dict(id=2, revision=1, key=True)]))
        self.assertIn("error", await self.tool_call([new], work_cursor=key))
        self.assertEqual(len(board.rows), 2)
        second = await self.tool_call(work_cursor="current")
        self.assertNotEqual(key, second["work_cursor"])
        self.assertTrue(second["decision_context"]["choices"][0]["key"])
        Composer(other).use([1])
        self.assertIn(
            "error", await self.tool_call([new], work_cursor=second["work_cursor"])
        )
        self.assertIn("error", await self.tool_call(work_cursor="current"))
        self.assertEqual(len(board.rows), 2)
        self.complete("goal")
        self.assertEqual(Composer(board).work, (1,))

    async def test_selection_change_and_special_turns_invalidate_work_reads(self):
        board, c = self.portable_goal()
        read = dict(work_cursor="current")
        key = (await self.tool_call(**read))["work_cursor"]
        c.use([1])
        self.assertIn("error", await self.tool_call(**read))
        new = dict(decision="Preserve class order", reason="Why", impact="Effect")
        self.assertIn("error", await self.tool_call([new], work_cursor=key))
        self.complete("goal")
        self.event("turn/started", turn=dict(id="ask"))
        c.start("ask", (2,))
        self.assertIn("error", await self.tool_call(**read))
        self.complete("ask")
        c.use([])
        self.event("turn/started", turn=dict(id="full"))
        self.assertIn("error", await self.tool_call(**read))
        self.complete("full")
        c.use([1])
        self.event("turn/started", turn=dict(id="new"))
        self.b.foreign_context = {"decision_context": {}}
        self.assertIn("error", await self.tool_call(**read))
        self.b.foreign_context = {}
        self.b.native = True
        self.b.tracking = True
        self.assertIn("error", await self.tool_call(**read))
        self.b.native = False
        key = (await self.tool_call(**read))["work_cursor"]
        self.ui.command("off")
        self.assertIn("error", await self.tool_call([new], work_cursor=key))
        self.assertEqual(len(board.rows), 2)

    async def test_work_write_survives_a_refresh_failure_and_interruption(self):
        board, c = self.portable_goal()
        key = (await self.tool_call(work_cursor="current"))["work_cursor"]
        new = dict(decision="Preserve class order", reason="Why", impact="Effect")
        with patch.object(c, "read_work", side_effect=ValueError("Selection moved")):
            result = await self.tool_call([new], work_cursor=key)
        self.assertEqual(
            result, dict(saved=[dict(id=3, revision=1)], work_notice="Selection moved")
        )
        self.assertIn("error", await self.tool_call([new], work_cursor=key))
        self.complete("goal", status="interrupted")
        self.assertEqual(Composer(board).work, (2,))
        self.assertEqual(board.rows[3]["derived_from"], [2])
        self.assertFalse(Composer(board).history(0).replies)

    async def test_portable_goal_can_record_without_a_selection_after_resume(self):
        self.fixture()
        b, c, board = self.b, self.ui.composer, self.ui.board
        b.writer = Mock()
        b.writer.is_closing.return_value = False
        b.tool_config = {"command": "/adapter"}
        self.assertFalse(b.tracking)
        self.assertIn("error", await self.tool_call())
        self.event("turn/started", turn=dict(id="goal"))
        self.assertIn("error", await self.tool_call(thread=str(uuid4())))
        self.assertEqual((await self.tool_call())["total"], 2)
        self.assertFalse(c.portable)
        self.assertEqual(c.focus, (2,))
        new = dict(
            decision="Preserve class order",
            reason="Consistency",
            impact="Reports",
            depends_on=[1],
        )
        self.assertEqual(
            (await self.tool_call([new]))["saved"], [dict(id=3, revision=1)]
        )
        self.assertNotIn("derived_from", board.rows[3])
        self.assertEqual(board.rows[3]["value"]["depends_on"], [1])
        self.assertIn(
            "error",
            await self.tool_call(
                intents=[dict(project=True, quote="Keep all original labels")]
            ),
        )
        self.complete("goal")
        self.assertIn("error", await self.tool_call())
        reopened = Composer(board)
        self.assertEqual(reopened.work, (2,))
        self.assertFalse(reopened.history(0).replies)
        self.assertEqual(self.ui.project.prompt_selection(), (1,))
        self.submit("Now use the preview")
        self.ack("main")
        self.deliver("Now use the preview")
        self.assertIsNotNone(c.portable)
        self.assertEqual(c.focus, (1,))
        await self.tool_call([dict(new, decision="Use a stable index")])
        self.assertEqual(board.rows[4]["derived_from"], [1])
        self.complete()
        self.assertEqual(Composer(board).work, (4,))

    def empty_goal(self, *, native=False):
        self.open()
        b, board = self.b, self.ui.board
        b.native = native
        b.writer = Mock()
        b.writer.is_closing.return_value = False
        b.tool_config = {"command": "/adapter"}
        self.event("turn/started", turn=dict(id="goal"))
        return board

    async def test_native_goal_first_choice_reaches_the_same_turn(self):
        board = self.empty_goal(native=True)
        self.assertFalse((await self.native_request("goal")).get("context"))
        first = dict(decision="Group by person", reason="Why", impact="New folds")
        self.change_rule(None, "Include every participant.")
        stale = await self.tool_call([first])
        self.assertIn("Inputs changed", stale["error"])
        self.assertFalse(board.rows)
        packet = (await self.native_request("goal"))["context"]
        self.assertEqual(
            packet["user_intent"][0]["quote"], "Include every participant."
        )
        self.assertIn("saved", await self.tool_call([first]))
        packet = (await self.native_request("goal"))["context"]
        self.assertEqual(packet["work"], ["D01"])
        self.assertFalse(Composer(board).work)
        self.assertFalse(self.ui.composer.received_prompt)
        self.complete("goal", status="interrupted")
        self.assertFalse(Composer(board).work)
        self.assertFalse(Composer(board).history(7).replies)

    async def test_portable_goal_reads_empty_work_then_follows_only_on_success(self):
        board = self.empty_goal()
        self.change_rule(None, "Keep all labels.")
        read = await self.tool_call(work_cursor="current")
        self.assertEqual(read["decision_context"]["work"], [])
        self.assertEqual(
            read["decision_context"]["user_intent"][0]["quote"], "Keep all labels."
        )
        self.assertEqual(read, await self.tool_call(work_cursor="current"))
        first = dict(decision="Group by person", reason="Why", impact="New folds")
        self.change_rule(None, "Never mix sites.")
        stale = await self.tool_call([first], work_cursor=read["work_cursor"])
        self.assertIn("Inputs changed", stale["error"])
        self.assertFalse(board.rows)
        self.assertEqual(len(stale["decision_context"]["user_intent"]), 2)
        result = await self.tool_call([first], work_cursor=stale["work_cursor"])
        self.assertEqual(result["decision_context"]["work"], ["D01"])
        self.assertNotIn("derived_from", board.rows[1])
        second = dict(first, decision="Summarize each fold", depends_on=[1])
        self.assertIn(
            "error", await self.tool_call([second], work_cursor=stale["work_cursor"])
        )
        updated = await self.tool_call([second], work_cursor=result["work_cursor"])
        self.assertEqual(updated["decision_context"]["work"], ["D02"])
        self.assertEqual(
            updated["decision_context"]["dependency_groups"], [["D01"], ["D02"]]
        )
        self.assertFalse(Composer(board).work)
        self.assertTrue(board.organize)
        self.assertFalse(self.ui.composer.received_prompt)
        self.complete("goal")
        self.assertEqual(Composer(board).work, (2,))
        self.assertIn("error", await self.tool_call(work_cursor="current"))

    async def test_empty_work_receipt_cannot_claim_another_clients_first_card(self):
        board = self.empty_goal()
        first = dict(decision="Group by person", reason="Why", impact="New folds")
        read = await self.tool_call(work_cursor="current")
        self.assertEqual(read["decision_context"], {"work": []})
        self.another_client().record(dict(decisions=[first]))
        result = await self.tool_call(
            [dict(first, decision="Keep order")], work_cursor=read["work_cursor"]
        )
        self.assertIn("Working selection changed", result["error"])
        self.assertIn("error", await self.tool_call(work_cursor="current"))
        self.complete("goal")
        self.assertFalse(Composer(board).work)
        self.assertEqual(len(board.rows), 1)

    async def test_empty_work_receipt_respects_full_chat_in_another_client(self):
        board = self.empty_goal()
        read = await self.tool_call(work_cursor="current")
        Composer(self.another_client()).use([])
        first = dict(decision="Group by person", reason="Why", impact="New folds")
        self.assertIn(
            "error", await self.tool_call([first], work_cursor=read["work_cursor"])
        )
        self.assertIn("error", await self.tool_call(work_cursor="current"))
        self.complete("goal")
        self.assertTrue(Composer(board).full)
        self.assertFalse(board.rows)

    async def test_empty_automatic_map_does_not_start_following_or_grant_history(self):
        board = self.empty_goal()
        b = self.b
        first = dict(
            decision="Split by participant", reason="Leakage", impact="New folds"
        )
        self.assertIn(
            "error",
            await self.tool_call(
                intents=[dict(quote="Historical text", source="history", project=True)]
            ),
        )
        b.writer.write.assert_not_called()
        await self.tool_call(work_cursor="current")
        self.assertIn("saved", await self.tool_call([first]))
        self.assertIn("error", await self.tool_call(work_cursor="current"))
        self.complete("goal")
        self.assertFalse(Composer(board).work)
        self.assertTrue(board.organize)
        self.event("turn/started", turn=dict(id="later"))
        b.native = True
        self.assertIn("error", await self.tool_call())
        b.native = False
        b.foreign_context = {"codex_decisions": {"kind": "untrusted"}}
        self.assertIn("error", await self.tool_call())
        b.foreign_context = {}
        b.writer = None
        self.assertIn("error", await self.tool_call())
        b.writer = Mock()
        self.ui.command("off")
        self.assertIn("error", await self.tool_call())

    async def test_first_long_prompt_can_follow_without_quote_evidence(self):
        self.open()
        text = "A" * 65537
        self.submit(text)
        self.ack("main")
        self.deliver(text)
        self.assertFalse(self.ui.composer.user_texts)
        first = dict(decision="Group by region", reason="Coverage", impact="New totals")
        self.assertIn("saved", await self.tool_call([first]))
        self.complete()
        self.assertEqual(self.ui.composer.work, (1,))
        self.assertFalse(self.ui.composer.received_prompt)

    def seed_rules(self):
        self.fixture()
        for n in (1, 2):
            texts = tuple(f"Card {n} item {i}. " + "字" * 125 for i in range(5))
            self.ui.board.record(
                dict(decisions=[], intents=[dict(quote=s, nodes=[n]) for s in texts]),
                texts=texts,
                turn="setup",
            )

    async def test_page_changes_on_delivery_not_on_preview_or_acknowledgement(self):
        self.seed_rules()

        def token(raw):
            data = json.loads(raw)["params"]["additionalContext"]["decision_context"]
            return json.loads(data["value"])["intent_cursor"]

        one = token(self.submit("First report"))
        self.ack("main")
        self.assertIn("error", await self.read_omitted(one))
        self.deliver("First report")
        page = await self.read_omitted(one)
        self.assertTrue(page["intents"])
        self.assertTrue(all(row["nodes"] == [1] for row in page["intents"]))
        self.ui.project.select(2)
        self.ui.project.workspace_lines(12, 79)
        two = token(self.submit("Second report", req=12, steering="main"))
        self.ack("main", req=12, steering=True)
        self.assertEqual(await self.read_omitted(one), page)
        self.assertIn("error", await self.read_omitted(two))
        self.deliver("Second report")
        self.assertIn("error", await self.read_omitted(one))
        page = await self.read_omitted(two)
        self.assertTrue(page["intents"])
        self.assertTrue(all(row["nodes"] == [2] for row in page["intents"]))
        self.event("thread/reverted")
        self.assertIn("error", await self.read_omitted(two))

    async def test_steer_replaces_only_the_delivered_decision_pages(self):
        self.fixture()
        self.ui.board.record(
            dict(
                decisions=[
                    dict(
                        decision=f"Layer {n} " + "x" * 203,
                        reason="Why",
                        impact="Effect",
                        depends_on=[n - 2],
                    )
                    for n in range(3, 33)
                ]
            )
        )

        def submit(n, prompt, req, steering=None):
            self.ui.project.workspace_lines(12, 79)
            self.ui.project.select(n)
            self.ui.project.workspace_lines(12, 79)
            msg = json.loads(self.submit(prompt, req=req, steering=steering))
            data = msg["params"]["additionalContext"]["decision_context"]
            return json.loads(data["value"])["decision_cursor"]

        async def read(token, **extra):
            return await self.read_omitted(token, field="decision_cursor", **extra)

        one = submit(31, "First report", 11)
        self.ack("main")
        self.assertIn("error", await read(one))
        self.deliver("First report")
        page = await read(one)
        self.assertTrue(page["choices"])
        self.assertTrue(all(int(r["id"][1:]) % 2 for r in page["choices"]))
        two = submit(32, "Second report", 12, "main")
        self.ack("main", req=12, steering=True)
        self.assertEqual(await read(one), page)
        self.assertIn("error", await read(two))
        self.deliver("Second report")
        self.assertIn("error", await read(one))
        page = await read(two)
        self.assertTrue(page["choices"])
        self.assertTrue(all(not int(r["id"][1:]) % 2 for r in page["choices"]))
        self.assertFalse(self.ui.composer.owned)
        # A cursor read cannot double as a historical source lookup.
        self.b.previous_sources = AsyncMock()
        self.assertIn(
            "error",
            await read(
                two, intents=[dict(quote="Old", source="history", project=True)]
            ),
        )
        self.b.previous_sources.assert_not_called()
        self.event("turn/completed", turn=dict(id="main", status="completed"))
        self.assertIn("error", await read(two))

    async def test_active_projection_only_during_an_ask_and_a_steered_review(self):
        self.seed_rules()
        b, c = self.b, self.ui.composer
        b.writer = Mock()
        b.writer.is_closing.return_value = False
        board = self.ui.board
        b.ask(c.parts, 1, board.rows[1], "What will this change?")
        req = json.loads(b.writer.write.call_args.args[0])

        def token(req, name="decision_context"):
            packet = req["params"]["additionalContext"][name]
            return json.loads(packet["value"])["intent_cursor"]

        ask = token(req)
        self.ack("ask", req=req["id"])
        self.assertEqual(
            {row["nodes"][0] for row in (await self.read_omitted(ask))["intents"]}, {1}
        )
        self.event("turn/completed", turn=dict(id="ask", status="completed"))
        self.assertIn("error", await self.read_omitted(ask))
        self.event("turn/started", turn=dict(id="main"))
        b.correct(board.rows[1], "Resample by group")
        req = json.loads(b.writer.write.call_args.args[0])
        local, review = token(req), token(req, "decision_continuity")
        self.ack("main", req=req["id"], steering=True)
        self.assertIn("error", await self.read_omitted(review))
        self.deliver(req["params"]["input"][0]["text"])
        # D02 is still the operator's working position. Its own rules do
        # not apply to this independent D01 edit.
        self.assertEqual(c.work, (2,))
        for key in (local, review):
            page = await self.read_omitted(key)
            self.assertTrue(page["intents"])
            self.assertTrue(all(row["nodes"] == [1] for row in page["intents"]))
        self.event("turn/completed", turn=dict(id="main", status="interrupted"))
        self.assertIn("error", await self.read_omitted(review))

    def outdated_question(self):
        self.fixture()
        b, c, board = self.b, self.ui.composer, self.ui.board
        b.writer = Mock()
        b.writer.is_closing.return_value = False
        b.tool_config = {"command": "/adapter"}
        index = c.decision_index()
        node = c.parts.add(
            1,
            board.rows[1],
            "Which grouping?",
            "sent",
            sources={1: index.answer_versions[1], 2: index.path_versions[2]},
        )
        c.parts.finish(node, "done", "By label", turn="old")
        self.change_rule(2)
        board.refresh()
        return reask_plan(c.parts, c.decision_index(), node)

    async def test_reask_declines_obsolete_scope_and_failed_or_interrupted_replacement(
        self,
    ):
        plan = self.outdated_question()
        b, c = self.b, self.ui.composer
        p = c.parts
        old = p.items[plan.node].copy()
        self.change_rule(2, "Use one fold per group.")
        with self.assertRaisesRegex(ValueError, "Inputs changed"):
            b.reask(p, plan)
        b.writer.write.assert_not_called()
        plan = reask_plan(p, c.decision_index(), plan.node)
        b.writer.write.side_effect = OSError()
        with self.assertRaisesRegex(ValueError, "Send failed"):
            b.reask(p, plan)
        b.writer.write.side_effect = None
        self.assertFalse(b.questions)
        self.assertFalse(b.inputs)
        for native in (False, True):
            b.native = native
            for outcome in ("reject", "interrupt", "empty", "steer", "unmatched"):
                turn = f"{outcome}-{native}"
                self.assertEqual(b.reask(p, plan), plan.node)
                message = json.loads(b.writer.write.call_args.args[0])
                if outcome == "reject":
                    b.server(encode(dict(id=message["id"], error=dict(code=-1))))
                else:
                    self.ack(turn, req=message["id"])
                    self.deliver(message["params"]["input"][0]["text"], turn=turn)
                    if native:
                        await self.native_request(turn)
                    if outcome == "steer":
                        self.submit("Change the report", req=12, steering=turn)
                        self.ack(turn, req=12, steering=True)
                        self.deliver("Change the report", turn=turn)
                    elif outcome == "unmatched":
                        self.deliver("New request", turn=turn)
                    self.complete(
                        turn,
                        status="interrupted" if outcome == "interrupt" else "completed",
                        reply="" if outcome == "empty" else "Unexpected reply",
                    )
                p.refresh()
                self.assertEqual(p.items, {plan.node: old}, outcome)
                self.assertFalse(p.earlier_answers(plan.node))
                self.assertFalse(b.questions or b.answers)

    async def test_native_question_checks_both_sides_of_a_tool_batch(self):
        plan = self.outdated_question()
        b, c, board = self.b, self.ui.composer, self.ui.board
        b.native = True
        old = c.parts.items[plan.node].copy()
        for retry in (False, True):
            for case in ("no_start", "no_end", "extra_projection", "ok"):
                turn = f"{case}-{retry}"
                with self.subTest(turn=turn):
                    node = (
                        b.reask(c.parts, plan)
                        if retry
                        else b.ask(c.parts, 1, board.rows[1], "Which groups?")
                    )
                    req = json.loads(b.writer.write.call_args.args[0])
                    self.ack(turn, req=req["id"])
                    self.deliver(req["params"]["input"][0]["text"], turn=turn)
                    if case != "no_start":
                        await self.native_request(turn)
                    if case == "extra_projection":
                        await self.native_request(turn)
                    # Multiple reads in one batch need just one following request.
                    for _ in range(2):
                        self.assertIn("records", await self.tool_call(after_id=0))
                    if case in ("ok", "no_start"):
                        await self.native_request(turn)
                    self.complete(turn, reply="Check the groups.")
                    c.parts.refresh()
                    item = c.parts.items[node]
                    if case == "ok":
                        self.assertEqual(item["state"], "done")
                        self.assertEqual(c.parts.links[node].turn, turn)
                    elif retry:
                        self.assertEqual(item, old)
                        self.assertFalse(c.parts.earlier_answers(node))
                    else:
                        self.assertEqual(item["state"], "unverified")
                        self.assertFalse(c.parts.links[node].sources)
                    self.assertEqual(c.work, (2,))

    async def test_usage_only_detects_gaps_for_its_own_native_question(self):
        plan = self.outdated_question()
        b, c = self.b, self.ui.composer
        old = c.parts.items[plan.node].copy()
        for turn, native in (("missing", True), ("mobile", False)):
            b.native = native
            node = b.reask(c.parts, plan)
            req = json.loads(b.writer.write.call_args.args[0])
            self.ack(turn, req=req["id"])
            self.deliver(req["params"]["input"][0]["text"], turn=turn)
            if native:
                await self.native_request(turn)
            for _ in range(2):
                self.event("thread/tokenUsage/updated", turnId=turn)
            self.complete(turn, reply="Answer after two calls.")
            if native:
                self.assertEqual(c.parts.items[node], old)
                self.assertFalse(c.parts.earlier_answers(node))
            else:
                self.assertEqual(c.parts.links[node].turn, turn)

        b.native = True
        node = b.ask(c.parts, 1, self.ui.board.rows[1], "What changed?")
        req = json.loads(b.writer.write.call_args.args[0])
        self.ack("current", req=req["id"])
        self.deliver(req["params"]["input"][0]["text"], turn="current")
        await self.native_request("current")
        self.event("thread/tokenUsage/updated", turnId="current")
        self.event("thread/tokenUsage/updated", turnId="previous")
        self.event("thread/tokenUsage/updated", turnId="current", thread=str(uuid4()))
        self.complete("current")
        self.assertEqual(c.parts.links[node].turn, "current")

    async def test_reask_requires_the_delivered_question_and_confirmed_scope(self):
        plan = self.outdated_question()
        b, c = self.b, self.ui.composer
        p = c.parts
        old = p.items[plan.node].copy()
        for native in (True, False):
            b.native = native
            cases = ["no_prompt"]
            if native:
                cases += ["no_request", "fallback", "second_request"]
            for case in cases:
                turn = f"{case}-{native}"
                with self.subTest(case=case, native=native):
                    b.reask(p, plan)
                    msg = json.loads(b.writer.write.call_args.args[0])
                    self.ack(turn, req=msg["id"])
                    if case != "no_prompt":
                        self.deliver(msg["params"]["input"][0]["text"], turn=turn)
                    if native and case != "no_request":
                        await self.native_request(turn)
                        if case == "fallback":
                            self.assertEqual(
                                await self.native_request(turn, protocol=2), {}
                            )
                        elif case == "second_request":
                            self.change_rule(2, "Use one fold per group.")
                            data = await self.native_request(turn)
                            self.assertIn("Use one fold per group.", str(data))
                    self.complete(turn, reply="Unverified response")
                    p.refresh()
                    self.assertEqual(p.items[plan.node], old)
                    self.assertFalse(p.earlier_answers(plan.node))
                    self.assertIn("Reply in chat only", self.ui.message)
                    self.assertFalse(b.answers or b.questions or b.inputs)
                    plan = reask_plan(p, c.decision_index(), plan.node)

    async def test_reask_rechecks_the_cards_returned_by_the_read_only_tool(self):
        plan = self.outdated_question()
        b, c = self.b, self.ui.composer
        p = c.parts
        for native in (False, True):
            b.native = native
            turn = f"read-{native}"
            b.reask(p, plan)
            msg = json.loads(b.writer.write.call_args.args[0])
            self.ack(turn, req=msg["id"])
            self.deliver(msg["params"]["input"][0]["text"], turn=turn)
            if native:
                await self.native_request(turn)
            row = self.ui.board.rows[2]
            decision = f"Group by household for {turn}."
            self.another_client().record(
                dict(
                    decisions=[
                        dict(
                            id=2,
                            revision=row["revision"],
                            decision=decision,
                            reason="Avoid overlap",
                            impact="New groups",
                        )
                    ]
                )
            )
            read = await self.tool_call(after_id=0)
            self.assertEqual(read["records"][1]["decision"], decision)
            self.complete(turn, reply="The second source changed.")
            p.refresh()
            self.assertEqual(p.items[plan.node]["answer"], "By label")
            self.assertFalse(p.earlier_answers(plan.node))
            self.assertIn("Reply in chat only", self.ui.message)
            plan = reask_plan(p, c.decision_index(), plan.node)

    async def test_reask_never_uses_a_changed_portable_selection_after_a_refused_write(
        self,
    ):
        plan = self.outdated_question()
        b, c = self.b, self.ui.composer
        b.native = False
        node = b.reask(c.parts, plan)
        msg = json.loads(b.writer.write.call_args.args[0])
        self.ack("refresh", req=msg["id"])
        self.deliver(msg["params"]["input"][0]["text"], turn="refresh")
        self.change_rule(1, "Keep family members in the same group.")
        result = await self.tool_call([dict(id=1, revision=1, key=True)])
        self.assertIn("read-only", result["error"])
        self.assertIn("Keep family members", str(result["decision_context"]))
        self.complete("refresh", reply="Answer to the revised question")
        c.parts.refresh()
        self.assertEqual(c.parts.items[node]["answer"], "By label")
        self.assertFalse(c.parts.earlier_answers(node))
        self.assertEqual(c.work, (2,))

    async def test_reask_distinguishes_a_changed_parent_answer_from_an_unrelated_note(
        self,
    ):
        self.outdated_question()
        b, c, board = self.b, self.ui.composer, self.ui.board
        b.native = True
        p = c.parts
        versions = c.decision_index().answer_versions
        parent = p.add(
            1, board.rows[1], "Which field?", "sent", sources={1: versions[1]}
        )
        p.finish(parent, "done", "User ID", turn="parent")
        node = p.add(
            parent,
            board.rows[1],
            "Name a row?",
            "sent",
            sources={1: versions[1], 2: versions[2]},
        )
        p.finish(node, "done", "User", turn="old-label")
        self.change_rule(2, "Measure once per device.")
        board.refresh()
        for turn in ("new-parent", "other-note"):
            plan = reask_plan(p, c.decision_index(), node)
            b.reask(p, plan)
            msg = json.loads(b.writer.write.call_args.args[0])
            self.ack(turn, req=msg["id"])
            self.deliver(msg["params"]["input"][0]["text"], turn=turn)
            other = Composer(self.another_client()).parts
            other.refresh()
            if turn == "new-parent":
                other.finish(
                    parent,
                    "done",
                    "Device ID",
                    turn="new-field",
                    previous="parent",
                    sources={1: versions[1]},
                )
            else:
                other.add(1, board.rows[1], "An independent note")
            req = await self.native_request(turn)
            self.assertIn("Device ID", str(req["context"]["material"]))
            self.complete(turn, reply="Device")
            p.refresh()
            if turn == "new-parent":
                self.assertEqual(p.items[node]["answer"], "User")
                self.assertFalse(p.earlier_answers(node))
            else:
                self.assertEqual(p.items[node]["answer"], "Device")
                self.assertEqual(p.earlier_answers(node), ("User",))

    async def test_reask_rechecks_the_actual_packet_before_sending(self):
        plan = self.outdated_question()
        b, c = self.b, self.ui.composer
        for native in (True, False):
            b.native = native
            build = b.portable_context

            def concurrent_change(*args, **kwargs):
                self.change_rule(1, f"Update the grouping for {native}.")
                self.ui.board.refresh()
                return build(*args, **kwargs)

            with patch.object(b, "portable_context", side_effect=concurrent_change):
                with self.assertRaisesRegex(ValueError, "Inputs changed"):
                    b.reask(c.parts, plan)
            b.writer.write.assert_not_called()
            self.assertFalse(b.questions or b.inputs)
            plan = reask_plan(c.parts, c.decision_index(), plan.node)

    async def test_reask_uses_the_delivered_snapshot_when_inputs_change_later(self):
        plan = self.outdated_question()
        b, c, board = self.b, self.ui.composer, self.ui.board
        p = c.parts
        for native in (False, True):
            b.native = native
            turn = f"retry-{native}"
            node = b.reask(p, plan)
            msg = json.loads(b.writer.write.call_args.args[0])
            self.ack(turn, req=msg["id"])
            if native:
                # Separate channels can deliver the input notification last.
                await self.native_request(turn)
            self.deliver(msg["params"]["input"][0]["text"], turn=turn)
            self.change_rule(2, f"Later requirement for {native}.")
            self.complete(turn, reply="Snapshot answer " + turn)
            board.refresh()
            p.refresh()
            self.assertEqual(p.items[node]["answer"], "Snapshot answer " + turn)
            self.assertTrue(p.earlier_answers(node))
            plan = reask_plan(p, c.decision_index(), node)
            self.assertEqual(plan.changed, (2,))

    async def test_reask_updates_only_its_card_and_checks_visible_versions(self):
        plan = self.outdated_question()
        b, c, board = self.b, self.ui.composer, self.ui.board
        p = c.parts
        b.native = True
        c.use([1])
        before = board.seq
        node = b.reask(p, plan)
        message = json.loads(b.writer.write.call_args.args[0])
        self.assertEqual(message["method"], "turn/start")
        self.assertEqual(len(p.items), 1)
        self.ack("again", req=message["id"])
        self.deliver("Ask D01 + D02\nWhich grouping?", turn="again")
        data = await self.native_request("again")
        self.assertEqual(data["context"]["work"], ["D01", "D02"])
        self.assertNotIn("By label", str(data))
        self.assertEqual((await self.tool_call(after_id=0))["total"], 2)
        result = await self.tool_call([dict(id=1, revision=1, key=True)])
        self.assertIn("read-only", result["error"])
        # The model sees the tool results in a subsequent request.
        final = await self.native_request("again")
        self.assertEqual(final["context"]["work"], ["D01", "D02"])
        self.complete("again", reply="By household")
        self.assertEqual((c.work, board.seq), ((1,), before))
        self.assertEqual(p.earlier_answers(node), ("By label",))
        self.assertEqual(set(p.links[node].sources), {1, 2})
        self.assertIsNone(reask_plan(p, c.decision_index(), node))
        self.assertEqual(p.items[node]["also"], [])
        self.assertEqual(p.items[node]["parent"], 1)
        self.assertIn("again", c.project("ordinary", 128000, 7)["omit"])
        c.use([node])
        self.assertIn("By household", str(c.project("open", 128000, 8)))
        self.change_rule(2, "Count only the first session.")
        board.refresh()
        after = c.project("new", 128000, 8)
        self.assertEqual(after["context"]["material"][0]["reply_status"], "outdated")
        self.assertNotIn("By household", str(after))
        self.assertNotIn("By label", str(after))

    async def test_last_visible_join_controls_answers_after_a_branch_edit(self):
        self.fixture()
        b, c, board = self.b, self.ui.composer, self.ui.board
        b.writer = Mock()
        b.writer.is_closing.return_value = False
        b.native = True
        c.use([1, 2])
        c.project("both", 128000, 7)
        c.reply = "Use the full folds for each label."
        c.finish("both", True)
        c.use([1])
        notes = {}
        for kind in ("chat", "ask"):
            for seen in (False, True):
                turn = f"{kind}-{seen}"
                if kind == "ask":
                    node = b.ask(c.parts, 1, board.rows[1], "Which folds?")
                    message = json.loads(b.writer.write.call_args.args[0])
                    self.ack(turn, req=message["id"])
                    self.deliver(message["params"]["input"][0]["text"], turn=turn)
                    notes[turn] = node
                else:
                    self.event("turn/started", turn=dict(id=turn))
                for visible in (not seen, seen):
                    plan = await self.native_request(
                        turn,
                        assistant_turns=["both"] if visible else [],
                        assistant_turns_complete=True,
                    )
                    self.assertEqual(plan["context"]["work"], ["D01"])
                    self.assertNotIn("D02", str(plan))
                    self.assertFalse(plan["recalled"])
                    self.assertEqual(set(c.basis.paths), {1, 2} if visible else {1})
                self.complete(turn, reply="Answer for " + turn)
                self.assertEqual(c.work, (1,))
        self.change_rule(2)
        restored = Composer(Board(self.home, board.thread))
        restored.use([1, *notes.values()])
        visible = restored.project(
            "check",
            128000,
            7,
            assistant_turns=["both", "chat-True", "chat-False", *notes],
        )
        self.assertEqual(set(visible["omit"]), {"both", "chat-True", "ask-True"})
        later = restored.project("compact", 128000, 8)
        self.assertEqual(later["recalled"], [["chat-False", "Answer for chat-False"]])
        current, outdated = later["context"]["material"]
        self.assertEqual(current["reply"], "Answer for ask-False")
        self.assertEqual(outdated["reply_status"], "outdated")
        self.assertEqual(outdated["question"], "Which folds?")
        self.assertNotIn("reply", outdated)
        self.assertNotIn("D02", str(later))

    async def test_selected_owner_and_its_note_share_one_explanation(self):
        self.fixture()
        b, c, board = self.b, self.ui.composer, self.ui.board
        b.writer = Mock()
        b.writer.is_closing.return_value = False
        b.tool_config = {"command": "/adapter"}
        row = board.rows[1]
        note = c.parts.add(1, row, "Only the training labels")
        c.parts.add(1, row, "Separate experiment")
        for native in (False, True):
            b.native = native
            turn = f"ask-{native}"
            node = b.ask(c.parts, 1, row, "Why?", [(note, row)])
            request = json.loads(b.writer.write.call_args.args[0])
            self.ack(turn, req=request["id"])
            self.deliver(request["params"]["input"][0]["text"], turn=turn)
            if native:
                context = (await self.native_request(turn))["context"]
            else:
                extra = request["params"]["additionalContext"]
                context = json.loads(extra["decision_context"]["value"])
            self.assertEqual(context["work"], ["D01", "C01"])
            self.assertEqual(str(context).count("codex_explanation"), 1)
            self.assertIn("Only the training labels", str(context))
            self.assertNotIn("Separate experiment", str(context))
            self.assertEqual((await self.tool_call(after_id=0))["total"], 1)
            if native:
                final = await self.native_request(turn)
                self.assertEqual(final["context"]["work"], ["D01", "C01"])
                self.assertEqual(str(final["context"]).count("codex_explanation"), 1)
            self.complete(turn, reply="No missing classes")
            self.assertEqual(
                c.parts.links[node].sources, {1: c.decision_index().answer_versions[1]}
            )
            self.assertEqual(c.work, (2,))

    async def test_follow_up_inherits_only_live_answer_inputs(self):
        self.fixture()
        b, c, board = self.b, self.ui.composer, self.ui.board
        b.writer = Mock()
        b.writer.is_closing.return_value = False

        async def ask(parent, question, answer, also=()):
            node = b.ask(c.parts, parent, board.rows[1], question, also)
            req = json.loads(b.writer.write.call_args.args[0])
            turn = f"ask{-node}"
            self.ack(turn, req=req["id"])
            self.deliver(req["params"]["input"][0]["text"], turn=turn)
            if b.native:
                await self.native_request(turn)
            self.complete(turn, reply=answer)
            return node

        for native in (False, True):
            b.native = native
            first = await ask(1, "Which score?", "Session score", [(2, board.rows[2])])
            via = c.parts.add(first, board.rows[1], "Add a header")
            second = await ask(via, "Column name?", "session_score")
            separate = await ask(1, "Format?", "Markdown")
            self.assertEqual(set(c.parts.links[second].sources), {1, 2})
            c.use([second, separate])
            c.project("joint", 128000)
            c.reply = "Shared advice"
            c.finish("joint", True)
            c.use([second])
            report = c.project("report", 128000)
            # Browsing a subset while both answers are current is safe.
            self.assertNotIn("joint", report["omit"])
            packet = report["context"]
            self.assertEqual([entry["id"] for entry in packet["choices"]], ["D01"])
            c.reply = "Use the session_score header"
            c.finish("report", True)
            # The report decision did not change. An input used for the
            # score did, and a stale answer cannot justify a new column.
            quote = "Score by participant." if not native else "Score by group."
            board.record(
                dict(decisions=[], intents=[dict(quote=quote, nodes=[2])]),
                texts=(quote,),
                turn="revise",
            )
            restored = Composer(Board(self.home, board.thread))
            restored.observed_compaction()
            window = dict(assistant_turns=["report", "joint"], complete_window=True)
            plan = restored.project("restore", 128000, 8, **window)
            self.assertEqual(set(plan["omit"]), {"report", "joint"})
            self.assertFalse(plan["recalled"])
            self.assertNotIn(quote, str(plan))
            self.assertNotIn("session_score", str(plan))
            stale, _, ancestor = plan["context"]["material"]
            self.assertEqual(stale["reply_status"], "outdated")
            self.assertEqual(ancestor["reply_status"], "outdated")
            restored.use([second, separate])
            partial = restored.project("partial", 128000, 8, **window)
            self.assertIn("Markdown", str(partial))
            # The independent formatting answer survives. A reply that also
            # used the outdated score is unsafe even with both cards selected.
            self.assertEqual(set(partial["omit"]), {"report", "joint"})
            self.assertNotIn("Shared advice", str(partial))
            self.assertFalse(partial["recalled"])
            follow = await ask(second, "Replace the obsolete name", "score")
            self.assertEqual(set(c.parts.links[follow].sources), {1})

    async def test_steered_question_cannot_capture_the_new_path_answer(self):
        self.fixture()
        b, c = self.b, self.ui.composer
        b.writer = Mock()
        b.writer.is_closing.return_value = False
        board = self.ui.board
        node = b.ask(c.parts, 1, board.rows[1], "What if the labels change?")
        req = json.loads(b.writer.write.call_args.args[0])
        self.ack("main", req=req["id"])
        self.ui.project.select(2)
        self.submit("Switch to deployment", req=12, steering="main")
        self.ack("main", req=12, steering=True)
        self.assertEqual(c.parts.items[node]["state"], "sent")
        self.deliver("Switch to deployment")
        self.assertEqual(c.focus, (2,))
        self.event(
            "item/completed",
            turnId="main",
            item=dict(
                type="agentMessage", phase="final_answer", text="A deployment answer"
            ),
        )
        self.event("turn/completed", turn=dict(id="main", status="completed"))
        self.assertEqual(c.parts.items[node]["state"], "interrupted")
        self.assertEqual(c.parts.items[node]["answer"], "")
        self.assertNotIn("A deployment answer", str(c.context([node], 32000)[1]))

    async def test_explicit_launcher_starts_only_new_threads(self):
        initial = self.open()
        self.assertTrue(self.ui.workspace)
        self.assertFalse(self.ui.captured)
        self.assertIsInstance(self.ui.composer, Composer)
        self.ui.command("off")
        self.assertTrue(Board(self.home, initial).stock.is_file())
        self.assertFalse(self.ui.workspace)
        self.b.select(None)
        self.b.reopen = True
        self.open("thread/resume", initial)
        self.assertFalse(self.ui.workspace)
        self.assertFalse(self.ui.stock_requested)
        other = self.open()
        self.assertTrue(self.ui.workspace)
        self.b.start_graph = False
        self.open()
        self.assertFalse(self.ui.workspace)
        self.open("thread/resume", other)
        self.assertTrue(self.ui.workspace)
        self.assertTrue(Board(self.home, initial).stock.is_file())

    async def test_preview_draft_and_native_commands(self):
        self.fixture()
        t = self.term
        t.handle("/compact")
        t.handle(ENTER)
        self.submit("/compact")
        self.assertEqual(self.ui.composer.work, (2,))
        t.handle("q")
        t.handle(HOME)
        t.handle(RIGHT)
        t.handle(END)
        self.assertEqual(self.ui.project.node, 1)
        t.handle("\x15")
        self.assertEqual(self.ui.composer.work, (2,))
        t.keys = "\033[200~A new instruction\033[201~\r"
        t.consume()
        self.assertEqual(self.ui.composer.work, (2,))
        self.submit("A new instruction")
        self.assertEqual(self.ui.composer.work, (2,))
        self.ack("main")
        self.assertEqual(self.ui.composer.work, (2,))
        self.deliver("A new instruction")
        self.assertEqual(self.ui.composer.work, (1,))
        self.assertIsNone(self.ui.project.prompt_selection())
        t.send.assert_called_with(ENTER)
        t.handle(ESC)
        t.send.assert_called_with(ESC)
        self.assertTrue(self.ui.workspace)
        self.assertTrue(self.ui.board.enabled)
        self.focus_graph("/decisions")
        t.handle(ESC)
        self.assertTrue(self.ui.workspace)
        self.assertFalse(self.ui.captured)

    async def test_history_is_native_and_only_submitted_text_moves_work(self):
        self.fixture()
        t = self.term
        keys = UP + UP + DOWN + HOME + RIGHT + END + ENTER
        t.keys = keys
        t.consume()
        self.assertEqual("".join(c.args[0] for c in t.send.call_args_list), keys)
        self.assertFalse(self.ui.captured)
        self.assertEqual(self.ui.project.node, 1)
        self.submit("An unrelated input", thread=str(uuid4()))
        self.submit("/goal resume")
        self.submit(" ")
        self.assertEqual(self.ui.composer.work, (2,))
        self.assertFalse(self.b.inputs)
        self.event("turn/started", turn=dict(id="main"))
        self.submit("Recalled by the native editor", steering="main")
        self.ack("main", steering=True)
        self.assertEqual(self.ui.composer.work, (2,))
        self.deliver("Recalled by the native editor")
        self.assertEqual(self.ui.composer.work, (1,))

    async def test_restore_requires_the_latest_delivered_chat_message(self):
        self.b.native = True
        self.fixture()
        b, c = self.ui.board, self.ui.composer
        new = "Group the labels"
        previous = b.rows[1]["value"]["decision"]
        b.correct(b.rows[1], new)
        b.record(dict(decisions=[dict(id=1, revision=2, decision=new)]))
        quote = "D01, please restore the original label policy."
        revision = dict(
            id=1, revision=3, decision=previous, reason="Labels", impact="Output"
        )
        restore = dict(decisions=[dict(revision, restore_quote=quote)])

        async def rejected():
            await self.native_request("main")
            with self.assertRaisesRegex(ValueError, "current user message"):
                await self.b.record(b.thread, restore)
            self.assertEqual(b.rows[1]["revision"], 3)

        # A graph heading in chat, an unacknowledged steer and a message from
        # a different client all lack fresh evidence for a restoration.
        replay = "Edit D01\n" + quote
        self.submit(replay)
        self.ack("main")
        self.deliver(replay)
        await rejected()
        self.submit(quote, req=12, steering="main")
        self.ack("main", req=12, steering=True)
        await rejected()
        self.deliver(quote)
        self.assertEqual(c.latest_chat, (quote,))
        changed = "Check the results first."
        self.submit(changed, req=13, steering="main")
        self.ack("main", req=13, steering=True)
        self.deliver(changed)
        self.assertIn(quote, c.user_texts)
        await rejected()
        self.deliver(quote)
        self.assertFalse(c.latest_chat)
        await rejected()
        self.complete()
        self.submit(quote)
        self.ack("next")
        self.deliver(quote, turn="next")
        await self.native_request("next")
        with self.assertRaisesRegex(ValueError, "restore_quote"):
            await self.b.record(b.thread, dict(decisions=[revision]))
        result = await self.b.record(b.thread, restore)
        self.assertEqual(result["saved"], [dict(id=1, revision=4)])
        self.assertEqual(b.rows[1]["value"]["decision"], previous)
        self.assertNotIn(quote, json.dumps(b.rows, ensure_ascii=False))
        self.assertFalse(b.intents)
        self.complete("next")
        self.assertFalse(c.latest_chat)

    async def test_replayed_edit_moves_work_without_creating_or_changing_rules(self):
        self.b.native = True
        self.fixture()
        b, c = self.ui.board, self.ui.composer
        prior = "Keep the test split frozen."
        b.record(
            dict(decisions=[], intents=[dict(quote=prior, project=True)]),
            turn="prior",
            texts=(prior,),
        )
        picked, added = "Resample all data.", "Drop the frozen split."
        text = f"Edit D02\n{picked} {added}"
        params = json.loads(self.submit(text))["params"]
        self.assertEqual(params["input"], [dict(type="text", text=text)])
        self.assertNotIn("decision_event", params["additionalContext"])
        hint = "Do not quote this message"
        fields = params["additionalContext"]
        self.assertIn(hint, fields["codex_decisions_replay"]["value"])
        self.assertNotIn("codex_decisions_repair", fields)
        self.assertNotIn(hint, fields["codex_decisions"]["value"])
        self.ack("main")
        self.assertEqual(c.work, (2,))
        self.deliver(text)
        self.assertEqual(c.work, (1,))
        self.assertTrue(c.received_prompt)
        self.assertFalse(c.user_texts)

        await self.native_request("main")
        choice = dict(id=1, revision=1, decision=picked, reason="Why", impact="Effect")
        for intent in (
            dict(quote=picked, project=True),
            dict(id=1, revision=1, quote=added, project=True),
            dict(id=1, revision=1, retire=True, release_quote=added),
        ):
            with (
                self.subTest(intent=intent),
                self.assertRaisesRegex(ValueError, "current user message"),
            ):
                await self.b.record(
                    b.thread, dict(decisions=[choice], intents=[intent])
                )
        self.assertEqual(b.rows[1]["revision"], 1)
        self.assertEqual(b.intents[1]["quote"], prior)
        self.assertFalse(b.intent_releases)
        await self.b.record(b.thread, dict(decisions=[choice]))
        self.complete()

        # The same words in an independent chat message carry their own evidence.
        params = json.loads(self.submit(added))["params"]
        self.assertNotIn("codex_decisions_replay", params["additionalContext"])
        self.assertEqual(
            fields["codex_decisions"], params["additionalContext"]["codex_decisions"]
        )
        self.ack("next")
        self.deliver(added, turn="next")
        await self.native_request("next")
        await self.b.record(
            b.thread,
            dict(
                decisions=[],
                intents=[dict(id=1, revision=1, retire=True, release_quote=added)],
            ),
        )
        self.assertFalse(b.intents)
        self.assertTrue(b.intent_releases)

    async def test_recalled_steers_preserve_only_independent_chat_evidence(self):
        self.fixture()
        c = self.ui.composer
        self.event("turn/started", turn=dict(id="main"))
        for header in ("Ask C12 + D01", " Review D02\t", "Edit D100"):
            text = header + "\r\nKeep the original labels."
            params = json.loads(self.submit(text, steering="main"))["params"]
            packet = params["additionalContext"]["decision_context"]
            self.assertEqual(json.loads(packet["value"])["work"], ["D01"])
            self.ack("main", steering=True)
            self.deliver(text)
            self.assertEqual(c.work, (1,))
            self.assertFalse(c.user_texts)
        plain = "Edit D01 to keep the original labels."
        self.submit(plain, req=12, steering="main")
        self.submit(text, req=13, steering="main")
        for req in (13, 12):
            self.ack("main", req=req, steering=True)
        self.deliver(plain)
        self.deliver(text)
        self.assertEqual(list(c.user_texts), [plain])

    async def test_header_in_its_own_part_protects_the_whole_submission(self):
        self.fixture()
        parts = [
            dict(type="text", text="Review D01 + D02"),
            dict(type="text", text="Drop the training report."),
        ]
        self.b.client(
            encode(
                dict(
                    id=11,
                    method="turn/start",
                    params=dict(threadId=self.ui.board.thread, input=parts),
                )
            )
        )
        self.ack("main")
        self.event(
            "item/completed",
            turnId="main",
            item=dict(type="userMessage", content=parts),
        )
        self.assertTrue(self.ui.composer.received_prompt)
        self.assertFalse(self.ui.composer.user_texts)

    async def test_steer_changes_only_the_request_after_delivery(self):
        self.fixture()
        c = self.ui.composer
        self.event("turn/started", turn=dict(id="main"))
        old = c.project("main", 128000)
        c.user_texts.append("Old instruction")
        c.reply = "Old reply"
        c.owned[2] = "old"
        text = "Continue with the preview"
        raw = self.submit(text, steering="main")
        extra = json.loads(raw)["params"]["additionalContext"]["decision_context"]
        self.assertEqual(json.loads(extra["value"])["work"], ["D01"])
        self.ack("main", steering=True)
        self.deliver(text, turn="other")
        self.deliver(text, thread=str(uuid4()))
        self.deliver("Unrelated native prompt")
        self.assertIs(old, c.project("main", 128000))
        self.assertEqual(c.work, (2,))
        self.assertEqual(c.focus, (2,))
        self.assertEqual(tuple(c.user_texts), ("Old instruction",))
        self.ui.project.select(2)
        self.deliver(text)
        self.assertEqual(c.focus, (1,))
        self.assertEqual(Composer(self.b.board).work, (1,))
        self.assertEqual(self.ui.project.prompt_selection(), (2,))
        self.assertFalse(c.owned)
        self.assertFalse(c.sources)
        self.assertFalse(c.reply)
        self.assertEqual(tuple(c.user_texts), (text,))
        self.assertEqual(c.project("main", 128000)["context"]["work"], ["D01"])
        self.assertEqual(list(c.sources), [1])
        self.assertFalse(self.b.inputs)

    async def test_rejection_and_interruption_cannot_consume_a_preview(self):
        self.fixture()
        c = self.ui.composer
        text = "Run from this card"
        self.submit(text)
        self.b.server(encode(dict(id=11, error=dict(code=-32602, message="Rejected"))))
        self.assertFalse(self.b.inputs)
        self.event("turn/started", turn=dict(id="main"))
        self.submit(text, steering="main")
        self.ack("wrong", steering=True)
        self.assertFalse(self.b.inputs)
        self.deliver(text)
        self.assertFalse(c.user_texts)
        self.submit(text, steering="main")
        self.ack("main", steering=True)
        self.event("turn/completed", turn=dict(id="main", status="interrupted"))
        self.assertFalse(self.b.inputs)
        self.assertEqual(self.ui.project.prompt_selection(), (1,))
        self.assertEqual(Composer(self.b.board).work, (2,))
        self.event("turn/started", turn=dict(id="other"))
        self.deliver(text, turn="other")
        self.assertEqual(c.focus, (2,))
        self.assertFalse(c.user_texts)

    async def test_identical_steers_and_new_preview_have_separate_lifetimes(self):
        self.fixture()
        c, view = self.ui.composer, self.ui.project
        self.event("turn/started", turn=dict(id="main"))
        text = "Same text"
        self.submit(text, steering="main")
        view.select(2)
        self.submit(text, req=12, steering="main")
        self.ack("main", req=12, steering=True)
        self.ack("main", steering=True)
        view.select(1)
        self.deliver(text)
        self.assertEqual(view.prompt_selection(), (1,))
        self.assertEqual(c.focus, (1,))
        self.deliver(text)
        self.assertEqual(c.focus, (2,))
        self.assertEqual(c.work, (2,))
        self.assertEqual(view.prompt_selection(), (1,))
        self.assertFalse(self.b.inputs)

    async def test_explicit_work_during_delivery_wins_even_at_same_position(self):
        self.fixture()
        c = self.ui.composer
        self.event("turn/started", turn=dict(id="main"))
        self.submit("Queued", steering="main")
        self.ack("main", steering=True)
        self.ui.project.select(2)
        self.ui.project.act("work")
        self.deliver("Queued")
        self.assertEqual(c.focus, (1,))
        self.assertIsNone(c.created)
        self.assertEqual(c.work, (2,))
        self.submit("Next instruction", steering="main")
        self.ack("main", steering=True)
        self.deliver("Next instruction")
        self.assertEqual(c.focus, (2,))
        self.assertEqual(c.created, {})
        self.assertEqual(tuple(c.user_texts), ("Next instruction",))

    async def test_explicit_same_card_follow_restarts_only_after_next_input(self):
        self.fixture()
        c = self.ui.composer
        self.event("turn/started", turn=dict(id="main"))
        self.ui.project.select(2)
        self.ui.project.act("work")
        self.assertIsNone(c.created)
        self.submit("Advance from two", steering="main")
        self.ack("main", steering=True)
        self.assertIsNone(c.created)
        self.deliver("Advance from two")
        self.assertEqual(c.created, {})
        self.assertEqual(c.focus, (2,))

    async def test_other_client_selection_and_retired_paths(self):
        self.fixture()
        c = self.ui.composer
        self.submit("Inspect this")
        self.ack("main")
        Composer(self.ui.board).use(())
        self.deliver("Inspect this")
        self.assertEqual(c.focus, (1,))
        self.assertTrue(c.full)
        self.assertIsNone(c.created)
        self.assertTrue(Composer(self.ui.board).full)
        self.ui.project.select(2)
        self.submit("Use second", steering="main")
        self.ack("main", steering=True)
        self.ui.board.change(self.ui.board.rows[2], retired=True)
        self.deliver("Use second")
        self.assertFalse(c.focus)
        self.assertIsNone(c.created)
        self.assertTrue(c.full)
        self.assertIn("Selection unavailable", self.ui.message)
        self.assertFalse(c.project("main", 128000))

    async def test_pending_input_cannot_outlive_thread_switch(self):
        self.fixture()
        self.submit("First thread")
        self.assertTrue(self.b.inputs)
        self.open()
        self.assertFalse(self.b.inputs)
        self.ack("main")
        self.deliver("First thread")
        self.assertFalse(self.ui.composer.user_texts)
        self.assertFalse(self.ui.composer.work)

    async def test_address_is_a_one_time_preview_even_when_work_matches(self):
        self.fixture()
        thread = self.ui.board.thread
        self.b.select(None)
        self.b.launch_preview = (thread, "D02")
        self.open("thread/resume", thread)
        view = self.ui.project
        self.assertEqual(view.prompt_selection(), (2,))
        self.assertFalse(self.ui.captured)
        self.assertIn("Next input · D02", view.workspace_lines(12, 79)[-1])
        self.submit("/goal resume")
        self.assertEqual(view.prompt_selection(), (2,))
        self.assertEqual(self.ui.composer.work, (2,))
        self.assertIsNone(self.b.launch_preview)
        self.b.select(None)
        self.open("thread/resume", thread)
        self.assertIsNone(self.ui.project.prompt_selection())

    async def test_address_rejects_partial_or_unrelated_selections(self):
        self.fixture()
        thread = self.ui.board.thread
        self.ui.board.change(self.ui.board.rows[1], retired=True)
        for cards in (
            "D02+D01",
            "D02+C01",
            "D02+D99",
            "D02+D02",
            "D02+D0",
            "D02+X02",
            "D02+",
            "D02+D1",
            "D02+Ｄ01",
            "D02+C0001",
        ):
            self.b.select(None)
            self.b.launch_preview = (thread, cards)
            self.open("thread/resume", thread)
            self.assertIsNone(self.ui.project.prompt_selection(), cards)
            self.assertTrue(self.ui.message, cards)
            self.assertEqual(self.ui.composer.work, (2,))
        self.b.launch_preview = (str(uuid4()), "D02")
        self.b.select(None)
        self.open("thread/resume", thread)
        self.assertIsNone(self.ui.project.prompt_selection())
        self.assertIsNone(self.b.launch_preview)

    async def test_address_restores_only_the_requested_material_and_roots(self):
        self.fixture()
        thread = self.ui.board.thread
        parts = self.ui.project.parts
        parts.add(1, self.ui.board.rows[1], "First note")
        parts.add(1, self.ui.board.rows[1], "Second note")
        self.b.select(None)
        self.b.launch_preview = (thread, "C01+D02")
        self.open("thread/resume", thread)
        self.assertEqual(self.ui.project.prompt_selection(), (-1, 2))
        self.assertEqual(self.ui.composer.work, (2,))
        text = "Combine the first note with the second decision"
        raw = self.submit(text)
        context = json.loads(raw)["params"]["additionalContext"]["decision_context"]
        self.assertIn("First note", context["value"])
        self.assertNotIn("Second note", context["value"])
        self.ack("main")
        self.deliver(text)
        self.assertIsNone(self.ui.project.prompt_selection())
        self.assertEqual(self.ui.composer.work, (-1, 2))

    async def test_enable_or_resume_during_a_turn_still_observes_delivery(self):
        self.b.start_graph = False
        thread = self.open()
        self.event("turn/started", turn=dict(id="running"))
        self.ui.command("on")
        self.submit("In progress", steering="running")
        self.ack("running", steering=True)
        self.deliver("In progress", turn="running")
        self.assertEqual(tuple(self.ui.composer.user_texts), ("In progress",))
        self.ui.command("on")
        self.assertEqual(tuple(self.ui.composer.user_texts), ("In progress",))
        self.b.select(None)
        self.b.client(
            encode(dict(method="thread/resume", params=dict(threadId=thread), id=1))
        )
        active = dict(id="running", status="inProgress", items=[])
        self.b.server(
            encode(dict(id=1, result=dict(thread=dict(id=thread, turns=[active]))))
        )
        self.submit("After resume", steering="running")
        self.ack("running", steering=True)
        self.deliver("After resume", turn="running")
        self.assertEqual(tuple(self.ui.composer.user_texts), ("After resume",))

    async def test_same_card_reselected_while_waiting_preserves_new_preview(self):
        self.fixture()
        self.submit("Start")
        self.ack("main")
        view = self.ui.project
        view.select(2)
        view.select(1)
        self.deliver("Start")
        self.assertEqual(view.prompt_selection(), (1,))
        self.assertEqual(self.ui.composer.focus, (1,))

    async def test_cancel_preview_keeps_submitted_input_and_the_next_selection(self):
        self.fixture()
        self.submit("Start")
        self.ack("main")
        view = self.ui.project
        self.focus_graph()
        view.act("cancel_preview")
        self.assertIsNone(view.prompt_selection())
        self.assertEqual(self.ui.composer.work, (2,))
        self.focus_graph()
        view.select(1)
        self.deliver("Start")
        self.assertEqual(self.ui.composer.focus, (1,))
        self.assertEqual(view.prompt_selection(), (1,))

    async def test_only_the_focused_workspace_takes_card_clicks(self):
        self.fixture()
        t, view = self.term, self.ui.project
        with (
            patch("terminal.emit"),
            patch("terminal.termios.tcgetwinsize", return_value=(36, 140)),
            patch("terminal.termios.tcsetwinsize") as resize,
            patch.object(t, "master", 10),
        ):
            t.draw()
            self.assertFalse(t.project_mouse)
            self.focus_graph()
            t.draw()
            self.assertIsNone(view.bar)
            self.assertEqual(t.project_mouse, b"1002")
            x, _, y, _, _ = next(hit for hit in view.hits if hit[-1] == 2)
            click = f"\033[<0;{x+1};{y+1}M"
            t.handle(click)
            self.assertEqual(view.prompt_selection(), (2,))
            t.draw()
            t.handle("\033[<0;136;1M")
            t.draw()
            self.assertIsNone(view.prompt_selection())
            self.assertFalse(self.ui.captured)
            self.assertFalse(t.project_mouse)
            t.handle(click)
            self.assertIsNone(view.prompt_selection())
            t.send.assert_not_called()
            resize.assert_called_once()

    async def test_stale_delivery_cannot_override_explicit_full_conversation(self):
        self.fixture()
        self.submit("Start from one")
        self.ui.project.act("unfocus")
        self.ack("main")
        self.deliver("Start from one")
        c = self.ui.composer
        self.assertTrue(c.full)
        self.assertEqual(c.focus, (1,))
        self.assertIsNone(c.created)
        self.submit("Keep going", steering="main")
        self.ack("main", steering=True)
        self.deliver("Keep going")
        self.assertTrue(c.full)
        self.assertEqual(c.focus, ())
        self.assertIsNone(c.created)
        self.assertEqual(tuple(c.user_texts), ("Keep going",))

    async def test_empty_history_does_not_disable_graph_or_slash_commands(self):
        self.fixture()
        t = self.term
        t.size = (20, 100, 0)
        t.overlay = False
        with patch("terminal.emit"):
            for key in (UP, DOWN, "\033OA", "\033OB", "\x10", "\x0e"):
                t.handle(key)
                t.send.assert_called_with(key)
                t.relay_output(b"\033[17;3H\033[?25h")
                self.assertFalse(t.unknown_draft)
        t.handle(END)
        t.send.assert_called_with(END)
        self.assertEqual(self.ui.project.node, 1)
        t.handle("/decisions")
        self.assertEqual(t.command, "/decisions")

    async def test_inline_composer_can_be_near_the_top(self):
        self.fixture()
        t = self.term
        t.size = (60, 110, 0)
        t.overlay = False
        with patch("terminal.emit") as emit:
            t.handle(UP)
            t.relay_output(b"\033[8;3H\033[?25h")
            t.handle("/dec")
            t.relay_output(b"\033[8;7H\033[?25h")
        output = emit.call_args.args[1].decode()
        row = output.split("\033[7;1H\033[0m\033[7;1m")[-1].split("\033[0m")[0]
        self.assertTrue(row.startswith("› /decisions"))
        self.assertEqual(len(row), 110)

    async def test_recalled_text_cannot_trigger_an_embedded_local_command(self):
        self.fixture()
        t = self.term
        t.keys = "\033OA/decisions off\r"
        t.consume()
        self.assertTrue(self.ui.board.enabled)
        self.assertEqual(
            "".join(c.args[0] for c in t.send.call_args_list), "\033OA/decisions off\r"
        )

    async def test_return_from_history_and_vertical_card_navigation(self):
        self.fixture()
        t = self.term
        t.size = (20, 100, 0)
        t.overlay = False
        with patch("terminal.emit"):
            t.handle(UP)
            t.relay_output(b"\033[17;3H\033[?25h")
            t.relay_output(b"\033[17;9H\033[?25h")
            t.handle(HOME)
            t.relay_output(b"\033[17;3H\033[?25h")
            t.handle("\x15")
            t.handle(RIGHT)
            t.send.assert_called_with(RIGHT)
            t.handle(DOWN)
            t.relay_output(b"\033[17;3H\033[2mPlaceholder\033[17;3H\033[?25h")
        t.send.reset_mock()
        for key in (PGUP, PGDN, TRANSCRIPT):
            t.handle(key)
            t.send.assert_called_with(key)
        self.assertEqual(self.ui.project.node, 1)
        t.send.reset_mock()
        self.focus_graph()
        view = self.ui.project
        t.handle(DOWN)
        self.assertEqual(view.node, 2)
        t.handle(UP)
        self.assertEqual(view.node, 1)
        t.handle(ENTER)
        self.assertTrue(self.ui.fullscreen)
        t.handle(ESC)
        self.assertTrue(self.ui.captured)
        self.assertFalse(self.ui.fullscreen)
        t.handle(ESC)
        self.assertTrue(self.ui.workspace)
        self.assertFalse(self.ui.captured)
        self.assertEqual(self.ui.composer.work, (2,))
        t.send.assert_not_called()

    async def test_stale_selection_does_not_continue_from_the_wrong_card(self):
        self.fixture()
        self.ui.board.change(self.ui.board.rows[1], retired=True)
        with self.assertRaises(SelectionChanged):
            self.submit("Check the selected split")
        self.assertEqual(self.ui.composer.work, (2,))

    async def test_chat_owns_all_navigation_even_on_empty_prompt(self):
        self.fixture()
        t = self.term
        for key in (
            LEFT,
            RIGHT,
            PGUP,
            PGDN,
            HOME,
            END,
            ENTER,
            ESC,
            TRANSCRIPT,
            UP,
            DOWN,
        ):
            t.handle(key)
            t.send.assert_called_once_with(key)
            t.send.reset_mock()
            self.assertEqual(self.ui.project.node, 1)
            self.assertEqual(self.ui.composer.work, (2,))
            self.assertFalse(self.ui.captured)

    async def test_command_opens_in_place_and_does_not_reach_main(self):
        self.open()
        view = self.ui.project
        self.assertIn("/decision Graph", view.workspace_lines(7, 79)[-1])
        self.focus_graph()
        self.assertIs(view, self.ui.project)
        self.assertIn("Esc Chat", view.workspace_lines(7, 79)[-1])
        self.term.handle(ESC)
        self.assertIs(view, self.ui.project)
        self.assertFalse(self.ui.captured)
        self.term.send.assert_not_called()
        self.assertEqual(self.ui.composer.work, ())

    async def test_side_chat_keeps_the_parent_selection_and_owns_all_input(self):
        self.fixture()
        thread = self.b.board.thread

        def reply(number, **fields):
            self.assertTrue(self.b.server(encode(dict(id=number, **fields))))

        def side():
            params = dict(threadId=thread, threadSource="tui_side_chat", ephemeral=True)
            raw = encode(dict(id=2, method="thread/fork", params=params))
            self.assertEqual(self.b.client(raw), raw)
            self.assertTrue(self.b.side_open)

        side()
        reply(2, error=dict(message="could not start"))
        self.assertFalse(self.b.side_open)
        side()
        child = str(uuid4())
        reply(2, result=dict(thread=dict(id=child, forkedFromId=thread)))
        self.assertIn("Close the side chat", self.ui.project.workspace_lines(8, 79)[-1])
        keys = (
            "/decision"
            + ENTER
            + UP
            + PGUP
            + RIGHT
            + ESC
            + DOWN
            + PGDN
            + LEFT
            + "\033[200~/decisions clear\033[201~"
            + ENTER
            + "/decisions off"
            + ENTER
        )
        self.term.keys = keys
        self.term.consume(expired=True)
        self.assertEqual(
            "".join(c.args[0] for c in self.term.send.call_args_list), keys
        )
        self.assertEqual(self.b.board.thread, thread)
        self.assertTrue(self.b.board.enabled)
        self.assertFalse(self.ui.captured)
        self.assertEqual(self.ui.project.node, 1)
        self.assertEqual(self.b.composer.work, (2,))
        close = encode(
            dict(id=3, method="thread/unsubscribe", params=dict(threadId=child))
        )
        self.assertEqual(self.b.client(close), close)
        reply(3, error=dict(message="still open"))
        self.assertTrue(self.b.side_open)
        self.b.client(close)
        reply(3, result=dict(status="unsubscribed"))
        self.assertFalse(self.b.side_open)
        self.assertTrue(self.term.unknown_draft)
        with patch("terminal.emit"):
            self.term.relay_output(b"\033[12;3H\033[2mPlaceholder\033[12;3H\033[?25h")
        self.assertFalse(self.term.unknown_draft)
        self.term.send.reset_mock()
        self.focus_graph()
        self.assertEqual(self.ui.project.node, 1)

    async def test_focus_survives_streaming_but_esc_does_not_interrupt(self):
        self.fixture()
        t = self.term
        self.b.turn = "running"
        self.focus_graph()
        t.handle(DOWN)
        self.b.prompts[1] = self.b.board.thread, self.b.turn
        t.handle(UP)
        t.send.assert_called_once_with(UP)
        self.assertEqual(self.ui.project.node, 2)
        self.b.answered(1)
        self.assertTrue(self.ui.captured)
        t.handle(UP)
        t.handle(ESC)
        self.assertFalse(self.ui.captured)
        self.assertEqual(self.ui.project.node, 1)
        t.send.assert_called_once_with(UP)
        t.handle(ESC)
        t.send.assert_called_with(ESC)

    async def test_ordinary_typing_does_not_poll_the_tracking_file(self):
        self.fixture()
        t = self.term
        keys = ["a", "字", LEFT, "e", RIGHT, "\x7f", "\033[200~paste\033[201~"]
        with patch.object(Path, "is_file", side_effect=AssertionError):
            for key in keys:
                t.keys = key
                t.consume()
        self.assertEqual([call.args[0] for call in t.send.call_args_list], keys)
        self.assertTrue(self.ui.workspace)
        self.ui.board.flag.unlink()
        self.assertFalse(self.ui.workspace)

    async def test_one_tracking_read_per_frame_including_clickable_labels(self):
        self.fixture()
        t, ui = self.term, self.ui
        ui.board.record(
            dict(
                decisions=[
                    dict(
                        decision="Report",
                        reason="why",
                        impact="what",
                        depends_on=[1, 2],
                    )
                ]
            )
        )
        self.focus_graph("/decision D03")
        flag = ui.board.flag
        original = Path.is_file
        reads = Mock()

        def inspect(path):
            if path == flag:
                reads()
            return original(path)

        with (
            patch("terminal.emit"),
            patch("terminal.termios.tcgetwinsize", return_value=(48, 158)),
            patch("terminal.termios.tcsetwinsize"),
            patch.object(t, "master", 10),
            patch.object(Path, "is_file", inspect),
        ):
            for zoom in (False, True):
                if zoom:
                    ui.project.act("scale")
                reads.reset_mock()
                t.draw()
                reads.assert_called_once_with()
            with patch.object(t, "draw_workspace", side_effect=ValueError):
                with self.assertRaises(ValueError):
                    t.draw()
            flag.unlink()
            self.assertFalse(ui.workspace)
            self.assertFalse(ui.project.tracking)
        t.send.assert_not_called()

    async def test_short_action_menu_keeps_the_composer_and_viewport(self):
        self.open()
        t = self.term
        self.ui.board.record(
            dict(
                decisions=[dict(decision="Short title", reason="Why", impact="Effect")]
            )
        )
        self.ui.composer.use([1])
        with (
            patch("terminal.emit"),
            patch("terminal.termios.tcgetwinsize", return_value=(22, 68)),
            patch("terminal.termios.tcsetwinsize") as resize,
            patch.object(t, "draw_project") as full,
            patch.object(t, "master", 10),
        ):
            t.draw()
            self.focus_graph()
            for key in (ENTER, DOWN, ESC, ESC):
                t.handle(key)
                t.draw()
                self.assertEqual(t.viewport.top, 10)
            resize.assert_called_once_with(10, (12, 68))
            full.assert_not_called()
            t.send.assert_not_called()
            self.assertFalse(self.ui.captured)

    async def test_long_input_search_owns_typing_paste_and_the_real_cursor(self):
        self.open()
        t, ui = self.term, self.ui
        ui.board.record(
            dict(
                decisions=[
                    dict(
                        decision="Join \u6570\u636e on key"
                        if n == 4
                        else f"Choice {n}",
                        reason="Why",
                        impact="Effect",
                        depends_on=[n - 1] if n > 1 else [],
                    )
                    for n in range(1, 12)
                ]
            )
        )
        ui.composer.use([11])
        with (
            patch("terminal.emit"),
            patch("terminal.termios.tcgetwinsize", return_value=(24, 80)),
            patch("terminal.termios.tcsetwinsize") as resize,
            patch.object(t, "master", 10),
        ):
            t.draw()
            self.focus_graph("/decision D11")
            t.handle(ENTER)
            menu = ui.project.menu
            index = next(
                i
                for i, (_, name, _) in enumerate(menu.picker.rows)
                if name.startswith("Edit an input")
            )
            t.handle(str(index + 1))
            t.draw()
            self.assertIn(b"Type an ID", t.paint)
            self.assertEqual(ui.caret, (1, 2))
            t.keys = "jk"
            t.consume()
            t.draw()
            self.assertIn(b"No matching inputs", t.paint)
            self.assertNotIn(b"Enter Select", t.paint)
            t.keys = ENTER + "\x15\033[200~join\n\u6570\u636e\033[201~"
            t.consume()
            t.draw()
            self.assertEqual(ui.caret, (1, 17))
            self.assertEqual(t.caret, b"\033[2;18H\033[?25h")
            self.assertEqual(menu.picker.rows.nodes, [4])
            t.handle(ENTER)
            t.draw()
            self.assertEqual((ui.target, ui.edit_tip), (4, 11))
            self.assertEqual(ui.composer.work, (11,))
            t.handle(ESC)
            t.draw()
            self.assertFalse(t.caret)
            resize.assert_called_once_with(10, (12, 80))
            t.send.assert_not_called()

    async def test_fullscreen_skips_an_unchanged_frame_but_moves_the_caret(self):
        self.fixture()
        t, ui = self.term, self.ui
        self.focus_graph()
        ui.project.act("edit")
        t.handle("Draft")
        with patch("terminal.emit") as emit:
            t.draw_project(20, 76)
            previous = t.editor_cursor()
            self.assertTrue(previous)
            emit.reset_mock()
            t.draw_project(20, 76)
            emit.assert_not_called()
            t.handle(LEFT)
            t.draw_project(20, 76)
            self.assertNotEqual(previous, t.editor_cursor())
            self.assertTrue(emit.call_args.args[1].endswith(t.editor_cursor()))
            self.assertNotIn(b"Draft", emit.call_args.args[1])
        t.send.assert_not_called()

    async def test_inline_editor_restores_the_real_cursor_around_native_output(self):
        self.fixture()
        t, ui = self.term, self.ui
        with (
            patch("terminal.emit") as emit,
            patch("terminal.termios.tcgetwinsize", return_value=(24, 80)),
            patch("terminal.termios.tcsetwinsize") as resize,
            patch.object(t, "master", 10),
        ):
            t.draw()
            self.focus_graph()
            t.draw()
            ui.project.act("edit")
            t.handle(chr(0x4E2D))
            t.draw()
            row, col = ui.caret
            self.assertLess(row, t.viewport.top)
            self.assertEqual(col, 5)
            caret = f"\033[{row+1};6H\033[?25h".encode()
            self.assertEqual(t.caret, caret)
            t.child_output(b"\033[1;1Hreply\033[6n\033[?25h")
            self.assertEqual(
                emit.call_args.args[1], b"\0338\033[13;1Hreply\033[6n\0337" + caret
            )
            t.handle(LEFT)
            t.draw()
            self.assertTrue(emit.call_args.args[1].endswith(b";4H\033[?25h"))
            self.b.prompts[7] = self.b.board.thread, "turn"
            t.draw()
            self.assertFalse(ui.captured or t.caret)
            self.assertNotIn(b"> D01", t.paint)
            self.b.answered(7)
            t.draw()
            self.assertTrue(ui.captured and t.caret)
            self.assertEqual(ui.text, chr(0x4E2D))
            t.handle(ESC)
            t.draw()
            self.assertFalse(t.caret)
            self.assertTrue(emit.call_args.args[1].endswith(b"\033[?25l"))
            t.handle(ESC)
            t.draw()
            self.assertFalse(ui.captured)
            self.assertIn(b"\033[?25h", emit.call_args.args[1])
            resize.assert_called_once_with(10, (12, 80))
            t.send.assert_not_called()

    async def test_details_leave_chat_running_and_do_not_move_the_graph(self):
        self.fixture()
        t, v = self.term, self.ui.project
        with (
            patch("terminal.emit") as emit,
            patch("terminal.termios.tcgetwinsize", return_value=(24, 80)),
            patch("terminal.termios.tcsetwinsize") as resize,
            patch.object(t, "draw_project") as full,
            patch.object(t, "master", 10),
        ):
            t.draw()
            self.focus_graph()
            t.draw()
            before = t.paint, v.canvas.viewport, v.prompt_selection()
            v.act("details")
            t.draw()
            self.assertIn(b"Keep all original labels", t.paint)
            emit.reset_mock()
            t.relay_output(b"Streaming reply")
            self.assertTrue(
                any(b"Streaming reply" in call.args[1] for call in emit.call_args_list)
            )
            for key in (END, LEFT, RIGHT, ENTER, ESC, HOME, ESC):
                t.handle(key)
                t.draw()
            self.assertEqual((t.paint, v.canvas.viewport, v.prompt_selection()), before)
            self.assertTrue(self.ui.captured)
            self.assertFalse(v.inspect)
            self.assertEqual(self.ui.composer.work, (2,))
            resize.assert_called_once_with(10, (12, 80))
            full.assert_not_called()
            t.send.assert_not_called()

    async def test_review_from_details_stays_above_chat_only_when_it_fits(self):
        self.open()
        ui, t = self.ui, self.term
        ui.board.record(
            dict(
                decisions=[
                    dict(decision="Split by date", reason="Why", impact="Effect"),
                    dict(
                        decision="Publish totals",
                        reason="Why",
                        impact="Report",
                        depends_on=[1],
                    ),
                    dict(
                        decision="Distribution " + "\u6570\u636e" * 113,
                        reason="Why",
                        impact="Report",
                        depends_on=[1],
                    ),
                ]
            )
        )
        ui.composer.use([2, 3])
        ui.board.correct(ui.board.rows[1], "Split by site")
        with (
            patch("terminal.emit") as emit,
            patch("terminal.termios.tcgetwinsize", return_value=(24, 80)),
            patch("terminal.termios.tcsetwinsize") as resize,
            patch.object(t, "master", 10),
        ):
            t.draw()
            self.focus_graph()
            t.draw()
            ui.project.act("details")
            ui.project.page = None  # A click on Context starts at the request.
            t.draw()
            before = t.paint
            self.assertIn(b"Enter Review D01", before)
            t.handle(ENTER)
            t.draw()
            self.assertIsNone(t.project_size)
            self.assertIn(b"Review path to D02", t.paint)
            self.assertIn(b"Publish totals", t.paint)
            self.assertNotIn(b"Distribution", t.paint)
            emit.reset_mock()
            t.draw()
            emit.assert_not_called()
            t.relay_output(b"Streaming reply")
            self.assertIn(b"Streaming reply", emit.call_args.args[1])
            t.handle(ESC)
            t.draw()
            self.assertEqual(t.paint, before)
            t.handle(DOWN)
            t.draw()
            long_row = t.paint
            t.handle(ENTER)
            t.draw()
            self.assertEqual(t.project_size, (24, 80))
            self.assertIn("Review path to D03", "".join(t.project_lines))
            self.assertTrue(all(row.endswith("\033[K") for row in t.project_lines))
            self.assertFalse(any(" " * 70 in row for row in t.project_lines))
            t.handle(ESC)
            t.draw()
            self.assertEqual(t.paint, long_row)
            resize.assert_called_once_with(10, (12, 80))
            self.assertEqual(ui.composer.work, (2, 3))
            t.send.assert_not_called()

    async def test_reading_an_input_only_encodes_the_changed_column_until_a_clear(self):
        self.open()
        ui, t = self.ui, self.term
        ui.board.record(
            dict(
                decisions=[
                    dict(decision="Group by date", reason="Why", impact="Effect"),
                    dict(
                        decision="Publish monthly totals",
                        reason="Keep the card still",
                        impact="Report",
                        depends_on=[1],
                    ),
                ]
            )
        )
        ui.composer.use([2])
        with (
            patch("terminal.emit") as emit,
            patch("terminal.termios.tcsetwinsize"),
            patch.object(t, "frame", wraps=t.frame) as encode_frame,
        ):
            t.draw_workspace(38, 148)
            self.focus_graph()
            ui.project.act("details")
            t.draw_workspace(38, 148)
            encode_frame.reset_mock()
            t.handle(DOWN)
            t.draw_workspace(38, 148)
            delta = emit.call_args.args[1]
            self.assertIn(b"Enter Edit D01", delta)
            self.assertNotIn(b"Keep the card still", delta)
            caption = ui.project.inspector(t.viewport.top, 147)[-1]
            self.assertIn("Review D02", caption)
            end = caption.index("Esc Back") + len("Esc Back")
            gap = caption.index("Review D02") - end
            compact = caption.replace(" " * gap, f"\033[K\033[{gap}C")
            self.assertIn(compact.encode(), delta)
            self.assertNotIn(caption.encode(), delta)
            t.relay_output(b"Streaming reply")
            self.assertEqual(encode_frame.call_count, 1)
            for _ in range(2):
                t.relay_output(b"\033[2J")
                frame = emit.call_args.args[1]
                self.assertIn(b"Keep the card still", frame)
                self.assertIn(b"Enter Edit D01", frame)
            self.assertEqual(encode_frame.call_count, 2)

    async def test_reply_counts_repaint_only_the_inspector(self):
        self.fixture()
        t, c = self.term, self.ui.composer
        self.b.native = True
        c.use([1])
        c.project("first", 128000)
        c.reply = "A private reply."
        c.finish("first", True)
        with (
            patch("terminal.emit") as emit,
            patch("terminal.termios.tcsetwinsize") as resize,
        ):
            c.project("now", 128000, assistant_turns=[], complete_window=True)
            t.draw_workspace(38, 148)
            self.assertIn(b"Keep all original labels", t.paint)
            emit.reset_mock()
            c.project("now", 128000, assistant_turns=["first"], complete_window=True)
            t.draw_workspace(38, 148)
            delta = emit.call_args.args[1]
            self.assertIn(b"Replies  1 in", delta)
            self.assertIn(b";112H", delta)
            self.assertNotIn(b"Keep all original labels", delta)
            self.assertNotIn(b"private reply", delta)
            # A child clear must still be able to replay the entire graph.
            self.assertIn(b"Keep all original labels", t.paint)
            self.assertIn(b"Replies  1 in", t.paint)
            emit.reset_mock()
            t.draw_workspace(38, 148)
            emit.assert_not_called()
            resize.assert_called_once()

    async def test_menu_completion_and_cursor_follow_explicit_focus(self):
        self.fixture()
        t = self.term
        with (
            patch("terminal.emit") as emit,
            patch("terminal.termios.tcsetwinsize") as resize,
        ):
            t.draw_workspace(38, 148)
            t.keys = "/"
            t.consume()
            row = t.size[0] - 3
            t.relay_output(f"\033[{row};4H\033[?25h".encode())
            self.assertIn(b"/decision ", emit.call_args.args[1])
            t.handle(UP)
            self.assertEqual(t.command, "/decision")
            t.handle(DOWN)
            self.assertEqual(t.command, "/")
            t.handle("dec")
            t.handle("\t")
            self.assertEqual(t.command, "/decision")
            t.handle(ENTER)
            t.draw_workspace(38, 148)
            self.assertIn(b"\033[?25l", emit.call_args.args[1])
            t.relay_output(f"background\033[{row};3H\033[?25h".encode())
            self.assertIn(b"background", emit.call_args.args[1])
            self.assertNotIn(b"\033[?25h", emit.call_args.args[1])
            t.handle(ESC)
            t.draw_workspace(38, 148)
            self.assertIn(b"\033[?25h", emit.call_args.args[1])
            resize.assert_called_once()

    async def test_focus_restores_the_composer_edge_when_the_cursor_arrives_later(self):
        self.fixture()
        t = self.term
        with patch("terminal.emit"), patch("terminal.termios.tcsetwinsize"):
            t.draw_workspace(24, 80)
            for fill in ("─", " "):
                edge = ("\033[38;5;244;49m" + fill * 80).encode()
                t.relay_output(b"\033[11;3H\033[?25h")
                t.relay_output(b"\033[8;1H" + edge)
                t.relay_output(b"\033[9;3H\033[?25h")
                t.keys = "/decision"
                t.consume()
                self.assertIn(b"/decision ", t.menu_frame())
                t.handle(ENTER)
                self.assertIn(b"\033[20;1H\033[0m" + edge, t.menu_frame())
                t.handle(ESC)

    async def test_child_mouse_reports_are_relative_to_its_pane(self):
        self.fixture()
        t = self.term
        t.viewport.resize(12, 12)
        t.handle("\033[<0;9;16M")
        t.send.assert_called_once_with("\033[<0;9;4M")
        t.send.reset_mock()
        t.handle("\033[<0;9;1M")
        t.send.assert_not_called()

    async def test_exit_sends_the_whole_device_query_before_waiting_for_a_reply(self):
        t = self.term
        t.resume_prefix = b"codex --remote unix:///tmp/decisions-abc/cli.sock resume "
        t.resume_command = b"codex resume "
        t.released = True
        for query in (b"\033[c", b"\033[0c", b"\033[>c"):
            for cut in range(len(query) + 1):
                with (
                    self.subTest(query=query, cut=cut),
                    patch("terminal.emit") as output,
                ):
                    t.child_output(query[:cut])
                    t.child_output(query[cut:])
                    self.assertEqual(
                        b"".join(c.args[1] for c in output.call_args_list), query
                    )
                    self.assertFalse(t.resume_tail)
                    # An actual command can still start with a lone c.
                    output.reset_mock()
                    t.child_output(b"c")
                    t.child_output(t.resume_prefix[1:] + b"uuid\n")
                    self.assertEqual(
                        b"".join(c.args[1] for c in output.call_args_list),
                        b"codex resume uuid\n",
                    )

    async def test_exit_replaces_only_the_private_socket(self):
        t = self.term
        t.resume_prefix = b"codex --remote unix:///tmp/decisions-abc/cli.sock resume "
        t.resume_command = b"codex resume "
        t.released = True
        data = b"To reconnect\n" + t.resume_prefix + b"uuid\n"
        for cut in range(len(data)):
            with patch("terminal.emit") as output:
                t.forward(data[:cut])
                t.forward(data[cut:])
                result = b"".join(call.args[1] for call in output.call_args_list)
                self.assertEqual(result, b"To reconnect\ncodex resume uuid\n")
        other = b"codex --remote unix:///elsewhere resume uuid\n"
        with patch("terminal.emit") as output:
            t.forward(other)
            output.assert_called_once_with(1, other)

    async def test_action_ownership_and_native_picker(self):
        self.fixture()
        t = self.term
        t.native_cursor = False
        t.handle(ENTER)
        t.send.assert_called_once_with(ENTER)
        self.assertFalse(self.ui.captured)
        t.native_cursor = True
        self.focus_graph()
        t.handle(ENTER)
        self.assertTrue(self.ui.fullscreen)
        self.b.prompts[7] = self.b.board.thread, "turn"
        self.assertFalse(self.ui.captured)
        t.handle(ESC)
        t.send.assert_called_with(ESC)
        self.b.answered(7)
        self.assertTrue(self.ui.captured)
        t.handle(ESC)
        self.assertTrue(self.ui.captured)
        t.handle(ESC)
        self.assertFalse(self.ui.captured)
        self.b.turn = "running"
        t.handle(ESC)
        self.assertTrue(self.ui.workspace)
        self.assertEqual(t.send.call_count, 2)
        self.assertEqual(self.ui.composer.work, (2,))

    async def test_focus_command_during_fragmented_resize_keeps_the_slash(self):
        self.fixture()
        t = self.term
        t.size, t.overlay = (19, 148, 0), False
        # Codex hides the cursor while repainting. Each PTY read may end
        # before the composer cursor and the synchronized update return.
        with patch("terminal.emit"):
            for command in ("/decision", "/decisions"):
                t.send.reset_mock()
                t.child_output(b"\033[?2026h\033[?25l")
                t.keys = command
                t.consume()
                t.child_output(b"\033[16;12H\033[?25h\033[?2026l")
                t.handle(ENTER)
                self.assertTrue(self.ui.captured)
                self.assertEqual(
                    "".join(call.args[0] for call in t.send.call_args_list),
                    command + "\x7f" * len(command),
                )
                t.handle(ESC)

    async def test_picker_visibility_commits_at_the_end_of_a_frame(self):
        self.fixture()
        t = self.term
        t.size, t.overlay = (19, 148, 0), False
        with patch("terminal.emit"):
            t.child_output(b"\033[?2026h\033[?25l\033[?2026l\033[?2026h\033[?25h")
            self.assertFalse(t.native_cursor)
            t.keys = "/decision\r"
            t.consume()
            self.assertFalse(self.ui.captured)
            self.assertEqual(
                "".join(c.args[0] for c in t.send.call_args_list), "/decision\r"
            )
            t.child_output(b"\033[?2026l")
            self.assertTrue(t.native_cursor)
            t.child_output(b"\033[?25l")
            self.assertFalse(t.native_cursor)
            t.child_output(b"\033[?25h")
            self.assertTrue(t.native_cursor)

    async def test_no_partial_cursor_state_at_any_pty_boundary(self):
        self.fixture()
        t = self.term
        t.size, t.overlay = (19, 148, 0), False
        repaint = b"\033[?2026h\033[?25l\033[2J\033[16;3H\033[?25h\033[?2026l"
        picker = b"\033[?2026h\033[?25l\033[?2026h\033[?2026l"
        with patch("terminal.emit"):
            for frame in (repaint, picker):
                for cut in range(1, len(frame)):
                    t.child_output(frame[:cut])
                    self.assertTrue(t.native_cursor, (frame, cut))
                    t.child_output(frame[cut:])
                    self.assertEqual(t.native_cursor, frame == repaint)
                    self.assertIsNone(t.frame_cursor)
                    t.child_output(b"\033[?25h")


if __name__ == "__main__":
    unittest.main()
