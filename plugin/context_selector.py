"""Select opaque references for one request. No storage, I/O or message formats."""

from collections import deque
from collections.abc import Iterable, Mapping, Sequence, Set
from dataclasses import dataclass

Ref = str | int


@dataclass(frozen=True, slots=True)
class DecisionIndex:
    # Every live node has an entry, including leaves with no prerequisites.
    parents: Mapping[Ref, Sequence[Ref]]
    # Known versions include retired decisions. Absent IDs have unknown ownership.
    versions: Mapping[Ref, str]
    review: Set[Ref] = frozenset()


@dataclass(frozen=True, slots=True)
class Reply:
    ref: Ref
    owners: Mapping[Ref, str]
    recoverable: bool = False


@dataclass(frozen=True, slots=True)
class Selection:
    order: tuple[Ref, ...]
    review: frozenset[Ref]
    omit: Mapping[Ref, str]
    recall: tuple[Ref, ...]


def dependency_order(parents: Mapping[Ref, Sequence[Ref]], roots: Iterable[Ref]):
    """Visit explicit roots first, then prerequisites by distance and edge order."""
    queue = deque(roots)
    seen = set()
    while queue:
        ref = queue.popleft()
        if ref not in parents or ref in seen:
            continue
        seen.add(ref)
        yield ref
        queue.extend(parents[ref])


def dependency_groups(nodes, parents, children):
    """Strongly connected components in topological order, including isolated choices."""
    # Condense feedback loops with two iterative DFS passes (Kosaraju).
    visited, finished = set(), []
    for start in nodes:
        if start in visited:
            continue
        stack = [(start, False)]
        while stack:
            node, leaving = stack.pop()
            if leaving:
                finished.append(node)
            elif node not in visited:
                visited.add(node)
                stack.append((node, True))
                stack.extend((child, False) for child in children.get(node, ()))
    components = []
    while finished:
        start = finished.pop()
        if start not in visited:
            continue
        component = []
        pending = [start]
        while pending:
            n = pending.pop()
            if n in visited:
                visited.remove(n)
                component.append(n)
                pending.extend(parents[n])
        components.append(component)
    return components


def follow_work(
    parents: Mapping[Ref, Sequence[Ref]],
    work: Sequence[Ref],
    created: Iterable[Ref],
) -> tuple[Ref, ...]:
    """Advance a completed turn to its own new tips, in creation order.

    The host supplies live cards created from this work and excludes temporary
    requests. Existing leaves elsewhere on the map cannot redirect the user.
    """
    if not work:
        return ()
    new = tuple(dict.fromkeys(n for n in created if n in parents))
    if not new:
        return tuple(work)
    if len(new) == len(work) == 1 and work[0] in parents:
        # The common linear case needs no traversal, even on a deep map.
        return new

    # Walk only the new paths. A group with no successor on these paths is
    # a tip, even when its members depend on one another in a feedback loop.
    reachable = set(dependency_order(parents, new))
    children = {}
    for n in reachable:
        for parent in parents[n]:
            if parent in reachable:
                children.setdefault(parent, []).append(n)
    tips = set()
    for group in dependency_groups(reachable, parents, children):
        members = set(group)
        if not any(c not in members for n in group for c in children.get(n, ())):
            tips.update(members)

    # Explicit edges identify the particular branch that moved. With only
    # provenance, the whole working group advanced. Keep attached material.
    separate = not reachable.isdisjoint(work)
    keep = (n for n in work if n not in parents or (separate and n not in reachable))
    return tuple(n for n in new if n in tips) + tuple(keep)


def select_context(
    index: DecisionIndex,
    roots: Iterable[Ref],
    replies: Iterable[Reply] = (),
    *,
    current: Ref | None = None,
) -> Selection:
    """Return ordered candidates. The caller owns rendering and retention checks."""
    order = tuple(dependency_order(index.parents, roots))
    if not order:
        return Selection((), frozenset(), {}, ())
    selected = set(order)
    review = frozenset(selected.intersection(index.review))
    omit = {}
    recall = []
    for reply in replies:
        if reply.ref == current or not reply.owners:
            continue
        # Partial attribution is insufficient to suppress or reconstruct a reply.
        if any(
            not version or not index.versions.get(ref)
            for ref, version in reply.owners.items()
        ):
            continue
        matches = sum(
            ref in selected and ref not in review and index.versions[ref] == version
            for ref, version in reply.owners.items()
        )
        if not matches:
            if selected.isdisjoint(reply.owners):
                omit[reply.ref] = "outside_selection"
            elif not review.isdisjoint(reply.owners):
                omit[reply.ref] = "needs_review"
            else:
                omit[reply.ref] = "superseded"
        elif reply.recoverable and matches == len(reply.owners):
            recall.append(reply.ref)
    return Selection(order, review, omit, tuple(recall))
