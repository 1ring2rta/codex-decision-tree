"""Read the unsent part of one projection without retaining another copy of it."""

from dataclasses import dataclass, field, replace
from heapq import merge
from itertools import groupby, islice
import json
from typing import TYPE_CHECKING, NamedTuple
from uuid import uuid4

from agent_results import cited, identity, public_result, received
from components import read_items
from context_selector import dependency_schedule, intent_order, review_prerequisites
from graph import LiveParents, is_key, label
from wording import mark_wording

if TYPE_CHECKING:
    from intent import Release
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
MAX_CONTEXT_BYTES = 16 * 1024
REPAIR_BYTES = 4096
RECORD_LIMIT = 12
# Reserve the MCP text envelope when Code Mode quotes the entire result.
INTENT_PAGE_BYTES = 4096 - 64
INLINE_INPUTS = 6
# Allow a whole 1,200-character edit and a block of 64-bit IDs in 8 KiB.
PARENT_BLOCK = 96
REPLY_BLOCK = 1200
CANDIDATE_BLOCK = 32


def citations(row, losses):
    """Separate each choice's original citations from any replacements."""
    sources = cited(row)
    if not sources:
        return {}
    fields = {}
    if losses and (missing := losses.get(row["id"])):
        fields["lost_results"] = list(missing)
        sources = [n for n in sources if n not in missing]
    if sources:
        fields["uses_results"] = sources
    return fields


def review_inputs(row, rows, losses=None):
    """Separate withdrawn inputs from live edges in an explicit review."""
    parents = row["value"].get("depends_on", ())
    fields = citations(row, losses)
    if not parents:
        return fields
    fields["depends_on"] = live_parents(parents, rows)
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


@dataclass(frozen=True, slots=True)
class ReleaseRef:
    event: "Release"
    nodes: tuple[int, ...]

    def render(self, *, wording=True):
        item = dict(id=f"I{self.event.ref:02}")
        if self.nodes:
            item["nodes"] = list(map(label, self.nodes))
        else:
            item["project"] = True
        if wording and self.event.quote:
            item["release_quote"] = self.event.quote
        return item


def recent_releases(notices, scope):
    """Group shared withdrawals by event, including only the selected owners."""
    if not notices:
        return

    def events(node):
        for event in notices[node]:
            yield event.seq, node or 0, event

    owners = [None] if None in notices else []
    if scope:
        owners.extend(n for n in scope if n in notices)
    ordered = merge(*(events(n) for n in owners), reverse=True)
    for _, group in groupby(ordered, key=lambda row: row[0]):
        rows = list(group)
        event = rows[0][2]
        nodes = tuple(n for _, n, _ in reversed(rows)) if event.nodes else ()
        yield ReleaseRef(event, nodes)


def release_gap(releases, packet):
    """Keep notices missing their wording and the start of the unseen tail."""
    first = packet.get("released_intent")
    shown = (first, *packet.get("earlier_releases", ())) if first else ()
    partial = tuple(
        ref
        for item, ref in zip(shown, releases)
        if ref.event.quote and "release_quote" not in item
    )
    return partial, len(shown)


def unavailable(row, item):
    """An address lets Main request a plan without exposing a held choice."""
    item.update(status="unavailable", reason=row["result_hold"])
    if ref := row.get("workspace_repair"):
        item["workspace_repair"] = ref.copy()
    return item


def review_reference(row, rows):
    """A read-only input. Another open review owns its unconfirmed wording."""
    item = dict(id=row["id"], revision=row["revision"])
    if row.get("result_hold"):
        return unavailable(row, item)
    if row.get("needs_review") or row.get("correction"):
        item["status"] = "needs_review" if row.get("needs_review") else "user_edit"
        return item
    item["decision"] = row["value"]["decision"]
    item.update(review_inputs(row, rows))
    mark_wording(item, row)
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


def review_window(rows, ids):
    """Reserve all record slots for local choices on a long mixed review."""
    if len(ids) <= RECORD_LIMIT:
        return ids, {}
    local = []
    example = None
    for n in ids:
        if rows[n].get("result_hold") == "other_workspace":
            if example is None:
                example = review_reference(rows[n], rows)
        else:
            local.append(n)
    if example is None:
        return ids, {}
    return local, dict(
        unavailable_count=len(ids) - len(local), unavailable_example=example
    )


