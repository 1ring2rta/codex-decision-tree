"""Select opaque references for one request. No storage, I/O or message formats."""

from collections import Counter, deque
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence, Set
from dataclasses import dataclass, field, replace
from itertools import chain

Ref = str | int


@dataclass(frozen=True, slots=True)
class DecisionIndex:
    # Every live node has an entry, including leaves with no prerequisites.
    parents: Mapping[Ref, Sequence[Ref]]
    # Known versions include retired decisions. Absent IDs have unknown ownership.
    versions: Mapping[Ref, str]
    review: Set[Ref] = frozenset()
    # An optional version covers all prerequisites and applicable constraints.
    # Older reply receipts have only a direct content version.
    path_versions: Mapping[Ref, str] = field(default_factory=dict)
    intents: Mapping[Ref, Sequence[Ref]] = field(default_factory=dict)
    project_intents: Sequence[Ref] = ()
    review_sources: Mapping[Ref, Ref] = field(default_factory=dict)
    # A candidate for restoring a quote does not inherit it yet.
    recoverable: Mapping[Ref, Collection[Ref]] = field(default_factory=dict)
    # Only accepted results with unchanged prerequisites have an input version.
    result_inputs: Mapping[Ref, str] = field(default_factory=dict)
    # A replacement uses the inputs before folding this cycle's results.
    result_bases: Mapping[Ref, str] = field(default_factory=dict)
    result_status: Mapping[Ref, str] = field(default_factory=dict)
    # Used when project rules are the only context available to Main.
    project_version: str = ""
    # Citations rank results or their withdrawal notices already in scope.
    result_citations: Mapping[Ref, Sequence[Ref]] = field(default_factory=dict)
    # A question can additionally depend on the recorded explanation of
    # its target. That version covers the same path and the explanation.
    answer_versions: Mapping[Ref, str] = field(default_factory=dict)

    def matches_source(self, ref, expected):
        return bool(expected) and (
            self.path_versions.get(ref) == expected
            or self.answer_versions.get(ref) == expected
        )

    def include_sources(self, into, sources, covered=()):
        """Retain the stronger evidence when two replies share an owner."""
        for ref, version in sources.items():
            if version and version == self.path_versions.get(ref):
                if ref not in covered:
                    into.setdefault(ref, version)
            elif version and version == self.answer_versions.get(ref):
                into[ref] = version


@dataclass(frozen=True, slots=True)
class Material:
    """One selected attachment can lead to its parent, never to its siblings."""

    owner: Ref
    parent: Ref
    sources: Mapping[Ref, str] = field(default_factory=dict)
    turn: Ref | None = None


@dataclass(frozen=True, slots=True)
class Reply:
    ref: Ref
    owners: Mapping[Ref, str]
    recoverable: bool = False
    path_versioned: bool = False
    discussion: Ref | None = None
    # Actual working IDs mapped to their versioned decision owners. Only
    # needed when two paths can share a decision without sharing a note.
    targets: Mapping[Ref, Ref] = field(default_factory=dict)
    # An answer on this path can have extra inputs from a previous join.
    evidence: Mapping[Ref, Mapping[Ref, str]] = field(default_factory=dict)
    # A batch can share a receipt without answering a combined question.
    registration: bool = False


class ReplyIndex:
    """Find candidate replies in history order across selections of the same graph."""

    def __init__(self, replies: tuple[Reply, ...]):
        self.replies = replies
        self.by_turn = {}
        self.by_card = {}
        for i, reply in enumerate(replies):
            self.by_turn[reply.ref] = i
            card = reply.discussion
            if card is None:
                if not reply.recoverable or not reply.owners:
                    continue
                # A joint answer needs every target for recall. One is
                # enough to find it, never enough to authorize its use.
                card = next(iter(reply.targets or reply.owners))
            self.by_card.setdefault(card, []).append(i)

    def candidates(self, cards, visible):
        # A direct scan is cheaper than sorting most of the history.
        # Duplicate turn IDs also need the full scan.
        if visible is None or len(self.by_turn) != len(self.replies):
            return self.replies
        groups = [self.by_card[n] for n in cards if n in self.by_card]
        if 2 * (len(visible) + sum(map(len, groups))) >= len(self.replies):
            return self.replies
        positions = set(chain.from_iterable(groups))
        positions.update(self.by_turn[t] for t in visible if t in self.by_turn)
        return map(self.replies.__getitem__, sorted(positions))


@dataclass(frozen=True, slots=True)
class Selection:
    order: tuple[Ref, ...]
    review: frozenset[Ref]
    omit: Mapping[Ref, str]
    recall: tuple[Ref, ...]
    groups: tuple[tuple[Ref, ...], ...] = ()
    intents: tuple[Ref, ...] = ()
    material: tuple[Ref, ...] = ()
    outdated: frozenset[Ref] = frozenset()
    discussions: Mapping[Ref, Ref] = field(default_factory=dict)
    review_sources: Mapping[Ref, Ref] = field(default_factory=dict)
    recoverable: Mapping[Ref, tuple[Ref, ...]] = field(default_factory=dict)
    recall_targets: Mapping[Ref, tuple[Ref, ...]] = field(default_factory=dict)
    visible_targets: Mapping[Ref, tuple[Ref, ...]] = field(default_factory=dict)
    results: tuple[Ref, ...] = ()
    result_status: Mapping[Ref, str] = field(default_factory=dict)
    # A joint reply can remain in the native history on just one branch.
    # Its additional sources matter for writes without selecting those cards.
    reply_inputs: Mapping[Ref, str] = field(default_factory=dict)
    # The unabridged assignment keeps its order. Limited views use this prefix.
    priority_results: tuple[Ref, ...] = ()
    direct_result_count: int = 0
    result_prerequisites: frozenset[Ref] = frozenset()
    # Changing the order of visible decisions must not reorder quote, file,
    # reply or review reads. The original scope and schedule stay intact.
    choice_order: tuple[Ref, ...] = ()
    blocker_prerequisites: frozenset[Ref] = frozenset()
    work_blockers: Mapping[Ref, tuple[Ref, ...]] = field(default_factory=dict)
    # Names of directly changed inputs for an expired result. None denotes
    # a project-wide requirement. The host can omit unsupported provenance.
    result_changes: Mapping[Ref, tuple[Ref | None, ...]] = field(default_factory=dict)
    # Current starting points for an optional refresh, never a work queue.
    refresh_first: tuple[Ref, ...] = ()
    # A review can have inherited its source without adding a dependency.
    # Bind that evidence only when the host delivers the corresponding text.
    recall_inputs: Mapping[Ref, Mapping[Ref, str]] = field(default_factory=dict)
    # Unique, attributable turns in a complete host window. A partial suffix
    # can label recent messages but cannot establish a total.
    window_count: int | None = None
    # The subset of visible reply inputs that can invalidate a later answer.
    inherited_inputs: Mapping[Ref, str] = field(default_factory=dict)

    @property
    def multiple_stale_results(self) -> bool:
        return sum(s == "inputs_changed" for s in self.result_status.values()) > 1


