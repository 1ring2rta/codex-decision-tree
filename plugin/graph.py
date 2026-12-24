"""Thread-local project path, causal dependencies and navigation links."""

from collections import deque
from functools import cached_property
import hashlib
import json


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
    """Bind a suggestion to both choices, independent of which end proposed it."""
    return "".join(fingerprint(row) for row in sorted((a, b), key=lambda r: r["id"]))


def pending_link(rows, n):
    row = rows[n]
    hint = row.get("link_hint")
    if not hint:
        return None
    other = rows.get(hint["id"])
    if not other:
        return None
    for a, b in ((row, other), (other, row)):
        if a.get("retired") or a.get("needs_review") or a.get("correction"):
            return None
        if b["id"] in a.get("derived_from", ()) or any(
            b["id"] in a["value"].get(k, ()) for k in ("depends_on", "links")
        ):
            return None
        if a.get("dismissed_links", {}).get(str(b["id"])) == hint["version"]:
            return None
    if hint["version"] == link_version(row, other):
        return hint


def is_key(row):
    override = row.get("key_override")
    return row["value"].get("key", False) if override is None else override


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
    def __init__(self, rows, items=None):
        items = items or {}
        self.parents = {}
        self.children = {}
        self.branches = {None: []}
        self.primary = {}
        self.references = {}
        self.backlinks = {}
        self.origins = {}
        self.derived = {}
        self.suggestions = {}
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
            if hint := pending_link(rows, number):
                reverse = self.suggestions.get(hint["id"])
                if not reverse or reverse["id"] != number:
                    self.suggestions[number] = hint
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
                for p in row["value"].get("links", ())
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
        queue = deque([number])
        seen = {number}
        while queue:
            for child in self.children.get(queue.popleft(), ()):
                if child not in seen:
                    seen.add(child)
                    queue.append(child)
                    yield child

    def links(self, number):
        parents = self.parents[number]
        children = self.children.get(number, [])
        cross = [child for child in children if self.primary[child] != number]
        refs = self.references[number] + self.backlinks.get(number, [])
        lineage = self.origins[number] + self.derived.get(number, [])
        return list(
            dict.fromkeys(refs + parents[1:] + cross + parents[:1] + children + lineage)
        )

    def groups(self, parents, children):
        """Strongly connected components in topological order, including isolated choices."""
        # Condense feedback loops with two iterative DFS passes (Kosaraju).
        visited, finished = set(), []
        for start in self.timeline:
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

    @cached_property
    def components(self):
        return self.groups(self.parents, self.children)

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
        return self.groups(self.path_parents, self.path_children)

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
