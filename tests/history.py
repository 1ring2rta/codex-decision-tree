"""Thread-local evidence, prompt edits and private App Server reads."""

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
from bootstrap import HISTORY_RULES, proposals, verify
from board import Board, ORGANIZE
from bridge import Bridge, GOAL_INTRO, encode
from panel import Panel
from registration import DISABLED, IN_USE, UNVERIFIED
import reconcile

QUOTE = "Score participants equally."
LOCAL = "Keep recordings local."
CURRENT = "Organize the existing project."
HISTORY = dict(quote=QUOTE, source="history", nodes=[1])
DECISION = dict(decision="Split by subject", reason="Avoid overlap", impact="New folds")


def message(text=QUOTE, key="msg"):
    return dict(id=key, type="userMessage", content=[dict(type="text", text=text)])


def completed(*items, turn="earlier"):
    return dict(id=turn, status="completed", items=list(items))


class Evidence(unittest.IsolatedAsyncioTestCase):
    def test_proposals_identify_only_new_exact_quotes(self):
        self.assertEqual(
            proposals([HISTORY, HISTORY, dict(quote=LOCAL, project=True)]), {QUOTE}
        )
        for invalid in (
            dict(HISTORY, source="user"),
            dict(HISTORY, turn="spoofed"),
            dict(HISTORY, id=1, revision=2),
            dict(HISTORY, project=True),
            dict(quote=QUOTE, source="history", project=False),
            dict(HISTORY, quote=" " * 12),
            dict(HISTORY, quote="x" * 241),
            dict(HISTORY, quote=["fake"]),
            dict(id=1, revision=2, source="history", retire=True),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                proposals([invalid])
        with self.assertRaises(ValueError):
            proposals([HISTORY] * 9)

    async def test_ignore_commands_other_roles_attachments_and_split_quotes(self):
        good = message()
        items = [
            None,
            {},
            dict(good, content=None),
            dict(good, content=[None]),
            dict(good, content=good["content"] + [dict(type="image")]),
            dict(good, content=[dict(type="image", text=QUOTE)]),
            dict(good, type="agentMessage"),
            dict(good, type="contextCompaction"),
            dict(good, type="developerMessage"),
            dict(good, type="commandExecution"),
            message("Score participants "),
            message("equally."),
            message(QUOTE.lower()),
            *[
                message(prefix + QUOTE)
                for prefix in (
                    " /goal ",
                    "<instructions>",
                    "Ask D01 + C02\n",
                    "Edit D01\n",
                    "Review D02\n",
                    "  Ask C01+D02\r\n",
                    "\tEdit D100  \r\n",
                    "\nReview D02 + D01\t\n",
                )
            ],
        ]
        turns = [
            None,
            dict(completed(), items=None),
            completed(*items),
            completed(good, turn="now"),
            *[
                dict(completed(good), status=status)
                for status in ("inProgress", "failed", "interrupted")
            ],
        ]
        read = AsyncMock(return_value=dict(data=turns))
        with self.assertRaisesRegex(ValueError, "Omit"):
            await verify({QUOTE}, "now", read)
        self.assertEqual(read.await_count, 1)

    async def test_summary_is_not_evidence_or_authority_for_the_turn_or_item(self):
        candidate = dict(turnId="earlier", item=message())
        for actual in (
            None,
            {},
            dict(candidate, turnId="other"),
            *[
                dict(candidate, item=item)
                for item in (
                    None,
                    message(LOCAL),
                    message(key="other"),
                    dict(message(), type="agentMessage"),
                    message("/goal " + QUOTE),
                    message(" Edit D01\r\n" + QUOTE),
                )
            ],
        ):
            with self.subTest(actual=actual), self.assertRaisesRegex(
                ValueError, "Omit"
            ):
                read = AsyncMock(
                    side_effect=[dict(data=[completed(message())]), dict(data=[actual])]
                )
                await verify({QUOTE}, "now", read)

    async def test_recent_exact_match_and_grouped_reads(self):
        first = message("Intro. " + QUOTE, "a")
        second = message(LOCAL, "b")
        read = AsyncMock(
            side_effect=[
                dict(
                    data=[completed(first, second, turn="new"), completed(message())],
                    nextCursor="more",
                ),
                dict(data=[dict(turnId="new", item=m) for m in (first, second)]),
            ]
        )
        found = await verify({LOCAL, QUOTE}, "now", read)
        self.assertEqual(
            {q: v.turn for q, v in found.items()}, {QUOTE: "new", LOCAL: "new"}
        )
        self.assertEqual(found[QUOTE].text, "Intro. " + QUOTE)
        self.assertNotIn("Intro.", repr(found))
        self.assertEqual(read.await_count, 2)
        read.assert_awaited_with(
            "thread/items/read", turnId="new", itemIds=["a", "b"], deferImages=True
        )

    async def test_limit_four_pages_and_stop_before_reading_partial_matches(self):
        read = AsyncMock(
            return_value=dict(
                data=[completed(message())] * 32 + [completed(message(LOCAL))],
                nextCursor="more",
            )
        )
        with self.assertRaisesRegex(ValueError, "Omit"):
            await verify({LOCAL, QUOTE}, "now", read)
        self.assertEqual(read.await_count, 4)
        for call in read.await_args_list:
            self.assertEqual(call.args, ("thread/turns/list",))
            self.assertEqual(call.kwargs["limit"], 32)
            self.assertEqual(call.kwargs["itemsView"], "summary")
            self.assertTrue(call.kwargs["deferImages"])


class Activation(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.ui = Panel(Mock(), graph_native=True)
        self.ui.bridge = self.b = Bridge(self.home, self.ui)
        self.b.experimental = self.b.native = True
        self.b.writer = Mock()
        self.b.writer.is_closing.return_value = False
        self.open()

    def open(self, *, history=True):
        self.thread = str(uuid4())
        self.b.select(self.thread)
        self.b.has_history = history
        self.ui.command("on")

    def submit(self, text=CURRENT, *, steer=False):
        params = dict(threadId=self.thread, input=message(text)["content"])
        if steer:
            params["expectedTurnId"] = "now"
        raw = self.b.client(
            encode(
                dict(
                    id=11, method="turn/steer" if steer else "turn/start", params=params
                )
            )
        )
        fields = json.loads(raw)["params"]["additionalContext"]
        rules = fields["codex_decisions"]["value"]
        self.assertNotIn(ORGANIZE, rules)
        self.assertNotIn(HISTORY_RULES, rules)
        return fields.get("codex_decisions_map", {}).get("value", "")

    def event(self, method, **params):
        self.b.server(
            encode(dict(method=method, params=dict(threadId=self.thread, **params)))
        )

    def ack(self):
        self.b.server(encode(dict(id=11, result=dict(turn=dict(id="now")))))
        self.event("turn/started", turn=dict(id="now"))

    def deliver(self, text=CURRENT):
        self.event("item/completed", turnId="now", item=message(text))

    def start(self):
        self.assertIn(HISTORY_RULES, self.submit())
        self.ack()
        self.deliver()
        self.assertTrue(self.b.opening)

    async def test_recalled_graph_messages_stay_out_of_compacted_user_quotes(self):
        self.start()
        for header in ("Edit D01", " Ask C05 + D02", "Review D02\t"):
            self.deliver(header + "\r\n" + QUOTE)
        instruction = "Review D02 before launch.\n" + LOCAL
        self.deliver(instruction)
        self.event("item/completed", turnId="now", item=dict(type="contextCompaction"))
        self.assertEqual(self.ui.composer.compacted, (CURRENT, instruction))

    async def record(self, *intents, thread=None):
        reader = asyncio.StreamReader()
        reader.feed_data(
            encode(
                [
                    thread or self.thread,
                    dict(decisions=[DECISION], intents=list(intents)),
                ]
            )
            + b"\n"
        )
        reader.feed_eof()
        out = Mock(drain=AsyncMock())
        await self.b.tool(reader, out)
        return json.loads(out.write.call_args.args[0])

    def test_empty_new_thread_and_reenabled_map_never_grant_history(self):
        self.open(history=False)
        self.assertNotIn(HISTORY_RULES, self.submit())
        self.ack()
        self.deliver()
        self.assertIsNone(self.b.opening)
        self.event("turn/completed", turn=dict(id="now", status="completed"))
        self.ui.command("on")
        self.assertIn(ORGANIZE, self.submit())
        self.assertNotIn(HISTORY_RULES, self.submit())

    async def test_only_matching_delivery_consumes_the_invitation_once(self):
        self.assertNotIn(ORGANIZE, self.submit("/compact"))
        self.assertIn(HISTORY_RULES, self.submit())
        self.b.server(encode(dict(id=11, error=dict(code=-1))))
        self.assertTrue(Board(self.home, self.thread).first_map)
        self.b.select(None)
        self.b.select(self.thread)
        self.assertIn(HISTORY_RULES, self.submit())
        self.ack()
        self.deliver("Another input.")
        self.assertIn("first map", (await self.record(HISTORY))["error"])
        self.assertTrue(self.b.board.first_map)
        self.deliver()
        self.assertTrue(self.b.opening)
        self.assertFalse(Board(self.home, self.thread).organize)
        self.assertIn("off", (await self.record(HISTORY, thread=str(uuid4())))["error"])
        self.event("turn/completed", turn=dict(id="now", status="completed"))
        self.ui.command("on")
        self.assertNotIn(HISTORY_RULES, self.submit())
        self.ack()
        self.deliver()
        self.assertIn("first map", (await self.record(HISTORY))["error"])
        self.b.writer.write.assert_not_called()

    async def test_history_fragment_needs_its_own_source_in_the_verified_item(self):
        self.start()
        short = dict(quote="participants equally", project=True, source="history")
        original = message("Private remark. " + QUOTE)
        extra = message("Elsewhere, weight participants equally.", "other")
        summary = message(QUOTE + " Also weight participants equally.")

        def answer(raw):
            request = json.loads(raw)
            if request["method"] == "thread/turns/list":
                data = [completed(extra, summary)]
            else:
                data = [dict(turnId="earlier", item=m) for m in (extra, original)]
            self.assertFalse(
                self.b.server(encode(dict(result=dict(data=data), id=request["id"])))
            )

        self.b.writer.write.side_effect = answer
        failed = await self.record(short, HISTORY)
        self.assertIn("independent", failed["error"])
        self.assertNotIn("Private", str(failed))
        self.assertFalse(self.b.board.rows)
        self.assertFalse(self.b.board.intents)
        original = message(
            "Private remark. " + QUOTE + " Also weight participants equally."
        )
        result = await self.record(HISTORY, short)
        self.assertEqual(len(result["saved_intents"]), 2)
        self.assertNotIn("Private", str(result))
        self.assertNotIn(b"Private remark", self.b.board.db.read_bytes())
        self.assertTrue(self.b.board.intents[2]["project"])

    async def test_private_reads_and_mixed_atomic_attribution(self):
        self.start()
        item = message("Unrelated content. " + QUOTE)

        def answer(raw):
            request = json.loads(raw)
            self.assertEqual(request["params"]["threadId"], self.thread)
            self.assertNotIn(QUOTE.encode(), raw)
            if request["method"] == "thread/turns/list":
                data = [completed(item)]
            else:
                self.assertEqual(request["method"], "thread/items/read")
                data = [dict(turnId="earlier", item=item)]
            # Put the ID after the body to exercise late field order.
            response = encode(dict(result=dict(data=data), id=request["id"]))
            self.assertFalse(self.b.server(response))

        self.b.writer.write.side_effect = answer
        result = await self.record(HISTORY, dict(quote=CURRENT, project=True))
        self.assertEqual(len(result["saved_intents"]), 2)
        self.assertEqual(self.b.writer.write.call_count, 2)
        self.assertNotIn("Unrelated", str(result))
        self.assertNotIn(b"Unrelated", self.b.board.db.read_bytes())
        with closing(sqlite3.connect(self.b.board.db)) as db:
            self.assertEqual(
                dict(db.execute("SELECT quote,turn FROM intents")),
                {QUOTE: "earlier", CURRENT: "now"},
            )

    async def test_current_or_unverified_quotes_do_not_trigger_implicit_search(self):
        self.start()
        result = await self.record(dict(quote=QUOTE, nodes=[1]))
        self.assertIn("current user", result["error"])
        self.assertFalse(self.b.board.rows)
        result = await self.record(dict(quote=CURRENT, nodes=[1]))
        self.assertIn("saved_intents", result)
        self.b.writer.write.assert_not_called()

    async def test_unsupported_reads_leave_board_untouched_and_allow_retry(self):
        self.start()
        for fields in (
            dict(error=dict(code=-32601)),
            dict(result=None),
            dict(result=dict(data={})),
            dict(result=dict(data=[])),
        ):
            self.b.writer.write.side_effect = lambda raw: self.b.server(
                encode(dict(id=json.loads(raw)["id"], **fields))
            )
            self.assertIn(
                "error", await self.record(HISTORY, dict(quote=CURRENT, project=True))
            )
            self.assertFalse(self.b.board.rows)
            self.assertFalse(self.b.board.intents)
            self.assertFalse(self.b.history.pending)
        self.assertIn("saved", await self.record())

    async def test_timeout_late_reply_and_ordinary_notifications(self):
        self.start()
        deadline = asyncio.timeout(0)
        with patch("bootstrap.asyncio.timeout", return_value=deadline):
            result = await self.record(HISTORY)
        self.assertIn("Retry", result["error"])
        self.assertFalse(self.b.history.pending)
        req = json.loads(self.b.writer.write.call_args.args[0])["id"]
        self.assertFalse(
            self.b.server(
                encode(dict(result=dict(data=[completed(message())]), id=req))
            )
        )
        self.assertTrue(
            self.b.server(
                encode(dict(method="item/agentMessage/delta", params=dict(delta=req)))
            )
        )
        self.assertTrue(self.b.server(encode(dict(id=42, result=dict(text=req)))))

    async def test_clear_during_initial_setup_removes_pending_and_current_evidence(
        self,
    ):
        self.start()
        self.assertIn(
            "saved_intents", await self.record(dict(quote=CURRENT, project=True))
        )
        started = asyncio.Event()
        self.b.writer.write.side_effect = lambda raw: started.set()
        pending = asyncio.create_task(self.record(HISTORY))
        await asyncio.wait_for(started.wait(), 1)
        self.ui.command("clear")
        self.ui.key("y")
        self.assertIn("error", await asyncio.wait_for(pending, 1))
        self.assertFalse(self.b.board.rows)
        self.assertFalse(self.b.board.intents)
        self.assertFalse(self.b.composer.user_texts)
        self.assertFalse(self.b.composer.recent)
        self.assertIn("error", await self.record(dict(quote=CURRENT, project=True)))
        self.ui.command("undo")
        self.assertEqual(list(self.b.board.rows), [1])
        self.assertEqual(self.b.board.intents[1]["quote"], CURRENT)
        self.assertIn("first map", (await self.record(HISTORY))["error"])
        self.b.writer.write.assert_called_once()

    async def test_disconnect_aborts_pending_reads_and_forgets_private_inputs(self):
        self.start()
        writer = self.b.writer
        self.b.writer = None
        stream = asyncio.StreamReader()

        async def idle():
            await asyncio.Event().wait()
            yield b""

        relay = asyncio.create_task(
            self.b.relay(idle(), Mock(stdin=writer, stdout=stream))
        )
        started = asyncio.Event()
        writer.write.side_effect = lambda raw: started.set()
        pending = asyncio.create_task(self.record(HISTORY))
        await asyncio.wait_for(started.wait(), 1)
        stream.feed_eof()
        await asyncio.wait_for(relay, 1)
        self.assertIn("error", await asyncio.wait_for(pending, 1))
        self.assertFalse(self.b.history.pending)
        self.assertFalse(self.b.tracking)
        self.assertFalse(self.b.opening)
        self.assertFalse(self.b.composer.user_texts)
        self.assertFalse(self.b.board.rows)

    async def test_in_flight_read_expires_on_delivery_revert_end_switch_or_off(self):
        for action in ("steer", "revert", "end", "switch", "off"):
            with self.subTest(action=action):
                self.open()
                self.start()
                original = self.b.board
                started = asyncio.Event()
                self.b.writer.write.side_effect = lambda raw: started.set()
                pending = asyncio.create_task(self.record(HISTORY))
                await asyncio.wait_for(started.wait(), 1)
                req = json.loads(self.b.writer.write.call_args.args[0])["id"]
                if action == "steer":
                    self.submit("New direction.", steer=True)
                    self.b.server(encode(dict(id=11, result=dict(turnId="now"))))
                    self.assertTrue(self.b.opening)
                    self.deliver("New direction.")
                elif action == "revert":
                    self.event("thread/reverted")
                elif action == "end":
                    self.event(
                        "turn/completed", turn=dict(id="now", status="interrupted")
                    )
                elif action == "switch":
                    self.b.select(str(uuid4()))
                else:
                    self.ui.command("off")
                self.assertIn("error", await asyncio.wait_for(pending, 1))
                self.assertFalse(self.b.history.pending)
                self.assertFalse(
                    self.b.server(
                        encode(dict(id=req, result=dict(data=[completed(message())])))
                    )
                )
                original.refresh()
                self.assertFalse(original.rows)
                self.assertFalse(original.intents)


class ToolSettings(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.thread = str(uuid4())
        self.ui = Panel(Mock(), graph_native=True)
        self.ui.bridge = self.b = Bridge(self.home, self.ui)
        self.b.writer = Mock()
        self.b.experimental = self.b.start_graph = True
        self.b.tool_config = {"command": "/adapter"}
        self.config = {}
        self.reads = []
        self.b.writer.write.side_effect = self.answer

    def answer(self, raw):
        request = json.loads(raw)
        method, params = request["method"], request["params"]
        self.reads.append((method, params))
        if method == "thread/read":
            self.assertEqual(params, dict(threadId=self.thread, includeTurns=False))
            result = dict(thread=dict(id=self.thread, cwd="/saved"))
        else:
            self.assertEqual(method, "config/read")
            result = dict(config=self.config)
        self.assertFalse(self.b.server(encode(dict(result=result, id=request["id"]))))

    def opened(self, req, thread=None):
        result = dict(thread=dict(id=thread or self.thread, cwd="/saved"))
        self.assertTrue(self.b.server(encode(dict(id=req, result=result))))

    async def open_goal(self):
        await self.b.from_client(encode(dict(id=1, method="thread/start", params={})))
        self.opened(1)
        self.b.writer.is_closing.return_value = False
        self.b.writer.reset_mock()
        self.b.writer.write.side_effect = lambda raw: self.assertFalse(
            self.b.server(encode(dict(id=json.loads(raw)["id"], result={})))
        )

    async def goal(self, req=2, **changes):
        params = dict(threadId=self.thread, origin="user", status="active")
        params.update(changes)
        raw = encode(dict(id=req, method="thread/goal/set", params=params))
        self.assertEqual(await self.b.from_client(raw), raw)

    async def test_goal_instructions_are_static_private_and_retained_once(self):
        await self.open_goal()
        board = self.b.board
        enabled = board.flag.read_bytes()
        await self.goal(objective="Private objective", tokenBudget=500)
        self.b.writer.write.assert_called_once()
        request = json.loads(self.b.writer.write.call_args.args[0])
        self.assertEqual(request["method"], "thread/inject_items")
        item = dict(
            type="message",
            role="developer",
            content=[dict(type="input_text", text=GOAL_INTRO)],
        )
        self.assertEqual(
            request["params"],
            dict(
                threadId=self.thread,
                items=[dict(item=item, retention="alwaysInThread")],
            ),
        )
        self.assertFalse(self.b.tracking)
        self.assertTrue(board.organize)
        self.assertEqual(board.flag.read_bytes(), enabled)
        self.assertFalse(self.b.inputs)
        self.assertFalse(self.b.registration.pending)
        self.b.select(self.thread)
        await self.goal()
        self.b.writer.write.assert_called_once()
        self.b.select(str(uuid4()))
        self.ui.command("on")
        await self.goal(threadId=self.b.board.thread)
        self.assertEqual(self.b.writer.write.call_count, 2)

    async def test_unrelated_or_unverified_goals_do_not_change_history(self):
        await self.open_goal()
        for params in [
            dict(origin=None),
            dict(origin="automatic"),
            dict(status="paused"),
            dict(status=None, tokenBudget=10),
            dict(threadId=str(uuid4())),
            dict(req="tui-dynamic-2"),
        ]:
            await self.goal(**params)
        for key, value in [
            ("experimental", False),
            ("tool_config", None),
            ("composer", None),
            ("sides", {"side"}),
            ("foreign_context", {"codex_decisions": {}}),
            ("foreign_context", {"decision_context": {}}),
        ]:
            with patch.object(self.b, key, value):
                await self.goal()
        with patch.object(self.b.board, "read_only", DISABLED):
            await self.goal()
        self.ui.command("off")
        await self.goal()
        self.b.writer.write.assert_not_called()

    async def test_goal_survives_an_unsupported_or_unconfirmed_injection(self):
        await self.open_goal()
        answer = self.b.writer.write.side_effect
        self.b.writer.write.side_effect = None
        with patch("bridge.asyncio.timeout", return_value=asyncio.timeout(0)):
            await self.goal()
        req = json.loads(self.b.writer.write.call_args.args[0])
        self.assertFalse(self.b.registration.pending)
        self.assertFalse(self.b.server(encode(dict(id=req["id"], result={}))))
        self.b.writer.write.side_effect = lambda raw: self.assertFalse(
            self.b.server(
                encode(dict(id=json.loads(raw)["id"], error={"code": -32601}))
            )
        )
        await self.goal()
        self.assertIn("unconfirmed", self.ui.message)
        self.assertTrue(self.b.board.enabled)
        self.b.writer.write.side_effect = answer
        await self.goal()
        await self.goal()
        self.assertEqual(self.b.writer.write.call_count, 3)

    async def test_resume_rechecks_the_project_and_preserves_the_saved_map(self):
        board = Board(self.home, self.thread)
        board.toggle(True)
        board.record(dict(decisions=[DECISION]))
        saved = board.flag.read_bytes()
        self.config = dict(mcp_servers=dict(codex_decisions=dict(enabled=False)))
        request = dict(method="thread/resume", params=dict(threadId=self.thread))
        raw = encode(dict(id=1, **request))
        self.assertEqual(await self.b.from_client(raw), raw)
        self.assertEqual(
            self.reads[-1], ("config/read", dict(includeLayers=False, cwd="/saved"))
        )
        self.opened(1)
        self.assertEqual(self.ui.message, DISABLED)
        self.assertIsNone(self.b.composer)
        self.assertFalse(self.b.board.enabled)
        self.ui.command("")
        self.assertTrue(self.ui.focus)
        self.assertIn(1, self.b.board.rows)
        for command in ("on", "clear", "undo"):
            self.ui.command(command)
            self.assertEqual(self.ui.message, DISABLED)
        with self.assertRaisesRegex(ValueError, "disabled"):
            self.b.board.clear(self.b.board.seq)
        self.assertEqual(board.flag.read_bytes(), saved)
        for method in ("turn/start", "turn/steer"):
            raw = encode(
                dict(
                    id=10,
                    method=method,
                    params=dict(threadId=self.thread, input=message()["content"]),
                )
            )
            self.assertEqual(await self.b.from_client(raw), raw)
        self.assertEqual(len(self.reads), 2)
        self.config = {}
        restored = await self.b.from_client(encode(dict(id=2, **request)))
        self.assertIn(b"mcp_servers.codex_decisions", restored)
        self.opened(2)
        self.assertTrue(self.b.board.enabled)
        self.assertIn(1, self.b.board.rows)
        self.assertIsNotNone(self.b.composer)
        self.assertEqual(len(self.reads), 3)

    async def test_unverified_settings_never_enable_or_fork_and_off_still_works(self):
        parent = Board(self.home, self.thread)
        parent.toggle(True)
        self.b.select(self.thread)
        for config in (None, [], dict(mcp_servers=None), dict(mcp_servers=[])):
            self.config = config
            raw = encode(
                dict(
                    id=1,
                    method="thread/fork",
                    params=dict(threadId=self.thread, cwd="/other"),
                )
            )
            self.assertEqual(await self.b.from_client(raw), raw)
            self.assertEqual(self.reads[-1][1]["cwd"], "/other")
            self.assertEqual(self.b.pending[1].read_only, UNVERIFIED)
        child = str(uuid4())
        self.opened(1, child)
        self.assertFalse(self.b.board.path.exists())
        raw = encode(
            dict(id=2, method="thread/resume", params=dict(threadId=self.thread))
        )
        self.assertEqual(await self.b.from_client(raw), raw)
        self.opened(2)
        self.ui.command("off")
        self.assertTrue(self.ui.stock_requested)
        self.assertTrue(parent.stock.is_file())
        self.assertFalse(parent.enabled)

    async def test_only_the_latest_successful_foreground_open_affects_tracking(self):
        for source in ("thread_title", "tui_side_chat", "guardian_review"):
            raw = encode(
                dict(id=0, method="thread/start", params=dict(threadSource=source))
            )
            self.assertEqual(await self.b.from_client(raw), raw)
        self.assertFalse(self.reads)
        self.config = dict(mcp_servers=dict(codex_decisions=dict(command="user")))
        raw = encode(dict(id=1, method="thread/start", params={}))
        self.assertEqual(await self.b.from_client(raw), raw)
        self.assertEqual(self.b.pending[1].read_only, IN_USE)
        self.config = {}
        await self.b.from_client(encode(dict(id=2, method="thread/start", params={})))
        self.opened(2)
        self.opened(1, str(uuid4()))
        self.assertTrue(self.b.board.enabled)
        self.assertEqual(self.b.board.thread, self.thread)
        self.config = dict(mcp_servers=dict(codex_decisions={}))
        await self.b.from_client(raw)
        self.b.server(encode(dict(id=1, error=dict(code=-1))))
        self.assertTrue(self.b.board.enabled)

    async def test_failed_or_late_config_reads_stay_private(self):
        raw = encode(dict(id=1, method="thread/start", params={}))
        self.b.writer.write.side_effect = None
        with patch("registration.asyncio.timeout", return_value=asyncio.timeout(0)):
            self.assertEqual(await self.b.from_client(raw), raw)
        req = json.loads(self.b.writer.write.call_args.args[0])
        self.assertEqual(req["params"]["cwd"], ".")
        self.assertFalse(self.b.registration.pending)
        self.assertFalse(
            self.b.server(encode(dict(result=dict(config={}), id=req["id"])))
        )
        self.opened(1)
        self.assertEqual(self.ui.message, UNVERIFIED)
        self.assertFalse(self.b.board.path.exists())
        self.b.writer.write.side_effect = lambda data: self.b.server(
            encode(
                dict(id=json.loads(data)["id"], error=dict(message="private detail"))
            )
        )
        self.assertEqual(await self.b.from_client(raw), raw)
        self.assertEqual(self.b.pending[1].read_only, UNVERIFIED)

    async def test_resume_never_attaches_a_saved_map_via_a_different_history(self):
        saved = Board(self.home, self.thread)
        saved.toggle(True)
        saved.record(dict(decisions=[DECISION]))
        for overrides in (
            {},
            dict(threadId=str(uuid4()), path="/other"),
            dict(threadId=str(uuid4()), history=[]),
        ):
            params = dict(cwd="/project", **overrides)
            raw = encode(dict(id=0, method="thread/resume", params=params))
            self.assertEqual(await self.b.from_client(raw), raw)
            self.opened(0)
            self.assertEqual(self.b.board.read_only, reconcile.UNVERIFIED)
            self.assertIsNone(self.b.composer)
            self.assertTrue(saved.enabled)
            self.assertEqual(self.reads[-1][0], "config/read")

    async def test_dormant_chat_reports_conflicts_only_on_request(self):
        self.b.start_graph = False
        self.config = dict(mcp_servers=dict(codex_decisions=dict(command="/user")))
        await self.b.from_client(encode(dict(id=1, method="thread/start", params={})))
        self.opened(1)
        self.assertFalse(self.ui.message)
        self.assertFalse(self.ui.visible)
        self.assertFalse(self.ui.captured)
        self.ui.command("")
        self.assertEqual(self.ui.message, IN_USE)
        self.assertTrue(self.ui.captured)
        self.ui.key("\x1b")
        self.assertFalse(self.ui.captured)
        self.assertFalse(self.b.board.path.exists())

    async def test_failed_tool_keeps_drafts_and_native_turn_state(self):
        await self.b.from_client(encode(dict(method="thread/start", id=1, params={})))
        self.opened(1)
        board = self.b.board
        board.record(dict(decisions=[DECISION]))
        self.ui.command("")
        self.ui.project.select(1)
        self.ui.project.act("edit")
        self.ui.text = "Use a different split"
        self.b.turn = "live"
        self.b.prompts[2] = (self.thread, "live")
        self.b.tracking = True

        def status(thread, name="codex_decisions", state="failed"):
            params = dict(
                threadId=thread, name=name, status=state, error="private detail"
            )
            self.assertTrue(
                self.b.server(
                    encode(
                        dict(method="mcpServer/startupStatus/updated", params=params)
                    )
                )
            )

        status(str(uuid4()))
        status(None)
        status(self.thread, "unrelated")
        status(self.thread, state="ready")
        self.assertTrue(board.enabled)
        self.assertTrue(self.b.tracking)
        status(self.thread)
        self.assertEqual(self.ui.text, "Use a different split")
        self.assertNotIn("private detail", self.ui.message)
        self.assertTrue(self.b.native_prompt)
        self.assertEqual(self.b.turn, "live")
        self.assertTrue(self.ui.workspace)
        self.assertTrue(board.tracking_requested)
        self.assertFalse(board.enabled)
        self.assertFalse(self.b.tracking)
        self.assertIsNone(self.b.composer)
        with self.assertRaisesRegex(ValueError, "did not start"):
            self.b.ready()
        raw = encode(
            dict(
                id=3,
                method="turn/steer",
                params=dict(threadId=self.thread, input=message()["content"]),
            )
        )
        self.assertEqual(await self.b.from_client(raw), raw)
        self.assertTrue(Board(self.home, self.thread).enabled)


class Rewind(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.thread = str(uuid4())
        self.ui = Panel(Mock(), graph_native=True)
        self.ui.bridge = self.b = Bridge(self.home, self.ui)
        self.b.writer = Mock()
        self.b.experimental = True
        self.b.select(self.thread)
        self.ui.command("on")
        self.board = self.b.board
        self.board.record(dict(decisions=[DECISION]))
        c = self.b.composer
        c.use([1])
        for turn in ("preserved", "edited", "later"):
            c.project(turn, 128000)
            c.reply = "reply to " + turn
            c.finish(turn, True)
        self.raw = encode(
            dict(
                id=0,
                method="thread/revert",
                params=dict(threadId=self.thread, beforeTurnId="edited"),
            )
        )

    def page(self, *ids, cursor=None, revision="head"):
        return dict(
            data=[dict(id=t) for t in ids], itemsRevision=revision, nextCursor=cursor
        )

    def serve(self, *pages):
        queue = iter(pages)

        def answer(raw):
            request = json.loads(raw)
            if request["method"] == "config/read":
                result = dict(config={})
            else:
                self.assertEqual(request["method"], "thread/turns/list")
                self.assertEqual(request["params"]["itemsView"], "notLoaded")
                self.assertEqual(request["params"]["threadId"], self.thread)
                result = next(queue)
            self.assertFalse(
                self.b.server(encode(dict(result=result, id=request["id"])))
            )

        self.b.writer.write.side_effect = answer

    def finish(self, thread=None, **fields):
        fields = fields or dict(result=dict(thread=dict(id=thread or self.thread)))
        self.assertTrue(self.b.server(encode(dict(id=0, **fields))))

    def available(self):
        return set(self.b.composer.history(1).excerpts)

    async def resume(self, *pages, req=0, **params):
        self.b.tool_config = {"command": "/adapter"}
        self.serve(*pages)
        raw = encode(
            dict(
                id=req,
                method="thread/resume",
                params=dict(threadId=self.thread, cwd="/project", **params),
            )
        )
        return await self.b.from_client(raw)

    def resumed(self, revision=None, *, req=0, **kwargs):
        thread = dict(id=self.thread, historyMode="paginated")
        thread.update(kwargs)
        result = dict(thread=thread, itemsRevision=revision)
        self.assertTrue(self.b.server(encode(dict(id=req, result=result))))

    def stored(self):
        board = Board(self.home, self.thread)
        with closing(sqlite3.connect(board.db)) as db:
            return reconcile.sources(db)

    async def test_resume_recovers_original_quotes_and_unowned_discussions_once(self):
        # No turn_sources entry exists for the initial quote or the question.
        self.board.record(
            dict(decisions=[], intents=[dict(quote=QUOTE, project=True)]),
            turn="original",
            texts=(QUOTE,),
        )
        self.board.record(
            dict(
                decisions=[],
                intents=[dict(id=1, revision=1, quote=LOCAL, project=True)],
            ),
            turn="edited",
            texts=(LOCAL,),
        )
        parts = self.b.composer.parts
        note = parts.add(1, self.board.rows[1], "Keep this note")
        ask = parts.add(note, self.board.rows[1], "Withdraw this", "sent")
        parts.finish(ask, "done", "Local answer", turn="question")
        original = self.stored()
        self.assertEqual(
            original, {"original", "preserved", "edited", "later", "question"}
        )
        request = await self.resume(
            self.page("replacement", "preserved", cursor="older", revision=None),
            self.page("original", revision=None),
            self.page("original", cursor="newer", revision=None),
            self.page("preserved", "replacement", revision=None),
        )
        self.assertIn(b"mcp_servers.codex_decisions", request)
        self.assertEqual(self.stored(), original)
        self.resumed()
        self.assertEqual(self.stored(), {"original", "preserved"})
        self.assertEqual(self.available(), {"preserved"})
        self.assertEqual(self.ui.parts.items[note]["text"], "Keep this note")
        self.assertEqual(self.ui.parts.items[ask]["state"], "reverted")
        self.assertEqual(self.ui.parts.items[ask]["answer"], "Local answer")
        restored = dict(id=1, revision=3, quote=QUOTE, project=True)
        self.assertEqual(self.b.board.intents[1], restored)
        self.assertEqual(self.b.composer.work, (1,))
        self.b.writer.write.reset_mock()
        await self.resume(self.page("preserved", "original", cursor="more"))
        self.resumed("head")
        # Once all known IDs are found, skip any older pages and all writes.
        self.assertEqual(self.b.writer.write.call_count, 2)
        self.assertEqual(self.b.board.intents[1], restored)

    async def test_absence_requires_two_complete_consistent_views(self):
        one = self.page("preserved")
        first = self.page("preserved", cursor="next")
        original = self.stored()
        for pages in (
            (dict(data=[]),),
            (dict(data=[], nextCursor=None),),
            (self.page(" "),),
            (self.page("preserved", "preserved"),),
            (self.page(cursor="next"),),
            (first, self.page("more", cursor="next")),
            (first, self.page("more", revision="other")),
            (first, one),
            (one, self.page("edited")),
            (one, self.page("preserved", revision=None)),
            (self.page("new", "preserved"), self.page("new", "preserved")),
            (one, None),
        ):
            with self.subTest(pages=pages):
                request = await self.resume(*pages)
                self.assertNotIn(b"mcp_servers.codex_decisions", request)
                self.resumed("head")
                self.assertEqual(self.b.board.read_only, reconcile.UNVERIFIED)
                self.assertIsNone(self.b.composer)
                self.assertTrue(self.b.board.tracking_requested)
                self.assertEqual(self.stored(), original)
        request = await self.resume(one, one)
        self.assertIn(b"mcp_servers.codex_decisions", request)
        self.resumed("head")
        self.assertEqual(self.available(), {"preserved"})

    async def test_resume_rejection_supersession_and_identity_check(self):
        one = self.page("preserved")
        original = self.stored()
        await self.resume(one, one)
        self.finish(error=dict(message="native failure"))
        self.assertIs(self.board, self.b.board)
        await self.resume(one, one, req=1)
        await self.resume(self.page(*original), req=2)
        self.resumed("head", req=2)
        self.resumed("head", req=1)
        self.assertEqual(self.available(), original)
        for params in (dict(path="/other"), dict(history=[])):
            self.assertNotIn(
                b"mcp_servers.codex_decisions", await self.resume(**params)
            )
            self.resumed("head")
            self.assertEqual(self.b.board.read_only, reconcile.UNVERIFIED)
        for version, fields in (
            ("changed", {}),
            ("head", dict(historyMode="legacy")),
            ("head", dict(id=str(uuid4()))),
            ("head", dict(turns=[dict(id="edited")])),
        ):
            await self.resume(one, one)
            self.resumed(version, **fields)
            self.assertEqual(self.b.board.read_only, reconcile.UNVERIFIED)
            self.assertEqual(self.stored(), original)

    async def test_timeout_during_confirmation_keeps_private_headers_private(self):
        self.b.tool_config = {"command": "/adapter"}
        pending = []

        def answer(raw):
            request = json.loads(raw)
            if request["method"] == "config/read":
                result = dict(config={})
            elif request["params"]["sortDirection"] == "desc":
                result = self.page("preserved")
            else:
                pending.append(request["id"])
                return
            self.assertFalse(
                self.b.server(encode(dict(id=request["id"], result=result)))
            )

        self.b.writer.write.side_effect = answer
        raw = encode(
            dict(
                id=0,
                method="thread/resume",
                params=dict(threadId=self.thread, cwd="/project"),
            )
        )
        timeout = asyncio.timeout
        with patch("reconcile.asyncio.timeout", side_effect=lambda _: timeout(0)):
            self.assertEqual(await self.b.from_client(raw), raw)
        self.assertFalse(self.b.registration.pending)
        (req,) = pending
        self.assertFalse(
            self.b.server(encode(dict(id=req, result=self.page("preserved"))))
        )
        self.resumed("head")
        self.assertEqual(self.b.board.read_only, reconcile.UNVERIFIED)
        self.assertEqual(self.stored(), {"preserved", "edited", "later"})

    async def test_concurrent_change_cannot_withdraw_new_evidence(self):
        one = self.page("preserved")
        await self.resume(one, one)
        self.board.record(
            dict(decisions=[], intents=[dict(quote=QUOTE, project=True)]),
            turn="concurrent",
            texts=(QUOTE,),
        )
        self.resumed("head")
        self.assertIsNone(self.b.composer)
        self.assertEqual(self.b.board.read_only, reconcile.UNVERIFIED)
        self.assertEqual(self.stored(), {"concurrent", "preserved", "edited", "later"})

    async def test_disable_keeps_edits_pending_through_a_second_native_rewind(self):
        self.board.disable_native()
        self.b.reopen = True
        original = self.stored()
        await self.resume(
            self.page("edited", "preserved"), self.page("preserved", "edited")
        )
        self.resumed("head")
        self.assertTrue(self.b.board.stock.is_file())
        self.assertIsNone(self.b.composer)
        self.assertEqual(self.stored(), original)
        self.serve(self.page("edited", "preserved"))
        await self.b.prepare_revert(self.raw)
        self.finish()
        self.assertEqual(self.stored(), original)
        self.ui.command("on")
        self.assertFalse(self.b.board.stock.exists())
        self.assertEqual(self.available(), {"preserved"})

    async def test_multiple_pages_without_a_revision_after_an_earlier_rewind(self):
        self.serve(
            self.page("later", cursor="next", revision=None),
            self.page("edited", "preserved", revision=None),
            self.page("preserved", "edited", "later", revision=None),
        )
        await self.b.prepare_revert(self.raw)
        self.finish()
        self.assertEqual(self.available(), {"preserved"})

    async def fork(self, *, req=0, **params):
        params.setdefault("threadId", self.thread)
        raw = encode(dict(method="thread/fork", id=req, params=params))
        await self.b.prepare_fork(self.b.client(raw))

    async def test_partial_fork_applies_the_boundary_only_to_the_new_map(self):
        c = self.b.composer
        note = c.parts.add(1, self.board.rows[1], "Local note")
        ask = c.parts.add(note, self.board.rows[1], "Later question", "sent")
        c.parts.finish(ask, "done", "Later answer", turn="later")
        self.board.record(
            dict(decisions=[], intents=[dict(quote=QUOTE, nodes=[1])]),
            turn="preserved",
            texts=(QUOTE,),
        )
        release = "Drop the scoring rule."
        self.board.record(
            dict(
                decisions=[],
                intents=[
                    dict(id=1, revision=1, retire=True, release_quote=release),
                    dict(quote=LOCAL, project=True),
                ],
            ),
            turn="edited",
            texts=(release + " " + LOCAL,),
        )
        self.serve(self.page("later", cursor="older"), self.page("edited", "preserved"))
        await self.fork(beforeTurnId="edited")
        child = str(uuid4())
        self.assertFalse((self.home / "decisions" / child).exists())
        self.finish(result=dict(thread=dict(id=child, forkedFromId=self.thread)))
        self.assertEqual(self.available(), {"preserved"})
        self.assertEqual(self.ui.parts.items[ask]["state"], "reverted")
        self.assertEqual(self.ui.parts.items[note]["text"], "Local note")
        self.assertEqual(self.b.composer.work, (1,))
        fork = Board(self.home, child)
        self.assertEqual(
            fork.intents, {1: dict(id=1, revision=3, quote=QUOTE, nodes=[1])}
        )
        self.assertFalse(fork.intent_releases)
        self.b.select(self.thread)
        self.assertEqual(self.available(), {"preserved", "edited", "later"})
        self.assertEqual(self.ui.parts.items[ask]["state"], "done")
        self.assertEqual(
            self.b.board.intents, {2: dict(id=2, revision=1, quote=LOCAL, project=True)}
        )
        self.assertEqual(self.b.board.intent_releases[1].quote, release)

    async def test_last_turn_is_inclusive_and_full_fork_needs_no_private_read(self):
        for args, expected in (
            (dict(lastTurnId="edited"), {"preserved", "edited"}),
            (dict(lastTurnId="later"), {"preserved", "edited", "later"}),
            (dict(beforeTurnId="preserved"), set()),
            (
                dict(lastTurnId=None, beforeTurnId=None),
                {"preserved", "edited", "later"},
            ),
        ):
            with self.subTest(args=args):
                self.b.writer.write.reset_mock()
                self.serve(self.page("later", "edited", "preserved"))
                await self.fork(**args)
                self.finish(str(uuid4()))
                self.assertEqual(self.available(), expected)
                self.assertEqual(
                    self.b.writer.write.call_count, int(any(args.values()))
                )
                self.b.select(self.thread)

    async def test_partial_fork_requires_a_verified_source_and_stable_snapshot(self):
        for failure in ("missing", "parent changed", "foreign", "rejected"):
            with self.subTest(failure=failure):
                child = str(uuid4())
                self.serve(
                    self.page("later")
                    if failure == "missing"
                    else self.page("later", "edited")
                )
                await self.fork(beforeTurnId="edited")
                if failure == "parent changed":
                    Board(self.home, self.thread).record(
                        dict(decisions=[dict(DECISION, decision="One more")])
                    )
                if failure == "rejected":
                    self.finish(error=dict(message="failed"))
                    self.assertEqual(self.b.board.thread, self.thread)
                else:
                    parent = str(uuid4()) if failure == "foreign" else self.thread
                    self.finish(result=dict(thread=dict(id=child, forkedFromId=parent)))
                    self.assertEqual(self.b.board.thread, child)
                    self.assertFalse(self.b.board.enabled)
                    self.assertIn("without a map", self.ui.message)
                self.assertFalse((self.home / "decisions" / child).exists())
                self.b.select(self.thread)
                self.assertEqual(self.available(), {"preserved", "edited", "later"})

    async def test_side_or_dynamic_fork_reads_no_history_or_selection(self):
        for fields in (
            dict(ephemeral=True),
            dict(attachToSource=True),
            dict(threadSource="tui_side_chat"),
            dict(req="tui-dynamic-background"),
        ):
            await self.fork(beforeTurnId="edited", **fields)
            self.assertFalse(self.b.pending)
            self.b.writer.write.assert_not_called()
            self.assertIs(self.b.board, self.board)

    async def test_paginated_revert_preserves_earlier_replies_and_local_discussion(
        self,
    ):
        c, board = self.b.composer, self.board
        note = c.parts.add(1, board.rows[1], "Local note")
        ask = c.parts.add(note, board.rows[1], "Withdrawn question", "sent")
        c.parts.finish(ask, "done", "Withdrawn reply", turn="later")
        c.use([ask])
        intent = dict(decisions=[], intents=[dict(quote=QUOTE, project=True)])
        board.record(intent, turn="edited", texts=(QUOTE,))
        self.serve(self.page("later", cursor="older"), self.page("edited", "preserved"))
        await self.b.prepare_revert(self.raw)
        self.assertEqual(self.available(), {"preserved", "later", "edited"})
        self.finish()
        self.assertEqual(self.available(), {"preserved"})
        self.assertEqual(c.work, (ask,))
        self.assertEqual(c.parts.items[ask]["answer"], "Withdrawn reply")
        self.assertEqual(self.ui.parts.items[ask]["state"], "reverted")
        projected = c.project("new", 128000, 1)
        self.assertNotIn("Withdrawn", str(projected))
        self.assertIn("Local note", str(projected))
        self.assertNotIn(QUOTE, str(projected))
        self.assertFalse(Board(self.home, self.thread).intents)
        board.record(intent, turn="new", texts=(QUOTE,))
        self.assertEqual(board.intents[2]["quote"], QUOTE)

    async def test_rejection_foreign_thread_and_disabled_tracking_are_noops(self):
        self.serve(self.page("later", "edited"), self.page("later", "edited"))
        await self.b.prepare_revert(self.raw)
        self.finish(error=dict(message="failed"))
        await self.b.prepare_revert(self.raw)
        self.finish(thread=str(uuid4()))
        self.assertFalse(self.b.reverts)
        self.assertEqual(self.available(), {"preserved", "edited", "later"})
        other = self.raw.replace(self.thread.encode(), str(uuid4()).encode())
        await self.b.prepare_revert(other)
        self.ui.command("off")
        await self.b.prepare_revert(self.raw)
        self.assertEqual(self.b.writer.write.call_count, 2)
        self.assertFalse(self.b.reverts)

    async def test_invalid_or_changing_pages_never_expand_the_edit(self):
        head = self.page("later", cursor="older")
        for pages in [
            [head, self.page("edited", revision="changed")],
            [head, head],
            [self.page("later")],
            [dict(data=[{}, dict(id="edited")])],
            [None],
        ]:
            with self.subTest(pages=pages):
                self.serve(*pages)
                await self.b.prepare_revert(self.raw)
                self.finish()
                self.assertEqual(self.available(), {"preserved", "later"})
                self.assertIn("Only the edited turn", self.ui.message)

    async def test_timeout_never_delivers_private_turn_ids_to_the_tui(self):
        with patch("bootstrap.asyncio.timeout", return_value=asyncio.timeout(0)):
            await self.b.prepare_revert(self.raw)
        self.finish()
        self.assertEqual(self.available(), {"preserved", "later"})
        req = json.loads(self.b.writer.write.call_args.args[0])["id"]
        self.assertFalse(self.b.history.pending)
        self.assertFalse(
            self.b.server(encode(dict(id=req, result=self.page("later", "edited"))))
        )


if __name__ == "__main__":
    unittest.main()
