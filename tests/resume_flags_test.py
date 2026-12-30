"""Resume flag parsing, foreground-only delivery, verification and handoff."""

import asyncio
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / p) for p in ("plugin", "dist/deps")]

from bridge import Bridge, encode
from main import arguments, native_args
from resume_flags import ResumeError, StartupAccount, plan, preview_target


class StartupRead(unittest.IsolatedAsyncioTestCase):
    timeout = dict(code=-32603, message="workspace routing discovery timed out")
    request = encode(dict(id=1, method="account/read", params={}))
    error = encode(dict(id=1, error=timeout))
    success = encode(dict(id=1, result={}))

    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.home = Path(root.name)
        self.uid = str(uuid4())
        self.directory = self.home / "decisions" / self.uid
        self.directory.mkdir(parents=True)
        self.flag = self.directory / "enabled"
        self.flag.touch()
        self.args = ["resume", self.uid]

    def test_exact_enabled_resume_only(self):
        for args in (
            [],
            ["resume"],
            ["resume", "--last"],
            ["resume", "label"],
            ["resume", self.uid.replace("-", "")],
            ["resume", str(uuid4())],
            ["fork", self.uid],
            [*self.args, "prompt"],
            [*self.args, "-a", "never"],
            ["-s", "read-only", *self.args],
        ):
            self.assertIsNone(StartupAccount.for_resume(self.home, args))
        self.assertIsNotNone(
            StartupAccount.for_resume(self.home, ["resume", self.uid.upper()])
        )
        self.flag.unlink()
        self.assertIsNone(StartupAccount.for_resume(self.home, self.args))
        self.flag.touch()
        (self.directory / "stock").touch()
        self.assertIsNone(StartupAccount.for_resume(self.home, self.args))

    async def relay(self, sent, responses, *, enabled=True, broken=False):
        """Use the actual bidirectional relay and compare complete wire bytes."""
        bridge = Bridge(self.home, Mock(workspace=False, project=None))
        stream = asyncio.StreamReader()
        writer = Mock(drain=AsyncMock())
        if broken:
            writer.drain.side_effect = [None, BrokenPipeError()]

        async def outbound():
            for item in sent:
                yield item
            if not enabled:
                self.flag.unlink()
            for item in responses:
                stream.feed_data(item + b"\n")
            stream.feed_eof()
            await asyncio.Event().wait()

        client = AsyncMock()
        client.__aiter__.side_effect = outbound
        startup = StartupAccount.for_resume(self.home, self.args)
        await asyncio.wait_for(
            bridge.relay(client, Mock(stdin=writer, stdout=stream), startup=startup), 2
        )
        self.assertIsNone(bridge.writer)
        return (
            [call.args[0] for call in writer.write.call_args_list],
            [call.args[0] for call in client.send.await_args_list],
        )

    async def unchanged(self, sent, replies, **kw):
        expected = ([x + b"\n" for x in sent], [x + b"\n" for x in replies])
        self.assertEqual(await self.relay(sent, replies, **kw), expected)

    async def test_only_the_exact_read_is_repeated_up_to_four_attempts(self):
        notice = encode(dict(method="account/updated", params={}))
        for key, params in ((1, {}), ("account", dict(refreshToken=False))):
            for failures in range(5):
                first = json.dumps(
                    dict(id=key, method="account/read", params=params)
                ).encode()
                error = encode(dict(id=key, error=self.timeout))
                retries = min(failures, 3)
                final = error if failures == 4 else encode(dict(id=key, result={}))
                sent = [
                    encode(dict(method="initialize", id=0, params={})),
                    encode(dict(method="initialized")),
                    first,
                ]
                writes, replies = await self.relay(
                    sent, [notice, error] * retries + [final]
                )
                self.assertEqual(writes, [x + b"\n" for x in sent + [first] * retries])
                self.assertEqual(replies, [notice + b"\n"] * retries + [final + b"\n"])

    async def test_a_different_error_ends_the_retry_window(self):
        refused = encode(dict(id=1, error=dict(code=-32603, message="Access denied")))
        writes, replies = await self.relay(
            [self.request], [self.error, self.error, refused, self.error]
        )
        self.assertEqual(writes, [self.request + b"\n"] * 3)
        self.assertEqual(replies, [refused + b"\n", self.error + b"\n"])

    async def test_recheck_the_graph_and_client_between_attempts(self):
        for event in ("stock", "disable", "operation"):
            startup = StartupAccount.for_resume(self.home, self.args)
            self.assertTrue(startup.observe(self.request))
            self.assertTrue(startup.response(self.error))
            if event == "operation":
                other = encode(dict(id=2, method="thread/resume", params={}))
                self.assertFalse(startup.observe(other))
            else:
                stock = self.directory / "stock"
                if event == "stock":
                    stock.touch()
                else:
                    self.flag.unlink()
                self.assertFalse(startup.response(self.error))
                stock.unlink(missing_ok=True)
                self.flag.touch()

    async def test_unrelated_errors_and_ambiguous_responses_pass_through(self):
        for reply in (
            self.success,
            encode(dict(id="1", error=self.timeout)),
            encode(dict(id=True, error=self.timeout)),
            encode(dict(id=2, error=self.timeout)),
            encode(dict(id=1, error={**self.timeout, "code": -32602})),
            encode(dict(id=1, error={**self.timeout, "code": -32603.0})),
            encode(dict(id=1, error={**self.timeout, "message": "Request timed out"})),
            encode(dict(id=1, error={**self.timeout, "data": {"other": True}})),
            encode(dict(id=1, result={}, error=self.timeout)),
            encode(dict(id=1, method="app/request", params={})),
            self.error.replace(b'"id":1', b'"id":2,"id":1'),
        ):
            await self.unchanged([self.request], [reply, self.error])

    async def test_a_refresh_or_unknown_request_never_gets_repeated(self):
        for params in (
            None,
            [],
            dict(refreshToken=True),
            dict(refreshToken=0),
            dict(unexpected=False),
        ):
            raw = encode(dict(id=1, method="account/read", params=params))
            await self.unchanged([raw], [self.error])
        for raw in (
            encode(dict(id=True, method="account/read", params={})),
            encode(dict(id=1, method="account/read")),
            encode(dict(id=1, method="account/read", params={}, result={})),
            self.request.replace(b"{}", b'{"refreshToken":true,"refreshToken":false}'),
        ):
            await self.unchanged([raw], [self.error])

    async def test_any_intervening_operation_disarms_the_read(self):
        for method in (
            "thread/read",
            "model/list",
            "account/read",
            "account/login/start",
        ):
            other = encode(dict(id=2, method=method, params={}))
            await self.unchanged([self.request, other], [self.error])
            await self.unchanged([other, self.request], [self.error])
        await self.unchanged([self.request], [self.error], enabled=False)

    async def test_connection_ending_cannot_reopen_or_swallow_an_error(self):
        await self.unchanged([self.request], [])
        writes, replies = await self.relay([self.request], [self.error], broken=True)
        self.assertEqual(writes, [self.request + b"\n"] * 2)
        self.assertEqual(replies, [self.error + b"\n"])