def material_order(material, tips, owners):
    """Visit explicit tips first, then one level of each selected path at a time."""
    queue = deque((ref, material[ref].owner) for ref in tips if ref in material)
    seen = set()
    while queue:
        ref, owner = queue.popleft()
        if ref in seen or owner not in owners:
            continue
        item = material.get(ref)
        if item is None or item.owner != owner:
            continue
        seen.add(ref)
        yield ref
        queue.append((item.parent, owner))


def source_issue(index, sources):
    """Name the first known changed source, or the first one we cannot check."""
    unknown = None
    for ref, expected in sources.items():
        if not expected:
            unknown = unknown or ("unknown", ref)
        elif ref in index.review or (
            ref in index.versions and ref not in index.parents
        ):
            return "superseded", ref
        elif ref not in index.path_versions:
            unknown = unknown or ("unknown", ref)
        elif not index.matches_source(ref, expected):
            return "superseded", ref
    return unknown


def source_status(index, sources):
    """Missing versions prevent recall without proving a joint reply obsolete."""
    issue = source_issue(index, sources)
    return issue[0] if issue else "current"


def sources_changed(index, sources):
    """Unverified sources also make an earlier answer unsafe to reuse."""
    return source_status(index, sources) != "current"


def reply_matches(index, reply, selected):
    """Count matching cards and flag obsolete inputs in a single pass.

    Return None on incomplete attribution. A branch can be unselected
    while its version remains current, including after a navigation edit.
    """
    versions = index.path_versions if reply.path_versioned else index.versions
    matches = 0
    stale = False
    for card in reply.targets or reply.owners:
        owner = reply.targets.get(card, card)
        expected = reply.owners[owner]
        if not expected or not index.versions.get(owner):
            return None
        actual = versions.get(owner)
        eligible = actual == expected and owner not in index.review
        # A known retired owner has no current path. Missing version
        # information on a live owner alone does not prove a change.
        if not eligible and (
            actual is not None or owner not in index.parents or owner in index.review
        ):
            stale = True
        if card in reply.evidence:
            status = source_status(index, reply.evidence[card])
            if status == "superseded":
                stale = True
            if status != "current":
                continue
        if eligible and card in selected:
            matches += 1
    return matches, stale and reply.path_versioned


def answer_inputs(index, material, tip):
    """Versions used by current answers on this path, beyond its own decision."""
    if tip not in material:
        return {}
    owner = material[tip].owner
    if owner in index.review:
        return {}
    inputs = {}
    for ref in material_order(material, (tip,), {owner}):
        sources = material[ref].sources
        if sources and not sources_changed(index, sources):
            index.include_sources(inputs, sources, (owner,))
    return inputs


def dependency_order(
    parents: Mapping[Ref, Sequence[Ref]], roots: Iterable[Ref], *, covered=()
):
    """Visit roots then prerequisites, skipping any paths already covered in full."""
    queue = deque(roots)
    seen = set(covered)
    while queue:
        ref = queue.popleft()
        if ref in seen or ref not in parents:
            continue
        seen.add(ref)
        yield ref
        queue.extend(parents[ref])


def evidence_distances(
    index: DecisionIndex,
    selection: Selection,
    roots: Iterable[Ref],
    *,
    material: Mapping[Ref, Material] | None = None,
) -> dict[Ref, int]:
    """Rank supplemental evidence by hops from work or a first stale report.

    Use the complete selection, even when the first page omitted some tips.
    Only follow selected notes towards their parents. A distance never
    establishes that a reply or a file is eligible to be read.
    """
    material = material or {}
    selected = set(selection.order)
    notes = set(selection.material)
    distance = {}
    for n in chain(roots, selection.refresh_first):
        if n in material and n not in notes:
            n = material[n].owner
        if n in selected or n in notes:
            distance[n] = 0
    queue = deque(distance)
    while queue:
        n = queue.popleft()
        if n in notes:
            note = material[n]
            parent = note.parent
            if parent not in notes or material[parent].owner != note.owner:
                parent = note.owner
            parents = (parent,)
        else:
            parents = index.parents[n]
        for parent in parents:
            if parent not in distance and (parent in selected or parent in notes):
                distance[parent] = distance[n] + 1
                queue.append(parent)
    return distance


def nearest_causes(
    children: Mapping[Ref, Sequence[Ref]], causes: Iterable[Ref]
) -> dict[Ref, Ref]:
    """Find the first cause by distance, breaking ties in the supplied order."""
    nearest = {n: n for n in causes if n in children}
    queue = deque(nearest)
    while queue:
        node = queue.popleft()
        for child in children[node]:
            if child not in nearest:
                nearest[child] = nearest[node]
                queue.append(child)
    return nearest


