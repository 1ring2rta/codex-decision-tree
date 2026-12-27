"""Verify and expand ordinary replies already present in a native request."""

import asyncio
from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
import json
import sqlite3
from uuid import uuid4

from components import plain
from context_pages import packed, projected_bytes, reply_cost
from reply_pages import PAGE_BYTES


LIMIT = 400
MAX_REPORTS = 4
GAP = "\n[… omitted …]\n"
UNAVAILABLE = "Cannot verify this reply_detail. Use the current excerpt."
TOO_LARGE = "Details exceed 8 KiB. Narrow match_line or page one turn at a time."


def boundary(text, edge, step):
    """Prefer a line, sentence or word boundary near the requested cut."""
    stop = edge + step * 64
    space = None
    for i in range(edge, stop, step):
        if text[i - 1] in "\n。！？" or text[i] == "\n":
            return i
        if space is None and (text[i - 1].isspace() or text[i].isspace()):
            space = i
    return space or edge


def ends(text):
    size = (LIMIT - len(GAP)) // 2
    return boundary(text, size, -1), boundary(text, len(text) - size, 1)


def excerpt(text):
    if len(text) > LIMIT:
        text = text.strip()
    if len(text) <= LIMIT:
        return plain(text)
    left, right = ends(text)
    head, tail = plain(text[:left]).rstrip(), plain(text[right:]).lstrip()
    return head + GAP + tail if head or tail else ""


def checksum(text):
    return sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def source_ref(text, item):
    """Only store a locator and integrity check for a truncated ordinary reply."""
    if len(text) > LIMIT and len(text.strip()) > LIMIT:
        ref = item if isinstance(item, str) and 0 < len(item) <= 256 else None
        return packed([ref, checksum(text)])


def store(db, turn, owners, epoch, text, item, discussion, targets):
    """Keep the original version index readable by older installations."""
    db.execute(
        """CREATE TABLE IF NOT EXISTS turn_sources(
           turn TEXT PRIMARY KEY, owners TEXT NOT NULL, excerpt TEXT NOT NULL,
           epoch INTEGER NOT NULL, discussion INTEGER, targets TEXT, reply_ref TEXT)"""
    )
    values = turn, packed(owners), excerpt(text), epoch
    ref = source_ref(text, item) if discussion is None else None
    if discussion is None and not targets and not ref:
        db.execute(
            "INSERT OR REPLACE INTO turn_sources(turn,owners,excerpt,epoch) VALUES(?,?,?,?)",
            values,
        )
        return

    # Migrate only when writing a row that needs the additional metadata.
    columns = {r[1] for r in db.execute("PRAGMA table_info(turn_sources)")}
    for column, kind in (
        ("discussion", "INTEGER"),
        ("targets", "TEXT"),
        ("reply_ref", "TEXT"),
    ):
        if column not in columns:
            db.execute(f"ALTER TABLE turn_sources ADD COLUMN {column} {kind}")
    scope = packed(targets) if targets and discussion is None else None
    db.execute(
        """INSERT OR REPLACE INTO turn_sources(
           turn,owners,excerpt,epoch,discussion,targets,reply_ref) VALUES(?,?,?,?,?,?,?)""",
        (*values, discussion, scope, ref),
    )


def sources(board, samples):
    """Resolve every locator from one snapshot before requesting any text."""
    uri = board.db.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=0.25)) as db:
        columns = {r[1] for r in db.execute("PRAGMA table_info(turn_sources)")}
        origin = "reply_ref" if "reply_ref" in columns else "NULL"
        ordinary = "AND discussion IS NULL" if "discussion" in columns else ""
        marks = ",".join("?" for _ in samples)
        rows = db.execute(
            f"SELECT turn, excerpt, {origin} FROM turn_sources WHERE turn IN ({marks}) {ordinary}",
            tuple(samples),
        ).fetchall()
    refs = {}
    for turn, sample, raw in rows:
        if samples[turn] != sample:
            raise ValueError(UNAVAILABLE)
        if raw is None and len(sample) == LIMIT and sample.strip():
            refs[turn] = (None, None)
            continue
        ref = json.loads(raw) if isinstance(raw, str) else None
        if (
            not isinstance(ref, list)
            or len(ref) != 2
            or not (
                ref[0] is None or isinstance(ref[0], str) and 0 < len(ref[0]) <= 256
            )
            or not isinstance(ref[1], str)
            or len(ref[1]) != 64
        ):
            raise ValueError(UNAVAILABLE)
        refs[turn] = ref
    if len(refs) != len(samples):
        raise ValueError(UNAVAILABLE)
    return refs


