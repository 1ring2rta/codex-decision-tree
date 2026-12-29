"""Route unfinished reviews without changing decision edges or receipt history."""

from dataclasses import dataclass, field
import json

from context_selector import dependency_order
from wording import comparable_words, mark_wording, read_row


@dataclass(frozen=True, slots=True)
class PathTargets:
    """The current card and any results explicitly joined for this action."""

    source: int
    tip: int
    nodes: tuple[int, ...]
    outside: int
    also: tuple[int, ...] = field(default=(), kw_only=True)

    @property
    def targets(self):
        return (self.tip, *self.also)

    @property
    def references(self):
        return tuple(n for n in self.targets if n not in self.nodes)

    @property
    def read_only_tip(self):
        return self.tip not in self.nodes


@dataclass(frozen=True, slots=True)
class EditPath(PathTargets):
    """A preview lists downstream checks only. The edit has no receipt yet."""

    def matches(self, path):
        return (
            path is not None
            and self.source == path.source
            and self.targets == path.targets
            and self.nodes == tuple(n for n in path.nodes if n != self.source)
            and self.outside == path.outside
        )


@dataclass(frozen=True, slots=True)
class ReviewPath(PathTargets):
    """One turn's upper bound. The durable review keeps every branch."""

    receipt: int
    depths: tuple[int, ...]
    revisions: tuple[int, ...]

    def describe(self, pending):
        """Keep the single-result wire format for the existing adapters."""
        if self.also:
            data = dict(review_targets=list(self.targets))
            if refs := [n for n in self.targets if n not in pending]:
                data["read_only_targets"] = refs
        else:
            data = dict(review_path=self.tip)
            if self.tip not in pending:
                data["read_only_tip"] = True
        return data

    def distances(self):
        return dict(zip(self.nodes, self.depths))

    def members(self, parents):
        """Keep the original edit but drop inputs disconnected since preview."""
        live = set(dependency_order(parents, self.targets))
        return (n for n in self.nodes if n == self.source or n in live)

    def pending(self, board, parents):
        return tuple(
            n
            for n in self.members(parents)
            if board.reviews.includes(board.rows.get(n, {}), self.receipt)
            and not board.selection_rows[n].get("result_hold")
        )

    def check_request(self, args):
        """A graph edit cannot fall back to map-wide reads or another receipt."""
        fields = set(args) - {"decisions"}
        if args.get("decisions"):
            valid = fields <= {"intents", "review_id"} and not args.get("intents")
        elif "review_id" in fields:
            valid = fields <= {"review_id", "after_id", "replacement_result"}
        else:
            valid = len(fields) == 1 and fields <= {
                "record_cursor",
                "decision_cursor",
                "review_cursor",
                "patch_cursor",
                "material_cursor",
                "intent_cursor",
                "reply_cursor",
                "reply_detail",
                "compare_replies",
            }
        if not valid or args.get("review_id", self.receipt) != self.receipt:
            raise ValueError("Use only this path's review_id and its current cursors")
        request = args.get("replacement_result")
        if isinstance(request, dict) and request.get("id") not in self.nodes:
            raise ValueError("Read replacement results only for this review path")

    def check_changes(self, board, changes, parents):
        """Check all writes against the live receipt under the board lock."""
        allowed = set(self.pending(board, parents))
        inputs = None
        for n, _, value in changes:
            if n not in allowed:
                raise ValueError("Update only pending decisions on this review path")
            if "depends_on" in value:
                if inputs is None:
                    inputs = set(dependency_order(parents, (self.source, *allowed)))
                if not inputs.issuperset(value["depends_on"]):
                    raise ValueError("Use only existing inputs on this review path")


class UnreadReplacement(ValueError):
    """Offer one scoped lookup. A rejected write never delivers the report."""

    def __init__(self, row, receipt, source):
        super().__init__(
            f"D{row['id']:02} has not received the current report from D{source:02}. "
            "No changes saved. Use retry_read to inspect the replacement_result "
            "before deciding whether to cite it."
        )
        self.retry_read = dict(
            decisions=[],
            review_id=receipt,
            replacement_result=dict(
                id=row["id"], revision=row["revision"], source=source
            ),
        )