def work_blockers(parents, review, endpoints, nearest):
    """Stop each input path at its first actionable decision.

    A single nearest ID cannot distinguish independent work from a join
    that needs both reports. Walk only held edges. A repair hides causes
    behind it, but never a second path around it.
    """
    # Direct citations and repairs already describe themselves. A note
    # still needs the address of its own unavailable decision.
    affected = {
        work: owner
        for work, owner in endpoints
        if owner in review
        and owner in nearest
        and nearest[owner] != work
        and nearest[owner] in review
    }
    if not affected:
        return {}
    owners = tuple(dict.fromkeys(affected.values()))
    edges = {}
    stops = []
    pending = deque(owners)
    while pending:
        n = pending.popleft()
        if n in edges:
            continue
        if nearest[n] == n:
            stops.append(n)
            edges[n] = ()
        else:
            edges[n] = tuple(p for p in parents[n] if p in review and p in nearest)
            pending.extend(edges[n])

    # Work can fan out to thousands of tips after an undo. Propagate their
    # membership together over shared paths, once per feedback component.
    # Cutting at a repair may have split a loop in the original schedule.
    if len(owners) == 1:
        found = {owners[0]: stops}
    else:
        masks = {node: 1 << i for i, node in enumerate(owners)}
        groups = dependency_groups(edges, edges, dependents(edges))
        for group in reversed(groups):
            mask = 0
            for n in group:
                mask |= masks.get(n, 0)
            for n in group:
                for p in edges[n]:
                    masks[p] = masks.get(p, 0) | mask
        found = {n: [] for n in owners}
        for cause in stops:
            mask = masks[cause]
            while mask:
                bit = mask & -mask
                found[owners[bit.bit_length() - 1]].append(cause)
                mask ^= bit

    # Keep the jump target first. The order of other selected tips must
    # never change a path's remaining IDs or its pagination boundaries.
    routes = {}
    for owner, causes in found.items():
        first = nearest[owner]
        if first in causes:
            causes.remove(first)
            causes.sort(key=lambda n: (isinstance(n, str), n))
            routes[owner] = (first, *causes)
    return {work: routes[n] for work, n in affected.items() if n in routes}


def prioritize_blockers(
    index: DecisionIndex,
    selection: Selection,
    roots: Sequence[Ref],
    nearest: Mapping[Ref, Ref],
    *,
    material: Mapping[Ref, Material] | None = None,
) -> Selection:
    """Reserve one explanation per affected path after work and cited inputs."""
    if not nearest:
        return selection
    material = material or {}
    owners = tuple(material[n].owner if n in material else n for n in roots)
    candidates = dict.fromkeys(nearest[n] for n in owners if n in nearest)
    if not candidates:
        return selection
    order = selection.order
    # A cause must already be on a selected, held path. Even an invalid
    # hint must never request an extra card from the host.
    causes = tuple(n for n in candidates if n in selection.review)
    if not causes:
        return selection
    prefix = set(owners).union(selection.result_prerequisites)
    # Keep the inputs already ranked by prioritize_results. A blocked
    # endpoint never buys its position at the expense of another endpoint.
    first = (n for n in order if n in prefix)
    # Defer the repeated markers before deferring an independent path.
    live = (n for n in order if n not in nearest)
    shown = tuple(dict.fromkeys(chain(first, causes, live, order)))
    # If a cause spills onto a page, bring its whole prerequisite closure
    # forward. Filtering the original schedule keeps cycles together.
    support = frozenset(dependency_order(index.parents, causes))
    return replace(
        selection,
        choice_order=shown,
        blocker_prerequisites=support,
        work_blockers=work_blockers(
            index.parents, selection.review, zip(roots, owners), nearest
        ),
    )


def split_work(
    parents: Mapping[Ref, Sequence[Ref]],
    roots: Iterable[Ref],
    holds: Collection[Ref],
) -> tuple[tuple[Ref, ...], dict[Ref, tuple[Ref, ...]]]:
    """Partition explicit endpoints without letting one hold stop every branch.

    Visit each reachable node once per endpoint. A shared prerequisite or a
    feedback loop can explain several holds, including one on the endpoint.
    A missing edge cannot silently turn a dependent into an independent task.
    """
    ready, blocked = [], {}
    for root in dict.fromkeys(roots):
        if root not in parents:
            raise ValueError("Unknown work endpoint")
        causes = []
        for node in dependency_order(parents, (root,)):
            if any(parent not in parents for parent in parents[node]):
                raise ValueError("Missing prerequisite in the selected graph")
            if node in holds:
                causes.append(node)
        if causes:
            blocked[root] = tuple(causes)
        else:
            ready.append(root)
    return tuple(ready), blocked


def targets_by_input(
    parents: Mapping[Ref, Sequence[Ref]],
    tips: Sequence[Ref],
    inputs: Iterable[Ref],
    *,
    include_results: bool = False,
) -> dict[Ref, tuple[Ref, ...]]:
    """Map inputs to the selected results that use them, including a pending result itself on request."""
    targets = tuple(dict.fromkeys(tips))
    wanted = set(inputs)
    if not include_results:
        wanted.difference_update(targets)
    if not wanted or any(n not in parents for n in targets):
        return {}
    paths = {}
    for tip in targets:
        remaining = len(wanted)
        for n in dependency_order(parents, (tip,)):
            if n in wanted:
                paths.setdefault(n, []).append(tip)
                remaining -= 1
                if not remaining:
                    break
    return {n: tuple(group) for n, group in paths.items()}


def shared_prerequisites(
    parents: Mapping[Ref, Sequence[Ref]], tips: Iterable[Ref]
) -> tuple[Ref, ...]:
    """Only inputs of every selected result, excluding results even in a loop."""
    targets = tuple(dict.fromkeys(tips))
    if not targets or any(n not in parents for n in targets):
        return ()
    ordered = tuple(dependency_order(parents, targets[:1]))
    common = set(ordered).difference(targets)
    for n in targets[1:]:
        if not common:
            return ()
        common.intersection_update(dependency_order(parents, (n,)))
    return tuple(n for n in ordered if n in common)


def pending_by_edit(
    parents: Mapping[Ref, Sequence[Ref]],
    tip: Ref,
    owners: Mapping[Ref, Ref],
    *,
    also: Sequence[Ref] = (),
) -> dict[Ref, dict[Ref, int]]:
    """Group pending inputs by edit, nearest selected results first.

    The report need not be pending. A retired input can hand its review
    to an edit outside the dependency graph. Include that edit only when
    it owns a reachable choice and still needs confirmation itself.
    """
    targets = dict.fromkeys((tip, *also), 0)
    if not owners or any(n not in parents for n in targets):
        return {}
    groups = {}
    distance = targets.copy()
    queue = deque(targets)
    while queue:
        n = queue.popleft()
        if n in owners:
            groups.setdefault(owners[n], {})[n] = distance[n]
        for parent in parents[n]:
            if parent in parents and parent not in distance:
                distance[parent] = distance[n] + 1
                queue.append(parent)
    if len(targets) > 1:
        # Every selected result must reach this edit or one of its
        # outstanding choices. A fully checked result can stay as context.
        # Never union the receipts of two independent edits.
        shared = set(groups)
        for target in targets:
            if not shared:
                return {}
            linked = set()
            for n in dependency_order(parents, (target,)):
                if n in shared:
                    linked.add(n)
                if n in owners and owners[n] in shared:
                    linked.add(owners[n])
                if len(linked) == len(shared):
                    break
            shared.intersection_update(linked)
        groups = {n: batch for n, batch in groups.items() if n in shared}
    for source, pending in groups.items():
        if (
            owners.get(source) == source
            and source in parents
            and source not in distance
        ):
            pending[source] = len(distance)
    return groups


