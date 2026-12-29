"""Identify the exact decision wording supported by local user actions."""

import json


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
    if row.get("correction") or row.get("result_hold"):
        return
    if row.get("aligned"):
        item["aligned"] = True
    if edit := row.get("edit"):
        item["edit"] = edit