class StaleReview(ValueError):
    """A pending choice still belongs to this review but needs another look."""

    def __init__(self, number, receipt):
        super().__init__(
            f"Stale decision D{number:02}. No changes saved. "
            f"Reassess the current inputs from review_id={receipt} before retrying."
        )
        # A read starts at this card even when the review spans many pages.
        self.retry_read = dict(decisions=[], review_id=receipt, after_id=number - 1)


def opening_parents(db, old):
    """Read the inputs at the start of this review, including after a resume."""
    # A withdrawn prerequisite can put a later report back on the
    # same receipt. Its latest flag starts that comparison.
    loss = old.get("review_loss")
    start = loss["span"][0] if loss else old.get("review_owner")
    if start:
        # The by_id index seeks straight to this card, including in
        # very large reviews. The full receipt need not be loaded.
        entry = db.execute(
            "SELECT payload FROM events WHERE id=? AND seq>=? ORDER BY seq LIMIT 1",
            (old["id"], start),
        ).fetchone()
        if entry:
            first = json.loads(entry[0])
            if first.get("needs_review") and first.get("review_owner") == old.get(
                "review_owner"
            ):
                return first["value"].get("depends_on", ())
    # Earlier boards may have a flag without a receipt.
    return old["value"].get("depends_on", ())


def citation_changes(board, old, row):
    """Compare the final bindings in this write. Only source IDs leave the board."""
    before = old.get("result_refs", {}).get("sources", {})
    after = row.get("result_refs", {}).get("sources", {})
    if before == after:
        return {}
    # Keeping a choice already shown without this evidence merely
    # acknowledges the loss. Adopting a replacement is a new input.
    lost = ()
    if old.get("needs_review") and before.keys() - after.keys():
        lost = board.review_losses.get(old["id"], ())
    return citation_delta(before, after, lost)


def citation_delta(before, after, lost=()):
    """Compare versioned report bindings without disclosing the bindings."""
    removed = set(map(int, before.keys() - after.keys())).difference(lost)
    result = {}
    for key, ids in (
        ("added_results", after.keys() - before.keys()),
        ("removed_results", removed),
        (
            "replaced_results",
            {k for k in before.keys() & after.keys() if before[k] != after[k]},
        ),
    ):
        if ids:
            result[key] = sorted(map(int, ids))
    return result


def changed_inputs(db, board, rows, changes):
    """A confirmed choice can acquire different inputs without a text edit."""
    result = {}
    for n in dict.fromkeys(
        n
        for n, _, value in changes
        if n
        and (
            "decision" in value
            or "depends_on" in value
            or value.get("review") == "keep"
        )
    ):
        old, row = board.rows.get(n), rows[n]
        if not old or row.get("retired") or row.get("needs_review"):
            continue
        if row["value"]["decision"] != old["value"]["decision"]:
            continue  # Text edits already use the original paths.
        change = citation_changes(board, old, row)
        # A pending card's edges can be staged over several calls. A settled
        # card commits them at the end of this batch, even without new text.
        previous = (
            opening_parents(db, old)
            if old.get("needs_review")
            else old["value"].get("depends_on", ())
        )
        current = row["value"].get("depends_on", ())
        if previous != current:
            previous, current = set(previous), set(current)
            for key, diff in (
                ("added", current - previous),
                ("removed", previous - current),
            ):
                live = sorted(
                    p for p in diff if p in rows and not rows[p].get("retired")
                )
                if live:
                    change[key] = live[:4]
                    if len(live) > 4:
                        change["more_" + key] = len(live) - 4
        if change:
            result[n] = change
    return result


def receipt_root(db, cutoff, owner):
    """Verify the original receipt even when its card has since been edited."""
    event = db.execute(
        "SELECT id,payload FROM events WHERE seq=? AND seq>?", (owner, cutoff)
    ).fetchone()
    if event:
        n, payload = event
        root = json.loads(payload)
        span = root.get("review_span")
        if span and span[0] == owner and root["id"] == n:
            return root