def pending_on_path(
    parents: Mapping[Ref, Sequence[Ref]],
    tip: Ref,
    source: Ref,
    pending: Iterable[Ref],
) -> dict[Ref, int]:
    """Select open choices on one path within a single edit.

    A retired review can have passed its choices to a new source without
    adding an edge. Include an unresolved source even in that case.
    Settled inputs and other reviews are traversable but never added.
    """
    owners = dict.fromkeys(pending, source)
    if tip not in owners:
        return {}
    return pending_by_edit(parents, tip, owners).get(source, {})


def review_prerequisites(parents: Mapping[Ref, Sequence[Ref]], affected: Iterable[Ref]):
    """Find inputs beyond a change and its pending list, nearest first.

    Walk through every affected choice, even when a cycle returns to the
    source. The caller already has those choices on the review receipt.
    """
    roots = dict.fromkeys(affected)
    for ref in dependency_order(parents, roots):
        if ref not in roots:
            yield ref


def dependency_groups(nodes, parents, children):
    """Strongly connected components in topological order, including isolated choices."""
    # The first pass of Kosaraju already gives the full order when no edge
    # returns to an unfinished ancestor. Keep just node IDs on the stack.
    done, finished = {}, []
    cyclic = False
    for start in nodes:
        if start in done:
            continue
        stack = [start]
        while stack:
            node = stack[-1]
            if node in done:
                stack.pop()
                if not done[node]:
                    done[node] = True
                    finished.append(node)
                continue
            done[node] = False
            for child in children.get(node, ()):
                if child not in done:
                    stack.append(child)
                elif not done[child]:
                    cyclic = True
    if not cyclic:
        return tuple((n,) for n in reversed(finished))

    components = []
    while finished:
        start = finished.pop()
        if start not in done:
            continue
        component = []
        pending = [start]
        while pending:
            n = pending.pop()
            if done.pop(n, False):
                component.append(n)
                pending.extend(parents[n])
        components.append(tuple(component))
    return tuple(components)


def dependents(parents, nodes=None):
    """Index reverse edges once for all paths in the same selection."""
    children = {n: [] for n in (parents if nodes is None else nodes)}
    edges = parents.items() if nodes is None else ((n, parents[n]) for n in children)
    for child, inputs in edges:
        for parent in inputs:
            if parent in children:
                children[parent].append(child)
    return children


def review_paths(children, roots, *, reconnected=(), current=None):
    """Visit a dependent once, from its closest edit. Input order breaks ties.

    A text edit follows the original edges. A confirmed change of inputs
    follows the remaining edges. In a mixed batch each traversal stays on
    its own graph even where the paths cross.
    """
    queue = deque((root, root) for root in dict.fromkeys(roots))
    claimed = {root for root, _ in queue}
    # Roots never need their own review. A root on the other version of
    # the graph can still be the only route to a downstream choice.
    original = revised = claimed
    if current is not None:
        original = claimed.difference(reconnected)
        revised = claimed.intersection(reconnected)
    while queue:
        root, parent = queue.popleft()
        if current is not None and root in reconnected:
            edges, visited = current, revised
        else:
            edges, visited = children, original
        for child in edges.get(parent, ()):
            if child in visited:
                continue
            queue.append((root, child))
            if current is not None:
                visited.add(child)
            if child not in claimed:
                claimed.add(child)
                yield root, child


def dependency_schedule(parents, order):
    """A prerequisite-first execution order, with each feedback loop in one group."""
    # The reverse pass visits only nodes reached in this selection. Keep
    # the original inputs and rank members only if a group needs ordering.
    order = tuple(order)
    children = dependents(parents, order)
    groups = dependency_groups(reversed(children), parents, children)
    if len(groups) == len(children):
        return groups
    rank = {n: i for i, n in enumerate(order)}
    return tuple(
        group if len(group) == 1 else tuple(sorted(group, key=rank.__getitem__))
        for group in groups
    )


def refresh_first(
    parents: Mapping[Ref, Sequence[Ref]],
    groups: Sequence[Sequence[Ref]],
    status: Mapping[Ref, str],
    review: Set[Ref] = frozenset(),
) -> tuple[Ref, ...]:
    """Find the first stale reports on independent, usable paths.

    A changed input can travel through choices with no report of their own.
    Carry that fact forward in prerequisite order. One return can change
    everything downstream, including the eligible peers in a feedback loop.
    """
    if "inputs_changed" not in status.values():
        return ()
    later = set()
    first = []
    for group in groups:
        if any(n in review or any(p in later for p in parents[n]) for n in group):
            later.update(group)
            continue
        stale = (n for n in group if status.get(n) == "inputs_changed")
        # Keep the same loop entry when approaching it from another tip.
        candidate = min(stale, key=lambda n: (isinstance(n, str), n), default=None)
        if candidate is not None:
            first.append(candidate)
            later.update(group)
    return tuple(first)


def direct_branches(
    work: Sequence[Ref], origins: Iterable[tuple[Ref, Sequence[Ref]]]
) -> tuple[Ref, ...]:
    """List live cards started from exactly this selection, in caller order.

    The caller supplies original, unpruned source IDs. Neither an overlapping
    join nor a prerequisite is evidence that a card started here. A shared
    origin says nothing about which turn created the cards.
    """
    selected = set(work)
    if not selected:
        return ()
    return tuple(
        node
        for node, sources in origins
        if len(sources) == len(selected) and selected == set(sources)
    )


