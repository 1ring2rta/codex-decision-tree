"""A single local TUI connection. Leave unrelated messages (including deltas) as bytes."""

import asyncio
import json
import re
import sqlite3
from uuid import uuid4
from websockets.exceptions import ConnectionClosed

from board import Board, RULES, OFF, clean, processed

CONTEXT = "codex_decisions"
THREADS = {"thread/start", "thread/resume", "thread/fork"}
TURNS = {"turn/start", "turn/steer"}
ERRORS = (ValueError, KeyError, TypeError, OSError, sqlite3.Error)
METHOD = re.compile(rb'"method"\s*:\s*"([^"]+)"')
CLIENT_METHODS = {m.encode() for m in THREADS | TURNS | {"initialize"}}
OBSERVE = {b"turn/started", b"turn/completed", b"thread/closed"}


def encode(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()


class Bridge:
    def __init__(self, home, ui):
        self.home, self.ui = home, ui
        self.board = None
        self.turn = None
        self.pending = {}
        self.submissions = {}
        self.foreign_context = {}
        self.writer = None
        self.tracking = False
        self.experimental = False
        self.generation = 0

    def select(self, thread):
        if self.board and self.board.thread == thread:
            return
        self.board = None
        self.turn = None
        self.foreign_context = {}
        self.tracking = False
        try:
            if thread:
                self.board = Board(self.home, thread)
        finally:
            self.ui.select(self.board)

    def context(self, params):
        # The v2 field replaces the complete set. Preserve other client entries.
        supplied = params.get("additionalContext")
        if supplied is not None:
            self.foreign_context = supplied
        if CONTEXT in self.foreign_context or not self.experimental:
            return False
        active = self.board.enabled
        if not active and not self.tracking:
            return False
        self.tracking = active
        params["additionalContext"] = {
            **self.foreign_context,
            CONTEXT: {"kind": "application", "value": RULES if active else OFF},
        }
        return True

    def client(self, raw):
        match = METHOD.search(raw, 0, 192)
        if match and match[1] not in CLIENT_METHODS:
            return raw
        data = json.loads(raw)
        method, params = data.get("method"), data.get("params") or {}
        if method == "initialize":
            self.experimental = bool(
                (params.get("capabilities") or {}).get("experimentalApi")
            )
        if (
            method in THREADS
            and not params.get("ephemeral")
            and not params.get("isolatedDynamicTools")
        ):
            self.generation += 1
            self.pending[data["id"]] = self.generation
        if (
            method in TURNS
            and self.board
            and params.get("threadId") == self.board.thread
        ):
            if self.context(params):
                return encode(data)
        return raw

    def server(self, raw):
        # Avoid JSON decoding the high-volume token, tool and progress streams.
        match = METHOD.search(raw, 0, 128)
        if match and match[1] not in OBSERVE:
            return True
        if not match and not (self.pending or self.submissions):
            return True
        data = json.loads(raw)
        method, req = data.get("method"), data.get("id")
        if not method and req in self.submissions:
            if "error" in data:
                self.reject(req)
            else:
                self.submissions.pop(req)
            return False
        if not method and req in self.pending:
            generation = self.pending.pop(req)
            thread = (data.get("result") or {}).get("thread") or {}
            if generation == self.generation and thread and not thread.get("ephemeral"):
                self.select(thread["id"])
                for turn in reversed(thread.get("turns") or []):
                    if turn.get("status") == "inProgress":
                        self.turn = turn["id"]
                        break
            return True
        params = data.get("params") or {}
        if not self.board or params.get("threadId") != self.board.thread:
            return True
        if method == "turn/started":
            self.turn = params["turn"]["id"]
        elif method == "turn/completed" and params["turn"]["id"] == self.turn:
            self.turn = None
        elif method == "thread/closed":
            self.select(None)
        return True

    async def tool(self, reader, writer):
        try:
            try:
                thread, args = json.loads(await asyncio.wait_for(reader.readline(), 5))
                if not self.board or thread != self.board.thread or not self.tracking:
                    raise ValueError("Decision tracking is off for this thread")
                seq = self.board.seq
                result = self.board.record(args)
                if seq != self.board.seq:
                    self.ui.notice("")
            except ERRORS as exc:
                result = {"error": str(exc)}
            writer.write(encode(result) + b"\n")
            await writer.drain()
        finally:
            writer.close()

    def reject(self, req):
        board, old, edit = self.submissions.pop(req)
        try:
            board.change(edit, correction=old["correction"], processed=processed(old))
        except ERRORS:
            # Never overwrite a later edit or a reply already incorporated by Main.
            pass
        if board is self.board:
            self.ui.notice("Send failed. Check the thread.")

    def correct(self, row, text):
        if (
            not self.writer
            or self.writer.is_closing()
            or self.pending
            or self.submissions
        ):
            raise ValueError("Busy. Please retry shortly.")
        text = clean(text, 1200)
        edit = self.board.change(row, correction=text, processed=True)
        msg = f"> D{edit['id']:02} {row['value']['decision']} (revision {edit['revision']})\n{text}"
        params = dict(
            threadId=self.board.thread,
            input=[dict(type="text", text=msg, text_elements=[])],
        )
        if self.turn:
            params["expectedTurnId"] = self.turn
        self.context(params)
        req = "decisions-" + str(uuid4())
        self.submissions[req] = self.board, row, edit
        request = dict(
            id=req, method="turn/steer" if self.turn else "turn/start", params=params
        )
        try:
            self.writer.write(encode(request) + b"\n")
        except (OSError, RuntimeError) as exc:
            self.reject(req)
            raise ValueError("Send failed. Check the thread.") from exc

    async def relay(self, ws, app):
        if self.writer is not None:
            await ws.close()
            return
        self.writer = app.stdin

        async def upstream():
            async for data in ws:
                raw = data.encode() if isinstance(data, str) else data
                try:
                    raw = self.client(raw)
                except ERRORS:
                    self.ui.notice("Could not attach instructions")
                app.stdin.write(raw + b"\n")
                await app.stdin.drain()

        async def downstream():
            async for raw in app.stdout:
                try:
                    if not self.server(raw):
                        continue
                except ERRORS:
                    self.ui.notice("Unable to update the sidebar")
                await ws.send(raw, text=True)

        tasks = [asyncio.create_task(f()) for f in (upstream, downstream)]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        except (ConnectionClosed, BrokenPipeError, ConnectionResetError):
            pass
        finally:
            self.writer = None
            for req in list(self.submissions):
                self.reject(req)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
