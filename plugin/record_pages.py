"""Bound whole-map and review reads before Codex can clip a tool result."""

from bisect import bisect_right
from uuid import uuid4

from context_pages import (
    RECORD_LIMIT,
    REPAIR_BYTES,
    citations,
    review_inputs,
    review_window,
    tool_bytes as size,
)
from graph import LiveParents, is_key, label, processed, related_links
from wording import mark_wording


PAGE_BYTES = 8192
# Keep the outer Code Mode text wrapper inside the review response budget.
REVIEW_BYTES = PAGE_BYTES - 64
# Reserve the header, 64-bit counts, next_after_id and all three initial
# review cursors even when Code Mode quotes the result a second time.
BODY_BYTES = PAGE_BYTES - 288


def listed_count(packet):
    """The receipt total includes choices represented by one example."""
    return packet["total"] - packet.get("unavailable_count", 0)


def preview_repair(board, plan):
    """Short reads need no map index or review of other cards' citations."""
    record = dict(
        id=plan.id,
        revision=plan.revision,
        status="preview",
        keep=list(plan.keep),
        connect=list(plan.connect),
        disconnect=list(plan.disconnect),
    )
    if size(record) <= BODY_BYTES:
        return record
    pages = board.record_pages
    key = ("workspace_repair", plan.id)
    if key in pages.heads:
        return pages.heads[key]
    return pages.split(record, key[0], BODY_BYTES)


def describe(rows, number, review, losses):
    row = rows[number]
    if reason := row.get("result_hold"):
        return dict(
            id=number, revision=row["revision"], status="unavailable", reason=reason
        )
    result = dict(
        id=number,
        revision=row["revision"],
        decision=row["value"]["decision"],
        processed=processed(row),
        aligned=row["aligned"],
        key=is_key(row),
    )
    mark_wording(result, row)
    for field in ("needs_review", "retired"):
        if row.get(field):
            result[field] = True
    if row.get("key_override") is not None:
        result["key_source"] = "user"
    # Keep the citation state on the first page even when a long reason,
    # correction or dependency list spills into record_cursor.
    result.update(
        review_inputs(row, rows, losses) if review else citations(row, losses)
    )
    result["correction"] = row["correction"]
    for field, value in row["value"].items():
        if field not in ("stage", "key") and field not in result:
            result[field] = value
    if row.get("derived_from"):
        result["derived_from"] = list(map(label, row["derived_from"]))
    if row.get("link_hint") and (links := related_links(rows, row)):
        result["links"] = links
    return result


def split_fields(fields):
    """Keep text intact. Only an array too large for its own page needs slices."""
    batch = {}
    room = BODY_BYTES
    for name, value in fields.items():
        cost = size({name: value}) + 2
        if cost > room and batch:
            yield dict(fields=batch)
            batch, room = {}, BODY_BYTES
        if cost <= room:
            batch[name] = value
            room -= cost
            continue
        if not isinstance(value, list):
            raise ValueError("Decision field exceeds the page size")
        # A large join can have thousands of IDs. Walk each ID once and
        # never advertise a partial edge list as the complete field.
        offset = 0
        available = BODY_BYTES - size({name: []})
        remaining = available
        for index, element in enumerate(value):
            cost = size(element) + 2
            if cost > available:
                raise ValueError("Decision entry exceeds the page size")
            if cost > remaining:
                yield dict(
                    fields={name: value[offset:index]}, offset=offset, total=len(value)
                )
                offset, remaining = index, available
            remaining -= cost
        yield dict(fields={name: value[offset:]}, offset=offset, total=len(value))
    if batch:
        yield dict(fields=batch)


class OpenReviews:
    """The still open subset of the review IDs delivered to one turn."""

    def __init__(self, board, version, chat, graph, path=None):
        self.version = version
        self.graph = graph
        self.path = path
        self.key = "open-" + uuid4().hex
        self.active = []
        receipts = {} if path else chat.copy()
        if graph:
            receipts[graph[1]] = graph[0]
        if not receipts:
            return
        records = board.record_pages.for_path(path)
        pending = records.review_ids(board.reviews)
        if path:
            # The user may have opened a pending report and Main may
            # already have confirmed it before recovering this review.
            self.targets = path.describe(pending.get(path.receipt, ()))
        for receipt, n in reversed(receipts.items()):
            try:
                board.check_review(board.rows, (n, receipt))
            except ValueError:
                continue
            count = len(pending.get(receipt, ()))
            unavailable = records.unavailable.get(receipt, 0)
            if board.selection_rows[n].get("result_hold"):
                continue
            if count > unavailable or (not path and n in board.intent_reviews):
                self.active.append((n, receipt, count, unavailable))

    def page(self, board, cursor):
        start = 0
        if cursor != "current":
            token, _, suffix = cursor.partition(":")
            if not (
                token == self.key
                and suffix.isascii()
                and suffix.isdecimal()
                and 0 < int(suffix) < len(self.active)
                and suffix == str(int(suffix))
            ):
                raise ValueError(
                    'Reviews changed. Read again with review_cursor="current".'
                )
            start = int(suffix)
        items = []
        packet = dict(open_reviews=items, review_total=len(self.active))
        room = REPAIR_BYTES - 64 - size(dict(packet, review_cursor="0" * 56))
        for n, receipt, count, unavailable in self.active[start : start + RECORD_LIMIT]:
            row = board.selection_rows[n]
            item = dict(
                id=n, revision=row["revision"], review_id=receipt, review_count=count
            )
            if unavailable:
                item["unavailable_count"] = unavailable
            if self.graph == (n, receipt):
                item["graph_edit"] = True
            if self.path:
                item.update(self.targets)
            elif n in board.intent_reviews:
                item["detached_quotes"] = True
            if not row.get("needs_review"):
                text = row["value"]["decision"]
                field = "decision" if len(text) <= 240 else "decision_preview"
                item[field] = text[:240]
                if field == "decision":
                    mark_wording(item, row)
            room -= size(item) + 2
            if room < 0:
                break
            items.append(item)
        end = start + len(items)
        if end < len(self.active):
            packet["review_cursor"] = f"{self.key}:{end}"
        return packet


