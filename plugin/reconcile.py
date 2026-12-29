"""Check durable evidence against the turns a host still owns after a resume."""

import asyncio
from contextlib import closing
from dataclasses import dataclass, replace
import json
import sqlite3
from uuid import UUID


UNVERIFIED = "Read-only · Cannot verify conversation history. Resume to retry."


def sources(db, *, trial=False):
    """Find source IDs without loading the transcript or any answer text."""
    tables = {
        r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    local = set()
    if "turn_sources" in tables:
        local.update(t for t, in db.execute("SELECT turn FROM turn_sources"))
    if "patch_paths" in tables:
        local.update(t for t, in db.execute("SELECT DISTINCT turn FROM patch_paths"))
    if "intent_edits" in tables:
        local.update(t for t, in db.execute("SELECT editor FROM intent_edits"))

    # Older trials inherited cards and quotations without their transcript.
    # Count only known local edits and replies when their origins are ambiguous.
    if "trial_origins" in tables or not (trial or "inherited_intents" in tables):
        if "intents" in tables:
            local.update(t for t, in db.execute("SELECT turn FROM intents"))
        if "intent_edits" in tables:
            local.update(t for t, in db.execute("SELECT source FROM intent_edits"))
        if "components" in tables and any(
            row[1] == "reply_meta"
            for row in db.execute("PRAGMA table_info(components)")
        ):
            for (raw,) in db.execute("SELECT reply_meta FROM components"):
                meta = json.loads(raw)
                if not isinstance(meta, dict):
                    raise ValueError(UNVERIFIED)
                if turn := meta.get("turn"):
                    local.add(turn)
        if "answer_history" in tables:
            local.update(t for t, in db.execute("SELECT turn FROM answer_history"))
    for name in ("trial_origins", "reverted_turns"):
        if name in tables:
            local.difference_update(t for t, in db.execute(f"SELECT turn FROM {name}"))
    if any(not isinstance(t, str) or not t.strip() for t in local):
        raise ValueError(UNVERIFIED)
    return frozenset(local)


def mark_inherited(db):
    """Keep the foreign origins of a trial even across a subsequent full fork."""
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='trial_origins'").fetchone():
        return
    local = sources(db, trial=True)
    db.execute("CREATE TABLE trial_origins(turn TEXT PRIMARY KEY)")
    db.executemany(
        "INSERT INTO trial_origins VALUES(?)", ((t,) for t in sources(db) - local)
    )


@dataclass(frozen=True, slots=True)
class Withdrawal:
    thread: str
    expected: frozenset[str]
    missing: frozenset[str]
    revision: str | None

    def check_resume(self, result):
        thread = result["thread"]
        if (
            thread.get("id") != self.thread
            or result.get("itemsRevision") != self.revision
        ):
            raise ValueError(UNVERIFIED)
        if not self.missing:
            return
        if thread.get("historyMode") != "paginated" or "itemsRevision" not in result:
            raise ValueError(UNVERIFIED)
        # After a rewind the server can report a null revision. Never
        # contradict a turn actually returned with the successful resume.
        page = result.get("initialTurnsPage") or {}
        for rows in (thread.get("turns"), page.get("data")):
            if any(row["id"] in self.missing for row in rows or ()):
                raise ValueError(UNVERIFIED)

    def extend(self, turns):
        """Keep further confirmed edits pending until an explicit on."""
        return replace(self, missing=self.missing | self.expected.intersection(turns))

    def check_board(self, db, *, trial):
        if sources(db, trial=trial) != self.expected:
            raise ValueError(UNVERIFIED)


async def _pages(read, thread, direction):
    """Read turn headers with a stable revision and no overlapping pages."""
    cursor = revision = None
    visited = set()
    seen = set()
    while True:
        page = await read(
            "thread/turns/list",
            threadId=thread,
            cursor=cursor,
            limit=100,
            sortDirection=direction,
            itemsView="notLoaded",
        )
        if not isinstance(page, dict) or "itemsRevision" not in page:
            raise ValueError(UNVERIFIED)
        if cursor is None:
            revision = page["itemsRevision"]
            if revision is not None and (not isinstance(revision, str) or not revision):
                raise ValueError(UNVERIFIED)
        elif page.get("itemsRevision") != revision:
            raise ValueError(UNVERIFIED)
        headers = page.get("data")
        if not isinstance(headers, list) or "nextCursor" not in page:
            raise ValueError(UNVERIFIED)
        ids = []
        for header in headers:
            key = header.get("id") if isinstance(header, dict) else None
            if not isinstance(key, str) or not key.strip() or key in seen:
                raise ValueError(UNVERIFIED)
            seen.add(key)
            ids.append(key)
        cursor = page["nextCursor"]
        if cursor is not None:
            if (
                not headers
                or not isinstance(cursor, str)
                or not cursor.strip()
                or cursor in visited
            ):
                raise ValueError(UNVERIFIED)
            visited.add(cursor)
        yield ids, revision
        if cursor is None:
            return


async def suffix(read, thread, before):
    """Identify a bounded edit or fork before the host changes its history."""
    async with asyncio.timeout(2):
        newest = []
        async for page, revision in _pages(read, thread, "desc"):
            if before in page and (revision or not newest):
                return set(newest + page[: page.index(before) + 1])
            newest.extend(page)
        if before not in newest:
            return None
        # A previous native edit can leave the revision null. Confirm the
        # complete order before trusting a boundary across multiple pages.
        await _confirm(read, thread, newest, revision)
        return set(newest[: newest.index(before) + 1])


async def _confirm(read, thread, newest, revision):
    oldest = []
    async for page, other in _pages(read, thread, "asc"):
        if revision != other:
            raise ValueError(UNVERIFIED)
        oldest.extend(page)
    if newest != oldest[::-1]:
        raise ValueError(UNVERIFIED)


async def check_history(home, params, read):
    """Stage a change. A rejected open must leave the stored graph untouched."""
    thread = params.get("threadId")
    if not isinstance(thread, str) or not thread:
        raise ValueError(UNVERIFIED)
    if params.get("history") is not None or params.get("path") is not None:
        # A supplied history or file takes precedence over the thread ID.
        # Even a lookup of a nonexistent board could then activate another map.
        raise ValueError(UNVERIFIED)
    db_path = home / "decisions" / str(UUID(thread)) / "board.sqlite3"
    if not db_path.is_file():
        return None
    with closing(
        sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.25)
    ) as db:
        db.execute("BEGIN")
        known = sources(db, trial=(db_path.parent / "trial").is_file())
    if not known:
        return None
    async with asyncio.timeout(2):
        newest = []
        missing = set(known)
        async for page, revision in _pages(read, thread, "desc"):
            missing.difference_update(page)
            if not missing:
                # Partial data can prove presence, never absence.
                break
            newest.extend(page)
        if missing:
            await _confirm(read, thread, newest, revision)
        return Withdrawal(thread, known, frozenset(missing), revision)