def follow_work(
    parents: Mapping[Ref, Sequence[Ref]],
    work: Sequence[Ref],
    created: Iterable[Ref],
    *,
    keep_unrelated: bool = False,
) -> tuple[Ref, ...]:
    """Find a turn's own new tips, in creation order.

    The host supplies live cards created from this work and excludes temporary
    requests. Existing leaves elsewhere on the map cannot redirect the user.
    During a joint request keep_unrelated retains every selected input even
    when none of the new paths declares it as a prerequisite.
    """
    if not work:
        return ()
    new = tuple(dict.fromkeys(n for n in created if n in parents))
    if not new:
        return tuple(work)
    if not keep_unrelated and len(new) == len(work) == 1 and work[0] in parents:
        # The common linear case needs no traversal, even on a deep map.
        return new

    # Walk only the new paths. A group with no successor on these paths is
    # a tip, even when its members depend on one another in a feedback loop.
    reachable = {n: parents[n] for n in dependency_order(parents, new)}
    children = dependents(reachable)
    tips = set()
    for group in dependency_groups(reachable, reachable, children):
        members = set(group)
        if not any(c not in members for n in group for c in children.get(n, ())):
            tips.update(members)

    # Explicit edges identify the particular branch that moved. With only
    # provenance, the whole working group advanced. Keep attached material.
    separate = keep_unrelated or not reachable.keys().isdisjoint(work)
    keep = (n for n in work if n not in parents or (separate and n not in reachable))
    return tuple(n for n in new if n in tips) + tuple(keep)


@dataclass(frozen=True, slots=True)
class Retirement:
    """The write batch that retired a card and its current review, if known."""

    batch: int
    review: Ref | None


@dataclass(frozen=True, slots=True)
class ReviewTips:
    # Only selected paths can contribute prerequisites to the next request.
    selected: tuple[Ref, ...]
    # Other retired paths can join later, while the review remains open.
    original: tuple[Ref, ...]
    owner: Ref | None


def review_tips(
    work: Sequence[Ref],
    original: Sequence[Ref],
    retired: Mapping[Ref, Retirement],
    previous: Ref | None = None,
) -> ReviewTips:
    """Select the paths involved in the last withdrawal of working tips.

    Work can already be at the inputs of retired tips when two reviews
    join. Revisit the original selection only for a verified transfer.
    """
    if not work:
        return ReviewTips((), (), None)
    current = set(work)
    at_inputs = current.isdisjoint(original)
    if at_inputs and (
        previous is None
        or not original
        or any(n not in retired or retired[n].review is None for n in original)
    ):
        original = work
        at_inputs = False

    # Reopening a card in history does not select it again.
    tips = tuple(
        n
        for n in original
        if n in current or (n in retired and retired[n].review is not None)
    )
    live = tuple(n for n in tips if n not in retired)
    if live:
        owners = (retired[n].review for n in tips if n in retired)
        return ReviewTips(live, tips, next((o for o in owners if o is not None), None))
    if not at_inputs and all(retired[n].review is None for n in current):
        # A local hide cannot recall an earlier branch on its own.
        return ReviewTips(tuple(work), tuple(work), None)

    # A single write can settle several reviews. Consecutive writes can
    # precede the same model request. Preserve the actual write boundary.
    batch = max(retired[n].batch for n in tips)
    last = {n for n in tips if retired[n].batch == batch}
    owners = dict.fromkeys(
        retired[n].review for n in tips if n in last and retired[n].review is not None
    )
    if at_inputs and (
        previous not in owners
        or any(retired[n].review not in owners for n in current if n in retired)
    ):
        # An unrelated review of the inputs begins a fresh selection.
        return review_tips(work, work, retired)
    selected = tuple(n for n in tips if n in last or retired[n].review in owners)
    return ReviewTips(selected, tips, next(iter(owners), None))


def reconnect_work(
    parents: Mapping[Ref, Sequence[Ref]], work: Sequence[Ref], retired: Set[Ref]
) -> tuple[Ref, ...]:
    """Keep surviving tips. If every tip retired, find their first live inputs."""
    live = tuple(n for n in work if n in parents and n not in retired)
    if live:
        return live
    queue = deque(work)
    seen = set()
    found = []
    while queue:
        n = queue.popleft()
        if n in seen:
            continue
        seen.add(n)
        if n in retired:
            queue.extend(parents.get(n, ()))
        elif n in parents:
            found.append(n)
    return tuple(found)


def adjacent_choices(
    parents: Mapping[Ref, Sequence[Ref]],
    sources: Sequence[Ref],
    retired: Set[Ref],
    *,
    children: Mapping[Ref, Sequence[Ref]] | None = None,
) -> tuple[Ref, ...]:
    """Find live neighbors through retired cards on the original dependency paths."""
    return tuple(adjacent_relations(parents, sources, retired, children=children))


def adjacent_relations(
    parents: Mapping[Ref, Sequence[Ref]],
    sources: Sequence[Ref],
    retired: Set[Ref],
    *,
    children: Mapping[Ref, Sequence[Ref]] | None = None,
) -> dict[Ref, str]:
    """Explain each neighbor's position relative to a lost scope.

    Walk each direction separately. Walking down after walking up would include
    siblings that happen to share an input.
    """
    if not sources or any(n not in retired for n in sources):
        return {}
    if children is None:
        children = dependents(parents)
    result = dict.fromkeys(reconnect_work(parents, sources, retired), "prerequisite")
    for n in reconnect_work(children, sources, retired):
        result[n] = "both" if n in result else "dependent"
    return result


def replacement_choices(
    paths: Mapping[Ref, Mapping[Ref, str]],
) -> dict[Ref, str]:
    """Merge nearest neighbors without letting one wide path fill the first page."""
    result = {}
    queues = deque(iter(neighbors.items()) for neighbors in paths.values())
    while queues:
        neighbors = queues.popleft()
        for n, relation in neighbors:
            if n in result:
                if result[n] != relation:
                    result[n] = "both"
                continue
            result[n] = relation
            queues.append(neighbors)
            break
    return result


def remaining_scopes(
    paths: Mapping[Ref, Collection[Ref]],
    targets: Collection[Ref],
    *,
    release: Collection[Ref] = (),
) -> tuple[Ref, ...]:
    """Each former scope can be covered, released or left for later."""
    uncovered = tuple(
        origin
        for origin, neighbors in paths.items()
        if not any(n in neighbors for n in targets)
    )
    if not release:
        return uncovered
    if not set(release).issubset(uncovered):
        raise ValueError(
            "Release only former nodes outside the chosen candidates' paths"
        )
    return tuple(origin for origin in uncovered if origin not in release)


