"""Read the unsent part of one projection without retaining another copy of it."""

from dataclasses import dataclass, field, replace
from itertools import islice
import json
from typing import TYPE_CHECKING
from uuid import uuid4

from agent_results import cited, public_result, received
from components import read_items
from context_selector import dependency_schedule, intent_order, review_prerequisites
from graph import LiveParents, is_key, label

if TYPE_CHECKING:
    from patch_paths import PatchPages


CURSORS = frozenset(
    (
        "intent_cursor",
        "decision_cursor",
        "material_cursor",
        "patch_cursor",
        "review_cursor",
        "recovery_cursor",
    )
)
REPAIR_BYTES = 4096
INLINE_INPUTS = 6
# Allow a whole 1,200-character edit and a block of 64-bit IDs in 8 KiB.
PARENT_BLOCK = 96
REPLY_BLOCK = 1200
CANDIDATE_BLOCK = 32


def review_inputs(row, rows):
    """Separate withdrawn inputs from live edges in an explicit review."""
    parents = row["value"].get("depends_on", ())
    if not parents:
        return {}
    fields = dict(depends_on=live_parents(parents, rows))
    if sources := cited(row):
        fields["uses_results"] = sources
    if row.get("needs_review"):
        retired = [p for p in parents if rows.get(p, {}).get("retired")]
        if retired:
            fields["retired_inputs"] = retired
    return fields


def merge_inputs(source, rows):
    """Only explicit trial inputs can extend a graph review to parallel branches."""
    return tuple(
        n
        for n in source.get("merge_roots", ())
        if n in rows and not rows[n].get("retired")
    )


def scoped_quote(item, scope):
    """Show only the owners in a review and keep other owners behind a count."""
    if scope is not None and not item.get("project"):
        nodes = [n for n in item["nodes"] if n in scope]
        if other := len(item["nodes"]) - len(nodes):
            return dict(item, nodes=nodes, other_node_count=other)
    return item


def review_reference(row, rows):
    """A read-only input. Another open review owns its unconfirmed wording."""
    item = dict(id=row["id"], revision=row["revision"])
    if reason := row.get("result_hold"):
        return dict(item, status="unavailable", reason=reason)
    if row.get("needs_review") or row.get("correction"):
        item["status"] = "needs_review" if row.get("needs_review") else "user_edit"
        return item
    item["decision"] = row["value"]["decision"]
    item.update(review_inputs(row, rows))
    if row.get("aligned"):
        item["aligned"] = True
    if is_key(row):
        item["key"] = True
    return item


def preview_inputs(rows, affected):
    """Stop after the first input that would require a separate page."""
    support = review_prerequisites(LiveParents(rows), affected)
    return tuple(islice(support, INLINE_INPUTS + 1))


def inline_inputs(rows, inputs, room):
    """Include all inputs of a short review or defer the whole list."""
    if not inputs or len(inputs) > INLINE_INPUTS:
        return None
    items = []
    for n in inputs:
        row = rows[n]
        if len(row["value"].get("depends_on", ())) > PARENT_BLOCK:
            return None
        item = review_reference(row, rows)
        room -= tool_bytes(item) + 2
        if room < 0:
            return None
        items.append(item)
    return items


def review_summaries(rows, groups):
    """Share one bounded first page across all edits in a tool response."""
    summaries = [
        dict(
            id=n,
            review_id=rows[n]["review_span"][0],
            review_count=len(children),
            review=[],
        )
        for n, children in groups.items()
    ]
    # Pending records have priority over read-only inputs. Reserve the
    # space needed to continue each list, even if it starts on page two.
    remaining = REPAIR_BYTES - tool_bytes(summaries) - 44 * len(groups) - 2
    for summary in summaries:
        if change := rows[summary["id"]].get("review_input_change"):
            cost = tool_bytes(dict(input_change=change)) + 2
            if cost <= remaining:
                summary["input_change"] = change
                remaining -= cost
    limit = 12
    for summary in summaries:
        page = summary["review"]
        for child in sorted(groups[summary["id"]]):
            row = rows[child]
            item = dict(
                id=row["id"],
                revision=row["revision"],
                decision=row["value"]["decision"],
            )
            if row.get("aligned"):
                item["aligned"] = True
            item.update(review_inputs(row, rows))
            size = tool_bytes(item) + 2
            if not limit or size > remaining:
                summary["next_after_id"] = page[-1]["id"] if page else 0
                break
            remaining -= size
            limit -= 1
            page.append(item)
    remaining = REPAIR_BYTES - tool_bytes(summaries) - 2
    for summary in summaries:
        if remaining < 64 or "next_after_id" in summary:
            continue
        n = summary["id"]
        inputs = preview_inputs(rows, (n, *groups[n]))
        if items := inline_inputs(rows, inputs, remaining - 24):
            summary["live_context"] = items
            remaining -= tool_bytes(dict(live_context=items))
    return summaries


