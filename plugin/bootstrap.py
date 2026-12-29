"""Read scoped, verifiable items from the native transcript."""

import asyncio
from collections import defaultdict
from dataclasses import dataclass, field
import json
import re
from uuid import uuid4


HISTORY_RULES = """For this first map only, you may save a still-applicable constraint you can already quote exactly from an earlier user message in this thread. Add source="history" to that new intent. Check later instructions for changes. Never use a summary, inferred preference, secret or permission. If verification fails, retry without the unverified quote."""
# The native transcript editor can return a graph message as ordinary text.
# Recognize a whole header line, including a header in its own text part.
MAP_ACTION = re.compile(
    r"^\s*(?:Ask|Edit|Review)[ \t]+[DC][0-9]+(?:[ \t]*\+[ \t]*[DC][0-9]+)*[ \t]*(?:[\r\n]|\Z)"
)
UNAVAILABLE = "Cannot verify earlier messages. Retry without historical quotes."
UNVERIFIED = "Could not verify an earlier user quote. Omit it and retry."


def proposals(intents):
    """Only new quotes can point at history. The caller never supplies an ID."""
    if not isinstance(intents, list) or len(intents) > 8:
        raise ValueError("Expected up to 8 intents")
    quotes = set()
    for item in intents:
        if not isinstance(item, dict) or "source" not in item:
            continue
        quote = item.get("quote")
        if (
            item["source"] != "history"
            or set(item) - {"source", "quote"} not in ({"project"}, {"nodes"})
            or ("project" in item and item["project"] is not True)
            or not isinstance(quote, str)
            or not quote.strip()
            or len(quote) > 240
        ):
            raise ValueError("Use source=history only on a new, exact quotation")
        quotes.add(quote)
    return quotes


def ordinary_text(item):
    """Exclude attachments, command envelopes and non-user items."""
    if not isinstance(item, dict) or item.get("type") != "userMessage":
        return ""
    content = item.get("content")
    if (
        not isinstance(content, list)
        or len(content) != 1
        or not isinstance(content[0], dict)
        or content[0].get("type") != "text"
    ):
        return ""
    text = content[0].get("text")
    if (
        not isinstance(text, str)
        or text.lstrip().startswith(("/", "<"))
        or MAP_ACTION.match(text)
    ):
        return ""
    return text


@dataclass(frozen=True, slots=True)
class VerifiedQuote:
    """The matched item is private to this write. Only its turn is stored."""

    turn: str
    text: str = field(repr=False)


async def verify(quotes, current, read):
    """Locate candidates in summaries and verify each quote in its original item."""
    matches = {}
    cursor = None
    for _ in range(4):
        page = await read(
            "thread/turns/list",
            sortDirection="desc",
            cursor=cursor,
            limit=32,
            itemsView="summary",
            deferImages=True,
        )
        for turn in page["data"][:32]:
            if not isinstance(turn, dict):
                continue
            ref = turn.get("id")
            if (
                not isinstance(ref, str)
                or not ref.strip()
                or ref == current
                or turn.get("status") != "completed"
                or not isinstance(turn.get("items"), list)
            ):
                continue
            for item in reversed(turn["items"]):
                text = ordinary_text(item)
                if not text:
                    continue
                key = item.get("id")
                if not isinstance(key, str) or not key:
                    continue
                for quote in quotes:
                    if quote in text:
                        matches.setdefault(quote, (ref, key))
        if len(matches) == len(quotes):
            break
        cursor = page.get("nextCursor")
        if not isinstance(cursor, str) or not cursor:
            break

    if len(matches) != len(quotes):
        raise ValueError(UNVERIFIED)
    by_turn = defaultdict(set)
    for ref, key in matches.values():
        by_turn[ref].add(key)
    verified = {}
    for ref, keys in by_turn.items():
        result = await read(
            "thread/items/read", turnId=ref, itemIds=sorted(keys), deferImages=True
        )
        for entry in result["data"]:
            if not isinstance(entry, dict) or entry.get("turnId") != ref:
                continue
            item = entry.get("item")
            text = ordinary_text(item)
            if not text:
                continue
            for quote, target in matches.items():
                if target == (ref, item.get("id")) and quote in text:
                    verified[quote] = VerifiedQuote(ref, text)
    if len(verified) != len(quotes):
        raise ValueError(UNVERIFIED)
    return verified


class PrivateReads:
    """Correlate private App Server reads without forwarding replies to the TUI."""

    def __init__(self):
        self.prefix = f"decisions-source-{uuid4()}-"
        self.marker = self.prefix.encode()
        self.pending = {}

    def close(self):
        for future in self.pending.values():
            if not future.done():
                future.set_result(None)

    def consume(self, raw):
        # A server may put the response ID after a large result. Also swallow
        # late replies to a cancelled or timed-out read, in either field order.
        if self.marker not in raw:
            return False
        data = json.loads(raw)
        req = data.get("id")
        if (
            data.get("method")
            or not isinstance(req, str)
            or not req.startswith(self.prefix)
        ):
            return False
        future = self.pending.get(req)
        if future and not future.done():
            future.set_result(data.get("result") if "error" not in data else None)
        return True

    async def request(self, writer, method, **params):
        req = self.prefix + str(uuid4())
        future = self.pending[req] = asyncio.get_running_loop().create_future()
        try:
            frame = dict(id=req, method=method, params=params)
            writer.write(json.dumps(frame).encode() + b"\n")
            result = await future
        finally:
            self.pending.pop(req, None)
        if not isinstance(result, dict):
            raise ValueError(UNAVAILABLE)
        return result


class HistoryReader(PrivateReads):
    async def read(self, thread, writer, method, **params):
        result = await self.request(writer, method, threadId=thread, **params)
        if not isinstance(result.get("data"), list):
            raise ValueError(UNAVAILABLE)
        return result

    async def final_reply(self, thread, writer, turn, item_id):
        """Fetch one assistant item. Older boards only know the turn."""
        error = "Original reply unavailable. Keep the excerpt."
        try:
            async with asyncio.timeout(2):
                if item_id is not None:
                    result = await self.read(
                        thread,
                        writer,
                        "thread/items/read",
                        turnId=turn,
                        itemIds=[item_id],
                        deferImages=True,
                    )
                else:
                    result = await self.read(
                        thread,
                        writer,
                        "thread/items/list",
                        turnId=turn,
                        sortDirection="desc",
                        limit=1,
                        deferImages=True,
                        deferOutput=dict(commandExecution=True, mcpToolCall=True),
                    )
        except (TimeoutError, OSError, RuntimeError, ValueError) as exc:
            raise ValueError(error) from exc
        rows = result["data"]
        entry = rows[0] if len(rows) == 1 else None
        item = entry.get("item") if isinstance(entry, dict) else None
        if (
            not isinstance(item, dict)
            or entry.get("turnId") != turn
            or item.get("type") != "agentMessage"
            or item.get("phase") not in (None, "final_answer")
            or (item_id is not None and item.get("id") != item_id)
            or not isinstance(item.get("text"), str)
        ):
            raise ValueError(error)
        return item["text"]

    async def lookup(self, quotes, thread, turn, writer, check):
        async def read(method, **params):
            check()
            result = await self.read(thread, writer, method, **params)
            check()
            return result

        try:
            async with asyncio.timeout(2):
                return await verify(quotes, turn, read)
        except (TimeoutError, OSError, RuntimeError) as exc:
            raise ValueError(UNAVAILABLE) from exc