def intent_order(index: DecisionIndex, order: Sequence[Ref]):
    """Take one reference per scope each round, skipping shared references."""
    queues = deque()
    if index.project_intents:
        queues.append(iter(index.project_intents))
    for ref in order:
        if scope := index.intents.get(ref):
            queues.append(iter(scope))
    seen = set()
    while queues:
        scope = queues.popleft()
        for ref in scope:
            if ref not in seen:
                seen.add(ref)
                yield ref
                queues.append(scope)
                break


def _reply_paths(index, selection, roots, material):
    """Assign each reply target to its closest working path, once.

    Walk feedback loops as a unit. Each working tip starts a branch.
    Linear steps share that branch until the inputs diverge.
    """
    groups = {n: g for g in selection.groups for n in g}
    groups.update((n, (n,)) for n in selection.material)
    paths = {}
    for n in roots:
        if n not in groups and n in material:
            # The decision can still be in scope when review hides its notes.
            n = material[n].owner
        if n in groups:
            tip = groups[n][0]
            paths[tip] = tip
    # Each new branch follows a known branch closer to the working tip.
    branches = {tip: (None, 0) for tip in paths}
    queue = deque(paths)
    while queue:
        n = queue.popleft()
        if n in material:
            card = material[n]
            parent = card.parent
            if parent not in material or material[parent].owner != card.owner:
                parent = card.owner
            parents = (groups[parent][0],)
        else:
            parents = dict.fromkeys(
                groups[p][0]
                for member in groups[n]
                for p in index.parents[member]
                if p in groups and groups[p][0] != n
            )
        branch = paths[n]
        for parent in parents:
            if parent in paths:
                continue
            if len(parents) > 1:
                branches[parent] = branch, branches[branch][1] + 1
                paths[parent] = parent
            else:
                paths[parent] = branch
            queue.append(parent)
    return {n: paths.get(g[0], g[0]) for n, g in groups.items()}, branches


def _branch_priority(branches, counts):
    # An untouched branch takes precedence over a deeper split on one
    # already represented. Then prefer the least used branches.
    priority = {}
    for branch, (parent, depth) in branches.items():
        if parent is not None and parent not in counts:
            priority[branch] = priority[parent]
        elif branch in counts:
            priority[branch] = len(branches) + counts[branch]
        else:
            priority[branch] = depth
    return priority


INLINE_EXCERPTS = 3


def direct_excerpts(
    targets: Mapping[Ref, tuple[Ref, ...]], cards: Collection[Ref]
) -> dict[Ref, Ref]:
    """Find the newest eligible individual result for each named card.

    The host supplies the same newest-first, version-checked references
    used for automatic recall. A joint answer cannot stand in for a
    particular card, even when every owner was requested.
    """
    remaining = set(cards)
    found = {}
    if remaining:
        for turn, sources in targets.items():
            if len(sources) == 1 and sources[0] in remaining:
                card = sources[0]
                found[card] = turn
                remaining.remove(card)
                if not remaining:
                    break
    return found


def deferred_excerpts(
    selection: Selection,
    included: Collection[Ref],
    *,
    distances: Mapping[Ref, int] | None = None,
) -> tuple[Ref, ...]:
    """Schedule eligible replies that did not fit, once per actual projection.

    A setup shared by every branch does not replace the individual results.
    Offer one direct result per uncovered source before revisiting a busy
    source. Within each round prefer work and its nearest inputs, then
    individual answers. Rotate joint replies across equally near cards
    before taking another from the same one. Keep newest-first ties.
    """
    targets = selection.recall_targets
    distances = distances or {}
    sent = set(included)
    counts = {}

    def source(cards):
        return cards[0] if len(cards) == 1 else frozenset(cards)

    for cards in chain(
        selection.visible_targets.values(), (targets[t] for t in sent if t in targets)
    ):
        counts[source(cards)] = 1
    rounds = {}
    shared = Counter()
    for turn, cards in targets.items():
        if turn in sent:
            continue
        # A joined answer can still supply evidence for a branch without
        # a direct result. Keep it together and count it only once.
        group = source(cards)
        level = counts.get(group, 0)
        owner = cards[0]
        position = 0
        if len(cards) > 1 and distances:
            owner = min(
                cards,
                key=lambda n: (distances.get(n, len(distances)), shared[level, n]),
            )
            position = shared[level, owner]
            shared[level, owner] += 1
        near = distances.get(owner, len(distances))
        rounds.setdefault((level, near, len(cards) > 1, position), []).append(turn)
        counts[group] = level + 1
    return tuple(turn for key in sorted(rounds) for turn in rounds[key])


def select_excerpts(
    index: DecisionIndex,
    selection: Selection,
    roots: Sequence[Ref],
    budget: int,
    cost: Callable[[Ref], int],
    *,
    material: Mapping[Ref, Material] | None = None,
    limit: int = INLINE_EXCERPTS,
) -> tuple[Ref, ...]:
    """Choose eligible excerpt IDs. The host supplies the cost of each ID.

    Prefer direct work, then unrepresented branches. A shared reply covers
    all its paths in one slot. Prefer fresh coverage over repeating a path,
    then break ties in the supplied reply order.
    """
    if not selection.recall or budget <= 0 or limit <= 0:
        return ()
    candidates = selection.recall_targets
    remaining = set(roots)
    chosen, costs = [], {}
    if len(selection.recall) <= limit:
        # No competition for space. Avoid a second walk of a long dependency
        # chain just to return the same excerpts.
        costs = {ref: cost(ref) for ref in selection.recall}
        if sum(costs.values()) <= budget:
            return selection.recall
    paths, branches = _reply_paths(index, selection, roots, material or {})
    counts = {}
    skipped = set()
    while len(chosen) < limit and budget > 0:
        priority = _branch_priority(branches, counts)
        best = None
        first = -1 if remaining else min(priority.values(), default=0)
        for ref, cards in candidates.items():
            if ref in skipped:
                continue
            if not remaining.isdisjoint(cards):
                rank = -1
            elif len(cards) == 1:
                rank = priority.get(paths[cards[0]], len(branches))
            else:
                rank = min(priority.get(paths[n], len(branches)) for n in cards)
            # Once the report is covered, prefer a reply specific to a
            # missing input over another report that also used that input.
            overlap = len(cards) > 1 and any(paths[n] in counts for n in cards)
            score = rank, overlap
            if best is not None and score >= best[0]:
                continue
            if ref not in costs:
                costs[ref] = cost(ref)
            if costs[ref] > budget:
                skipped.add(ref)
                continue
            best = score, ref
            if rank == first and not overlap:
                break
        if best is None:
            break
        _, ref = best
        chosen.append(ref)
        skipped.add(ref)
        budget -= costs[ref]
        if len(chosen) == limit:
            break
        remaining.difference_update(candidates[ref])
        seen = set()
        for n in candidates[ref]:
            branch = paths[n]
            while branch in branches and branch not in seen:
                seen.add(branch)
                counts[branch] = counts.get(branch, 0) + 1
                branch = branches[branch][0]
    return tuple(chosen)