def material_card(node, item, outdated):
    """Keep notes, historical questions and assistant replies distinguishable."""
    card = dict(id=label(node), root=label(item["root"]), parent=label(item["parent"]))
    if item["state"] == "local":
        card["note"] = item["text"]
        return card
    if item["state"] == "reverted":
        return dict(card, reply_status="reverted")
    card["question"] = item["text"]
    if item["state"] != "done":
        card["reply_status"] = item["state"]
    elif outdated:
        card["reply_status"] = "outdated"
    elif item["answer"]:
        meta = item["reply_meta"]
        card["reply"] = item["answer"]
        if not meta.get("sources"):
            card["reply_status"] = "unverified"
        if meta.get("truncated") or (not meta and len(item["answer"]) == 16000):
            card["reply_truncated"] = True
    return card


def material_version(item):
    # Only compared in this process. An unrelated local note or a change
    # of the saved work position cannot invalidate an in-flight page.
    meta = item["reply_meta"]
    return hash(
        (
            item["root"],
            item["parent"],
            item["text"],
            item["state"],
            item["answer"],
            json.dumps(meta, sort_keys=True) if meta else None,
        )
    )


@dataclass(frozen=True, slots=True)
class MaterialRef:
    node: int
    version: int
    outdated: bool
    part: int = 0

    def render(self, items):
        row = items.get(self.node)
        if not row or self.version != material_version(row):
            raise ValueError(
                "The selected material changed. Use the latest material_cursor."
            )
        if self.part:
            start = (self.part - 1) * REPLY_BLOCK
            return dict(
                id=label(self.node),
                reply_part=self.part,
                reply=row["answer"][start : start + REPLY_BLOCK],
            )
        card = material_card(self.node, row, self.outdated)
        if "reply" in card and split_reply(card):
            card["reply_parts"] = part_count(card.pop("reply"))
        return card


def split_reply(card):
    # A page has 160 bytes of framing and at least two bytes of separators.
    # Check long replies against their actual encoded size, once per card.
    return tool_bytes(card) > 8192 - 192


def part_count(answer):
    return (len(answer) + REPLY_BLOCK - 1) // REPLY_BLOCK


def missing_material(items, packet, selection):
    shown = {row["id"] for row in packet.get("material", ())}
    for node in selection.material:
        if label(node) in shown:
            continue
        row = items[node]
        ref = MaterialRef(node, material_version(row), node in selection.outdated)
        yield ref
        if row["answer"]:
            card = material_card(node, row, ref.outdated)
            if "reply" in card and split_reply(card):
                for index in range(1, part_count(row["answer"]) + 1):
                    yield MaterialRef(node, ref.version, ref.outdated, index)


def cursor_bytes(name):
    return len(f',"{name}":""') + 34  # UUID hex plus the initial :0


