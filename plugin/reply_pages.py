"""Read compacted answers into the active projection, outside tool history."""

from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass, field
import sqlite3
from uuid import uuid4

from context_pages import cursor_bytes, reply_cost
from context_selector import deferred_excerpts, direct_excerpts
from graph import label


# The index is limited to 4096 turns. Reserve four digits for the largest
# offset, even when the first cursor ends with :0.
REPLY_METADATA = cursor_bytes("reply_cursor") + 3 + len(',"omitted_reply_count":4096')
PAGE_BYTES = 8192
PAGE_SIZE = 12
COMPARE_LIMIT = 8


def comparison(refs, targets, shown):
    """Resolve card labels or exact turns from the last projected excerpts."""
    if (
        not isinstance(refs, list)
        or not 1 <= len(refs) <= COMPARE_LIMIT
        or any(not isinstance(r, str) or not 1 <= len(r) <= 128 for r in refs)
        or len(set(refs)) != len(refs)
    ):
        raise ValueError("Use compare_replies with 1 to 8 distinct cards or turns")

    cards = {}
    for ref in refs:
        if ref[0] in "DC" and ref.isascii() and ref[1:].isdecimal():
            card = int(ref[1:]) * (1 if ref[0] == "D" else -1)
            if card and label(card) == ref:
                cards[ref] = card
    latest = direct_excerpts(targets, cards.values())
    chosen = []
    for ref in refs:
        if ref in cards:
            turn = latest.get(cards[ref])
        else:
            turn = ref if ref in shown else None
        if turn not in targets:
            raise ValueError(
                "Cannot resolve compare_replies. Use cards with individual compacted "
                "answers or a turn shown in prior_replies."
            )
        chosen.append(turn)
    return tuple(dict.fromkeys(chosen))


@dataclass(slots=True)
class ReplyPages:
    """One immutable selection, indexed by turn ID. No stored copy of its text."""

    version: int
    refs: tuple[str, ...]
    targets: Mapping[str, tuple[int, ...]]
    inline: int
    key: str = ""
    issued: set[int] = field(default_factory=lambda: {0})

    @classmethod
    def attach(cls, board, projection, *, get_distances=None):
        data = projection.context
        selection = projection.selection
        sources = selection.recall_targets
        if not sources:
            return None
        refs = ()
        if data.get("omitted_reply_count"):
            shown = [turn for turn, _ in projection.recalled if turn in sources]
            refs = deferred_excerpts(
                selection, shown, distances=get_distances() if get_distances else None
            )
        pages = cls(board.read_version, refs, sources, len(projection.recalled))
        if refs:
            pages.key = uuid4().hex
            data["reply_cursor"] = pages.cursor(0)
        return pages

    def cursor(self, start):
        return f"{self.key}:{start}"

    def position(self, cursor):
        if not self.refs or not isinstance(cursor, str) or len(cursor) > 56:
            raise ValueError("Invalid reply_cursor")
        key, _, suffix = cursor.partition(":")
        if key != self.key or not suffix.isascii() or not suffix.isdecimal():
            raise ValueError("Use reply_cursor from the active request")
        start = int(suffix)
        if start not in self.issued or str(start) != suffix:
            raise ValueError("Invalid reply_cursor position")
        return start

    def excerpts(self, board, batch):
        # Fetch only IDs in this page. Check the board's long-lived reader
        # after the lookup to catch edits and rewinds during or before it.
        excerpts = {}
        if batch:
            uri = board.db.resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True, timeout=0.25)) as db:
                marks = ",".join("?" for _ in batch)
                excerpts = dict(
                    db.execute(
                        f"SELECT turn, excerpt FROM turn_sources WHERE turn IN ({marks})",
                        batch,
                    )
                )
        board.refresh()
        if board.read_version != self.version or len(excerpts) != len(batch):
            raise ValueError("Evidence changed. Use the latest reply_cursor.")
        return excerpts

    def load(self, board, plan, args):
        """One bounded supplement. Explicit picks do not move the stream."""
        paging = "reply_cursor" in args
        start = self.position(args["reply_cursor"]) if paging else 0
        picks = ()
        if "compare_replies" in args:
            picks = comparison(
                args["compare_replies"], self.targets, plan.get("reply_nodes", {})
            )
        recalled = plan["recalled"][: self.inline]
        sources = {turn: plan["reply_nodes"][turn] for turn, _ in recalled}
        extra = tuple(turn for turn in picks if turn not in sources)
        stream = self.refs[start : start + PAGE_SIZE] if paging else ()
        # Reserve slots for the comparison first. A pick also in the stream
        # consumes its position once, without duplicating the excerpt.
        batch = tuple(dict.fromkeys(extra + stream))[:PAGE_SIZE]
        excerpts = self.excerpts(board, batch)
        room = PAGE_BYTES - len(',"prior_replies":[]')
        for turn in batch:
            labels = list(map(label, self.targets[turn]))
            text = excerpts[turn]
            room -= reply_cost(turn, labels, text)
            if room < 0:
                break
            sources[turn] = labels
            recalled.append([turn, text])
        if not all(turn in sources for turn in picks):
            raise ValueError("Comparison exceeds one page. Use fewer compare_replies.")
        data = plan["context"].copy()
        receipt = dict(compared_reply_count=len(picks)) if picks else {}
        if paging:
            end = start
            for turn in stream:
                if turn not in sources:
                    break
                end += 1
            if end == start:
                raise ValueError(
                    "No room for the next reply. Use fewer compare_replies."
                )
            receipt.update(loaded_reply_count=end - start, reply_total=len(self.refs))
            if end < len(self.refs):
                self.issued.add(end)
                data["reply_cursor"] = receipt["reply_cursor"] = self.cursor(end)
                data["omitted_reply_count"] = len(self.refs) - end
            else:
                data.pop("reply_cursor", None)
                data.pop("omitted_reply_count", None)
        # The host deduplicates every turn against its actual assistant
        # messages. Only the small receipt enters the permanent tool output.
        return dict(plan, context=data, recalled=recalled, reply_nodes=sources), receipt