class LocalResume(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.stock = self.home / "package/bin/codex"
        self.stock.parent.mkdir(parents=True)
        self.stock.touch()
        self.manifest = self.stock.parent.parent / "codex-package.json"
        self.install()
        self.thread = str(uuid4())
        self.other = str(uuid4())
        self.ui = Mock(workspace=False, project=None)
        self.bridge = Bridge(self.home, self.ui)
        self.args = ["resume", self.thread, "-a", "never", "-s", "read-only"]
        self.bridge.resume = plan(self.stock, self.args)

    def install(self, **override):
        info = dict(
            layoutVersion=1,
            version="0.180.0",
            variant="codex",
            target="x86_64-unknown-linux-musl",
            entrypoint="bin/codex",
        )
        self.manifest.write_text(json.dumps({**info, **override}))

    def raw(self, key=1, method="thread/resume", **params):
        if method == "thread/resume":
            params.setdefault("threadId", self.thread)
        return encode(dict(id=key, method=method, params=params))

    def reply(self, **settings):
        settings.setdefault("thread", dict(id=self.thread))
        settings.setdefault("approvalPolicy", "never")
        settings.setdefault("sandbox", dict(type="readOnly"))
        return self.bridge.server(encode(dict(id=1, result=settings)))

    def test_only_known_local_layouts_and_explicit_flags(self):
        for fields in (
            dict(version="0.181.0"),
            dict(target="aarch64-unknown-linux-gnu"),
            dict(variant="other"),
            dict(layoutVersion=2),
            dict(entrypoint="../bin/codex"),
        ):
            self.install(**fields)
            self.assertIsNone(plan(self.stock, self.args))
        self.install(version="0.179.0")
        link = self.home / "upstream"
        link.symlink_to(self.stock)
        self.assertEqual(plan(link, self.args).target, self.thread)
        self.manifest.write_text("{")
        self.assertIsNone(plan(self.stock, self.args))
        self.manifest.unlink()
        self.assertIsNone(plan(self.stock, self.args))

    def test_fresh_and_ordinary_invocations_skip_host_lookup(self):
        with patch(
            "resume_flags.supported", side_effect=AssertionError("unused manifest")
        ):
            for args in (
                [],
                ["-s", "read-only"],
                ["resume"],
                ["resume", "--last"],
                ["resume", self.thread, "--", "-s", "read-only"],
                ["-m", "resume", "-s", "read-only"],
                ["-i", "resume", "-a", "never"],
                ["--", "resume", "-s", "read-only"],
                ["fork", self.thread, "-a", "never"],
            ):
                self.assertIsNone(plan(self.stock, args))

    def test_leave_unknown_presets_config_and_invalid_combinations_to_codex(self):
        for extra in (
            ["--remote", "unix:///tmp/other"],
            ["--cloud"],
            ["--add-dir", "/tmp"],
            ["--approve-for-me"],
            ["--dangerously-bypass-approvals-and-sandbox"],
            ["--profile", "another"],
            ["-c", 'sandbox_mode="workspace-write"'],
            ["--config=approval_policy=on-request"],
            ["-c", "network.enabled=true"],
            ["--config", "permissions.other.file_system=restricted"],
            ["--ask-for-approval", "on-request"],
            ["--sandbox=workspace-write"],
            ["-m"],
            ["--unknown"],
            ["--enable", "-a"],
        ):
            with self.subTest(extra=extra):
                self.assertIsNone(plan(self.stock, self.args + extra))
        for invalid in (
            ["-a", "on-failure"],
            ["-s"],
            ["-a=untrusted"],
            ["-s", "other"],
        ):
            self.assertIsNone(plan(self.stock, ["resume", *invalid]))

    def test_preview_survives_only_a_prompt_free_resume_of_its_thread(self):
        resume = ["resume", self.thread]
        address = self.thread + "/D02+C01"
        target = (self.thread, "D02+C01")
        config = ["-c", 'name="two words"', "--config", "flag=true"]
        options = ["-a", "on-request", *config, "-s", "read-only"]
        launch = plan(self.stock, options + resume)
        self.assertEqual(launch.args, config + resume)
        self.assertEqual(preview_target(launch.args, address), target)
        self.assertEqual(preview_target(resume, address), target)
        self.assertEqual(arguments(launch.args)[1], config)
        self.assertIsNone(preview_target(resume, self.thread))
        for args in (
            [],
            ["resume", self.other],
            ["fork", self.thread],
            [*resume, "prompt"],
            ["--last", self.other, *resume],
            ["-c", *resume],
            ["-c", "--config=x", *resume],
            ["-c", "resume", *resume],
            ["-s", "unknown", *resume],
            [*config, "resume", self.other, *resume],
        ):
            self.assertIsNone(preview_target(args, address), args)

    def test_original_arguments_and_separator_are_preserved(self):
        for a in (["-a", "never"], ["-anever"], ["--ask-for-approval=never"]):
            for s in (["-s=read-only"], ["-sread-only"], ["--sandbox", "read-only"]):
                before = ["-c", 'model="resume"', "--no-daemon"]
                after = ["--enable", "goals", "--", "-s", "workspace-write"]
                args = before + a + ["resume", self.thread] + s + after
                initial = args.copy()
                launch = plan(self.stock, args)
                self.assertEqual(args, initial)
                self.assertEqual(launch.args, before + ["resume", self.thread] + after)
                self.assertEqual(
                    launch.fields, dict(approvalPolicy="never", sandbox="read-only")
                )
                client, server = arguments(launch.args)
                self.assertEqual(client[-3:], ["--", "-s", "workspace-write"])
                self.assertEqual(server, ["-c", 'model="resume"', "--enable", "goals"])

    async def test_only_first_foreground_resume_gets_settings(self):
        b = self.bridge
        for raw in (
            self.raw("tui-dynamic-1"),
            self.raw(2, ephemeral=True),
            self.raw(3, threadSource="guardian_review"),
            self.raw(4, "thread/fork", threadSource="tui_side_chat"),
            self.raw(5, "thread/read"),
        ):
            self.assertEqual(await b.from_client(raw), raw)
        self.assertIsNone(b.resume.opening)
        packet = json.loads(
            await b.from_client(self.raw(config={"features.goals": True}))
        )
        self.assertEqual(
            packet["params"],
            dict(
                threadId=self.thread,
                config={"features.goals": True},
                approvalPolicy="never",
                sandbox="read-only",
            ),
        )
        self.assertTrue(self.reply())
        self.assertEqual(b.resume.owner, self.thread)
        for raw in (
            self.raw(6, threadId=self.other),
            self.raw(7),
            self.raw(8, "thread/start"),
        ):
            self.assertEqual(await b.from_client(raw), raw)
        self.assertEqual(b.resume.handoff(self.args, self.thread, False), self.args)
        self.assertEqual(
            b.resume.handoff(self.args, self.other, False), ["resume", self.thread]
        )

    async def test_graph_registration_failure_still_preserves_partial_settings(self):
        b = self.bridge
        b.tool_config = dict(command="mock")
        b.registration.attach = AsyncMock(return_value="read only")
        b.resume = plan(self.stock, ["resume", "--last", "-s", "read-only"])
        raw = self.raw(approvalPolicy=None, config={"other": "keep"})
        request = json.loads(await b.from_client(raw))
        self.assertEqual(
            request["params"],
            dict(
                threadId=self.thread,
                approvalPolicy=None,
                sandbox="read-only",
                config={"other": "keep"},
            ),
        )
        self.assertTrue(self.reply(approvalPolicy="on-request"))
        self.assertTrue(b.board.read_only)

    async def test_stock_picker_receives_original_flags_prompt_and_thread_once(self):
        b = self.bridge
        b.redirect = Mock()
        marker = self.home / "decisions" / self.thread / "stock"
        marker.parent.mkdir(parents=True)
        marker.touch()
        args = ["-a", "never", "resume", "--last", "Verify this."]
        b.resume = plan(self.stock, args)
        self.assertIsNone(await b.from_client(self.raw()))
        b.redirect.assert_called_once_with(self.thread)
        self.assertIsNone(b.resume.opening)
        handoff = b.resume.handoff(args, self.thread, True)
        self.assertEqual(
            native_args(handoff, self.thread, True),
            ["-a", "never", "resume", self.thread, "--", "Verify this."],
        )

    async def test_changed_permissions_are_not_replayed_on_off(self):
        b = self.bridge
        await b.from_client(self.raw())
        self.reply()
        for thread, policy in (
            (self.other, "on-request"),
            (self.thread, "never"),
            (self.thread, "on-request"),
        ):
            notification = dict(
                threadId=thread,
                threadSettings=dict(
                    approvalPolicy=policy, sandboxPolicy=dict(type="readOnly")
                ),
            )
            self.assertTrue(
                b.server(
                    encode(dict(method="thread/settings/updated", params=notification))
                )
            )
            self.assertEqual(
                b.resume.changed, thread == self.thread and policy != "never"
            )
        handoff = b.resume.handoff(self.args, self.thread, False)
        self.assertEqual(
            native_args(handoff, self.thread), ["--no-daemon", "resume", self.thread]
        )

    async def test_foreground_target_must_be_unambiguous(self):
        for raw in (
            self.raw(2, threadId=self.other),
            self.raw(3, threadId=None),
            self.raw(4, path="elsewhere"),
            self.raw(5, history=[]),
            self.raw(6, permissions="example"),
            self.raw(7, approvalPolicy="on-request"),
            self.raw(8, sandbox="workspace-write"),
            self.raw(9, config={"sandbox_mode": "workspace-write"}),
            self.raw(10, "thread/start"),
            self.raw(11, "thread/fork", threadId=self.thread),
        ):
            with self.subTest(raw=raw), self.assertRaises(ResumeError):
                await self.bridge.from_client(raw)
        self.assertIsNone(self.bridge.resume.opening)
        self.assertFalse(self.bridge.pending)

    async def test_server_error_is_preserved_and_settings_are_never_reassigned(self):
        b = self.bridge
        await b.from_client(self.raw())
        self.assertTrue(
            b.server(encode(dict(id=1, error=dict(code=-32602, message="Refused"))))
        )
        self.assertIsNone(b.resume.owner)
        with self.assertRaises(ResumeError):
            await b.from_client(self.raw(2, threadId=self.other))

    async def test_disagreeing_response_cannot_claim_a_board(self):
        for conflict in (
            dict(thread=dict(id=self.other)),
            dict(approvalPolicy="on-request"),
            dict(sandbox=dict(type="workspaceWrite")),
            dict(sandbox=None),
        ):
            self.bridge.resume = plan(self.stock, self.args)
            await self.bridge.from_client(self.raw())
            with self.assertRaises(ResumeError) as raised:
                self.reply(**conflict)
            self.assertEqual(raised.exception.response["id"], 1)
            self.assertIsNone(self.bridge.resume.owner)
            self.assertIsNone(self.bridge.board)

    async def test_picker_and_empty_last_can_start_a_fresh_thread(self):
        for option in ([], ["--last"]):
            self.bridge.resume = plan(
                self.stock, ["resume", *option, "--sandbox=read-only"]
            )
            raw = await self.bridge.from_client(
                self.raw(method="thread/start", threadSource="user")
            )
            params = json.loads(raw)["params"]
            self.assertEqual(params, dict(sandbox="read-only", threadSource="user"))
            self.assertTrue(self.reply())
            self.assertEqual(self.bridge.resume.owner, self.thread)


if __name__ == "__main__":
    unittest.main()