def review_summaries(rows, groups, *, losses=None):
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
    limit = RECORD_LIMIT
    for summary in summaries:
        page = summary["review"]
        ids, held = review_window(rows, sorted(groups[summary["id"]]))
        if held:
            cost = tool_bytes(held) + 2
            if cost > remaining:
                summary["next_after_id"] = 0
                continue
            summary.update(held)
            remaining -= cost
        for child in ids:
            row = rows[child]
            if row.get("result_hold"):
                item = review_reference(row, rows)
            else:
                item = dict(
                    id=row["id"],
                    revision=row["revision"],
                    decision=row["value"]["decision"],
                )
                mark_wording(item, row)
                item.update(review_inputs(row, rows, losses))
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
        available = (child for child in groups[n] if not rows[child].get("result_hold"))
        inputs = preview_inputs(rows, (n, *available))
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


# Budget checks and delivery share one format. Reuse the encoder across
# the many small records in a preview without caching the records themselves.
packed = json.JSONEncoder(ensure_ascii=False, separators=(",", ":")).encode


def projected_bytes(value):
    """Bound the final JSON, including the host's escapes for angle brackets."""
    raw = packed(value).encode()
    return len(raw) + 5 * (raw.count(b"<") + raw.count(b">"))


def tool_bytes(value):
    """Code Mode can quote an MCP text result again before the model sees it."""
    raw = json.dumps(value, ensure_ascii=False).encode()
    return len(raw) + raw.count(b'"') + raw.count(b"\\")


def release_packet(releases, limit=None, *, measure=projected_bytes):
    """Use remaining space for scoped notices, never a fragment of a quote."""
    result = {}
    missing = False
    for ref in releases:
        item = ref.render(wording=False)
        quote = ref.event.quote
        if limit is not None:
            if not result:
                cost = measure({"released_intent": item})
            elif "earlier_releases" not in result:
                cost = measure({"earlier_releases": [item]})
            else:
                cost = measure(item) + 2
            if cost > limit:
                missing = True
                break
            limit -= cost
        if quote:
            extra = {"release_quote": quote}
            if limit is None or (cost := measure(extra)) <= limit:
                item.update(extra)
                if limit is not None:
                    limit -= cost
            else:
                missing = True
        if not result:
            result["released_intent"] = item
        else:
            result.setdefault("earlier_releases", []).append(item)
    if missing:
        result["more_releases"] = True
    return result


def revision(board):
    return board.thread, board.seq, board.input_version, board.files.workspace


def reply_cost(turn, nodes, text):
    """Charge the complete record the native host can add to prior_replies."""
    return projected_bytes(dict(turn=turn, nodes=nodes, text=text)) + 1


def live_parents(parents, rows):
    return [p for p in parents if p in rows and not rows[p].get("retired")]


def mark_result(item, status, refresh):
    """Give full choices, short notices and review inputs the same signal."""
    if status:
        item["result_status"] = status
        if refresh:
            item["refresh_first"] = True


def parent_prefix(row, evidence):
    # A long correction can be made entirely of escaped angle brackets.
    # Move the edges to the next block so the old text still fits whole.
    if evidence and len(row["value"]["decision"]) > 800:
        return 0
    return PARENT_BLOCK


def choice(
    n,
    row,
    rows,
    *,
    paged=False,
    source=None,
    evidence=False,
    result_status=None,
    refresh=False,
):
    """Use identical text and review rules in a request and its later pages."""
    item = dict(id=label(n), revision=row["revision"])
    if row.get("result_hold"):
        if row.get("workspace_source"):
            item["workspace_source"] = True
        return unavailable(row, item)
    if row.get("needs_review"):
        item["status"] = "needs_review"
        if source is not None:
            item["review_from"] = label(source)
        elif row.get("review_input_change", {}).get("changed_results"):
            item["review_reason"] = "result_changed"
        if not evidence:
            return item
        item["previous_decision"] = row["value"]["decision"]
    else:
        item["decision"] = row["value"]["decision"]
        if sources := cited(row):
            item["uses_results"] = list(map(label, sources))
    mark_wording(item, row)
    mark_result(item, result_status, refresh)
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
        if paged and len(parents) > (limit := parent_prefix(row, evidence)):
            item["dependency_count"] = len(parents)
            parents = parents[:limit]
        item["depends_on"] = list(map(label, parents))
    return item


@dataclass(frozen=True, slots=True)
class ResultRef:
    node: int


