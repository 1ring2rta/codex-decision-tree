"""Thread-local working position and model request projections."""

from collections import deque
from contextlib import closing
from dataclasses import dataclass, field, replace
from functools import cache, cached_property
import json
import hashlib
import sqlite3
from uuid import uuid4
import weakref

import agent_results
import result_sources
from branch_pages import BranchPages
from components import Components, label
from context_pages import (
    INLINE_INPUTS,
    MAX_CONTEXT_BYTES,
    REPAIR_BYTES,
    Remainder,
    ResultRef,
    attach_routes,
    choice,
    cursor_bytes,
    first_route_bytes,
    mark_result,
    material_card,
    merge_inputs,
    missing_routes,
    packed,
    projected_bytes,
    recent_releases,
    release_gap,
    release_packet,
    reply_cost,
    review_inputs,
    review_reference,
    revision,
    scoped_quote,
    tool_bytes,
)
from context_selector import (
    INLINE_EXCERPTS,
    Reply,
    ReplyIndex,
    Retirement,
    Selection,
    answer_inputs,
    dependency_order,
    evidence_distances,
    follow_work,
    intent_order,
    prioritize_blockers,
    prioritize_changes,
    prioritize_results,
    reconnect_work,
    review_prerequisites,
    review_tips,
    select_context,
    select_excerpts,
    select_key_choices,
)
from decision_index import cited_reports, graph_index, rule_index
from graph import MAX_WORK, LiveParents, decision_parents, fingerprint, is_key, processed
from patch_paths import PatchPages, TurnPatches
from record_pages import OpenReviews, REVIEW_BYTES, listed_count
import questions
import reply_detail
from reply_pages import REPLY_METADATA, ReplyPages
from wording import mark_wording


PORTABLE_WINDOW = 32000
BASE_FRAME = 100
REPLY_HEADER = len(',"prior_replies":[]')
# The stock server does not expose a native window number. A subsequent
# compaction notification is evidence that this reply predates a new window.
UNKNOWN_WINDOW = (1 << 63) - 1
HISTORY_BYTES = 1536
MAX_ASSISTANT_TURNS = 4096
# Scanning short histories costs less than building and sorting candidate lists.
REPLY_INDEX_MIN = 256


@dataclass(frozen=True)
class History:
    replies: tuple[Reply, ...]
    excerpts: dict[str, str]
    sizes: dict[str, int] = field(default_factory=dict, compare=False, repr=False)

    @cached_property
    def indexed(self):
        return ReplyIndex(self.replies)

    def cost(self, turn, targets):
        # A recoverable turn always has the same complete set of sources in
        # this snapshot. A new epoch or a new receipt discards the sizes too.
        if turn not in self.sizes:
            self.sizes[turn] = reply_cost(
                turn, list(map(label, targets)), self.excerpts[turn]
            )
        return self.sizes[turn]


@dataclass(frozen=True)
class InputPath:
    """A submitted selection, independent of later cursor or work changes."""

    nodes: tuple[int, ...]
    revision: int
    preview: int | None


@dataclass(frozen=True, slots=True)
class InputBasis:
    """Versions of the paths supplied to Main, independent of reply ownership."""

    token: tuple
    paths: dict[int, str]
    project: str = ""
    inline_results: dict[int, str] = field(default_factory=dict)
    paged_results: dict[int, str] = field(default_factory=dict)
    # Only reply evidence carried by the final native request. It can
    # invalidate a later answer without making its sources working cards.
    inherited: dict[int, str] | None = None
    # Share the index's version table. Only paths represent delivered inputs.
    versions: dict[int, str] = field(default_factory=dict, compare=False, repr=False)

    @property
    def results(self):
        return self.inline_results | self.paged_results


class StaleInputs(ValueError):
    """The delivered selection changed before Main's batch could commit."""


class StalePrerequisites(StaleInputs):
    """A proposed dependency changed outside the working selection."""

    def __init__(self, nodes):
        self.nodes = nodes
        super().__init__(
            "A prerequisite changed. Nothing was saved. Read prerequisite_context "
            "and its remaining pages, then reassess the whole batch. Work is unchanged."
        )


@dataclass(slots=True)
class PrerequisiteRead:
    """A supplemental read cannot confirm a dependency before its last page."""

    packet: dict | None
    pages: tuple
    versions: dict[int, str]
    cursors: dict[str, str] = field(default_factory=dict)
    results: dict[int, str] = field(default_factory=dict)

    def delivered(self, args, result):
        if self.packet is not None:
            data = result.get("prerequisite_context")
            if data is not self.packet:
                return False
            self.cursors = {p.field: data[p.field] for p in self.pages}
            self.packet = None
        else:
            if "error" in result:
                return False
            field = next((k for k, v in self.cursors.items() if args.get(k) == v), None)
            if not field:
                return False
            if field in result:
                self.cursors[field] = result[field]
            else:
                del self.cursors[field]
            data = result
        self.results.update(agent_results.received(data))
        return not self.cursors


@dataclass(slots=True)
class Prerequisites:
    """Compare explicit joins with the first delivery of this input."""

    initial: dict[int, str] | None = None
    refreshed: dict[int, str] = field(default_factory=dict)
    results: dict[int, str] = field(default_factory=dict)
    pending: PrerequisiteRead | None = None

    def begin(self, basis):
        if basis is not None and self.initial is None:
            self.initial = basis.versions

    def check(self, index, basis, changes):
        current = index.path_versions
        if self.initial is None or (current is self.initial and not self.refreshed):
            return
        # A projection after a tool call refreshes only its own closure.
        # A map listing does not deliver the rules behind the listed choices.
        changed = {}
        for row in changes:
            for n in row.get("depends_on", ()):
                previous = self.refreshed.get(n, self.initial.get(n))
                if previous != current.get(n):
                    if n not in current:
                        raise ValueError(
                            f"{label(n)} is no longer available. Nothing was saved. "
                            "Reassess the batch using live prerequisites."
                        )
                    changed[n] = None
        if changed:
            covered = set(dependency_order(index.parents, basis.paths))
            if roots := tuple(n for n in changed if n not in covered):
                raise StalePrerequisites(roots)

    def delivered(self, args, result):
        """Credit only a complete response written to the tool connection."""
        if self.pending and self.pending.delivered(args, result):
            self.refreshed.update(self.pending.versions)
            self.results.update(self.pending.results)
            self.pending = None


@dataclass(slots=True)
class NativeDelivery:
    """Evidence for the current input, independent of the projection cache."""

    current: bool = False
    scope: tuple[dict, dict, int] | None = None
    gap: bool = False
    compacting: bool = False
    pending: object | None = None

    def begin(self):
        # Overlapping sockets can drain in a different order. Only the
        # latest request can supply a receipt for this selection.
        self.current = False
        self.scope = None
        self.pending = object()
        return self.pending

    def compact(self, started):
        self.compacting = started
        self.current = False
        self.scope = self.pending = None

    def projected(self, scope):
        # A later request can authorize its own writes. It cannot supply
        # the missing history of a reply spanning several requests.
        self.pending = None
        self.current = scope is not None
        self.compacting = False
        self.scope = scope
        if not self.current:
            self.gap = True

    def responded(self):
        # A usage notification can close a request, never prove delivery.
        if not self.current:
            self.gap = True
        self.current = False
        self.pending = None

    def tool(self):
        # Multiple calls can share one response. Their results require
        # another model request even on hosts without usage events.
        if not self.current:
            self.gap = True
        self.scope = None

    @property
    def complete(self):
        return self.scope is not None and not self.gap


def snapshot_tag(turn, name, value):
    """Checksum the exact additional context consumed by this turn."""
    # Keep the original delivery records for portable selections readable.
    prefix = "" if name == "decision_context" else name + "\0"
    return hashlib.sha1(
        (turn + "\0" + prefix + value).encode(), usedforsecurity=False
    ).hexdigest()


@dataclass(frozen=True, slots=True)
class PortableInput:
    """A graph packet awaiting delivery. Never contains the user's draft."""

    nodes: tuple[int, ...]
    sources: dict
    targets: dict
    pages: tuple
    value: str
    inputs: tuple[int, ...]
    basis: InputBasis

    def receipt(self, turn):
        return snapshot_tag(turn, "decision_context", self.value)


@dataclass(frozen=True, slots=True)
class WorkRead:
    """A portable selection bound to the saved position that authorized it."""

    key: str
    nodes: tuple[int, ...]
    version: tuple[int, tuple | None]
    pages: tuple
    inputs: tuple[int, ...]
    basis: InputBasis
    keys: dict[int, bool]


@dataclass(frozen=True)
class Projection:
    selection: Selection
    context: dict
    recalled: list
    indexed: int
    reply_nodes: dict[str, list[str]]

    def request(self):
        plan = dict(
            context=self.context, omit=list(self.selection.omit), recalled=self.recalled
        )
        if self.reply_nodes:
            plan["reply_nodes"] = self.reply_nodes
        return plan


@dataclass(frozen=True)
class NativeRequest:
    key: tuple
    plan: dict
    pages: ReplyPages | None = None
    detail: reply_detail.Detail | None = None
    projected: bool = True
    inputs: tuple[int, ...] = ()
    basis: InputBasis | None = None
    projection: Projection | None = None
    legacy: bool = False

    @property
    def packet(self):
        return self.detail.plan if self.detail else self.plan

    @cached_property
    def encoded(self):
        # Repeated tool calls can see exactly the same input. Replacing
        # this request (including on page delivery) drops the encoded copy.
        plan = dict(self.packet, protocol=1)
        # Older hosts read the labels as text and still need the real
        # turn ID to filter replies. Keep the shared projection unchanged.
        if self.legacy and (nodes := plan.pop("reply_nodes", None)):
            plan["recalled"] = [
                [turn, "[" + " ".join(nodes[turn]) + "]\n" + text]
                for turn, text in plan["recalled"]
            ]
        return packed(plan).encode()

    def with_positions(self, positions):
        # Only the final field depends on where portable messages landed
        # in this window. Append it inside the encoded object's closing brace.
        return b"".join(
            (
                memoryview(self.encoded)[:-1],
                b',"replace_portable":',
                packed(positions).encode(),
                b"}",
            )
        )

    def delivered_basis(self, plan):
        """Bind the visible replies and only the excerpts sent in this request."""
        if not self.basis or not self.projection:
            return self.basis
        selection = self.projection.selection
        inherited = selection.inherited_inputs
        if not inherited and not selection.recall_inputs:
            return self.basis
        for turn, _ in plan.get("recalled", ()):
            if extra := selection.recall_inputs.get(turn):
                inherited = questions.with_inherited(inherited, extra)
        if not inherited:
            return self.basis
        return replace(
            self.basis,
            paths=questions.with_inherited(self.basis.paths, inherited),
            inherited=inherited,
        )


def reply_targets(scope):
    if not scope:
        return {}, {}, False
    data = json.loads(scope)
    targets = {int(n): root for n, root in data.get("nodes", data).items()}
    evidence = {
        int(n): {int(owner): version for owner, version in sources.items()}
        for n, sources in data.get("evidence", {}).items()
    }
    return targets, evidence, data.get("registration") is True


def decision_targets(sources, tips):
    """Keep off-path versions for validation without giving them the reply."""
    nodes = {n: n for n in tips if n in sources}
    evidence = {n: v for n, v in sources.items() if n not in nodes}
    return dict(nodes=nodes, evidence=dict.fromkeys(nodes, evidence))