def packed(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def projected_bytes(value):
    """Bound the final JSON, including the host's escapes for angle brackets."""
    raw = packed(value).encode()
    return len(raw) + 5 * (raw.count(b"<") + raw.count(b">"))


def tool_bytes(value):
    """Code Mode can quote an MCP text result again before the model sees it."""
    raw = json.dumps(value, ensure_ascii=False).encode()
    return len(raw) + raw.count(b'"') + raw.count(b"\\")


def revision(board):
    return board.thread, board.seq, board.input_version, board.files.workspace


def reply_cost(turn, nodes, text):
    """Charge the complete record the native host can add to prior_replies."""
    return projected_bytes(dict(turn=turn, nodes=nodes, text=text)) + 1


def live_parents(parents, rows):
    return [p for p in parents if p in rows and not rows[p].get("retired")]


def choice(
    n, row, rows, *, paged=False, source=None, evidence=False, result_status=None
):
    """Use identical text and review rules in a request and its later pages."""
    item = dict(id=label(n), revision=row["revision"])
    if reason := row.get("result_hold"):
        return dict(item, status="unavailable", reason=reason)
    if row.get("needs_review"):
        item["status"] = "needs_review"
        if source is not None:
            item["review_from"] = label(source)
        elif row.get("review_input_change", {}).get("changed_results"):
            item["review_reason"] = "result_changed"
        if not evidence:
            return item
        item["previous_decision"] = row["value"]["decision"]
        if row.get("aligned"):
            item["aligned"] = True
    else:
        item["decision"] = row["value"]["decision"]
        if sources := cited(row):
            item["uses_results"] = list(map(label, sources))
    if result_status:
        item["result_status"] = result_status
    if row.get("correction"):
        item["status"] = "user_edit"
    if is_key(row):
        item["key"] = True
    if parents := row["value"].get("depends_on"):
        previous = len(parents)
        parents = live_parents(parents, rows)
        if evidence and len(parents) < previous:
            # Do not expose the IDs or the text of an unselected path.
            item["missing_input_count"] = previous - len(parents)
        if paged and len(parents) > PARENT_BLOCK:
            item["dependency_count"] = len(parents)
            parents = parents[:PARENT_BLOCK]
        item["depends_on"] = list(map(label, parents))
    return item


@dataclass(frozen=True, slots=True)
class ResultRef:
    node: int


@dataclass(frozen=True, slots=True)
class ParentBlock:
    node: int
    parents: tuple


def parent_blocks(board, n, start):
    parents = live_parents(board.selection_rows[n]["value"]["depends_on"], board.rows)
    for pos in range(start, len(parents), PARENT_BLOCK):
        yield ParentBlock(n, tuple(parents[pos : pos + PARENT_BLOCK]))


def missing_choices(board, packet, selection, *, evidence=False):
    """Keep a result with its prerequisites, even across pages."""
    if evidence:
        needed = {n for n in selection.review if board.rows[n].get("needs_review")}
    else:
        shown = {
            n
            for n, item in zip(selection.order, packet["choices"])
            if item.get("status") != "read_details"
        }
        needed = set(selection.order) - shown
        pending = set()
        if packet.get("omitted_result_count"):
            shown = {item["node"] for item in packet.get("agent_results", ())}
            pending = {n for n in selection.results if label(n) not in shown}
            for n in selection.priority_results:
                if n in pending:
                    pending.remove(n)
                    yield ResultRef(n)
        for n, item in zip(selection.order, packet["choices"]):
            if "dependency_count" in item:
                yield from parent_blocks(board, n, 0)
        # These choices form a complete prerequisite closure. Restricting
        # the schedule to it first cannot move a child ahead of its parent.
        if support := needed.intersection(selection.result_prerequisites):
            needed.difference_update(support)
            yield from choice_refs(
                board,
                selection.groups,
                support,
                selection.review_sources,
                result_status=selection.result_status,
            )
        if pending:
            for group in selection.groups:
                for n in group:
                    if n in pending:
                        yield ResultRef(n)
    yield from choice_refs(
        board,
        selection.groups,
        needed,
        selection.review_sources,
        evidence=evidence,
        result_status=selection.result_status,
    )


def choice_refs(
    board,
    groups,
    needed,
    sources,
    *,
    evidence=False,
    reference=False,
    result_status=None,
):
    for group in groups:
        cycle = group[0] if len(group) > 1 else None
        for n in group:
            if n not in needed:
                continue
            yield n, cycle, sources.get(n), (
                result_status.get(n) if result_status else None
            )
            row = board.selection_rows[n]
            if row.get("result_hold"):
                continue
            if reference and row.get("correction"):
                continue
            parents = row["value"].get("depends_on", ())
            if len(parents) > PARENT_BLOCK and (
                evidence or not row.get("needs_review")
            ):
                yield from parent_blocks(board, n, PARENT_BLOCK)


@dataclass(frozen=True, slots=True)
class RecoveryBlock:
    ref: int
    nodes: tuple
    total: int

    def render(self, board):
        quote = board.recovery.quotes[self.ref]
        item = dict(
            id=self.ref,
            revision=quote["revision"],
            previous_quote=quote["quote"],
            candidates=list(self.nodes),
        )
        if self.total > len(self.nodes):
            item["candidate_count"] = self.total
        return item


@dataclass(frozen=True, slots=True)
class Remainder:
    """A cursor identifies a kind of data, a board revision and an ordered gap."""

    key: str
    field: str
    revision: tuple
    refs: tuple
    total: int
    patches: "PatchPages | None" = None
    # Only a page Main actually read can authorize moving its quotes.
    grants: dict[int, tuple[str, int]] = field(
        default_factory=dict, compare=False, repr=False
    )
    # A cursor can name many unseen assignments. Credit only returned pages.
    read_results: dict[int, str] = field(
        default_factory=dict, compare=False, repr=False
    )
    review_id: int | None = None
    intent_scope: frozenset[int] | None = None

    @classmethod
    def for_review(cls, board, receipt, order, index):
        """Keep live IDs and revisions even if two shared scopes look alike here."""
        refs = tuple(intent_order(index, order))
        return cls(
            uuid4().hex,
            "intent_cursor",
            revision(board),
            refs,
            len(refs),
            review_id=receipt,
            intent_scope=frozenset(order) if refs or board.intent_releases else None,
        )

    @classmethod
    def for_prerequisites(cls, board, receipt, inputs, parents):
        groups = dependency_schedule(parents, inputs) if inputs else ()
        refs = tuple(choice_refs(board, groups, set(inputs), {}, reference=True))
        return cls(
            uuid4().hex,
            "decision_cursor",
            revision(board),
            refs,
            len(inputs),
            review_id=receipt,
        )

    def cursor(self, start=0):
        return f"{self.key}:{start}"

    @classmethod
    def attach(
        cls,
        board,
        packet,
        refs,
        *,
        selection=None,
        parts=None,
        previous=(),
        hidden=(),
        intent_scope=None,
    ):
        """Only outgoing packets get cursors. Browsing is side-effect free."""
        pages = []
        snapshot = revision(board)

        def add(field, missing, total, patches=None, *, scope=None):
            # Rebuilding the same projection between tool calls must leave
            # an in-progress read valid while its source is unchanged.
            receipt = next(
                (
                    r
                    for r in previous
                    if r.review_id is None
                    and r.field == field
                    and r.revision == snapshot
                    and r.refs == missing
                    and r.intent_scope == scope
                ),
                None,
            )
            if receipt is None:
                receipt = cls(
                    uuid4().hex,
                    field,
                    snapshot,
                    missing,
                    total,
                    patches,
                    intent_scope=scope,
                )
            elif receipt.patches is not patches:
                # A change to the available file space need not interrupt a
                # read of the very same decision or material text.
                receipt = replace(receipt, patches=patches)
            packet[field] = receipt.cursor()
            pages.append(receipt)

        if count := packet.get("omitted_intent_count"):
            shown = {int(row["id"][1:]) for row in packet.get("user_intent", ())}
            add(
                "intent_cursor",
                tuple(ref for ref in refs if ref not in shown),
                count,
                scope=frozenset(intent_scope) if intent_scope is not None else None,
            )
        if selection is not None:
            active, pending = board.files.pages(
                board, packet, selection, parts, hidden, previous
            )
            if active:
                packet["patch_cursor"] = active.cursor()
                pages.append(active)
            if pending:
                # A pending path becomes visible only through review_cursor.
                pages.append(pending)
            if selection.recoverable:
                blocks = tuple(
                    RecoveryBlock(ref, nodes[i : i + CANDIDATE_BLOCK], len(nodes))
                    for ref, nodes in selection.recoverable.items()
                    for i in range(0, len(nodes), CANDIDATE_BLOCK)
                )
                add("recovery_cursor", blocks, len(selection.recoverable))
            if selection.review:
                # Local holds share the selector's exclusion rules but
                # cannot be settled by reading a review in this checkout.
                missing = tuple(
                    missing_choices(board, packet, selection, evidence=True)
                )
                if missing:
                    total = sum(
                        bool(board.rows[n].get("needs_review"))
                        for n in selection.review
                    )
                    add("review_cursor", missing, total, pending)
            if total := packet.get("omitted_material_count"):
                add(
                    "material_cursor",
                    tuple(missing_material(parts.items, packet, selection)),
                    total,
                    active,
                )
            count = packet.get("omitted_count", 0) + sum(
                row.get("status") == "read_details" for row in packet["choices"]
            )
            if (
                count
                or packet.get("omitted_result_count")
                or any("dependency_count" in row for row in packet["choices"])
            ):
                add(
                    "decision_cursor",
                    tuple(missing_choices(board, packet, selection)),
                    count,
                    active,
                )
        return tuple(pages)

    @staticmethod
    def read(board, receipts, args):
        """Reject stale reads instead of substituting the current cursor's branch."""
        field, *extra = CURSORS.intersection(args)
        if extra or set(args) != {"decisions", field} or args["decisions"] != []:
            raise ValueError("Use just decisions=[] and one context cursor")
        cursor = args[field]
        if not isinstance(cursor, str) or len(cursor) > 56:
            raise ValueError(f"Invalid {field}")
        key, _, suffix = cursor.partition(":")
        receipt = next((r for r in receipts if r.field == field and r.key == key), None)
        if not receipt or not suffix.isascii() or not suffix.isdecimal():
            raise ValueError(f"Use {field} from the active request")
        start = int(suffix)
        if start >= len(receipt.refs) or str(start) != suffix:
            raise ValueError(f"Invalid {field} position")
        board.refresh()
        if receipt.revision != revision(board):
            raise ValueError(f"The decision map changed. Use the latest {field}.")
        return receipt.page(board, start)

    @staticmethod
    def restore(board, receipts, key):
        """Check the read page under the board write lock. Never widen its scope."""
        for receipt in receipts:
            if receipt.field != "recovery_cursor":
                continue
            for start, (ticket, end) in receipt.grants.items():
                if key != ticket:
                    continue
                if receipt.revision != revision(board):
                    raise ValueError(
                        "The decision map changed. Read the latest recovery_cursor."
                    )
                return {
                    block.ref: board.recovery.grant(block.ref, block.nodes)
                    for block in receipt.refs[start:end]
                }
        raise ValueError("Use restore_cursor from a recovery page read in this turn")

    def entry(self, board, ref):
        if isinstance(ref, ResultRef):
            return "agent_results", public_result(
                label(ref.node), board.results[ref.node]
            )
        if self.field == "intent_cursor":
            return "intents", scoped_quote(board.intents[ref], self.intent_scope)
        if isinstance(ref, RecoveryBlock):
            return "recoverable", ref.render(board)
        if isinstance(ref, ParentBlock):
            return "more_dependencies", dict(
                id=label(ref.node),
                depends_on=list(map(label, ref.parents)),
            )
        n, cycle, source, result_status = ref
        evidence = self.field == "review_cursor"
        row = board.selection_rows[n]
        if self.review_id is not None and (
            row.get("correction") or row.get("needs_review")
        ):
            item = review_reference(row, board.rows)
            item["id"] = label(n)
        else:
            item = choice(
                n,
                row,
                board.rows,
                paged=True,
                source=source,
                evidence=evidence,
                result_status=result_status,
            )
            if self.review_id is not None and row.get("aligned"):
                item["aligned"] = True
        if cycle:
            item["cycle"] = label(cycle)
        return ("pending" if evidence else "choices"), item

    def page(self, board, start):
        batch = self.refs[start : start + 12]
        items = None
        if self.field == "intent_cursor":
            result = dict(intents=[], intent_total=self.total)
            room = 4096
            if self.review_id is not None:
                result["review_id"] = self.review_id
                room -= 40
        elif self.field == "recovery_cursor":
            result = dict(recoverable=[], recoverable_count=self.total)
            room = 4096 - 64  # Leave room for the page's restore_cursor.
        elif self.field == "material_cursor":
            result = dict(material=[], material_total=self.total)
            items = read_items(board, {ref.node for ref in batch})
            room = 8192
        elif self.field == "review_cursor":
            result = dict(pending=[], pending_total=self.total)
            room = 8192
            if self.patches:
                room -= cursor_bytes("patch_cursor") + 8
        else:
            result = dict(choices=[], decision_total=self.total)
            room = 8192
            if self.review_id is not None:
                result.update(review_id=self.review_id, review_only=True)
                room -= 80
        room -= 160
        end = start
        for ref in batch:
            if (
                self.field == "recovery_cursor"
                and end > start
                and ref.ref == self.refs[end - 1].ref
            ):
                # Keep each quote unambiguous, even on very wide joins.
                break
            if items is not None:
                field, item = "material", ref.render(items)
            else:
                field, item = self.entry(board, ref)
            room -= tool_bytes(item) + 2
            if room < 0:
                break
            result.setdefault(field, []).append(item)
            end += 1
        if end == start:
            raise ValueError("Context item exceeds the page size")
        if end < len(self.refs):
            result[self.field] = self.cursor(end)
        if self.field == "recovery_cursor":
            ticket, _ = self.grants.setdefault(start, (uuid4().hex, end))
            result["restore_cursor"] = ticket
        if self.patches:
            self.patches.suggest(board, result)
        if "agent_results" in result:
            self.read_results.update(received(result))
        return result