@dataclass(frozen=True, slots=True)
class ParentBlock:
    node: int
    parents: tuple


@dataclass(frozen=True, slots=True)
class RouteBlock:
    work: int
    causes: tuple
    total: int
    field: str = "work_blockers"

    def render(self):
        item = dict(
            id=label(self.work),
            by=["project" if n is None else label(n) for n in self.causes],
        )
        if self.total > len(self.causes):
            item["total"] = self.total
        return item


def first_route_bytes(routes, field):
    """Reserve just the smallest inline preview of the first explanation."""
    work, causes = next(iter(routes.items()))
    item = RouteBlock(work, causes[:2], len(causes)).render()
    return len(f',"{field}":[]') + projected_bytes(item)


def attach_routes(packet, routes, room, *, needs_page, field="work_blockers"):
    """Spend spare bytes only after the working choices and reports fit.

    The caller reserved one decision cursor. Return its bytes only when
    the entire remainder fits. Give every endpoint a turn before expanding
    a wide join.
    """
    refund = 0 if needs_page else cursor_bytes("decision_cursor")
    # Try complete short lists, then a two-ID preview per path. The
    # first pass never serializes a large list of unselected details.
    for limit in (INLINE_INPUTS, 2):
        shown = []
        spent = len(f',"{field}":[]')
        complete = True
        for work, causes in routes.items():
            if len(causes) > limit:
                if limit != 2:
                    break
                complete = False
            item = RouteBlock(work, causes[:limit], len(causes)).render()
            cost = projected_bytes(item) + bool(shown)
            last = len(shown) + 1 == len(routes)
            if spent + cost > room + (refund if last and complete else 0):
                break
            shown.append(item)
            spent += cost
        if len(shown) == len(routes) or limit == 2:
            if shown:
                packet[field] = shown
                room -= spent
            if complete and len(shown) == len(routes):
                room += refund
            return room


def missing_routes(packet, routes, field="work_blockers"):
    shown = packet.get(field, ())
    for i, (work, causes) in enumerate(routes.items()):
        start = len(shown[i]["by"]) if i < len(shown) else 0
        for pos in range(start, len(causes), PARENT_BLOCK):
            yield RouteBlock(work, causes[pos : pos + PARENT_BLOCK], len(causes), field)


def parent_blocks(board, n, start):
    parents = live_parents(board.selection_rows[n]["value"]["depends_on"], board.rows)
    for pos in range(start, len(parents), PARENT_BLOCK):
        yield ParentBlock(n, tuple(parents[pos : pos + PARENT_BLOCK]))


def inline_nodes(packet):
    """An over-budget projection can skip an ID to fit an earlier key choice."""
    return tuple(int(item["id"][1:]) for item in packet["choices"])


def missing_choices(board, packet, selection, *, evidence=False, blockers=()):
    """Keep a result with its prerequisites, even across pages."""
    first = frozenset(selection.refresh_first)
    if evidence:
        needed = {
            n
            for n in selection.review
            if board.rows[n].get("needs_review")
            and not board.selection_rows[n].get("result_hold")
        }
    else:
        visible = inline_nodes(packet)
        shown = {
            n
            for n, item in zip(visible, packet["choices"])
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
        yield from blockers
        for n, item in zip(visible, packet["choices"]):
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
                first=first,
            )
        if pending:
            for group in selection.groups:
                for n in group:
                    if n in pending:
                        yield ResultRef(n)
        if blockers := needed.intersection(selection.blocker_prerequisites):
            needed.difference_update(blockers)
            yield from choice_refs(
                board,
                selection.groups,
                blockers,
                selection.review_sources,
                result_status=selection.result_status,
                first=first,
            )
    yield from choice_refs(
        board,
        selection.groups,
        needed,
        selection.review_sources,
        evidence=evidence,
        result_status=selection.result_status,
        first=first,
    )


class ChoiceRef(NamedTuple):
    node: int
    cycle: int | None
    source: int | None
    result_status: str | None
    refresh: bool