class RecordPages:
    """One board snapshot. Index IDs once and render only the requested page."""

    def __init__(self, rows, losses=None, *, stored=None, repair=None, ids=None):
        self.rows = rows
        self.stored = rows if stored is None else stored
        self.losses = losses
        self.repair = repair
        self.ids = sorted(rows if ids is None else ids)
        self.path = self.scoped = None
        self.by_review = None
        self.unavailable = {}
        self.windows = {}
        self.input_changes = {}
        self.heads = {}
        self.details = {}

    def for_path(self, path):
        """Keep a separate page index and detail cursors for the current path."""
        if not path:
            return self
        if self.path is not path:
            self.path = path
            members = path.members(LiveParents(self.stored))
            self.scoped = RecordPages(
                self.rows,
                self.losses,
                stored=self.stored,
                repair=self.repair,
                ids={path.source, *members}.intersection(self.rows),
            )
        return self.scoped

    def review_ids(self, reviews):
        if self.by_review is None:
            self.by_review = {}
            for n in self.ids:
                # Holds change the projection, not membership. Settled rows
                # can still carry an old review_owner after confirmation.
                row = self.stored[n]
                if change := row.get("review_input_change"):
                    if not row.get("retired") and (span := row.get("review_span")):
                        self.input_changes[span[0]] = change
                owner = reviews.receipt(row)
                if reviews.includes(row, owner):
                    self.by_review.setdefault(owner, []).append(n)
                    if self.rows[n].get("result_hold"):
                        self.unavailable[owner] = self.unavailable.get(owner, 0) + 1
        return self.by_review

    def page(self, after, *, review_id=None, reviews=None):
        ids = self.ids
        result = {}
        if review_id is not None:
            ids = self.review_ids(reviews).get(review_id, ())
            if ids and review_id in self.input_changes:
                result["input_change"] = self.input_changes[review_id]
        total = len(ids)
        if review_id in self.unavailable and total > RECORD_LIMIT:
            if review_id not in self.windows:
                self.windows[review_id] = review_window(self.rows, ids)
            ids, held = self.windows[review_id]
            result.update(held)
        start = bisect_right(ids, after)
        entries = []
        remaining = BODY_BYTES - (size(result) if result else 0)
        if review_id is not None:
            remaining -= PAGE_BYTES - REVIEW_BYTES
        for n in ids[start : start + RECORD_LIMIT]:
            if (review_id, n) in self.heads:
                if not entries:
                    entries.append(self.heads[review_id, n])
                break
            record = describe(self.rows, n, review_id is not None, self.losses)
            if self.repair and record.get("reason") == "other_workspace":
                if (parents := self.repair(n)) is not None:
                    record["repair_depends_on"] = parents
            cost = size(record) + 2
            if cost > remaining:
                if not entries:
                    entries.append(self.split(record, review_id, remaining))
                break
            entries.append(record)
            remaining -= cost
        result.update(total=total, records=entries)
        if start + len(entries) < len(ids):
            result["next_after_id"] = entries[-1]["id"]
        return result

    def whole_review(self, review_id, packet):
        """Return the canonical list only if it fits on one page, even on a late read."""
        if listed_count(packet) > RECORD_LIMIT or "next_after_id" in packet:
            return None
        if len(packet["records"]) == listed_count(packet):
            return packet
        # A narrow tail can belong to a list split by bytes rather than count.
        # page() already indexed the review and any split records.
        first = self.page(0, review_id=review_id)
        return first if "next_after_id" not in first else None

    def split(self, record, review_id, available):
        """Make progress on a single oversized card without losing its fields."""
        key = review_id, record["id"]
        header = {}
        rest = {}
        room = available - 96
        for name, value in record.items():
            cost = size({name: value}) + 2
            if cost <= room:
                header[name] = value
                room -= cost
            else:
                rest[name] = value
        if "correction" in rest:
            header["status"] = "user_edit"
        previous = header
        for part in split_fields(rest):
            cursor = uuid4().hex
            previous["record_cursor"] = cursor
            previous = self.details[cursor] = dict(
                id=record["id"], revision=record["revision"], **part
            )
        self.heads[key] = header
        return header

    def detail(self, cursor):
        if not isinstance(cursor, str) or cursor not in self.details:
            raise ValueError("Record changed or unavailable. Read its list again.")
        return self.details[cursor]