def select_key_choices(
    parents: Mapping[Ref, Sequence[Ref]],
    order: Sequence[Ref],
    roots: Collection[Ref],
    shown: Mapping[Ref, int],
    spare: int,
    cost: Callable[[Ref], int],
    *,
    keys: Set[Ref],
    marked: Set[Ref],
    processed: Set[Ref],
    protected: Set[Ref],
    minimum: int = 1,
) -> tuple[Ref, ...]:
    """Reconsider the far end of a short projection, within its original budget.

    The host has already allocated evidence, pending markers and user quotes.
    It supplies the costs of complete choices only, in selection order. The
    full dependency plan and the ordering of its later pages stay intact.
    """
    if not keys or keys.issubset(shown):
        return tuple(shown)
    roots = set(roots)
    near = [n for n in shown if n not in roots]
    keep = roots.union(protected, marked, near[: len(near) // 2])
    # At a join, preserve a visible input for each working card, even when
    # the other path took most of the early slots.
    for root in roots:
        for p in parents.get(root, ()):
            if p in shown and p not in roots:
                keep.add(p)
                break
    chosen = keep.intersection(shown)
    room = spare + sum(size for n, size in shown.items() if n not in chosen)
    if room < minimum:
        return tuple(shown)

    # Count only uses inside this request. A popular decision elsewhere on
    # the map cannot change which constraints survive on this path.
    uses = Counter(p for n in order for p in parents[n] if p in keys)
    ranked = [n for n in order if n in keys and n not in chosen]
    ranked.sort(key=lambda n: (n not in marked, n not in processed, -uses[n]))
    for n in ranked:
        if room < minimum:
            break
        size = shown[n] if n in shown else cost(n)
        if size <= room:
            room -= size
            chosen.add(n)
    if chosen.issubset(shown):
        return tuple(shown)
    # A long automatic key cannot buy its place by displacing several
    # shorter keys. An explicit star can take precedence over automatic ones.
    if len(chosen.intersection(keys)) < len(set(shown).intersection(keys)) and not (
        chosen.difference(shown).intersection(marked)
    ):
        return tuple(shown)
    for n, size in shown.items():
        if n not in chosen and size <= room:
            room -= size
            chosen.add(n)
    return tuple(n for n in order if n in chosen)


def prioritize_results(
    index: DecisionIndex,
    selection: Selection,
    roots: Sequence[Ref],
    *,
    material: Mapping[Ref, Material] | None = None,
) -> Selection:
    """Put the selected work and the evidence for its choices within reach.

    Preserve the existing eligibility boundary. Reading an upstream report
    does not imply that a worker based its answer on that report.
    """
    if not (selection.results or selection.result_status):
        return selection
    material = material or {}
    owners = tuple(material[n].owner if n in material else n for n in roots)
    eligible = set(selection.results)
    priority = dict.fromkeys(n for n in owners if n in eligible)
    working = tuple(priority)
    order = selection.order
    sources = {}
    changed = {}
    if index.result_citations:
        for n in order:
            for source in index.result_citations.get(n, ()):
                if n in selection.review:
                    if source in selection.result_status:
                        changed[source] = None
                elif source in eligible:
                    sources[source] = None
    if not (working or sources or changed):
        return selection

    priority.update(sources)
    direct_count = len(priority)
    # Keep the scoring rule near its score. Each walk handles shared
    # citations and cycles without revisiting the same report.
    supporting = frozenset()
    if sources or changed:
        selected = set(order)
        inputs = tuple(
            n for n in dependency_order(index.parents, sources) if n in selected
        )
        priority.update(dict.fromkeys(n for n in inputs if n in eligible))
        # Pending choices can surface the reason for review. Never rank a
        # new summary on the strength of an unconfirmed citation.
        notices = tuple(
            n for n in dependency_order(index.parents, changed) if n in selected
        )
        supporting = frozenset(chain(inputs, notices))
        order = tuple(
            dict.fromkeys(
                chain(
                    (n for n in owners if n in selected),
                    sources,
                    changed,
                    inputs,
                    notices,
                    order,
                )
            )
        )
    if working and len(priority) < len(eligible):
        for n in dependency_order(index.parents, working):
            if n in eligible:
                priority[n] = None
    return replace(
        selection,
        order=order,
        priority_results=tuple(priority),
        direct_result_count=direct_count,
        result_prerequisites=supporting,
    )


def prioritize_changes(
    selection: Selection,
    roots: Sequence[Ref],
    *,
    material: Mapping[Ref, Material] | None = None,
) -> Selection:
    """Keep the direct cause of a stale working result beside the work.

    The work and its citations still come first. A pending citation can
    explain a review but cannot promote a replacement as evidence.
    """
    if selection.work_blockers:
        return selection
    if not (selection.result_changes or selection.refresh_first):
        return selection
    material = material or {}
    owners = tuple(material[n].owner if n in material else n for n in roots)
    selected = set(selection.order)
    causes = dict.fromkeys(
        n
        for owner in owners
        for n in selection.result_changes.get(owner, ())
        if n in selected
    )
    # Keep the next report visible even when an earlier return left
    # just one stale report deep in a long chain.
    causes.update(dict.fromkeys(selection.refresh_first))
    if not causes:
        return selection
    prefix = set(owners).union(selection.result_prerequisites)
    first = (n for n in selection.order if n in prefix)
    priority = dict.fromkeys(selection.priority_results)
    if not selection.review:
        eligible = set(selection.results)
        priority.update(dict.fromkeys(n for n in causes if n in eligible))
    return replace(
        selection,
        choice_order=tuple(dict.fromkeys(chain(first, causes, selection.order))),
        priority_results=tuple(priority),
    )


def select_context(
    index: DecisionIndex,
    roots: Iterable[Ref],
    replies: Iterable[Reply] | ReplyIndex = (),
    *,
    current: Ref | None = None,
    material: Mapping[Ref, Material] | None = None,
    allow_recovery: bool = True,
    visible: Collection[Ref] = (),
    complete_window: bool = False,
) -> Selection:
    """Return ordered candidates. The caller owns rendering and retention checks."""
    material = material or {}
    roots = tuple(roots)
    owners = (material[n].owner if n in material else n for n in roots)
    order = tuple(dependency_order(index.parents, owners))
    if not order:
        return Selection(
            (), frozenset(), {}, (), window_count=0 if complete_window else None
        )
    selected = set(order)
    groups = dependency_schedule(index.parents, order)
    intents = tuple(intent_order(index, order))
    review = frozenset(selected.intersection(index.review))
    # An edit explains a pending choice. It cannot extend the selection
    # after that choice has moved to another path.
    review_sources = {
        n: index.review_sources[n]
        for n in review
        if n in index.review_sources and index.review_sources[n] in selected
    }
    candidates = {}
    if allow_recovery and index.recoverable:
        for n in order:
            if n not in review:
                for ref in index.recoverable.get(n, ()):
                    candidates.setdefault(ref, {})[n] = None
    path = tuple(material_order(material, roots, selected - review)) if material else ()
    selected_cards = selected.union(path) if path else selected
    outdated = frozenset(
        n
        for n in path
        if material[n].sources and sources_changed(index, material[n].sources)
    )
    # A selected discussion already carries its answer (or its status).
    # Do not also replay a shortened excerpt of the same answer.
    attached = {material[n].turn: n for n in path if material[n].turn is not None}
    discussions = {}
    omit = {}
    recall = {}
    present = {}
    reply_inputs = {}
    registration_inputs = {}
    recall_inputs = {}
    counted = set() if complete_window else None
    if isinstance(replies, ReplyIndex):
        replies = replies.candidates(
            selected_cards, visible if complete_window else None
        )
    for reply in replies:
        if reply.ref == current or not reply.owners:
            continue
        in_window = not complete_window or reply.ref in visible
        if reply.discussion is not None:
            if not in_window and attached.get(reply.ref) != reply.discussion:
                continue
            if any(
                not version or not index.versions.get(ref)
                for ref, version in reply.owners.items()
            ):
                continue
            if counted is not None and in_window:
                counted.add(reply.ref)
            # The answer belongs to one Ask once card, not every sibling
            # with the same decision owner. No fallback to a partial excerpt.
            if attached.get(reply.ref) != reply.discussion:
                omit[reply.ref] = "outside_selection"
            elif reply.discussion in outdated:
                if in_window:
                    omit[reply.ref] = "superseded"
            elif reply.ref in visible:
                present[reply.ref] = (reply.discussion,)
                discussions[reply.discussion] = reply.ref
            elif not reply.recoverable:
                discussions[reply.discussion] = reply.ref
            continue
        targets = reply.targets or reply.owners
        # Outside a complete window only a restorable answer can matter.
        # Joint answers need every target, even if one alone would suffice
        # to retain a message that is already present.
        if not in_window and (
            not reply.recoverable
            or not selected_cards.issuperset(targets)
            or not review.isdisjoint(reply.owners)
        ):
            continue
        if reply.targets and (
            set(reply.targets.values()) != reply.owners.keys()
            or any(
                (material[n].owner if n in material else n) != owner
                for n, owner in reply.targets.items()
                if n in selected_cards
            )
        ):
            # Incomplete or contradictory attribution cannot identify a reply.
            continue
        result = reply_matches(index, reply, selected_cards)
        if result is None:
            continue
        matches, stale = result
        if counted is not None and in_window:
            counted.add(reply.ref)
        if not in_window and (not matches or stale):
            continue
        if not matches:
            if not review.isdisjoint(reply.owners):
                omit[reply.ref] = "needs_review"
            elif selected_cards.isdisjoint(targets):
                omit[reply.ref] = "outside_selection"
            else:
                omit[reply.ref] = "superseded"
        elif stale:
            omit[reply.ref] = "superseded"
        elif matches == len(targets) and reply.ref not in attached:
            if reply.ref in visible:
                present[reply.ref] = tuple(targets)
            elif reply.recoverable:
                recall[reply.ref] = tuple(targets)
            if reply.evidence and reply.path_versioned:
                extra = {}
                for inputs in reply.evidence.values():
                    index.include_sources(extra, inputs, selected)
                if extra and reply.ref in visible:
                    index.include_sources(reply_inputs, extra)
                elif extra and reply.recoverable:
                    recall_inputs[reply.ref] = extra
        elif (
            matches
            and matches < len(targets)
            and reply.path_versioned
            and reply.ref in visible
        ):
            # Keep every visible source in the write check. A shared
            # registration alone does not make answers on one branch
            # depend on the others. Explicit evidence always carries over.
            index.include_sources(
                registration_inputs if reply.registration else reply_inputs,
                reply.owners,
                selected,
            )
            for sources in reply.evidence.values():
                index.include_sources(reply_inputs, sources, selected)
    inherited_inputs = reply_inputs
    if registration_inputs:
        reply_inputs = reply_inputs.copy()
        index.include_sources(reply_inputs, registration_inputs)
    status = {
        n: state
        for n, state in index.result_status.items()
        if n in selected and n not in review
    }
    return Selection(
        order,
        review,
        omit,
        tuple(recall),
        groups,
        intents,
        path,
        outdated,
        discussions,
        review_sources,
        {ref: tuple(nodes) for ref, nodes in candidates.items()},
        recall,
        present,
        (
            tuple(n for n in order if n in index.result_inputs and n not in review)
            if index.result_inputs
            else ()
        ),
        status,
        reply_inputs,
        recall_inputs=recall_inputs,
        inherited_inputs=inherited_inputs,
        window_count=len(counted) if counted is not None else None,
        refresh_first=refresh_first(index.parents, groups, status, review),
    )