def read_receipt(db, cutoff, owner):
    if root := receipt_root(db, cutoff, owner):
        return root["id"], root["review_span"], root.get("review_base", owner)


def _opening_rows(db, cutoff, row, workspace):
    """Seek just the edit and the last version before its entire transaction."""
    owner = row["review_span"][0]
    root = receipt_root(db, cutoff, owner)
    if not root or root["id"] != row["id"]:
        return
    base = root.get("review_base", owner)
    if not cutoff < base <= owner:
        return
    event = db.execute(
        "SELECT seq,payload FROM events WHERE id=? AND seq>? AND seq<? "
        "ORDER BY seq DESC LIMIT 1",
        (row["id"], cutoff, base),
    ).fetchone()
    if not event:
        return
    old = read_row(db, cutoff, *event)
    if old.get("id") != row["id"] or not old.get("value"):
        return
    for item in (old, root):
        refs = item.get("result_refs")
        if refs and refs.get("workspace") != workspace:
            return
    return old, root


def repeats_previous_choice(db, cutoff, row, workspace, proposed, cache):
    """Check the card's user replacements, even after a review has closed."""
    if proposed == row["value"]["decision"] or not row.get("review_span"):
        return False
    words = comparable_words(proposed)
    if words == comparable_words(row["value"]["decision"]):
        return False
    # Index one immutable receipt chain per card, lazily on competing writes.
    # A rolled-back edit may point to a different chain. Reuse the old set
    # only if we actually reach that receipt on this path.
    key = cutoff, workspace, row["id"]
    head = row["review_span"][0]
    known, previously_replaced = cache.get(key, (None, None))
    if head == known:
        return words in previously_replaced
    replaced = set()
    changes = []
    limit = None
    while span := row.get("review_span"):
        if limit is not None and span[0] >= limit:
            break
        if span[0] == known:
            replaced = previously_replaced
            break
        pair = _opening_rows(db, cutoff, row, workspace)
        if not pair:
            break
        row, root = pair
        limit = root.get("review_base", span[0])
        submitted = root.get("correction")
        if root.get("restored_choice"):
            submitted = root["value"]["decision"]
        if submitted:
            previous = row.get("correction") or row["value"]["decision"]
            changes.append((comparable_words(previous), comparable_words(submitted)))
    for previous, submitted in reversed(changes):
        replaced.add(previous)
        replaced.discard(submitted)
    cache[key] = head, replaced
    return words in replaced


def opening_change(db, cutoff, row, workspace):
    pair = _opening_rows(db, cutoff, row, workspace)
    if not pair:
        return
    old, root = pair
    previous = old.get("correction") or old["value"]["decision"]
    change = dict(previous_revision=old["revision"])
    if previous != row["value"]["decision"]:
        change["previous_decision"] = previous
        mark_wording(change, old)
    inputs = root.get("review_input_change")
    if not inputs:
        # A text rewrite can also swap inputs. Input-only receipts above
        # already account for an edge staged before the choice was kept.
        parents = set(old["value"].get("depends_on", ()))
        current = set(root["value"].get("depends_on", ()))
        before = old.get("result_refs", {}).get("sources", {})
        after = root.get("result_refs", {}).get("sources", {})
        inputs = citation_delta(before, after)
        if current != parents:
            inputs.update(
                added=sorted(current - parents), removed=sorted(parents - current)
            )
    if inputs:
        change["input_change"] = inputs
    return change


def live_sources(receipts, rows, source_for, *, retiring=()):
    """Follow actual retirements. Resolve shared tails once, including broken ones."""
    resolved = {}
    for original in receipts:
        receipt, path = original, set()
        while receipt and receipt not in resolved and receipt not in path:
            path.add(receipt)
            number = source_for(receipt)
            row = rows.get(number)
            if not row or not row.get("review_span"):
                break
            if not row.get("retired"):
                resolved[receipt] = number
                break
            # A local hide is reversible. It grants no other review the
            # right to handle the hidden source's unfinished choices.
            if not row.get("retired_at") and number not in retiring:
                break
            receipt = row.get("review_owner")
        target = resolved.get(receipt)
        resolved.update(dict.fromkeys(path, target))
        if target is not None:
            yield original, target