def inherit_reply_inputs(owners, targets, inherited):
    """A verified change to any input invalidates the entire joint reply."""
    nodes = targets.get("nodes") or {n: n for n in owners}
    evidence = dict(targets.get("evidence", {}))
    # Store the shared inputs once, in the existing per-card format. Even on
    # a partial selection reply_matches checks every card for stale evidence.
    first = next(iter(nodes))
    evidence[first] = questions.with_inherited(evidence.get(first, {}), inherited)
    return dict(nodes=nodes, evidence=evidence)


def recent_sources(selection, assistant_turns, space):
    """Align a suffix with the assistant messages left in this request.

    The host counts backwards before exclusions. In the returned list the
    newest message comes last. Unknown messages must retain their positions.
    """
    if not selection.visible_targets:
        return []
    room = space - len(',"recent_assistant_nodes":[]')
    suffix = []
    seen = set()
    for turn in assistant_turns:
        if turn in selection.omit:
            continue
        if len(suffix) == 32:
            break
        targets = selection.visible_targets.get(turn)
        # Earlier commentary from the same turn is not its final answer.
        nodes = list(map(label, targets)) if targets and turn not in seen else None
        seen.add(turn)
        room -= projected_bytes(nodes) + 1
        if room < 0:
            break
        suffix.append(nodes)
    while suffix and suffix[-1] is None:
        suffix.pop()
    return suffix[::-1]


# All entries include an ID, revision, quoted text and a scope. An empty
# project rule is a strict lower bound for every legal nonempty quotation.
MIN_RULE = projected_bytes(dict(id="I01", revision=1, quote="", project=True)) + 1


def closure(rows, roots):
    """Resolve board rows for callers without a precomputed graph."""
    return {n: rows[n] for n in dependency_order(decision_parents(rows), roots)}


def active(row):
    return row and not row.get("retired") and not row.get("needs_review")


def add_history(data, messages, space):
    """Use only complete, recent user messages, preserving their original order."""
    remaining = min(HISTORY_BYTES, space) - 32
    for text in reversed(messages):
        size = projected_bytes(text) + 1
        if size > remaining:
            break
        data.setdefault("earlier_user_messages", []).insert(0, text)
        remaining -= size
        space -= size
    return space - 32


