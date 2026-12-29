"""Identify the exact decision wording supported by local user actions."""

from dataclasses import dataclass
import json
import re
import unicodedata

_OUTER_QUOTES = {'"': '"', "'": "'", "“": "”", "‘": "’", "「": "」", "『": "』"}


def clean(text, limit):
    if (
        not isinstance(text, str)
        or not text.strip()
        or len(text) > limit
        or any(
            unicodedata.category(c) in {"Cc", "Cs", "Zl", "Zp"}
            or unicodedata.bidirectional(c)
            in {"LRE", "RLE", "LRO", "RLO", "PDF", "LRI", "RLI", "FSI", "PDI"}
            for c in text
        )
    ):
        raise ValueError(f"Enter one line of length 1–{limit}")
    return text.strip()


def comparable_words(text):
    """Compare quotation boundaries only. Keep the exact evidence in storage."""
    text = text.strip()
    while len(text) > 1:
        # Preserve an ellipsis or a dot used as a path, pattern or argument.
        if (text[-1] == "。" and text[-2] != "。") or (
            text[-1] == "." and not text[-2].isspace() and text[-2] not in "./\\*="
        ):
            text = text[:-1].rstrip()
        elif _OUTER_QUOTES.get(text[0]) == text[-1]:
            text = text[1:-1].strip()
        else:
            break
    return text


@dataclass(frozen=True, slots=True, repr=False)
class TypedEdit:
    """One delivered edit. Only the typed spans may supply evidence this turn."""

    body: str
    spans: tuple[tuple[int, int], ...]


def quote_spans(messages):
    """Keep surrounding text available to recognize a repeated rule."""
    for message in messages:
        if isinstance(message, str):
            yield message, 0, len(message)
        else:
            for start, end in message.spans:
                yield message.body, start, end


@dataclass(frozen=True, slots=True)
class EditSource:
    """A transient map of the submitted edit. Never store the draft or its ranges."""

    kind: str | None = None
    typed: tuple[tuple[int, int], ...] = ()

    @classmethod
    def from_draft(cls, draft, mask, picked):
        # clean() strips the edit before handing it to Codex. Offsets refer
        # to Unicode characters in that body, excluding the Edit Dxx header.
        if not mask:
            return cls()
        if len(mask) != len(draft):
            raise ValueError("The draft changed. Preview the edit again.")
        mask = mask[len(draft) - len(draft.lstrip()) : len(draft.rstrip())]
        if b"\x01" not in mask:
            return cls()
        runs = tuple(m.span() for m in re.finditer(b"\x00+", mask))
        if not runs and draft.strip() == picked:
            return cls("picked_suggestion")
        return cls("edited_suggestion", runs)

    def describe(self, event):
        if self.kind:
            event["edit_source"] = self.kind
            if self.typed:
                # Bound the hint. The local check always uses every range.
                event["typed_ranges"] = self.typed[:8]
                if len(self.typed) > 8:
                    event["more_typed_ranges"] = len(self.typed) - 8

    def evidence(self, delivered):
        if not self.kind:
            return delivered
        spans = tuple((i, j) for i, j in self.typed if delivered[i:j].strip())
        if spans:
            return TypedEdit(delivered, spans)


def replacement(row, decision):
    # An explanation for the original choice may contradict the correction.
    value = dict(group=row["value"]["group"], decision=decision, reason="", impact="")
    for field in ("depends_on", "links", "key"):
        if field in row["value"]:
            value[field] = row["value"][field]
    return value


def edit_wording(submitted, decision):
    return "as_submitted" if submitted == decision else "reworded"


def prior_edit(db, cutoff, seq, row):
    """Recognize the old correction → acknowledgement pair, without replaying a map."""
    text = row["value"]["decision"]
    # A metadata edit can follow the acknowledgement. Only walk a short,
    # indexed suffix for this card, stopping at any other change of wording.
    history = db.execute(
        "SELECT payload FROM events WHERE id=? AND seq>? AND seq<? "
        "ORDER BY seq DESC LIMIT 16",
        (row["id"], cutoff, seq),
    )
    for (payload,) in history:
        previous = json.loads(payload)
        if previous["id"] != row["id"] or previous["revision"] + 1 != row["revision"]:
            break
        if submitted := previous.get("correction"):
            if (
                submitted != previous["value"]["decision"]
                or row["value"] != replacement(previous, text)
                or "review_owner" in row
                or "needs_review" in row
                or row.get("retired")
                or not row.get("processed")
                or row.get("aligned")
            ):
                break
            # A failed send restores the previous card as another revision.
            # A return to the old wording cannot prove acknowledgement.
            before = next(history, None)
            if before:
                original = json.loads(before[0])
                if (
                    original["id"] == previous["id"]
                    and original["revision"] + 1 == previous["revision"]
                    and original["value"]["decision"] != text
                    and not original.get("correction")
                ):
                    return edit_wording(submitted, text)
            break
        if previous["value"]["decision"] != text or row.get("merge_repo"):
            break
        row = previous


def read_row(db, cutoff, seq, payload):
    """Read the same evidence in live, historical and trial views."""
    row = json.loads(payload)
    # Earlier adapters kept the original choice visible until Main
    # replied. Present the latest edit on resume without rewriting it.
    if row.get("correction") and "stage" in row["value"]:
        row["value"] = replacement(row, row["correction"])
    if (
        row.get("processed")
        and not row.get("correction")
        and not row.get("aligned")
        and "edit" not in row
        and row["revision"] >= 3
        and row["value"].get("reason") == row["value"].get("impact") == ""
        and (edit := prior_edit(db, cutoff, seq, row))
    ):
        row["edit"] = edit
    return row


def mark_wording(item, row):
    """Describe only the wording supplied here, never a status or a title."""
    if row.get("result_hold"):
        return
    if origin := row.get("edit_source"):
        item["edit_source"] = origin
    if row.get("correction"):
        return
    if row.get("aligned"):
        item["aligned"] = True
    if edit := row.get("edit"):
        item["edit"] = edit