class ReviewIndex:
    """A view of the current board. A receipt stays with its originating edit."""

    def __init__(self, rows, *, retiring=(), history=None):
        origins = {
            span[0]: n for n, row in rows.items() if (span := row.get("review_span"))
        }
        self.receipts = {}
        self.pending_receipts = set()
        self.sources = {}
        self.inherited = {}
        self.at_source = set()
        self.corrections = set()
        if not origins:
            return

        def source_for(receipt):
            if receipt in origins:
                return origins[receipt]
            if history:
                return history.get(receipt)

        targets = dict(live_sources(origins, rows, source_for, retiring=retiring))
        self.receipts = {
            original: rows[n]["review_span"][0] for original, n in targets.items()
        }
        for n, row in rows.items():
            if (
                row.get("correction")
                and row.get("review_span")
                and self.includes(row, row["review_span"][0])
            ):
                self.corrections.add(n)
            if not row.get("needs_review") or row.get("retired"):
                continue
            if span := row.get("review_span"):
                self.pending_receipts.add(span[0])
            owner = row.get("review_owner")
            source = targets.get(owner)
            if source is None:
                continue
            if source == n:
                # A feedback path can return a pending choice to its own
                # receipt. It belongs on the page, without a link to itself.
                self.at_source.add(n)
                continue
            self.sources[n] = source
            loss = row.get("review_loss")
            if loss or source != origins[owner]:
                self.inherited.setdefault(source, {})[n] = (
                    loss["via"] if loss else origins[owner]
                )

    def receipt(self, row):
        """Return the live receipt, including a trial's own pending root."""
        return self.receipts.get(row.get("review_owner"))

    def includes(self, row, owner):
        return (
            owner is not None
            and not row.get("retired")
            and (row.get("needs_review") or row.get("correction"))
            and self.receipt(row) == owner
        )

    def pending(self, source):
        result = [source] if source in self.at_source else []
        result.extend(n for n, origin in self.sources.items() if origin == source)
        return result

    def partition(self, source, affected):
        """An explicit graph edit can replace its own review, never a neighbor's."""
        own, elsewhere = [], []
        for row in affected:
            n = row["id"]
            owner = n if n in self.at_source else self.sources.get(n)
            if owner is not None and owner != source:
                elsewhere.append((row, owner))
            else:
                own.append(row)
        return own, elsewhere

    def withdrawal_hosts(self, changes):
        """Route a batch through its opening reviews, even across a feedback loop."""
        withdrawn = dict.fromkeys(
            n for n, _, value in changes if value.get("review") == "retire"
        )
        hosts = {}
        for n in withdrawn:
            if n not in self.sources and n not in self.at_source:
                continue
            source, seen = n, set()
            while source in withdrawn and source not in seen:
                seen.add(source)
                source = self.sources.get(source)
            hosts[n] = None if source in seen else source
        return hosts

    def received(self, source, previous):
        """Did this exact review acquire work from a different source?"""
        if source in self.at_source and source not in previous.at_source:
            return True
        current = self.inherited.get(source, {})
        earlier = previous.inherited.get(source, {})
        return any(n not in earlier for n in current)

    def check_changes(self, rows, owner, changes, *, explicit_id):
        """Validate against the opening scope, before applying any retirement."""
        for n, _, value in changes:
            row = rows.get(n, {})
            pending = row.get("needs_review")
            # An edit can acknowledge the initiating user correction or
            # add a new choice. A write by review_id can only settle items
            # that were already on that receipt.
            if not explicit_id and "review" not in value and not pending:
                continue
            if not pending or self.receipt(row) != owner:
                raise ValueError("Update only pending decisions in this review")