@dataclass(frozen=True, slots=True)
class Continuation:
    turn: str
    digest: str
    part: int
    offset: int
    cursor: str


@dataclass(frozen=True, slots=True)
class Detail:
    """Only the latest expansion stays in the request. The receipt has no body."""

    plan: dict
    more: Continuation | None = None


def fragment(text):
    """Keep column separators in verified text sent to the model as JSON."""
    return plain(text, keep_tabs=True)


def section(text, offset, budget):
    """Expand the middle. Keep the original conclusion on every page."""
    if not offset and len(text) <= budget:
        full = fragment(text)
        if projected_bytes(full) <= budget:
            return full, None
    left, right = ends(text)
    start = offset or left
    head = fragment(text[:left]) + (GAP if offset else "")
    tail = fragment(text[right:])
    room = budget - projected_bytes(head + GAP + tail)
    end = min(right, start + room)
    while end > start:
        # A quoted angle bracket can take six bytes. Only encode a bounded
        # slice, including when the original answer is several megabytes.
        size = projected_bytes(fragment(text[start:end])) - 2
        if size <= room:
            break
        # Halving also bounds the work on long runs of stripped controls.
        # Three halvings suffice for a worst-case six-byte escape.
        end = start + (end - start) // 2
    if end <= start:
        raise ValueError(UNAVAILABLE)
    if end < right:
        if end - start > 64:
            end = boundary(text, end, -1)
        tail = GAP + tail
    return head + fragment(text[start:end]) + tail, end if end < right else None


def verified(text, sample, digest):
    if not isinstance(text, str) or len(text) <= LIMIT:
        raise ValueError(UNAVAILABLE)
    actual = checksum(text)
    if digest:
        if actual != digest or excerpt(text) != sample or len(text.strip()) <= LIMIT:
            raise ValueError(UNAVAILABLE)
    elif plain(text[:LIMIT]) != sample:
        raise ValueError(UNAVAILABLE)
    return actual


def page(turn, text, actual, more, context, receipt):
    if more and actual != more.digest:
        raise ValueError(UNAVAILABLE)
    part = more.part + 1 if more else 1
    body, offset = section(
        text,
        more.offset if more else None,
        PAGE_BYTES - projected_bytes(turn) - 128,
    )
    continuation = None
    receipt["reply_part"] = part
    if offset:
        continuation = Continuation(turn, actual, part, offset, uuid4().hex)
        receipt["reply_detail"] = continuation.cursor
    if part > 1 or offset:
        context["reply_part"] = dict(turn=turn, index=part, more=bool(offset))
    return body, continuation


def matching_lines(text, needle):
    """Select complete literal matches, retaining the ends without repeating lines."""
    # Scan the original so reported line numbers include leading blank lines.
    # Skip directly to each hit. Never split a multi-megabyte reply into a list.
    clean = text.strip()
    first = text.find(clean[0]) if clean else 0
    last = first + len(clean)
    left, right = ends(clean) if len(clean) > LIMIT else (len(clean), len(clean))
    spans = [(first, first + left)]
    lines = []
    at = line = size = 0
    while (hit := text.find(needle, at)) >= 0:
        start = text.rfind("\n", at, hit) + 1
        start = max(start, at)
        end = text.find("\n", hit)
        if end < 0:
            end = len(text)
        size += end - start + 1
        if size > PAGE_BYTES:
            raise ValueError(TOO_LARGE)
        line += text.count("\n", at, hit) + 1
        lines.append(line)
        spans.append((start, end))
        at = end + 1
    if not lines:
        raise ValueError("No match_line in one or more replies. Check the exact text.")
    spans.append((first + right, last))
    # A match can touch either end or span the original cut. Merge overlaps
    # before cleaning the fragments. Keep adjacent matching rows together.
    # The tail can start before several hits. Merge it in source order
    # so those rows never appear a second time.
    spans.sort()
    parts = []
    left, right = spans[0]
    for start, end in spans[1:]:
        if start > right and not (start == right + 1 and text[right] == "\n"):
            parts.append(fragment(text[left:right]))
            left = start
        else:
            left = min(left, start)
        right = max(right, end)
    parts.append(fragment(text[left:right]))
    return GAP.join(parts), lines