def continuity(
    rows,
    number,
    pending,
    work,
    messages=(),
    *,
    intent=None,
    inputs=(),
    losses=None,
    focused=False,
):
    """Read-only context for one correction. Only the receipt defines review."""
    data = dict(intent or {})
    # The remaining framing also covers a file cursor for a long review.
    space = add_history(data, messages, REPAIR_BYTES - projected_bytes(data) - 96)
    source = rows[number]

    def details(row):
        if rows[row["id"]].get("result_hold"):
            return review_reference(rows[row["id"]], rows)
        value = row["value"]
        entry = dict(id=row["id"], decision=value["decision"])
        entry.update(review_inputs(row, rows, losses))
        mark_wording(entry, row)
        if is_key(row):
            entry["key"] = True
        return entry

    # Preserve working decisions and other prerequisites of the affected
    # choices. Accepted and key choices made later can also constrain repairs.
    candidates = dict.fromkeys(work)
    for row in (source, *pending):
        candidates.update(dict.fromkeys(row["value"].get("depends_on", ())))
    candidates.update(dict.fromkeys(inputs))
    if not focused and (is_key(source) or pending):
        candidates.update(
            dict.fromkeys(
                n
                for n in sorted(rows, reverse=True)
                if n > number and (rows[n].get("aligned") or is_key(rows[n]))
            )
        )
    reserve = min(1024, space // 2)
    opened_from = data.get("opened_from", {}).get("id")
    for n in candidates:
        row = rows.get(n)
        if n == number or n == opened_from:
            continue
        if n in inputs:
            item = review_reference(row, rows)
        elif active(row) and not row.get("correction"):
            item = details(row)
        else:
            continue
        size = projected_bytes(item) + 1
        if size > reserve:
            continue
        data.setdefault("live_context", []).append(item)
        reserve -= size
        space -= size
        if len(data["live_context"]) == INLINE_INPUTS:
            break
    for row in pending:
        if row["id"] == number:
            continue
        item = details(row)
        size = projected_bytes(item) + 1
        if size > space:
            break
        data.setdefault("before_review", []).append(item)
        space -= size
    return data


def intent_packet(intents, refs, limit, *, scope=None, releases=()):
    """Use whole quotations, never a clipped fragment that could invert meaning."""
    result = {}
    records = []
    for ref in refs:
        if limit <= MIN_RULE:
            break
        source = intents[ref]
        quote = source["quote"]
        if len(quote) > limit - MIN_RULE or len(quote.encode()) > limit - MIN_RULE:
            continue
        item = dict(id=f"I{ref:02}", revision=source["revision"], quote=quote)
        if source.get("project"):
            item["project"] = True
        else:
            source = scoped_quote(source, scope)
            item["nodes"] = [label(n) for n in source["nodes"]]
            if "other_node_count" in source:
                item["other_node_count"] = source["other_node_count"]
        size = projected_bytes(item) + 1
        if size <= limit:
            limit -= size
            records.append(item)
    if records:
        result["user_intent"] = records
    if len(records) != len(refs):
        result["omitted_intent_count"] = len(refs) - len(records)
    if releases:
        result.update(release_packet(releases, limit))
    return result


def select_material(items, selection, space):
    """Return complete cards and their cost, including any native fallback."""
    room = space - len(',"material":[]')
    sent = []
    for n in selection.material:
        if room < 40:
            break
        row = items[n]
        stale = n in selection.outdated
        # Avoid serializing thousands of long notes just to learn they
        # cannot fit. Even one-byte characters need this much space.
        length = 0 if row["state"] == "reverted" else len(row["text"])
        turn = selection.discussions.get(n)
        present = turn in selection.visible_targets
        if row["state"] == "done" and not stale and not present:
            length += len(row["answer"])
        if length + 40 > room:
            continue
        item = material_card(n, row, stale)
        extra = 0
        if turn and item.get("reply") and (present or not item.get("reply_truncated")):
            # Either the original turn or the fallback supplies this answer.
            # Budget both references before admitting a card, even at the
            # exact boundary between a full request and its first page.
            item["reply_turn"] = turn
            text = item.pop("reply")
            if present:
                item.pop("reply_truncated", None)
            else:
                extra = reply_cost(turn, [item["id"]], text)
        size = projected_bytes(item) + 1 + extra
        if size <= room:
            sent.append(item)
            room -= size
    return sent, space - room if sent else 0


def add_results(sent, order, results, space):
    """Fit complete summaries and charge the shared array header only once."""
    room = space if sent else space - len(',"agent_results":[]')
    before = len(sent)
    for n in order:
        if room < 100:
            break
        if n in sent or len(results[n]["text"]) + 100 > room:
            continue
        item = agent_results.public_result(label(n), results[n])
        size = projected_bytes(item) + 1
        if size <= room:
            sent[n] = item
            room -= size
    return space - room if len(sent) > before else 0


def choice_bytes(n, item, sizes):
    """Reuse byte counts within a graph snapshot, never rendered choices."""
    if sizes is None or n is None or "result_status" in item:
        return projected_bytes(item)
    if "status" in item:
        if item["status"] != "needs_review" or "previous_decision" in item:
            return projected_bytes(item)
        # An inherited review can name its source only on some paths.
        n = n, item.get("review_from")
    if n not in sizes:
        sizes[n] = projected_bytes(item)
    return sizes[n]


def promote_keys(packet, rows, owners, index, selection, charges, available, sizes):
    """Trade distant wording for key choices after reserving all other inputs."""
    visible = dict(zip(charges, packet["choices"], strict=True))
    pinned = set(owners).union(
        selection.review,
        selection.result_prerequisites,
        selection.results,
        selection.result_status,
    )
    for owner in owners:
        pinned.update(selection.result_changes.get(owner, ()))
    shown, markers = {}, {}
    for n, item in visible.items():
        if (
            n in index.result_citations
            or "dependency_count" in item
            or item.get("status") not in (None, "read_details")
        ):
            pinned.add(n)
        if "decision" in item:
            shown[n] = charges[n]
        elif n not in pinned:
            markers[n] = charges[n]
    keys = {
        n
        for n, row in rows.items()
        if is_key(row)
        and n not in pinned
        and n not in index.result_citations
        and not row.get("correction")
        and not row.get("result_hold")
    }
    if keys.issubset(shown):
        return available, visible

    def size(item, n=None):
        # Choice, separator and its ID in the dependency schedule.
        return choice_bytes(n, item, sizes) + len(item["id"]) + 6

    def cost(n):
        # Only complete, unpinned choices are eligible here. A warm price
        # lets us skip building their dependency lists until they win space.
        if sizes is not None and n in sizes:
            return sizes[n] + len(label(n)) + 6
        return size(choice(n, rows[n], rows), n)

    # Only exchange bytes already charged to choices. Reply excerpts and
    # file paths still have at least as much space as in the first pass.
    spare = sum(markers.values())
    selected = select_key_choices(
        index.parents,
        selection.order,
        owners,
        shown,
        spare,
        cost,
        keys=keys,
        marked={n for n in keys if rows[n].get("key_override")},
        processed={n for n in keys if processed(rows[n])},
        protected=pinned,
        minimum=size(dict(id="D01", revision=1, decision="", key=True)),
    )
    if selected == tuple(shown):
        return available, visible
    chosen = {n: visible[n] for n in pinned if n in visible and n not in shown}
    room = spare + sum(shown.values())
    for n in selected:
        if n in shown:
            chosen[n] = visible[n]
            room -= shown[n]
        else:
            chosen[n] = choice(n, rows[n], rows)
            room -= size(chosen[n], n)
    for n, charge in markers.items():
        if n not in chosen and charge <= room:
            chosen[n] = visible[n]
            room -= charge
    return available + room, {n: chosen[n] for n in rows if n in chosen}


def reserve_work_files(
    choices, rows, owners, charges, rules, files, hidden, available, limit
):
    """Make a little room for recent work on a path that already needs a page."""
    near = owners.copy()
    for n in owners.intersection(choices):
        near.update(rows[n]["value"].get("depends_on", ()))
    # A path can belong to several cards, in any order. Require the whole
    # group on the working cards or their visible, direct prerequisites.
    nearby = (n for n, item in choices.items() if n in near and "decision" in item)
    target = files.work_bytes(owners, nearby, hidden, limit)
    if not target or available >= target:
        return available
    keep = {ref for rule in rules for ref in rule.get("nodes", ())}
    for n in reversed(charges):
        item = choices.get(n)
        if (
            n in near
            or not item
            or item.get("key")
            or "status" in item
            or item["id"] in keep
            or processed(rows[n])
            or charges[n] > target
        ):
            continue
        if available + charges[n] > limit:
            break
        del choices[n]
        available += charges[n]
        if available >= target:
            break
    return available


def frame_bytes(count):
    return len(f',"dependency_groups":[],"omitted_count":{count}') + REPLY_HEADER


def context_budget(window):
    return max(1024, min(MAX_CONTEXT_BYTES, (window or 128000) // 12))


def packet(
    rows,
    roots,
    items,
    window,
    selection=None,
    intents=None,
    *,
    page_replies=False,
    files=None,
    hidden=(),
    intent_scope=None,
    releases=None,
    results=None,
    index=None,
    sizes=None,
):
    """Spend a bounded UTF-8 budget on actual choices before background material."""
    budget = context_budget(window)
    page_patches = files and files.has_active(selection, hidden)
    result = dict(work=[], choices=[])
    # Undoing a join can expose more roots than a user can pick by hand.
    # Keep the complete selection locally and bound even the list of IDs.
    # Charge the same framing before and after compaction. A newly eligible
    # answer must never evict a decision or change a dependency page.
    frame = frame_bytes(len(rows)) + REPLY_METADATA if page_replies else BASE_FRAME
    room = budget // 4 - (frame - BASE_FRAME)
    if selection and selection.recoverable:
        # A small window may need all cursors at once. Trim only
        # the displayed tips, keeping every path in the selector.
        room -= cursor_bytes("recovery_cursor")
    if page_patches:
        room -= cursor_bytes("patch_cursor")
    for n in roots:
        name = label(n)
        room -= len(name) + 3
        if room < 0:
            result["omitted_work_count"] = len(roots) - len(result["work"])
            break
        result["work"].append(name)
    if selection and (selection.intents or releases):
        result.update(
            intent_packet(
                intents,
                selection.intents,
                min(4096, budget // 3),
                scope=intent_scope,
                releases=recent_releases(
                    releases, rows if intent_scope is None else intent_scope
                ),
            )
        )
    if selection and selection.recoverable:
        result["recoverable_count"] = len(selection.recoverable)
    available = budget - projected_bytes(result) - frame
    if page_patches:
        available -= cursor_bytes("patch_cursor")
    if result.get("omitted_intent_count") or result.get("more_releases"):
        # Reserve the same cursor bytes for the preview and the delivered view.
        available -= cursor_bytes("intent_cursor")
    cursor_cost = cursor_bytes("decision_cursor") if selection else 0
    routes = selection.work_blockers if selection else {}
    changes = selection.result_changes if selection else {}
    if selection and selection.results:
        # Reserve the same cursor for omitted choices and their evidence.
        result_frame = len(',"omitted_result_count":') + len(
            str(len(selection.results))
        )
        available -= result_frame + cursor_cost
        cursor_cost = 0
    if selection and selection.review:
        available -= cursor_bytes("review_cursor")
    # An unavailable choice cannot be reviewed in this directory. Its
    # reservation can fund a route after the cards and reports are placed.
    unused_review = (
        cursor_bytes("review_cursor")
        if routes and all(rows[n].get("result_hold") for n in selection.review)
        else 0
    )
    if selection and selection.recoverable:
        available -= cursor_bytes("recovery_cursor")
    cards, spent, room = [], 0, 0
    sent = {}
    root_count = None
    held = 0
    if selection and (selection.material or selection.priority_results or changes):
        root_count = len({items[n]["root"] if n < 0 else n for n in roots})
    if selection and selection.material:
        # Reserve a route to the selected material even if the working
        # decisions alone fill the request. Both cursors can be present.
        available -= (
            cursor_bytes("material_cursor")
            + len(',"omitted_material_count":')
            + len(str(len(selection.material)))
        )
    # Track the bytes already charged, in delivery order. A tight
    # window can promote a key choice without encoding the rest twice.
    charges = {}
    deferred = []
    first = frozenset(selection.refresh_first) if selection else ()
    for n, row in rows.items():
        item = choice(
            n,
            row,
            rows,
            source=selection.review_sources.get(n) if selection else None,
            result_status=selection.result_status.get(n) if selection else None,
            refresh=n in first,
        )
        schedule_size = len(item["id"]) + 5 if selection else 0
        size = choice_bytes(n, item, sizes) + 1 + schedule_size
        extra = 0
        # A working choice may have hundreds of direct inputs. Price its
        # wording and citations first, then put back the IDs that fit.
        if (
            selection
            and (selection.priority_results or changes)
            and len(charges) < root_count
            and len(item.get("depends_on", ())) > INLINE_INPUTS
        ):
            parents = item.pop("depends_on")
            item["dependency_count"] = len(parents)
            cost = projected_bytes(item) + 1 + schedule_size
            extra = size - cost
            size = cost
        # Leave room for a prerequisite or a cursor. Charge the latter
        # exactly once, only when at least one choice needs a later read.
        more = len(charges) + 1 < len(rows)
        for_next = (80 if charges else cursor_cost) if more else 0
        if size + for_next > available and "decision" in item:
            available -= cursor_cost
            cursor_cost = 0
            item = dict(id=item["id"], revision=row["revision"], status="read_details")
            if selection:
                mark_result(item, selection.result_status.get(n), n in first)
            size = projected_bytes(item) + 1 + schedule_size
        # A complete selection needs no omitted_count. Reuse that header
        # and any unused review space before moving even the last choice.
        extra_page = (routes or changes) and not more and cursor_cost
        spare = 0
        if extra_page:
            reserve = REPLY_METADATA if page_replies and selection.recall else 0
            spare = frame - len(',"dependency_groups":[],"prior_replies":[]') - reserve
        if size + (cursor_cost if more else 0) > available or (
            extra_page and size + cursor_cost > available + spare + unused_review
        ):
            available -= cursor_cost
            break
        if extra_page:
            # Only the omitted count can be reclaimed permanently. plan()
            # releases reply metadata separately when history fits.
            available += min(spare, len(f',"omitted_count":{len(rows)}')) - cursor_cost
            cursor_cost = 0
        result["choices"].append(item)
        charges[n] = size
        available -= size
        if "dependency_count" in item:
            deferred.append((n, item, parents, extra))
        if len(charges) == root_count:
            if selection.material:
                room = max(0, min(available - cursor_cost, budget // 2))
                cards, spent = select_material(items, selection, room)
                available -= spent
            if selection.priority_results:
                # A cited summary may need more than a third of a short
                # window. Give it the same chance as a working choice.
                direct = selection.priority_results[: selection.direct_result_count]
                available -= add_results(sent, direct, results, available)
                available -= add_results(
                    sent,
                    selection.priority_results,
                    results,
                    min(available, max(1024, budget // 3)),
                )
            if changes and not routes and more:
                # Keep the first explanation ahead of distant choices,
                # without displacing a working choice or a cited report.
                cost = first_route_bytes(changes, "result_changes")
                if available - cursor_cost >= cost:
                    held = cost
                    available -= held
            for root, working, parents, extra in deferred:
                if extra <= available - cursor_cost:
                    del working["dependency_count"]
                    working["depends_on"] = parents
                    charges[root] += extra
                    available -= extra
    if selection and selection.material:
        # Short prerequisites can leave more room than the first pass
        # reserved. Repack in tip-first order with the actual remaining bytes.
        if len(cards) < len(selection.material) and available + spent > room:
            available += spent
            cards, spent = select_material(items, selection, available)
            available -= spent
        if cards:
            result["material"] = cards
        if missing := len(selection.material) - len(cards):
            result["omitted_material_count"] = missing
    if selection and selection.results:
        if extra := add_results(sent, selection.priority_results, results, available):
            available -= extra
            sent = {n: sent[n] for n in selection.priority_results if n in sent}
        available -= add_results(sent, selection.results, results, available)
        if sent:
            result["agent_results"] = list(sent.values())
        if missing := len(selection.results) - len(sent):
            result["omitted_result_count"] = missing
        else:
            available += result_frame
            if (
                not routes
                and not changes
                and len(charges) == len(rows)
                and not any(
                    item.get("status") == "read_details" or "dependency_count" in item
                    for item in result["choices"]
                )
            ):
                available += cursor_bytes("decision_cursor")
    if selection:
        if index is not None and (
            len(charges) < len(rows)
            or any(item.get("status") == "read_details" for item in result["choices"])
        ):
            owners = {items[n]["root"] if n < 0 else n for n in roots}
            available, chosen = promote_keys(
                result, rows, owners, index, selection, charges, available, sizes
            )
            # Keep the decision boundary independent of which replies survived
            # compaction. Only an existing file trail can earn this space.
            if (
                page_replies
                and page_patches
                and len(charges) < len(rows)
                and available < budget // 16
                and not (
                    selection.review
                    or selection.recoverable
                    or selection.material
                    or selection.results
                    or selection.result_status
                    or routes
                    or changes
                )
            ):
                available = reserve_work_files(
                    chosen,
                    rows,
                    owners,
                    charges,
                    result.get("user_intent", ()),
                    files,
                    hidden,
                    available,
                    budget // 16,
                )
            included = chosen.keys()
            result["choices"] = list(chosen.values())
        else:
            included = charges.keys()
        result["dependency_groups"] = [
            [label(n) for n in group if n in included]
            for group in selection.groups
            if not included.isdisjoint(group)
        ]
    if missing := len(rows) - len(result["choices"]):
        result["omitted_count"] = missing
    if routes or changes:
        available += unused_review + held
        needs_page = (
            missing
            or result.get("omitted_result_count")
            or any(
                item.get("status") == "read_details" or "dependency_count" in item
                for item in result["choices"]
            )
        )
        if routes:
            available = attach_routes(
                result, routes, available, needs_page=needs_page or changes
            )
            if changes and not needs_page:
                needs_page = any(missing_routes(result, routes))
        if changes:
            available = attach_routes(
                result,
                changes,
                available,
                needs_page=needs_page,
                field="result_changes",
            )
    return result, available


class Composer:
    """Own a work selection, never a separate conversation or model session."""

    def __init__(self, board):
        self.board = board
        self.parts = Components(board)
        self.work = ()
        self.review_seq = None
        self.full = False
        self.work_revision = self.focus_revision = 0
        self.turn = None
        self.epoch = None
        self.focus = ()
        self.created = None
        self.owned = {}
        self.sources = {}
        self.targets = {}
        self.reply, self.reply_id = "", None
        self.cache = None
        self.basis = None
        self.prerequisites = Prerequisites()
        self.delivery = NativeDelivery()
        self.index_seq = None
        self.result_changes = {}
        self.rules_seq = None
        self.rules = None
        self.last_window = self.last_epoch = None
        self.last_assistant_turns = ()
        self.complete_window = False
        self.history_version = 0
        self._history = None
        self._planned_history = None
        self.portable = None
        self.received_prompt = False
        self.receipts = set()
        self.replacements = None
        self.recent = deque(maxlen=3)
        self.compacted = ()
        self.repair = False
        self.review = None
        self.review_path = None
        self.chat_receipts = {}
        self.open_reviews = None
        self.candidate_revisions = {}
        self.replacement_reads = {}
        self.input_pages = ()
        self.native_pages = ()
        self.work_read = None
        self.branch_pages = None
        self.user_texts = deque(maxlen=8)
        self.latest_chat = ()
        self.intent_only = None
        self.patches = TurnPatches()
        if board.enabled:
            self.restore_work()

    def restore_work(self):
        with closing(sqlite3.connect(self.board.db, timeout=0.25)) as db:
            tables = {
                r[0]
                for r in db.execute(
                    "SELECT name FROM sqlite_master WHERE name IN ('working','review_work')"
                )
            }
            if "working" not in tables:
                return
            saved = db.execute("SELECT nodes FROM working").fetchone()
            if not saved:
                return
            self.work = tuple(json.loads(saved[0]))
            self.full = not self.work
            pending = (
                "review_work" in tables
                and db.execute(
                    "SELECT 1 FROM review_work WHERE current=?", saved
                ).fetchone()
            )
        if any(n < 0 for n in self.work):
            self.parts.refresh()
        if pending or self.needs_reconnect():
            # A process can exit between committing a review and receiving
            # turn/completed. Repair the pointer before the next follow.
            with self.board.write() as db:
                self.reconnect(db)

    def review_changed(self):
        return self.review_seq is not None and self.review_seq != self.board.seq

    def needs_reconnect(self):
        return self.review_changed() or self.valid(self.work) != self.work

    def reconnect(self, db):
        """Repair saved work. Return whether it still belonged to this selection."""
        saved = db.execute("SELECT nodes FROM working").fetchone()
        if not saved:
            self.review_seq = None
            self.work, self.full = (), False
            return False
        nodes = tuple(json.loads(saved[0]))
        if nodes != self.work:
            # Another client explicitly moved. Keep its selection.
            if any(n < 0 for n in nodes):
                self.parts.refresh()
            self.work, self.full = nodes, not nodes
            self.review_seq = None
            return False
        # Explicit moves (even to the same cards) and successful advances
        # delete this record. Older versions used the same three columns.
        db.execute(
            """CREATE TABLE IF NOT EXISTS review_work(
               owner INTEGER PRIMARY KEY, original TEXT NOT NULL, current TEXT NOT NULL)"""
        )
        prior = db.execute(
            "SELECT owner,original FROM review_work WHERE current=?", saved
        ).fetchone()
        restored, keep = self.review_position(nodes, prior)
        if keep != prior or restored != nodes:
            self.board.forget_review_work(db)
            if keep:
                db.execute(
                    "INSERT INTO review_work VALUES(?,?,?)", (*keep, packed(restored))
                )
        self.review_seq = self.board.seq if keep else None
        if restored != nodes:
            db.execute("UPDATE working SET nodes=?", (packed(restored),))
            self.work, self.full = restored, not restored
        return True

    def review_position(self, nodes, prior):
        """Resolve saved cards and notes against the same locked board snapshot."""
        rows = self.board.rows
        reviews = self.board.reviews
        original = tuple(json.loads(prior[1])) if prior else nodes
        previous = reviews.receipts.get(prior[0]) if prior else None
        if any(n < 0 for n in original):
            self.parts.refresh()
        retired = {}
        for n in dict.fromkeys((*original, *nodes)):
            if n < 0 and n not in self.parts.items:
                continue
            row = rows.get(self.parts.root(n))
            if row and row.get("retired"):
                # Legacy withdrawals have no batch marker. Keep their observed
                # group together. A local hide has no retirement receipt.
                owner = reviews.receipt(row) if row.get("retired_at") else None
                retired[n] = Retirement(row.get("retired_in", 0), owner)
        tips = review_tips(nodes, original, retired, previous)
        restored = self.surviving_work(tips.selected)
        # The review source can itself be under review, even after the last
        # working tip retires. A settled review needs no further checks.
        if (
            restored
            and tips.owner is not None
            and (
                any(rows[self.parts.root(n)].get("needs_review") for n in restored)
                or any(r.review in reviews.pending_receipts for r in retired.values())
            )
        ):
            return restored, (tips.owner, packed(tips.original))
        return restored, None

    def follows_work(self):
        return (
            self.created is not None
            and self.focus == self.work
            and self.focus_revision == self.work_revision
        )

    def request_nodes(self):
        """Resolve committed retirements before Main's next request in this turn."""
        if any(n < 0 for n in self.focus):
            self.parts.refresh(if_changed=True)
        nodes = self.valid(self.focus)
        if not self.follows_work() or (
            nodes == self.focus and not self.review_changed()
        ):
            return nodes
        # Use the saved review's original endpoints even across a restart.
        # A one-off question, review or concurrent selection must never
        # redirect an in-flight request to a different branch.
        with self.board.write() as db:
            matched = self.reconnect(db)
        # Bind the request and any reply cursor to the committed selection.
        self.board.refresh()
        if not matched:
            self.created = None
            self.work_revision += 1
            return nodes
        if self.focus == self.work:
            return self.focus
        self.focus = self.work
        self.portable = None
        self.input_pages = ()
        if not self.focus:
            self.created = None
        return self.focus

    def surviving_work(self, nodes):
        live = self.valid(nodes)
        if live or not nodes:
            return live
        rows = self.board.rows
        retired = {n for n, row in rows.items() if row.get("retired")}
        roots = [self.parts.root(n) for n in nodes if n > 0 or n in self.parts.items]
        parents = {n: row["value"].get("depends_on", ()) for n, row in rows.items()}
        return reconnect_work(parents, roots, retired)

    def project_only(self, window):
        if self.full or not (self.board.intents or None in self.board.release_notices):
            return {}
        return intent_packet(
            self.board.intents,
            self.decision_index().project_intents,
            max(512, min(4096, (window or 128000) // 24)),
            releases=recent_releases(self.board.release_notices, ()),
        )

    def valid(self, nodes):
        rows = self.board.rows
        return tuple(
            n
            for n in nodes
            if (n > 0 or n in self.parts.items)
            and self.parts.root(n) in rows
            and not rows[self.parts.root(n)].get("retired")
        )

    @property
    def caption(self):
        return " + ".join(map(label, self.valid(self.work)))

    def use(self, nodes):
        nodes = tuple(dict.fromkeys(nodes))
        if any(n < 0 for n in nodes):
            self.parts.refresh()
        self.store_work(nodes)
        self.work_revision += 1
        # An explicit choice during a turn always wins, including reselecting
        # the same card or switching back to full conversation.
        self.created = None
        self.cache = None
        self.work_read = None
        self.branch_pages = None

    def store_work(self, nodes, *, from_input=False):
        with self.board.write() as db:
            if len(nodes) > MAX_WORK or self.valid(nodes) != nodes:
                raise ValueError("Selection changed. Open the map again.")
            db.execute("CREATE TABLE IF NOT EXISTS working(nodes TEXT NOT NULL)")
            if from_input:
                # A second client can choose another path while this prompt
                # is waiting behind a tool. Keep its newer saved position.
                saved = db.execute("SELECT nodes FROM working").fetchone()
                previous = tuple(json.loads(saved[0])) if saved else ()
                if previous != self.work or (bool(saved) and not previous) != self.full:
                    if any(n < 0 for n in previous):
                        self.parts.refresh()
                    self.work, self.full = previous, bool(saved) and not previous
                    self.work_revision += 1
                    return
            self.board.forget_review_work(db)
            db.execute("DELETE FROM working")
            # An explicit Full conversation survives resume. Clearing the map
            # removes this row, allowing the next workspace to follow again.
            db.execute("INSERT INTO working VALUES(?)", (packed(nodes),))
        self.review_seq = None
        self.work = nodes
        self.full = not nodes

    def input_path(self, preview, preview_revision, *, steering):
        """Validate before sending. Never advance work on a request alone."""
        if preview:
            self.board.refresh()
            if any(n < 0 for n in preview):
                self.parts.refresh()
            if len(preview) > MAX_WORK or self.valid(preview) != preview:
                raise ValueError("Selection changed. Open the map again.")
            return InputPath(preview, self.work_revision, preview_revision)
        if steering and self.turn and self.focus_revision == self.work_revision:
            # An unscoped steer continues the turn, including a preceding
            # steering message that is still waiting to be consumed.
            return None
        return InputPath(self.valid(self.work), self.work_revision, None)

    def remember_chat(self, texts):
        # A request to restore a displaced choice belongs to this message
        # alone. Ordinary intent evidence can span earlier inputs in the turn.
        self.latest_chat = tuple(t for t in texts if len(t) <= 65536)[
            -self.user_texts.maxlen :
        ]
        self.user_texts.extend(self.latest_chat)

    def forget_input(self):
        self.latest_chat = ()
        self.user_texts.clear()
        self.intent_only = None
        self.prerequisites = Prerequisites()

    def saved_intents(self, items):
        """Recognize one new local rule that accounts for the entire message."""
        self.intent_only = (
            self.intent_only is None
            and len(items) == 1
            and set(items[0]) == {"quote", "nodes"}
            and bool(items[0]["nodes"])
            and self.latest_chat == (items[0]["quote"],)
        )

    def shared_registration(self):
        """Separate a shared receipt from a request to reason across branches."""
        if self.first_work():
            return len(self.created) > 1 and self.created.keys() == self.owned.keys()
        return (
            self.intent_only is True
            and not self.owned
            and not self.repair
            and len(self.user_texts) == 1
            and bool(self.latest_chat)
        )

    def drop_focus(self):
        """Separate the next reply from work finished before an input arrived."""
        self.patches.new_input()
        self.owned.clear()
        self.sources.clear()
        self.targets.clear()
        self.portable = None
        self.received_prompt = False
        self.forget_input()
        self.reply, self.reply_id = "", None
        self.created = None
        self.repair = False
        self.review = None
        self.review_path = None
        self.chat_receipts.clear()
        self.open_reviews = None
        self.candidate_revisions.clear()
        self.replacement_reads.clear()
        self.input_pages = self.native_pages = ()
        self.work_read = None
        self.branch_pages = None
        self.focus = ()
        self.cache = None
        self.basis = None
        self.delivery = NativeDelivery()

    def consume_input(self, path):
        """Switch the current turn only at the host's matching user message."""
        if path.preview is not None and self.work_revision == path.revision:
            self.store_work(path.nodes, from_input=True)
        nodes = self.valid(path.nodes)
        if nodes != path.nodes:
            raise ValueError("Selection changed while waiting for Codex")
        current = self.work_revision == path.revision and nodes == self.work
        if (
            path.preview is None
            and current
            and nodes == self.focus
            and self.focus_revision == path.revision
            and not self.repair
        ):
            return
        if (
            nodes != self.focus
            or self.repair
            or (path.preview is not None and self.created)
        ):
            # An old tool result can still complete before the steer lands.
            # Earlier decisions retain their origins but cannot move these tips.
            self.drop_focus()
        self.focus = nodes
        self.focus_revision = path.revision
        self.cache = None
        if not current or not nodes:
            self.created = None
        elif self.created is None:
            self.created = {}

    def start(
        self,
        turn,
        once=None,
        *,
        auto_follow=True,
        repair=False,
        review=None,
        review_path=None,
    ):
        if turn != self.turn:
            self.patches = TurnPatches(self.board.files.known)
            self.turn = turn
            self.epoch = None
            self.portable = None
            self.received_prompt = False
            self.receipts.clear()
            self.repair = False
            self.review = None
            self.review_path = None
            self.chat_receipts.clear()
            self.open_reviews = None
            self.candidate_revisions.clear()
            self.replacement_reads.clear()
            self.input_pages = self.native_pages = ()
            self.work_read = None
            self.branch_pages = None
            self.forget_input()
            self.focus = self.work
            self.focus_revision = self.work_revision
            first = auto_follow and not self.board.rows
            self.created = {} if self.focus or first else None
            self.owned = {}
            self.sources = {}
            self.targets = {}
            self.reply, self.reply_id = "", None
            self.cache = None
            self.basis = None
            self.delivery = NativeDelivery()
        if once is not None:
            self.drop_focus()
            self.repair = repair
            self.review = review if repair else None
            self.review_path = review_path if repair else None
            if any(n < 0 for n in once):
                self.parts.refresh()
            self.focus = self.valid(once)

    def changed(self, before, saved):
        # Tool reads, metadata-only edits and duplicate saves claim no history.
        if not self.turn:
            return
        for item in saved:
            n = item["id"]
            row = self.board.selection_rows[n]
            if (
                self.created is not None
                and n not in before
                and tuple(row.get("derived_from", ())) == self.focus
            ):
                self.created[n] = None
            if active(row) and (
                n not in before or fingerprint(row) != fingerprint(before[n])
            ):
                self.owned[n] = fingerprint(row)

    def patch_scope(self):
        """Require evidence for the entire active selection, including note IDs."""
        if self.focus:
            if self.valid(self.focus) != self.focus:
                return ()
            sources = self.portable.sources if self.portable else self.sources
            if not (self.work_read and self.work_read.nodes == self.focus) and any(
                self.parts.root(n) not in sources for n in self.focus
            ):
                return ()
        elif self.full and self.created is None:
            return ()
        # An ordinary turn can start a new branch before implementing it.
        # Do not make the card it came from an extra prerequisite. Explicit
        # joins, notes, repairs and edits to existing choices stay intact.
        if self._only_new_choices() and self.focus[0] not in dependency_order(
            self._follow_parents(), self.created
        ):
            return tuple(self.owned)
        return tuple(dict.fromkeys((*self.focus, *self.owned)))

    def can_bind_patches(self, scope):
        """Only ordinary work before its first choice can supply earlier files."""
        if (
            not self.follows_work()
            or self.full
            or self.repair
            or self.created
            or self.owned
            or scope != self.focus
        ):
            return False
        if not scope:
            return self.received_prompt and not self.board.rows
        # A local projection cannot establish delivery to the model.
        basis = self.work_read.basis if self.work_read else self.basis
        return bool(basis) and all(self.parts.root(n) in basis.paths for n in scope)

    def check_patches(self, paths, count):
        scope = self.patch_scope()
        if not self.can_bind_patches(scope):
            raise ValueError(
                "Use patched_paths only on the first new choices for this input"
            )
        self.patches.check(paths, scope, count)

    def _only_new_choices(self):
        if not (
            self.created
            and self.follows_work()
            and len(self.focus) == 1
            and self.focus[0] > 0
            and not self.repair
            and self.owned.keys() == self.created.keys()
        ):
            return False
        origin = self.focus[0]
        for n in (origin, *self.created):
            row = self.board.rows.get(n)
            if not active(row) or row["correction"]:
                return False
            if n != origin and fingerprint(row) != self.owned[n]:
                return False
        return True

    def _follow_parents(self):
        if self.index_seq == (self.board.seq, self.board.input_version):
            return self.index.parents
        return decision_parents(self.board.rows)

    def _tips(self, work, *, keep_unrelated=False):
        new = tuple(
            n
            for n in self.created
            if active(self.board.selection_rows.get(n))
            and not self.board.rows[n]["correction"]
        )
        # On an empty map the first choices supply their own starting set.
        return follow_work(
            self._follow_parents(), work or new, new, keep_unrelated=keep_unrelated
        )

    def empty_work(self):
        """An empty map before the first choice, distinct from full chat."""
        return (
            not self.focus
            and not self.full
            and not self.board.rows
            and self.follows_work()
        )

    def first_work(self):
        """A scoped write can start a path before the first position is saved."""
        return (
            not self.focus
            and not self.full
            and bool(self.created)
            and self.follows_work()
        )

    def requires_context(self):
        """Full chat and the first choice on a blank map need no selection."""
        if not self.turn:
            return bool(self.work)
        return bool(
            self.focus
            or self.first_work()
            or (
                not self.full
                and (
                    None in self.board.release_notices
                    or (self.board.intents and self.review_rules().project_intents)
                )
            )
        )

    def model_nodes(self, nodes):
        """Use newly recorded prerequisites without moving the saved position."""
        if not nodes:
            return self._tips(()) if self.first_work() else nodes
        if not self.created or not self.follows_work() or nodes != self.focus:
            return nodes
        # The initiating card alone is provenance. Keep explicit joins and
        # choices being edited in scope for the rest of the user's request.
        return self._tips(
            nodes, keep_unrelated=len(nodes) > 1 or nodes[0] in self.owned
        )

    @property
    def context_nodes(self):
        """The latest request roots for the live preview, without a graph traversal."""
        if self.created and self.follows_work():
            request = self.cache or self.work_read or self.portable
            if request and request.inputs:
                return request.inputs
        return self.work

    def advance(self, db):
        """Compare against the saved selection under the board write lock."""
        work = self.valid(self.work)
        if work != self.focus:
            return ()
        if not work:
            db.execute("CREATE TABLE IF NOT EXISTS working(nodes TEXT NOT NULL)")
        saved = db.execute("SELECT nodes FROM working").fetchone()
        if not work and saved:
            return ()
        if work and (not saved or self.valid(json.loads(saved[0])) != work):
            return ()
        nodes = self._tips(work)
        if nodes == work:
            return ()
        if len(nodes) <= max(MAX_WORK, len(work)):
            self.board.forget_review_work(db)
            if saved:
                db.execute("UPDATE working SET nodes=?", (packed(nodes),))
            else:
                db.execute("INSERT INTO working VALUES(?)", (packed(nodes),))
        return nodes

    def delivered(self, packet, snapshots=(), *, steering=False):
        """Bind only additional context matched to a consumed user item."""
        self.portable = None
        self.work_read = None
        if not self.turn:
            return
        # The projection socket and user notifications are independent.
        # The first user item can arrive after the request it confirms.
        if steering:
            self.delivery = NativeDelivery()
            self.prerequisites = Prerequisites()
        for name, value in snapshots:
            self.receipts.add(snapshot_tag(self.turn, name, value))
        if packet:
            self.reply, self.reply_id = "", None
            self.receipts.add(packet.receipt(self.turn))
            if packet.nodes == self.focus:
                self.portable = packet
                self.basis = packet.basis
                self.prerequisites.begin(self.basis)

    def observed_compaction(self):
        """Mark portable replies as eligible only after an observed boundary."""
        # A summary may omit the tool response. Retain the input's starting
        # versions so a later join still notices the change.
        self.prerequisites = Prerequisites(initial=self.prerequisites.initial)
        if self.review_path and self.portable:
            # Codex can retain the submitted context and drop newer tool
            # results. Check writes against that original selection until
            # a fresh read actually delivers the current path again.
            self.basis = self.portable.basis
            self.sources = {}
            self.targets = {}
            self.epoch = None
        with closing(sqlite3.connect(self.board.db, timeout=0.25)) as db, db:
            if (
                db.execute(
                    "SELECT count(*) FROM sqlite_master WHERE type='table' AND name IN ('portable_contexts', 'turn_sources')"
                ).fetchone()[0]
                == 2
            ):
                if db.execute(
                    "UPDATE turn_sources SET epoch=-1 WHERE epoch=?", (UNKNOWN_WINDOW,)
                ).rowcount:
                    self.history_version += 1
                    self.cache = None

    def replaced_inputs(self, candidates):
        """Confirm this window's old selections and action data by position."""
        if not isinstance(candidates, list) or len(candidates) > 4096:
            return []
        if self.replacements is None:
            with closing(sqlite3.connect(self.board.db, timeout=0.25)) as db:
                self.replacements = frozenset()
                if db.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='portable_contexts'"
                ).fetchone():
                    self.replacements = frozenset(
                        tag
                        for (tag,) in db.execute(
                            "SELECT tag FROM portable_contexts ORDER BY rowid DESC LIMIT 4096"
                        )
                    )
        return [
            i
            for i, tag in enumerate(candidates)
            if isinstance(tag, str) and tag in self.replacements
        ]

    def bind_discussion(self, turn, question):
        """Only a matching user item identifies a discussion in native history."""
        if turn != self.turn or question.store.board is not self.board:
            return
        if not question.delivered:
            self.drop_focus()
            return
        if not question.answer:
            return
        if not question.verified:
            # Even when the adapter was offline, this reply belongs only to
            # the question. Its card carries no live turn, so the selector
            # excludes the native message. Never save a replayable excerpt.
            self.delivery.scope = None
            self.sources = question.sources or {}
            self.targets = {}
            self.epoch = UNKNOWN_WINDOW
            self.reply, self.reply_id = "", None
        return question.node

    def finish(self, turn, success, *, discussion=None, attribute_reply=True):
        if turn != self.turn:
            return
        try:
            if not self.board.enabled:
                return
            # Use the scope sent with the final request. A later local plan
            # can contain new versions or even a different history window.
            save_reply = success and attribute_reply
            owners, targets, epoch = self.delivery.scope or (
                self.sources,
                self.targets,
                self.epoch,
            )
            if not save_reply:
                owners = {}
            if (
                save_reply
                and self.portable
                and epoch is None
                and self.reply
                and not self.owned
            ):
                # The portable client sees the submission, not later model
                # requests. A turn that rewrote decisions has ambiguous owners.
                owners, targets = self.portable.sources, self.portable.targets
                epoch = UNKNOWN_WINDOW
            if self.review_path and save_reply:
                # The shared edit and any revised inputs are evidence for
                # the answer. Only the selected results own that answer.
                tips = self.review_path.targets
                if not owners and self.reply:
                    # An unfinished review still has known provenance. Keep
                    # its pending version out of other branches and never
                    # treat a later confirmation as delivery of that version.
                    basis = self.portable.basis if self.portable else self.basis
                    owners = basis.paths if basis else {}
                    if epoch is None:
                        epoch = UNKNOWN_WINDOW
                targets = decision_targets(owners, tips)
            if owners and targets:
                owners = {n: owners[n] for n in targets["nodes"].values()}
            if owners and not discussion and self.basis and self.basis.inherited:
                targets = inherit_reply_inputs(owners, targets, self.basis.inherited)
            if len(owners) > 1 and not discussion and self.shared_registration():
                targets = targets or dict(nodes={n: n for n in owners})
                targets = dict(targets, registration=True)
            advance = success and self.created
            save_paths = self.patches.finish(success)
            if (
                not self.receipts
                and not owners
                and not advance
                and not save_paths
                and not self.needs_reconnect()
            ):
                return
            with self.board.write() as db:
                if save_paths:
                    self.patches.store(db, turn, self.board.files.workspace)
                if self.receipts:
                    # This table predates action receipts. A steer can deliver
                    # several packets even if generation is later interrupted.
                    db.execute(
                        "CREATE TABLE IF NOT EXISTS portable_contexts(tag TEXT PRIMARY KEY)"
                    )
                    db.executemany(
                        "INSERT OR IGNORE INTO portable_contexts(tag) VALUES(?)",
                        ((tag,) for tag in self.receipts),
                    )
                    self.replacements = None
                if owners:
                    reply_detail.store(
                        db,
                        turn,
                        owners,
                        epoch,
                        self.reply,
                        self.reply_id,
                        None if self.owned else discussion,
                        targets,
                    )
                nodes = self.advance(db) if advance else ()
                if not nodes and self.needs_reconnect():
                    self.reconnect(db)
            if owners:
                self.history_version += 1
            limit = max(MAX_WORK, len(self.work))
            if len(nodes) > limit:
                if not self.work:
                    return f"{len(nodes)} endpoints · Use /decision to choose up to {limit} working cards"
                return f"Working position unchanged · {len(nodes)} cards exceed the limit of {limit}"
            if nodes:
                self.review_seq = None
                self.work = nodes
                self.full = False
        finally:
            self.turn = None
            self.patches = TurnPatches()
            self.portable = None
            self.received_prompt = False
            self.receipts.clear()
            self.review = None
            self.review_path = None
            self.chat_receipts.clear()
            self.open_reviews = None
            self.candidate_revisions.clear()
            self.replacement_reads.clear()
            self.repair = False
            self.input_pages = self.native_pages = ()
            self.work_read = None
            self.branch_pages = None
            self.forget_input()
            self.focus = ()
            self.created = None
            self.owned = {}
            self.sources = {}
            self.targets = {}
            self.cache = None
            self.basis = None
            self.delivery = NativeDelivery()
            self.reply, self.reply_id = "", None

    def request_history(self, epoch):
        """Share one reply index between Main and previews after board refresh."""
        # Visibility, selection and budgets belong to each plan. Only the
        # decoded rows survive a change of those inputs. A local finish can
        # precede the next SQLite data_version observation.
        key = epoch, self.history_version, self.board.read_version
        if self._history is None or self._history[0] != key:
            self._history = key, self.history(epoch)
        return self._history[1]

    def history(self, epoch):
        """Read only completed, attributed replies. An unknown epoch disables replay."""
        with closing(sqlite3.connect(self.board.db, timeout=0.25)) as db:
            tables = {
                r[0]
                for r in db.execute(
                    "SELECT name FROM sqlite_master WHERE name IN ('turn_sources','reverted_turns')"
                )
            }
            if "turn_sources" not in tables:
                return History((), {})
            replies, excerpts = [], {}
            columns = {r[1] for r in db.execute("PRAGMA table_info(turn_sources)")}
            discussion = "discussion" if "discussion" in columns else "NULL"
            targets = "targets" if "targets" in columns else "NULL"
            live = (
                "WHERE turn NOT IN (SELECT turn FROM reverted_turns)"
                if "reverted_turns" in tables
                else ""
            )
            for owner, sources, excerpt, card, scope in db.execute(
                f"""SELECT turn,owners,CASE WHEN epoch < ? THEN excerpt ELSE '' END, {discussion}, {targets}
                   FROM turn_sources {live} ORDER BY rowid DESC LIMIT 4096""",
                (epoch,),
            ):
                refs = {int(n): digest for n, digest in json.loads(sources).items()}
                cards, evidence, registration = reply_targets(scope)
                if excerpt:
                    excerpts[owner] = excerpt
                replies.append(
                    Reply(
                        owner,
                        refs,
                        recoverable=bool(excerpt),
                        path_versioned=all(
                            v.startswith("path:") for v in refs.values()
                        ),
                        discussion=card,
                        targets=cards,
                        evidence=evidence,
                        registration=registration,
                    )
                )
        return History(tuple(replies), excerpts)

    def plan(
        self,
        nodes,
        window,
        history,
        *,
        parts,
        current=None,
        messages=(),
        allow_recovery=True,
        assistant_turns=(),
        complete_window=False,
        intent_scope=None,
    ):
        """Pure with respect to the working position, turn and request cache."""
        # One-off requests and large windows need no extra index. Build it
        # only when browsing or another request reuses the same snapshot.
        replies = history.replies
        visible = frozenset(assistant_turns or ())
        if (
            complete_window
            and len(replies) >= REPLY_INDEX_MIN
            and len(replies) > 2 * len(visible)
        ):
            if self._planned_history and self._planned_history() is history:
                replies = history.indexed
            else:
                self._planned_history = weakref.ref(history)
        selection, context, space = self.context(
            nodes,
            window,
            replies,
            current=current,
            parts=parts,
            allow_recovery=allow_recovery,
            visible=visible,
            complete_window=complete_window,
            page_replies=assistant_turns is not None,
            intent_scope=intent_scope,
        )

        def cost(turn):
            return history.cost(turn, selection.recall_targets[turn])

        if messages:
            space = add_history(context, messages, space)
        if (
            assistant_turns is not None
            and len(selection.recall) <= INLINE_EXCERPTS
            and sum(cost(turn) for turn in selection.recall) <= space + REPLY_METADATA
        ):
            # No page needed. Spend the cursor's bytes on answers and labels.
            space += REPLY_METADATA
        recalled = []
        reply_nodes = {}
        # The native host knows whether the original assistant message
        # survived normalization. Supply a full fallback for selected answers
        # in that window, so the host sends only one copy even on resume.
        for card in context.get("material", ()):
            turn = card.get("reply_turn")
            if not turn or turn in selection.visible_targets:
                continue
            node = -int(card["id"][1:])
            recalled.append([turn, parts.items[node]["answer"]])
            reply_nodes[turn] = [card["id"]]

        excerpts = select_excerpts(
            self.decision_index(),
            selection,
            nodes,
            space,
            cost,
            material=parts.links,
        )
        for turn in excerpts:
            recalled.append([turn, history.excerpts[turn]])
            reply_nodes[turn] = list(map(label, selection.recall_targets[turn]))
        if assistant_turns is not None and len(excerpts) < len(selection.recall):
            context["omitted_reply_count"] = len(selection.recall) - len(excerpts)
        available = space - sum(cost(turn) for turn in excerpts)
        if selection.visible_targets:
            # Only the last few admitted records matter here. Avoid keeping
            # a second cost index for every candidate in a long history.
            if recent := recent_sources(selection, assistant_turns, available):
                context["recent_assistant_nodes"] = recent
                available -= projected_bytes(dict(recent_assistant_nodes=recent))
        self.attach_files(
            context,
            available,
            selection,
            page_replies=assistant_turns is not None,
            replies=recalled,
        )
        return Projection(
            selection, context, recalled, len(history.replies), reply_nodes
        )

    def input_basis(
        self,
        inputs,
        reply_inputs=(),
        *,
        packet=None,
        pages=(),
        previous=None,
        asking=False,
    ):
        """Keep just the effective roots and live answers on selected discussions."""
        index = self.decision_index()
        paths = dict(reply_inputs)
        for n in inputs:
            owner = self.parts.root(n)
            if owner in index.path_versions:
                if asking:
                    paths[owner] = index.answer_versions[owner]
                else:
                    paths.setdefault(owner, index.path_versions[owner])
            if n < 0:
                index.include_sources(paths, answer_inputs(index, self.parts.links, n))
        page = next(
            (p for p in pages if p.field == "decision_cursor" and p.review_id is None),
            None,
        )
        seen = agent_results.received(packet) if packet else {}
        if page and previous:
            # An unrelated edit can rotate a cursor. Carry forward only
            # results still eligible in this selection, with the same content
            # and assignment. start() and drop_focus() clear prior delivery.
            old = previous.results
            if old:
                for ref in page.refs:
                    if isinstance(ref, ResultRef) and ref.node in old:
                        n = ref.node
                        if old[n] == agent_results.identity(self.board.results[n]):
                            seen[n] = old[n]
        return InputBasis(
            self.index_seq,
            paths,
            "" if inputs else index.project_version,
            seen,
            page.read_results if page else {},
            versions=index.path_versions,
        )

    def inputs_changed(self, basis):
        if basis.token == (self.board.seq, self.board.input_version):
            return False
        index = self.decision_index()
        return (basis.project and basis.project != index.project_version) or any(
            not index.matches_source(n, version) for n, version in basis.paths.items()
        )

    def check_inputs(self, basis, changes=()):
        """Run after Board.load under the same write lock as the changes."""
        if basis is None:
            # An apparently blank map can acquire a project rule while
            # the adapter is offline. Decide only after the locked refresh.
            if not self.requires_context():
                return
            raise StaleInputs(
                "No graph context received for this request. Nothing was saved. "
                "Reassess the batch when the selected context is available."
            )
        if self.inputs_changed(basis):
            raise StaleInputs(
                "Inputs changed during this request. Nothing was saved. "
                "Reassess the whole batch with the latest decision context."
            )
        if changes:
            self.prerequisites.check(self.decision_index(), basis, changes)

    def retry_prerequisites(self, conflict):
        """Send the changed paths without selecting them or granting a review."""
        nodes = conflict.nodes
        index = self.decision_index()
        scope = frozenset(dependency_order(index.parents, nodes))
        for window in (PORTABLE_WINDOW, 12288):
            selection, data, _ = self.context(
                nodes, window, allow_recovery=False, intent_scope=scope
            )
            pages = Remainder.attach(
                self.board,
                data,
                selection.intents,
                selection=selection,
                intent_scope=scope,
                asking=True,
            )
            data["prerequisites"] = data.pop("work")
            if "omitted_work_count" in data:
                data["omitted_prerequisite_count"] = data.pop("omitted_work_count")
            result = dict(error=str(conflict), prerequisite_context=data)
            if max(tool_bytes(result), projected_bytes(result)) <= REVIEW_BYTES:
                # Main can drop an intermediate choice and use a supplied
                # ancestor directly. No version advances until all pages arrive.
                self.prerequisites.pending = PrerequisiteRead(
                    data, pages, {n: index.path_versions[n] for n in scope}
                )
                return result
        raise ValueError(
            "Prerequisite context exceeds the tool limit. Nothing was saved."
        )

    def acknowledge_inputs(self, basis):
        """Advance only the paths Main itself just revised in portable chat."""
        if self.basis is not basis or basis.token == (
            self.board.seq,
            self.board.input_version,
        ):
            return
        index = self.decision_index()
        paths = {}
        for n, version in basis.paths.items():
            if n in index.path_versions:
                paths[n] = (
                    index.answer_versions[n]
                    if questions.AnswerVersions.covers_explanation(version)
                    else index.path_versions[n]
                )
        self.basis = replace(
            basis,
            token=self.index_seq,
            paths=paths,
            project=index.project_version if basis.project else "",
        )

    def reply_scope(self, nodes, owned=()):
        """Snapshot versioned reply owners and paths at request construction."""
        roots = dict.fromkeys(map(self.parts.root, nodes))
        roots.update(dict.fromkeys(owned))
        versions = self.decision_index().path_versions if roots else {}
        sources = {
            n: versions[n]
            for n in roots
            if n in versions and active(self.board.selection_rows[n])
        }
        if self.review_path and (
            any(n in nodes and n not in sources for n in self.review_path.targets)
            or self.review_path.source not in sources
        ):
            # A pending branch must not lend its answer to the common source.
            return {}, {}
        targets = {}
        if any(n < 0 for n in nodes):
            cards = {
                n: root
                for n in (*nodes, *owned)
                if (root := self.parts.root(n)) in sources
            }
            # One side of a join can still retain a shared native reply.
            evidence = {
                n: inputs
                for n in cards
                if n < 0
                and (
                    inputs := answer_inputs(self.decision_index(), self.parts.links, n)
                )
            }
            targets = dict(nodes=cards, evidence=evidence) if cards else {}
        return sources, targets

    @property
    def request_state(self):
        return (
            self.turn,
            self.last_window,
            self.last_epoch,
            self.last_assistant_turns,
            self.complete_window,
            self.patches.hidden_count,
            self.board.seq,
            self.board.input_version,
            self.board.read_version,
            self.parts.version,
        )

    def projected_work(self, work, parts):
        """Share the last request only while its inputs still match the graph."""
        request = self.cache
        if (
            not request
            or request.inputs != work
            or request.key[0] != self.request_state
        ):
            return None
        # A detached viewer's local material versions are independent.
        if parts is not self.parts and any(n < 0 for n in work):
            return None
        return request.projection

    def project(
        self,
        turn,
        window,
        epoch=0,
        *,
        auto_follow=True,
        assistant_turns=(),
        complete_window=False,
        asking=False,
    ):
        if not self.board.enabled:
            return {}
        self.board.refresh()
        self.board.prepare_results()
        self.start(turn, auto_follow=auto_follow)
        self.epoch = epoch
        self.last_window, self.last_epoch = window, epoch
        self.last_assistant_turns = (
            tuple(assistant_turns) if assistant_turns is not None else None
        )
        self.complete_window = (
            complete_window is True
            and assistant_turns is not None
            and len(self.last_assistant_turns) < MAX_ASSISTANT_TURNS
        )
        nodes = self.request_nodes()
        key = self.request_state, nodes, asking
        if self.cache and self.cache.key == key:
            packet = self.cache.packet
            if not self.cache.projected:
                # A page read stages answers. They become visible on the
                # request that actually includes them, never on a cursor move.
                shown = replace(
                    self.cache.projection,
                    context=packet["context"],
                    recalled=packet["recalled"],
                    reply_nodes=packet["reply_nodes"],
                )
                self.cache = replace(self.cache, projected=True, projection=shown)
            return packet
        # A correction or a concurrent write can land after the last model
        # request. Never label its response with a version it did not see.
        previous = self.sources
        self.sources, self.targets = self.reply_scope(nodes, self.owned)
        inputs = self.model_nodes(nodes)
        if not inputs:
            intent = self.project_only(window)
            self.native_pages = (
                Remainder.attach(
                    self.board,
                    intent,
                    self.decision_index().project_intents,
                    previous=self.native_pages,
                )
                if intent
                else ()
            )
            request = dict(context=intent, omit=[], recalled=[]) if intent else {}
            # An empty map can acquire a project constraint between this
            # request and the first write, even if there was nothing to send.
            basis = self.input_basis(()) if intent or self.empty_work() else None
            self.cache = NativeRequest(key, request, basis=basis)
            return request
        scope = self.review_owners(inputs)
        projection = self.plan(
            inputs,
            window,
            self.request_history(epoch),
            parts=self.parts,
            current=turn,
            intent_scope=scope,
            allow_recovery=self.follows_work(),
            assistant_turns=self.last_assistant_turns,
            complete_window=self.complete_window,
            messages=(
                self.compacted
                if self.repair
                and not self.review_path
                and not self.board.has_intent_history
                else ()
            ),
        )
        # An answer can still use the earlier prompt. Keep its original
        # version if a new branch no longer sees that starting card.
        if inputs != nodes and len(nodes) == 1:
            origin = nodes[0]
            if origin in previous and origin not in projection.selection.order:
                self.sources[origin] = previous[origin]
                if self._only_new_choices():
                    self.targets = decision_targets(self.sources, self.owned)
        distances = self.page_distances(inputs, projection.selection)
        self.native_pages = Remainder.attach(
            self.board,
            projection.context,
            projection.selection.intents,
            selection=projection.selection,
            parts=self.parts,
            previous=self.native_pages,
            hidden=self.patches.replaced,
            intent_scope=scope,
            get_distances=distances,
            review_path=self.review_path,
            asking=asking,
        )
        pages = (
            ReplyPages.attach(self.board, projection, get_distances=distances)
            if assistant_turns is not None
            else None
        )
        if asking:
            questions.attach(
                self.board.selection_rows,
                map(self.parts.root, inputs),
                projection.context,
                context_budget(window),
                recalled=projection.recalled,
                reply_nodes=projection.reply_nodes,
            )
        plan = projection.request()
        self.cache = NativeRequest(
            key,
            plan,
            pages,
            inputs=inputs,
            projection=projection,
            legacy=assistant_turns is None,
            basis=self.input_basis(
                inputs,
                projection.selection.reply_inputs,
                packet=projection.context,
                pages=self.native_pages,
                previous=self.basis,
                asking=asking,
            ),
        )
        return plan

    def read_replies(self, args):
        if (
            args.get("decisions") != []
            or not {"reply_cursor", "compare_replies"}.intersection(args)
            or set(args) - {"decisions", "reply_cursor", "compare_replies"}
        ):
            raise ValueError("Use decisions=[] with reply_cursor or compare_replies")
        request = self.cache
        if not self.turn or not self.board.enabled or not request or not request.pages:
            raise ValueError(
                "Use reply_cursor or compare_replies in the active native request"
            )
        if "compare_replies" in args and not request.projected:
            raise ValueError(
                "Wait for the next projection before using compare_replies"
            )
        plan, receipt = request.pages.load(self.board, request.plan, args)
        self.cache = replace(request, plan=plan, detail=None, projected=False)
        return receipt

    async def read_detail(self, args, read):
        if set(args) != {"decisions", "reply_detail"} or args["decisions"] != []:
            raise ValueError("Use decisions=[] and reply_detail alone")
        request = self.cache

        def check():
            self.board.refresh()
            if (
                not self.turn
                or not self.board.enabled
                or not request
                or self.cache is not request
                or not request.projected
                or not request.pages
                or self.board.read_version != request.pages.version
            ):
                raise ValueError("Use reply_detail from the active native request")

        check()
        try:
            detail, receipt = await reply_detail.expand(
                self.board,
                request.plan,
                request.detail,
                args["reply_detail"],
                read,
                check,
                targets=request.pages.targets,
            )
        except TimeoutError as exc:
            raise ValueError("Original replies timed out. Try fewer turns.") from exc
        # A steer, rewind or another read may have landed during the lookup.
        check()
        self.cache = replace(request, detail=detail, projected=False)
        return receipt

    def decision_index(self):
        token = self.board.seq, self.board.input_version
        if self.index_seq != token:
            self.index = graph_index(
                self.board.selection_rows,
                self.board.intents,
                self.board.intent_text_versions,
                releases=self.board.intent_releases,
                reviews=self.board.reviews,
                recoverable=self.board.recovery.by_node,
                results=self.board.results,
            )
            self.index_seq = token
            self.choice_sizes = {}
            self.result_changes.clear()
            self.rules_seq = self.rules = None
        return self.index

    def review_rules(self):
        """Share the full index if available. A preview only needs live edges and quotes."""
        token = self.board.seq, self.board.input_version
        if token == self.index_seq:
            return self.index
        if token != self.rules_seq:
            self.rules = rule_index(LiveParents(self.board.rows), self.board.intents)
            self.rules_seq = token
        return self.rules

    def page_distances(self, nodes, selection):
        """Walk only for overflow. Both cursors share one traversal per request."""

        @cache
        def distances():
            return evidence_distances(
                self.decision_index(), selection, nodes, material=self.parts.links
            )

        return distances

    def attach_files(self, packet, room, selection, *, page_replies=False, replies=()):
        """Spend unused framing only if it removes the file lookup entirely."""
        files = self.board.files
        if not files.by_node:
            return
        # Decisions and replies have already been selected. The fixed frame
        # can exceed the largest header, and an empty reply list is omitted.
        extra = cursor_bytes("patch_cursor")
        if not page_replies:
            extra += max(0, BASE_FRAME - frame_bytes(len(selection.order)))
        if not replies:
            extra += REPLY_HEADER
        hidden = self.patches.replaced
        files.attach(packet, room, hidden=hidden, selection=selection, extra=extra)

    def portable_selection(
        self,
        nodes,
        previous=(),
        *,
        allow_recovery=True,
        intent_scope=None,
        review_path=None,
        window=None,
        asking=False,
    ):
        """Use the same bounded selection for submitted chat and explicit lookup."""
        if window is None:
            window = PORTABLE_WINDOW
        selection = None
        distances = None
        if nodes:
            if any(n < 0 for n in nodes):
                self.parts.refresh(if_changed=True)
            selection, data, room = self.context(
                nodes,
                window,
                allow_recovery=allow_recovery,
                intent_scope=intent_scope,
            )
            self.attach_files(data, room, selection)
            distances = self.page_distances(nodes, selection)
            refs = selection.intents
        else:
            data = self.project_only(window)
            if not data:
                return {}, ()
            refs = self.decision_index().project_intents
        pages = Remainder.attach(
            self.board,
            data,
            refs,
            selection=selection,
            parts=self.parts,
            previous=previous,
            hidden=self.patches.replaced,
            intent_scope=intent_scope,
            get_distances=distances,
            review_path=review_path,
            asking=asking,
        )
        if asking:
            questions.attach(
                self.board.selection_rows,
                map(self.parts.root, nodes),
                data,
                context_budget(window),
            )
        return data, pages

    def read_open_reviews(self, args):
        """Recover the IDs delivered to this turn without changing the selection."""
        cursor = args["review_cursor"]
        if (
            not self.turn
            or args != dict(decisions=[], review_cursor=cursor)
            or not isinstance(cursor, str)
            or len(cursor) > 56
        ):
            raise ValueError('Use decisions=[] and review_cursor="current" alone')
        board = self.board
        board.refresh()
        graph = self.review if self.repair else None
        version = self.turn, revision(board), tuple(self.chat_receipts.items()), graph
        if not self.open_reviews or self.open_reviews.version != version:
            self.open_reviews = OpenReviews(
                board, version, self.chat_receipts, graph, self.review_path
            )
        return self.open_reviews.page(board, cursor)

    def read_branches(self, args):
        """Browse from the saved position, independent of any pending input."""
        cursor = args.get("branch_cursor")
        if (
            set(args) != {"decisions", "branch_cursor"}
            or args["decisions"] != []
            or not isinstance(cursor, str)
            or not 0 < len(cursor) <= 56
        ):
            raise ValueError("Use decisions=[] and branch_cursor alone")
        if not self.turn or not self.follows_work() or not self.focus:
            raise ValueError("No working selection is active for this turn")
        version = self.board.refresh(expected_nodes=self.focus)
        if any(n < 0 for n in self.focus):
            self.parts.refresh(if_changed=True)
        if self.valid(self.focus) != self.focus:
            raise ValueError("Working selection changed. Wait for the next turn.")
        rows = self.board.selection_rows
        version = self.turn, self.focus_revision, self.focus, version
        if not self.branch_pages or self.branch_pages.version != version:
            self.branch_pages = BranchPages(version, self.focus, rows)
        return self.branch_pages.page(rows, cursor)

    def can_read_work(self):
        if self.focus:
            return self.follows_work()
        return self.first_work() or self.empty_work()

    def read_work(self):
        """Show the current turn's work without consuming a preview or claiming a reply."""
        if not self.turn or not self.can_read_work():
            raise ValueError("No working selection is active for this turn")
        before = self.focus
        version = self.board.refresh(expected_nodes=before)
        if self.board.prepare_results():
            version = self.board.refresh(expected_nodes=before)
        reviewing = self.review_changed()
        nodes = self.request_nodes()
        inputs = self.model_nodes(nodes)
        if not self.follows_work() or (not inputs and not self.empty_work()):
            raise ValueError("Working selection changed. Wait for the next turn.")
        if nodes != before or reviewing:
            # A transfer can change the saved review even if every current
            # working card survived. Bind the cursor after that commit.
            version = self.board.refresh(expected_nodes=nodes)
        read = self.work_read
        current = read and read.nodes == nodes and read.version == version
        key = read.key if current else uuid4().hex
        data, pages = self.portable_selection(inputs, read.pages if current else ())
        if not inputs:
            data["work"] = []
        basis = self.input_basis(
            inputs,
            packet=data,
            pages=pages,
            previous=read.basis if read and read.nodes == nodes else self.basis,
        )
        keys = {n: is_key(self.board.rows[n]) for n in map(self.parts.root, inputs)}
        self.work_read = WorkRead(key, nodes, version, pages, inputs, basis, keys)
        self.prerequisites.begin(basis)
        return dict(decision_context=data, work_cursor=key)

    def retry_selection(self):
        """Refresh exactly the scope of a portable request after a rejected write."""
        if self.can_read_work():
            return self.read_work()
        return self.temporary_selection()

    def temporary_selection(self, *, response=None, budget=REVIEW_BYTES, asking=False):
        # A temporary question or review has no right to read or advance
        # the saved working position. It can still see its own selection.
        if not self.portable or self.portable.nodes != self.focus:
            raise ValueError("Wait for the next selection before writing")
        # A write or open-review lookup has already loaded its own snapshot.
        # A second refresh here could pair an old list with newer input.
        if response is None:
            self.board.refresh()
        if self.review:
            self.board.check_review(self.board.rows, self.review)
        inputs = self.valid(self.portable.inputs)
        if inputs != self.portable.inputs and not (inputs and self.review_path):
            raise ValueError("The original selection is no longer available")
        scope = self.review_owners(inputs)
        # On a long review the same tool result may already contain a
        # renewed receipt. Keep room for Code Mode's second JSON encoding.
        for window in (PORTABLE_WINDOW, min(PORTABLE_WINDOW, 12288)):
            data, pages = self.portable_selection(
                inputs,
                previous=self.input_pages,
                allow_recovery=False,
                intent_scope=scope,
                review_path=self.review_path,
                window=window,
                asking=asking,
            )
            if response is None:
                break
            combined = dict(response, decision_context=data)
            if max(tool_bytes(combined), projected_bytes(combined)) <= budget:
                break
        else:
            raise ValueError('Read the latest review with review_cursor="current".')
        basis = self.input_basis(
            inputs, packet=data, pages=pages, previous=self.basis, asking=asking
        )
        if self.review_path:
            # Different envelopes can leave different amounts of space.
            # Both starting cursors still serve this selection. Credit a
            # result read from either one, separately from review-only reads.
            keys = {page.key for page in pages}
            snapshot = revision(self.board)
            retained = []
            for page in self.input_pages:
                if page.key in keys:
                    continue
                if page.review_id is None:
                    if page.revision != snapshot:
                        continue
                    if page.field == "decision_cursor":
                        page = replace(page, read_results=basis.paged_results)
                retained.append(page)
            pages += tuple(retained)
            # This tool response supplied new versions after the original
            # portable submission. Only the report can own the final reply.
            self.sources = basis.paths.copy()
            self.epoch = UNKNOWN_WINDOW
        self.basis = basis
        self.input_pages = pages
        return dict(decision_context=data)

    def match_work(self, key):
        read = self.work_read
        if not (
            self.turn
            and self.follows_work()
            and read
            and read.key == key
            and read.nodes == self.focus
        ):
            raise ValueError(
                'Read the active selection with decisions=[] and work_cursor="current"'
            )
        return read

    def context(
        self,
        nodes,
        window,
        replies=(),
        *,
        current=None,
        parts=None,
        allow_recovery=True,
        visible=(),
        complete_window=False,
        page_replies=False,
        intent_scope=None,
    ):
        parts = parts or self.parts
        index = self.decision_index()
        selection = select_context(
            index,
            nodes,
            replies,
            current=current,
            material=parts.links,
            allow_recovery=allow_recovery,
            visible=visible,
            complete_window=complete_window,
        )
        selection = prioritize_results(index, selection, nodes, material=parts.links)
        if selection.result_status:
            selection = result_sources.explain(
                self.board, index, selection, self.result_changes
            )
        if self.board.foreign_citations and selection.review:
            paths = self.board.workspace_paths
            if not paths.held.isdisjoint(selection.review):
                selection = prioritize_blockers(
                    index, selection, nodes, paths.nearest, material=parts.links
                )
        if selection.result_changes or selection.refresh_first:
            selection = prioritize_changes(selection, nodes, material=parts.links)
        available = self.board.selection_rows
        rows = {n: available[n] for n in selection.choice_order or selection.order}
        context, space = packet(
            rows,
            nodes,
            parts.items,
            window,
            selection,
            self.board.intents,
            page_replies=page_replies,
            files=self.board.files,
            hidden=self.patches.replaced,
            intent_scope=intent_scope,
            releases=self.board.release_notices,
            results=self.board.results,
            index=index,
            sizes=self.choice_sizes,
        )
        return selection, context, space

    def intent_selection(self, roots):
        index = self.review_rules()
        order = tuple(dependency_order(index.parents, roots))
        return order, tuple(intent_order(index, order)) if order else ()

    def intent_refs(self, roots):
        return self.intent_selection(roots)[1] if self.board.intents else ()

    def review_intents(self, roots):
        """Only the edit, pending choices and explicit merge inputs own this read."""
        order, refs = self.intent_selection(roots)
        scope = frozenset(order)
        data = intent_packet(
            self.board.intents,
            refs,
            HISTORY_BYTES,
            scope=scope,
            releases=recent_releases(self.board.release_notices, scope),
        )
        return data, Remainder.attach(self.board, data, refs, intent_scope=scope), scope

    def review_owners(self, nodes):
        """Keep all owners of shared rules that participate in a pending join."""
        if not self.repair or not (self.board.intents or self.board.intent_releases):
            return None
        board = self.board
        roots = tuple(map(self.parts.root, nodes))
        if self.review:
            try:
                board.check_review(board.rows, self.review)
            except ValueError:
                pass  # A replacement review cannot expand the earlier request.
            else:
                source = self.review[0]
                if self.review_path:
                    # Confirming the tip does not remove it or its live inputs
                    # from the next model request in the same review.
                    roots = (source, *self.review_path.targets)
                else:
                    extra = merge_inputs(board.rows[source], board.rows)
                    roots = (source, *extra, *board.local_pending(source))
        return frozenset(dependency_order(LiveParents(board.rows), roots))

    def review_list(self, packet, receipt, *, after=0, budget=REVIEW_BYTES):
        """Offer inputs only for a review delivered to this turn."""
        if self.review_path and not packet["total"]:
            return
        board = self.board
        source = self.chat_receipts.get(receipt)
        chat = source is not None
        if not chat:
            if not self.repair or not self.review or self.review[1] != receipt:
                return
            source = self.review[0]
        try:
            board.check_review(board.rows, (source, receipt))
        except ValueError:
            # An older review still has a record list, but no live selection.
            return
        # Keep unavailable records on the receipt without opening their
        # inputs, evidence, file hints or scoped quotes in this directory.
        if board.foreign_citations and (
            source in board.workspace_paths.held
            or (
                packet["total"]
                and packet["total"]
                == board.record_pages.for_path(self.review_path).unavailable.get(
                    receipt
                )
                and source not in board.intent_reviews
            )
        ):
            return
        snapshot = revision(board)
        retained = []
        earlier = None
        for page in self.input_pages:
            if page.review_id is None or (
                page.revision == snapshot
                and (not isinstance(page, PatchPages) or page.current(board))
            ):
                retained.append(page)
            elif page.field == "decision_cursor" and page.read_results:
                if page.review_id == receipt:
                    earlier = page
                else:
                    # Keep only the delivered identities of an interleaved
                    # review. Its old choices and cursor have expired.
                    retained.append(replace(page, refs=()) if page.refs else page)
        self.input_pages = tuple(retained)
        # Preserve cursors across record pages and interleaved reviews. Cache
        # empty matches too, so a long review walks its prerequisites only once.
        pages = {p.field: p for p in self.input_pages if p.review_id == receipt}
        files = (
            (chat or self.review_path)
            and bool(board.files.by_node)
            and "patch_cursor" not in pages
        )
        # An open graph review can outlive the quotes supplied at launch.
        rules = (
            bool(board.intents or board.intent_releases)
            and "intent_cursor" not in pages
        )
        choices = "decision_cursor" not in pages
        if files or rules or choices:
            pending = (
                self.review_path.pending(board, LiveParents(board.rows))
                if self.review_path
                else board.local_pending(source)
            )
            roots = tuple(dict.fromkeys((source, *pending)))
            if files:
                pages["patch_cursor"] = PatchPages.for_chat(
                    board, receipt, roots, self.patches.replaced, path=self.review_path
                )
            if choices or rules:
                index = self.review_rules() if rules else None
                parents = index.parents if index else LiveParents(board.rows)
                inputs = tuple(review_prerequisites(parents, roots))
                reports = cited_reports(board, source, pending, inputs)
                pages["decision_cursor"] = Remainder.for_prerequisites(
                    board, receipt, inputs, parents, reports, pending=pending
                )
                if earlier and reports:
                    pages["decision_cursor"].read_results.update(
                        earlier.matching_results(board, reports)
                    )
                if rules:
                    # A graph merge can have explicit inputs outside the
                    # source's causal path. Re-read those same live owners.
                    order = (*roots, *inputs)
                    if self.review_path:
                        order = tuple(
                            dependency_order(
                                index.parents, (*self.review_path.targets, source)
                            )
                        )
                    elif not chat and (
                        extra := merge_inputs(board.rows[source], board.rows)
                    ):
                        order = tuple(
                            dependency_order(
                                index.parents, (source, *extra, *roots[1:])
                            )
                        )
                    rules_page = Remainder.for_review(board, receipt, order, index)
                    if rules_page.notices:
                        rules_page = self.review_releases(
                            packet, rules_page, pages, chat
                        )
                    pages["intent_cursor"] = rules_page
            self.input_pages = tuple(
                p for p in self.input_pages if p.review_id != receipt
            ) + tuple(pages.values())
        for page in pages.values():
            if page.count:
                packet[page.field] = page.cursor()
        if rules_page := pages.get("intent_cursor"):
            if rules_page.inline_releases:
                packet.update(rules_page.inline_releases)
            elif rules_page.count and not after and "next_after_id" in packet:
                # A whole first page can save a round trip. Every later list
                # still leads to the same starting point after compaction.
                room = (
                    REVIEW_BYTES
                    - tool_bytes(packet)
                    - tool_bytes(dict(intent_batch={}))
                    + 2
                )
                if room > 0 and (
                    batch := rules_page.intent_page(board, 0, available=room)
                ):
                    packet["intent_batch"] = batch
        # On a short list the complete set of live inputs fits beside the
        # pending records. Long lists keep one stable, independent cursor.
        support = pages["decision_cursor"]
        if support.refs and len(packet["records"]) == listed_count(packet):
            room = (
                budget
                - tool_bytes(packet)
                + tool_bytes(dict(decision_cursor=packet["decision_cursor"]))
            )
            fields = support.inline_review(board, room)
            if fields and tool_bytes(fields) <= room:
                del packet["decision_cursor"]
                packet.update(fields)
                support.read_results.update(agent_results.received(fields))

    def review_releases(self, packet, rules, pages, chat):
        """Use the entire short list to size its inline notices exactly once."""
        whole = self.board.record_pages.for_path(self.review_path).whole_review(
            rules.review_id, packet
        )
        if whole is None:
            return rules
        reserved = {p.field: p.cursor() for p in pages.values() if p.count}
        reserved[rules.field] = rules.cursor()
        # A newly observed file can add a location cursor without changing the
        # review's rules. Keep the initial notice boundary valid in that case.
        if chat:
            reserved.setdefault("patch_cursor", rules.cursor())
        shown = release_packet(
            rules.notices,
            REVIEW_BYTES - tool_bytes({**whole, **reserved}),
            measure=tool_bytes,
        )
        shown.pop("more_releases", None)
        partial, start = release_gap(rules.notices, shown)
        return replace(
            rules, notices=partial + rules.notices[start:], inline_releases=shown
        )
