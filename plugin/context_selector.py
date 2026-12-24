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
