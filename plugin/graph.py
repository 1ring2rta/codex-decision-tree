"""Thread-local project path, causal dependencies and navigation links."""

from collections import deque
from collections.abc import Mapping
from functools import cached_property
import hashlib
import json
import re

from context_selector import (
    dependency_groups,
    dependency_order,
    dependents,
    review_paths,
)
from reviews import ReviewIndex

CARD = re.compile(r"[DC](?:0[1-9]|[1-9][0-9]{1,18})")


def card_ids(text, limit):
    """Decode a local card address. Never silently drop or reorder a target."""
    refs = text.split("+")
    if (
        not 1 <= len(refs) <= limit
        or len(set(refs)) != len(refs)
        or not all(CARD.fullmatch(ref) for ref in refs)
    ):
        raise ValueError("Invalid card selection · Check the address")
    return tuple(int(ref[1:]) * (1 if ref[0] == "D" else -1) for ref in refs)


def tag(number):
    return f"D{number:02}"


def label(node):
    return tag(node) if node > 0 else f"C{-node:02}"


def fingerprint(row):
    # Navigation, acceptance and key marks leave decision content unchanged.
    value = row["value"]
    source = [value["decision"], sorted(value.get("depends_on", ()))]
    data = json.dumps(source, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()[:24]


def link_version(a, b):
    """Remember a removal in either direction until a choice or its inputs change."""
    return "".join(fingerprint(row) for row in sorted((a, b), key=lambda r: r["id"]))


def link_removed(row, other):
    for a, b in ((row, other), (other, row)):
        version = a.get("dismissed_links", {}).get(str(b["id"]))
        if version and version == link_version(row, other):
            return True
    return False


def missing_link(row, other):
    for a, b in ((row, other), (other, row)):
        if a.get("retired") or a.get("needs_review") or a.get("correction"):
            return False
        if b["id"] in a.get("derived_from", ()) or any(
            b["id"] in a["value"].get(k, ()) for k in ("depends_on", "links")
        ):
            return False
    return not link_removed(row, other)


def related_links(rows, row):
    """Read valid links from older boards without writing during resume."""
    links = row["value"].get("links", ())
    hint = row.get("link_hint")
    if hint and (other := rows.get(hint["id"])):
        if missing_link(row, other) and hint["version"] == link_version(row, other):
            return [*links, hint["id"]]
    return links


def processed(row):
    # Earlier boards stored only agreement. An edit also leaves the
    # pending list, without implying agreement with the original choice.
    return row.get("processed", row.get("aligned", False))


def is_key(row):
    override = row.get("key_override")
    return row["value"].get("key", False) if override is None else override


def decision_parents(rows):
    return {
        n: tuple(row["value"].get("depends_on", ()))
        for n, row in rows.items()
        if not row.get("retired")
    }


def affected_by_inputs(rows, scopes):
    """Visit the changed inputs and their live dependents, once per card."""
    if not scopes:
        return ()
    if None in scopes:
        return rows
    parents = decision_parents(rows)
    # Hiding an input removes it from the live graph. Include it as a
    # starting point without crossing other previously hidden cards.
    for n in scopes:
        parents.setdefault(n, ())
    return dependency_order(dependents(parents), scopes)


def result_reviews(rows, lost, history, *, changed=()):
    """Start at the consumers. Leave pending work with its existing editor."""
    groups = {
        n: []
        for n in sorted(lost)
        if not rows[n].get("needs_review") and not rows[n].get("correction")
    }
    index = ReviewIndex(rows, history=history)
    # A child may have been kept while its parent was still pending.
    # Reopen it only on a new change to the cited source, never on a
    # routine write that happens to find the same outstanding review.
    pending = {
        n: index.sources.get(n, n)
        for n in lost
        if (n in index.sources or n in index.at_source)
        and any(p in changed for p in lost[n])
    }
    extensions = {}
    for root, child in review_paths(
        dependents(decision_parents(rows)), (*groups, *sorted(pending))
    ):
        row = rows[child]
        if not row.get("needs_review") and not row.get("correction"):
            if root in pending:
                extensions.setdefault(pending[root], []).append((root, child))
            else:
                groups[root].append(child)
    # Replacing a receipt must carry all of its unfinished work forward,
    # including a child reconnected while the first review was open.
    for n, owner in index.sources.items():
        if owner in groups:
            groups[owner].append(n)
    return groups, extensions


class LiveParents(Mapping):
    """Read edges on demand when a review touches only a few paths."""

    def __init__(self, rows):
        self.rows = rows

    def __getitem__(self, n):
        row = self.rows[n]
        if row.get("retired"):
            raise KeyError(n)
        return row["value"].get("depends_on", ())

    def __iter__(self):
        return (n for n, row in self.rows.items() if not row.get("retired"))

    def __len__(self):
        return sum(1 for _ in self)


def unfinished_reviews(rows, roots=None, *, retiring=(), history=None):
    """Match pending choices to the live edit that owns their review."""
    sources = ReviewIndex(rows, retiring=retiring, history=history).sources
    if roots is None:
        return sources
    return {n: root for n, root in sources.items() if root in roots}


def chat_reviews(before, rows, changes, *, history=None, reconnected=()):
    """Return new review lists and pending choices whose inputs changed."""
    handled = dict.fromkeys(
        n
        for n, _, value in changes
        if n in before and ("decision" in value or "review" in value)
    )
    roots = [
        n
        for n in handled
        if not before[n]["correction"]
        and not rows[n].get("retired")
        and (
            n in reconnected
            or before[n]["value"]["decision"] != rows[n]["value"]["decision"]
        )
    ]
    # A bare edge change is not a confirmation of a simultaneous rewrite
    # upstream. Preserve the earlier review in that case. Independent edits
    # to settled inputs start their own reviews on the final graph.
    rewired = [
        n for n in reconnected if n not in handled and not before[n]["correction"]
    ]
    if not roots and not rewired:
        return {}, []
    original = (
        dependents(decision_parents(before))
        if any(n not in reconnected for n in roots)
        else None
    )
    final = dependents(decision_parents(rows)) if reconnected else None

    def paths():
        if original is None:
            return review_paths(final, roots)
        if final is None:
            return review_paths(original, roots)
        return review_paths(original, roots, reconnected=reconnected, current=final)

    if rewired:
        if roots:
            covered = {n for _, n in paths() if n in reconnected}
            rewired = [n for n in rewired if n not in covered]
        roots.extend(rewired)
    # A pending parent can change after a child was already kept. Recheck
    # settled children, leaving pending ones in their existing reviews.
    # A second rewrite of the same source must carry its pending work forward.
    # The same batch can retire a review source and rewrite the edit
    # receiving its unfinished work. Route before replacing any receipt.
    retiring = {n for n, _, v in changes if v.get("review") == "retire"}
    previous = unfinished_reviews(rows, roots, retiring=retiring, history=history)
    groups = {}
    refresh = []
    for root, n in paths():
        if n not in before:
            continue
        old = before[n]
        if n in handled or old["correction"] or rows[n].get("retired"):
            continue
        if old.get("needs_review") and n not in previous:
            refresh.append(n)
            continue
        # When several reviews are revised at once, keep each pending
        # choice with its own source, even if a closer input also changed.
        source = previous.pop(n, root)
        groups.setdefault(source, []).append(n)
    for n, root in previous.items():
        if n not in handled and rows[n].get("needs_review"):
            groups.setdefault(root, []).append(n)
    return groups, refresh


def withdrawal_reviews(before, rows, changes, hosts):
    """Find choices that still rely on a newly withdrawn premise.

    A withdrawal cannot host its own review. Follow its opening receipt
    to a surviving edit. Walk the final edges so an explicit reconnection
    also protects the work that depends on the reconnected choice.
    """
    grouped = {}
    refresh = []
    if not hosts:
        return grouped, refresh
    handled = {n for n, _, value in changes if "decision" in value or "review" in value}
    parents = decision_parents(rows)
    # Lost inputs are no longer live. Include just those starting points
    # in the reverse index, excluding every earlier retirement.
    parents.update(dict.fromkeys(hosts, ()))
    for lost, n in review_paths(dependents(parents), hosts):
        row = rows[n]
        if n not in before or n in handled:
            continue
        if row.get("correction"):
            continue
        if row.get("needs_review"):
            refresh.append(n)
            continue
        if not hosts[lost]:
            raise ValueError(
                f"Withdrawing {tag(lost)} leaves {tag(n)} without a review. "
                f"Reassess {tag(n)} in the same call or reconnect it first."
            )
        grouped.setdefault(hosts[lost], []).append((lost, n))
    return grouped, refresh


def validate(rows):
    for number, row in rows.items():
        for parent in (
            *row["value"].get("depends_on", ()),
            *row["value"].get("links", ()),
        ):
            if parent not in rows:
                raise ValueError(f"Unknown decision {tag(parent)}")
            if parent == number:
                raise ValueError("A decision cannot link to itself")


class Graph:
    def __init__(self, rows, items=None, *, reviews=None):
        items = items or {}
        self.review_sources = reviews.sources if reviews else unfinished_reviews(rows)
        self.parents = {}
        self.children = {}
        self.branches = {None: []}
        self.primary = {}
        self.references = {}
        self.backlinks = {}
        self.origins = {}
        self.derived = {}
        self.keys = set()
        self.linked = False
        for number in sorted(rows):
            row = rows[number]
            if row.get("retired"):
                continue
            # Work cards extend the visible path. Only explicit dependencies
            # participate in context selection and downstream review.
            self.origins[number] = []
            for source in row.get("derived_from", ()):
                root = items[source]["root"] if source in items else source
                if root in rows and not rows[root].get("retired"):
                    self.linked = True
                    self.origins[number].append(source)
                    self.derived.setdefault(source, []).append(number)
            if is_key(row):
                self.keys.add(number)
            parents = [
                p
                for p in row["value"].get("depends_on", ())
                if p in rows and not rows[p].get("retired")
            ]
            self.parents[number] = parents
            # The compact sidebar uses a forest. Back edges remain links
            # and participate in impact analysis, never recursive nesting.
            root = next((p for p in parents if p < number), None)
            self.primary[number] = root
            self.branches.setdefault(root, []).append(number)
            refs = [
                p
                for p in related_links(rows, row)
                if p in rows and not rows[p].get("retired")
            ]
            self.references[number] = refs
            for ref in refs:
                self.linked = True
                self.backlinks.setdefault(ref, []).append(number)
            for parent in parents:
                self.linked = True
                self.children.setdefault(parent, []).append(number)
        self.timeline = list(self.parents)
        self.position = {n: i for i, n in enumerate(self.timeline)}
        self.key_path = [n for n in self.timeline if n in self.keys]
        self.path_parents = {}
        self.path_children = {}
        for n, deps in self.parents.items():
            work = (items[p]["root"] if p < 0 else p for p in self.origins[n])
            self.path_parents[n] = list(dict.fromkeys([*deps, *work]))
            for p in self.path_parents[n]:
                self.path_children.setdefault(p, []).append(n)

    def affected(self, number):
        """Breadth-first, counting each decision only once across diamonds."""
        for _, child in review_paths(self.children, [number]):
            yield child

    def related(self, number):
        return list(
            dict.fromkeys(self.references[number] + self.backlinks.get(number, []))
        )

    def links(self, number):
        parents = self.parents[number]
        children = self.children.get(number, [])
        cross = [child for child in children if self.primary[child] != number]
        refs = self.references[number] + self.backlinks.get(number, [])
        lineage = self.origins[number] + self.derived.get(number, [])
        return list(
            dict.fromkeys(refs + parents[1:] + cross + parents[:1] + children + lineage)
        )

    @cached_property
    def components(self):
        return dependency_groups(self.timeline, self.parents, self.children)

    @cached_property
    def standalone(self):
        return {
            n
            for n in self.timeline
            if not self.path_parents[n] and not self.path_children.get(n)
        }

    @cached_property
    def path_groups(self):
        if self.path_parents == self.parents:
            return self.components
        return dependency_groups(self.timeline, self.path_parents, self.path_children)

    @cached_property
    def frontier(self):
        """Treat a feedback loop as one unit when deciding if a path continues."""
        ends = set()
        for group in self.path_groups:
            if group[0] in self.standalone:
                continue
            members = set(group)
            if not any(
                c not in members for n in group for c in self.path_children.get(n, ())
            ):
                ends.update(group)
        # With no paths yet, every independent choice is a one-card branch.
        return ends or self.standalone

    @cached_property
    def columns(self):
        """Stable starting columns for branches outside the cursor's paths."""
        return self._place({})

    def _place(self, fixed):
        rank = {}
        for group in self.path_groups:
            level = fixed.get(group[0])
            if level is None:
                # Side branches keep growing from their own parents.
                level = max(
                    (
                        rank[p] + 1
                        for n in group
                        for p in self.path_parents[n]
                        if p in rank
                    ),
                    default=0,
                )
            rank.update(dict.fromkeys(group, level))
        return rank

    @cached_property
    def anchors(self):
        """Only a path crossing a column can change with the cursor."""
        rank = self.columns
        sources, targets = set(), set()
        for n, parents in self.path_parents.items():
            for p in parents:
                if rank[n] - rank[p] > 1:
                    sources.add(p)
                    targets.add(n)
        if not sources:
            return {}

        for nodes, edges in (
            (sources, self.path_parents),
            (targets, self.path_children),
        ):
            queue = list(nodes)
            while queue:
                for other in edges.get(queue.pop(), ()):
                    if other not in nodes:
                        nodes.add(other)
                        queue.append(other)

        # All positions on an unbranched run yield the same relative layout.
        anchors = {}
        for group in self.path_groups:
            head = group[0]
            if head not in sources and head not in targets:
                continue
            anchor = head
            if len(group) == 1 and len(self.path_parents[head]) == 1:
                parent = self.path_parents[head][0]
                if parent in anchors and len(self.path_children[parent]) == 1:
                    anchor = anchors[parent]
            anchors.update(dict.fromkeys(group, anchor))
        return anchors

    @cached_property
    def path_group_of(self):
        return {n: group for group in self.path_groups for n in group}

    def columns_from(self, node):
        """Signed shortest paths from one decision, with each loop at one depth."""
        anchor = self.anchors.get(node)
        if anchor is None:
            return self.columns
        groups = self.path_group_of
        distance = {anchor: 0}
        for step, edges in ((-1, self.path_parents), (1, self.path_children)):
            queue = deque([anchor])
            while queue:
                head = queue.popleft()
                for member in groups[head]:
                    for other in edges.get(member, ()):
                        target = groups[other][0]
                        if target not in distance:
                            distance[target] = distance[head] + step
                            queue.append(target)
        first = min(distance.values())
        return self._place({n: d - first for n, d in distance.items()})

    @cached_property
    def frontier_path(self):
        return tuple(n for n in reversed(self.timeline) if n in self.frontier)

    def priorities(self, candidates):
        # Visit each component downstream-first to share reachability counts.
        seen = {}
        for nodes in reversed(self.components):
            reachable = 0
            for n in nodes:
                reachable |= 1 << self.position[n]
                for child in self.children.get(n, ()):
                    reachable |= seen.get(child, 0)
            for n in nodes:
                seen[n] = reachable
        return sorted(
            candidates,
            key=lambda n: (
                not candidates[n],
                n not in self.keys,
                -seen[n].bit_count(),
                n,
            ),
        )

    def path(self, number):
        while self.primary[number] is not None:
            number = self.primary[number]
            yield number

    def visible(self, collapsed):
        # Walk iteratively. Indentation stays bounded on deep chains.
        stack = [(n, "", True, 0) for n in reversed(self.branches[None])]
        while stack:
            number, indent, last, depth = stack.pop()
            children = self.branches.get(number, ())
            prefix = indent
            if depth:
                prefix += "└─" if last else "├─"
            if children:
                prefix += "▸ " if number in collapsed else "▾ "
            yield number, prefix
            if children and number not in collapsed:
                if depth:
                    indent = (indent + ("  " if last else "│ "))[-8:]
                stack.extend(
                    (child, indent, child == children[-1], depth + 1)
                    for child in reversed(children)
                )