def parse_detail(token, previous):
    if isinstance(token, str):
        more = previous and previous.more
        if more and token == more.cursor:
            return [more.turn], None, more
        turns, needle = [token], None
    elif isinstance(token, dict) and not set(token) - {"turns", "match_line"}:
        turns, needle = token.get("turns"), token.get("match_line")
        if "match_line" in token and not (
            isinstance(needle, str)
            and 1 <= len(needle) <= 128
            and needle.strip()
            and needle.replace("\t", " ").isprintable()
        ):
            raise ValueError("Use a short, nonempty literal for match_line")
    else:
        raise ValueError(UNAVAILABLE)
    if (
        not isinstance(turns, list)
        or not 1 <= len(turns) <= MAX_REPORTS
        or any(not isinstance(t, str) or not 1 <= len(t) <= 128 for t in turns)
        or len(set(turns)) != len(turns)
    ):
        raise ValueError("Use reply_detail with 1 to 4 distinct visible turns")
    return turns, needle, None


async def expand(board, plan, previous, token, read, check, *, targets):
    turns, needle, more = parse_detail(token, previous)
    shown = dict(plan["recalled"])
    if not all(t in targets and t in shown for t in turns):
        raise ValueError(UNAVAILABLE)
    samples = {turn: shown[turn] for turn in turns}
    for sample in samples.values():
        if (
            not sample
            or len(sample) > LIMIT
            or (len(sample) < LIMIT and GAP not in sample)
        ):
            raise ValueError(UNAVAILABLE)
    refs = sources(board, samples)
    check()
    context, receipt, bodies = plan["context"].copy(), {}, {}
    continuation = None
    room = PAGE_BYTES - len(',"prior_replies":[]')
    # The MCP transport has a five-second deadline. Bound the entire set
    # and release each original before reading another large answer.
    async with asyncio.timeout(3):
        for turn in turns:
            item, digest = refs[turn]
            original = await read(turn, item)
            check()
            actual = verified(original, samples[turn], digest)
            if not digest:
                receipt["verified_by"] = "turn_and_prefix"
            if isinstance(token, str):
                body, continuation = page(
                    turn,
                    original.strip() if digest else original,
                    actual,
                    more,
                    context,
                    receipt,
                )
            else:
                if needle:
                    body, lines = matching_lines(original, needle)
                    context.setdefault("reply_lines", []).append(
                        dict(turn=turn, lines=lines)
                    )
                else:
                    original = original.strip()
                    if len(original) > room:
                        raise ValueError(TOO_LARGE)
                    body = fragment(original)
                room -= reply_cost(turn, plan["reply_nodes"][turn], body)
                if room < 0:
                    raise ValueError(TOO_LARGE)
            bodies[turn] = body
            del original

    if isinstance(token, dict):
        receipt["expanded_reply_count"] = len(bodies)
        if needle:
            rows = context["reply_lines"]
            if projected_bytes(dict(reply_lines=rows)) > room:
                raise ValueError(TOO_LARGE)
            receipt["matched_line_count"] = sum(len(row["lines"]) for row in rows)
    replies = [[t, bodies.get(t, s)] for t, s in plan["recalled"]]
    updated = dict(plan, context=context, recalled=replies)
    return Detail(updated, continuation), receipt
