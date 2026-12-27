"""Bound whole-map and review reads before Codex can clip a tool result."""

from bisect import bisect_right
from uuid import uuid4

from agent_results import cited
from context_pages import review_inputs, tool_bytes as size
from graph import is_key, label, processed, related_links


PAGE_BYTES = 8192
# Reserve the header, 64-bit counts, next_after_id and all three initial
# review cursors even when Code Mode quotes the result a second time.
BODY_BYTES = PAGE_BYTES - 288


def describe(rows, number, review):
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
    for field in ("needs_review", "retired"):
        if row.get(field):
            result[field] = True
    if row.get("key_override") is not None:
        result["key_source"] = "user"
    if sources := cited(row):
        result["uses_results"] = sources
    result["correction"] = row["correction"]
    for field, value in row["value"].items():
        if field not in ("stage", "key"):
            result[field] = value
    if review:
        result.update(review_inputs(row, rows))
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


class RecordPages:
    """One board snapshot. Index IDs once and render only the requested page."""

    def __init__(self, rows):
        self.rows = rows
        self.ids = sorted(rows)
        self.by_review = None
        self.input_changes = {}
        self.heads = {}
        self.details = {}

    def page(self, after, *, review_id=None, reviews=None):
        ids = self.ids
        result = {}
        if review_id is not None:
            if self.by_review is None:
                self.by_review = {}
                for n in ids:
                    row = self.rows[n]
                    if change := row.get("review_input_change"):
                        if not row.get("retired") and (span := row.get("review_span")):
                            self.input_changes[span[0]] = change
                    owner = reviews.receipt(row)
                    if reviews.includes(row, owner):
                        self.by_review.setdefault(owner, []).append(n)
            ids = self.by_review.get(review_id, ())
            if ids and review_id in self.input_changes:
                result["input_change"] = self.input_changes[review_id]
        start = bisect_right(ids, after)
        entries = []
        remaining = BODY_BYTES - (size(result) if result else 0)
        for n in ids[start : start + 12]:
            if (review_id, n) in self.heads:
                if not entries:
                    entries.append(self.heads[review_id, n])
                break
            record = describe(self.rows, n, review_id is not None)
            cost = size(record) + 2
            if cost > remaining:
                if not entries:
                    entries.append(self.split(record, review_id, remaining))
                break
            entries.append(record)
            remaining -= cost
        result.update(total=len(ids), records=entries)
        if start + len(entries) < len(ids):
            result["next_after_id"] = entries[-1]["id"]
        return result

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