@dataclass(frozen=True, slots=True)
class ReviewChange:
    """One historical comparison for an edit already on the selected path."""

    node: int

    def render(self, board, scope):
        row = board.selection_rows[self.node]
        item = dict(id=label(self.node), revision=row["revision"])
        change = board.review_change(self.node)
        if change is None:
            return dict(item, status="history_unavailable")
        inputs = change.get("input_change", {})
        visible = {}
        # Reserve the whole previous choice, even when all 1,200 characters
        # need escaping. A single edit can change both edges and citations.
        remaining = 8
        for field, ids in inputs.items():
            if field.startswith("more_"):
                continue
            shown = list(islice((label(n) for n in ids if n in scope), remaining))
            if shown:
                visible[field] = shown
                remaining -= len(shown)
            count = len(ids) + inputs.get("more_" + field, 0)
            if count > len(shown):
                visible["more_" + field] = count - len(shown)
        item.update(change)
        if inputs:
            item["input_change"] = visible
        return item


def choice_refs(
    board,
    groups,
    needed,
    sources,
    *,
    evidence=False,
    reference=False,
    result_status=None,
    first=(),
):
    seen = set()
    for group in groups:
        cycle = group[0] if len(group) > 1 else None
        for n in group:
            if n not in needed:
                continue
            status = result_status.get(n) if result_status else None
            yield ChoiceRef(n, cycle, sources.get(n), status, n in first)
            row = board.selection_rows[n]
            if row.get("result_hold"):
                continue
            if evidence:
                source = sources.get(n)
                if source is None and n in board.reviews.at_source:
                    source = n
                if source is not None and source not in seen:
                    seen.add(source)
                    root = board.selection_rows[source]
                    if not root.get("result_hold") and (
                        source in needed or not root.get("needs_review")
                    ):
                        yield ReviewChange(source)
            if reference and row.get("correction"):
                continue
            parents = row["value"].get("depends_on", ())
            limit = parent_prefix(row, evidence)
            if len(parents) > limit and (evidence or not row.get("needs_review")):
                yield from parent_blocks(board, n, limit)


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
    # IDs visible on this path for shared quotes and historical citations.
    scope: frozenset[int] | None = None
    # A long review has one stream of active quotes followed by all withdrawals.
    # A short review can carry notices directly beside its pending records.
    notices: tuple[ReleaseRef, ...] = ()
    inline_releases: dict | None = None
    # Issuing a continuation never marks its preceding page as read.
    intent_starts: set[int] = field(
        default_factory=set, init=False, compare=False, repr=False
    )

    @classmethod
    def for_review(cls, board, receipt, order, index):
        """Keep live IDs and revisions even if two shared scopes look alike here."""
        refs = tuple(intent_order(index, order))
        scope = frozenset(order) if refs or board.intent_releases else None
        notices = tuple(recent_releases(board.release_notices, scope))
        return cls(
            uuid4().hex,
            "intent_cursor",
            revision(board),
            refs,
            len(refs),
            review_id=receipt,
            scope=scope,
            notices=notices,
        )

    @classmethod
    def for_prerequisites(
        cls, board, receipt, inputs, parents, reports=(), *, pending=()
    ):
        groups = dependency_schedule(parents, inputs) if inputs else ()
        status, first = (
            board.pending_citations.hints(parents, pending)
            if pending and board.citing
            else ({}, ())
        )
        refs = tuple(ResultRef(n) for n in reports) + tuple(
            choice_refs(
                board,
                groups,
                set(inputs),
                {},
                reference=True,
                result_status=status,
                first=frozenset(first),
            )
        )
        return cls(
            uuid4().hex,
            "decision_cursor",
            revision(board),
            refs,
            len(inputs),
            review_id=receipt,
        )

    def inline_review(self, board, room):
        """A short list can replace its cursor only with the complete evidence."""
        if not self.refs or self.total > INLINE_INPUTS:
            return None
        fields = {}
        inputs = []
        for ref in self.refs:
            if isinstance(ref, ParentBlock):
                return None
            if isinstance(ref, ResultRef):
                item = public_result(label(ref.node), board.results[ref.node])
                room -= tool_bytes(item) + 2
                if room < 0:
                    return None
                fields.setdefault("agent_results", []).append(item)
            else:
                inputs.append(ref)
        if fields:
            fields.update(review_id=self.review_id, review_only=True)
        if inputs:
            items = inline_inputs(
                board.selection_rows, [ref.node for ref in inputs], room
            )
            if not items:
                return None
            for item, ref in zip(items, inputs):
                mark_result(item, ref.result_status, ref.refresh)
            fields["live_context"] = items
        return fields

    def matching_results(self, board, reports):
        """A page can expire while the exact cited report stays applicable."""
        thread, _, _, workspace = self.revision
        if thread != board.thread or workspace != board.files.workspace:
            return {}
        return {
            n: self.read_results[n]
            for n in reports
            if n in self.read_results
            and self.read_results[n] == identity(board.results[n])
        }

    def cursor(self, start=0):
        return f"{self.key}:{start}"

    @property
    def count(self):
        return len(self.refs) + len(self.notices)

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
        get_distances=None,
        review_path=None,
        asking=False,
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
                    and r.scope == scope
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
                    scope=scope,
                )
            elif receipt.patches is not patches:
                # A change to the available file space need not interrupt a
                # read of the very same decision or material text.
                receipt = replace(receipt, patches=patches)
            packet[field] = receipt.cursor()
            pages.append(receipt)

        count = packet.get("omitted_intent_count", 0)
        if count or packet.get("more_releases"):
            shown = {int(row["id"][1:]) for row in packet.get("user_intent", ())}
            missing = tuple(ref for ref in refs if ref not in shown)
            if packet.get("more_releases"):
                owners = intent_scope
                if owners is None:
                    owners = selection.order if selection else ()
                releases = tuple(recent_releases(board.release_notices, owners))
                partial, start = release_gap(releases, packet)
                missing += partial + releases[start:]
            add(
                "intent_cursor",
                missing,
                count,
                scope=frozenset(intent_scope) if intent_scope is not None else None,
            )
        if selection is not None:
            # Keep every pending marker on a joined report. Only this
            # edit can open previous wording or pending file groups.
            reviewable = frozenset() if asking else selection.review
            if review_path and reviewable:
                reviewable = reviewable.intersection(
                    review_path.pending(board, LiveParents(board.rows))
                )
            active = pending = None
            # A prerequisite supplement has no selected files or materials.
            if parts is not None:
                active, pending = board.files.pages(
                    board,
                    packet,
                    selection,
                    parts,
                    hidden,
                    previous,
                    get_distances=get_distances,
                    reviewable=reviewable,
                )
            if active:
                packet["patch_cursor"] = active.cursor()
                pages.append(active)
            if pending:
                # A pending path becomes visible only through review_cursor.
                pages.append(pending)
            if selection.recoverable and not asking:
                blocks = tuple(
                    RecoveryBlock(ref, nodes[i : i + CANDIDATE_BLOCK], len(nodes))
                    for ref, nodes in selection.recoverable.items()
                    for i in range(0, len(nodes), CANDIDATE_BLOCK)
                )
                add("recovery_cursor", blocks, len(selection.recoverable))
            if reviewable:
                # Local holds share the selector's exclusion rules but
                # cannot be settled by reading a review in this checkout.
                missing = tuple(
                    missing_choices(
                        board,
                        packet,
                        replace(selection, review=reviewable),
                        evidence=True,
                    )
                )
                if missing:
                    total = sum(isinstance(ref, ChoiceRef) for ref in missing)
                    scope = frozenset(
                        n
                        for n in selection.order
                        if not board.selection_rows[n].get("result_hold")
                    )
                    add("review_cursor", missing, total, pending, scope=scope)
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
            blockers = (
                *missing_routes(packet, selection.work_blockers),
                *missing_routes(packet, selection.result_changes, "result_changes"),
            )
            if (
                count
                or blockers
                or packet.get("omitted_result_count")
                or any("dependency_count" in row for row in packet["choices"])
            ):
                add(
                    "decision_cursor",
                    tuple(missing_choices(board, packet, selection, blockers=blockers)),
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
        search = field == "patch_cursor" and isinstance(cursor, dict)
        if search:
            if set(cursor) != {"cursor", "match_path"}:
                raise ValueError("Use the initial patch_cursor and match_path")
            cursor = cursor["cursor"]
        if not isinstance(cursor, str) or len(cursor) > 56:
            raise ValueError(f"Invalid {field}")
        key, _, suffix = cursor.partition(":")
        receipt = next((r for r in receipts if r.field == field and r.key == key), None)
        if not receipt and field == "patch_cursor" and not search:
            receipt = next(
                (
                    page
                    for r in receipts
                    if r.field == field
                    for page in r.searches.values()
                    if page.key == key
                ),
                None,
            )
        if not receipt or not suffix.isascii() or not suffix.isdecimal():
            raise ValueError(f"Use {field} from the active request")
        start = int(suffix)
        if start >= receipt.count or str(start) != suffix:
            raise ValueError(f"Invalid {field} position")
        board.refresh()
        if receipt.revision != revision(board):
            raise ValueError(f"The decision map changed. Use the latest {field}.")
        if search:
            if start:
                raise ValueError("Search from the initial patch_cursor")
            return receipt.search(board, args[field]["match_path"])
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
            if isinstance(ref, ReleaseRef):
                return "withdrawals", ref.render()
            return "intents", scoped_quote(board.intents[ref], self.scope)
        if isinstance(ref, RecoveryBlock):
            return "recoverable", ref.render(board)
        if isinstance(ref, ReviewChange):
            return "review_changes", ref.render(board, self.scope)
        if isinstance(ref, RouteBlock):
            return ref.field, ref.render()
        if isinstance(ref, ParentBlock):
            return "more_dependencies", dict(
                id=label(ref.node),
                depends_on=list(map(label, ref.parents)),
            )
        n, cycle, source, result_status, refresh = ref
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
                refresh=refresh,
            )
            if evidence and row.get("result_refs"):
                # A citation may have lost its last edge on this path.
                # Only the full review can name the unselected sources.
                scope = self.scope or ()
                for key, ids in citations(row, board.review_losses).items():
                    visible = [label(p) for p in ids if p in scope]
                    if visible:
                        item[key] = visible
                    if key == "lost_results" and len(visible) < len(ids):
                        item["lost_result_count"] = len(ids) - len(visible)
        if cycle:
            item["cycle"] = label(cycle)
        return ("pending" if evidence else "choices"), item

    def intent_page(self, board, start, *, available=None):
        """Return whole quotes and identify this page after its last entry."""
        if start and start not in self.intent_starts:
            raise ValueError("Invalid intent_cursor position")
        count = self.count
        result = dict(intents=[], intent_total=self.total)
        if count > self.total:
            result["withdrawal_total"] = count - self.total
        if self.review_id is not None:
            result["review_id"] = self.review_id
        marker = dict(intent_page=self.cursor(start))
        # With the tool's JSON spacing, adding a field costs the size of a
        # one-field object (the comma and space take the place of its braces).
        room = INTENT_PAGE_BYTES - tool_bytes(result) - tool_bytes(marker)
        cursor_cost = tool_bytes(dict(intent_cursor=self.cursor(0))) - 1
        batch = []
        end = start
        for index in range(start, count):
            if index < len(self.refs):
                ref = self.refs[index]
            else:
                ref = self.notices[index - len(self.refs)]
            name, item = self.entry(board, ref)
            if batch and batch[-1][0] == name:
                room -= 2  # Array separator.
            elif name == "withdrawals":
                room -= tool_bytes(dict(withdrawals=[]))
            room -= tool_bytes(item)
            if room < 0:
                break
            batch.append((name, item))
            # A short last entry can fit in the space freed by dropping
            # the continuation. Keep the last usable boundary until then.
            if index + 1 == count or room >= cursor_cost + len(str(index + 1)):
                end = index + 1
        if end == start:
            raise ValueError("Context item exceeds the page size")
        for name, item in batch[: end - start]:
            result.setdefault(name, []).append(item)
        if end < count:
            result["intent_cursor"] = self.cursor(end)
        result.update(marker)
        # An embedded page must be interchangeable with the independent read.
        # A page that did not fit must not authorize a guessed continuation.
        if available is not None and tool_bytes(result) > available:
            return None
        if end < count:
            self.intent_starts.add(end)
        return result

    def page(self, board, start):
        if self.field == "intent_cursor":
            return self.intent_page(board, start)
        batch = self.refs[start : start + 12]
        items = None
        if self.field == "recovery_cursor":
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
            cost = tool_bytes(item)
            if self.field == "review_cursor":
                cost = max(cost, projected_bytes(item))
            room -= cost + 2
            if room < 0:
                break
            result.setdefault(field, []).append(item)
            end += 1
        if end == start:
            raise ValueError("Context item exceeds the page size")
        if end < self.count:
            result[self.field] = self.cursor(end)
        if self.field == "recovery_cursor":
            ticket, _ = self.grants.setdefault(start, (uuid4().hex, end))
            result["restore_cursor"] = ticket
        if self.patches:
            self.patches.suggest(board, result)
        if "agent_results" in result:
            self.read_results.update(received(result))
        return result
