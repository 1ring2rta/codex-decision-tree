"""Keep decisions editable when one thread is opened in several directories."""

from functools import cached_property

import agent_results
from context_selector import dependency_order, dependents
from graph import LiveParents, label


class WorkspacePaths:
    """Index two sets of paths, regardless of the number of other checkouts."""

    def __init__(self, rows, local, foreign):
        self.rows = rows
        self.local = local
        self.foreign = foreign

    @cached_property
    def children(self):
        return dependents(LiveParents(self.rows))

    @cached_property
    def held(self):
        if not self.foreign:
            return set()
        return set(dependency_order(self.children, self.foreign))

    @cached_property
    def here(self):
        if not self.local:
            return set()
        return set(dependency_order(self.children, self.local))

    def repair(self, n):
        """Offer a single edge-only repair for a join saved by an older client."""
        if n in self.foreign or n not in self.held or n not in self.here:
            return None
        row = self.rows[n]
        if row.get("correction"):
            return None
        parents = row["value"].get("depends_on", ())
        keep = [p for p in parents if p not in self.held]
        if len(keep) == len(parents):
            return None
        if n not in self.local:
            # Repair the join itself, never an arbitrary node farther down.
            return keep if not self.here.isdisjoint(keep) else None

        # The only path to an already cited, local report may pass through
        # the other checkout. Offer a direct edge to that same source.
        sources = set(agent_results.cited(row)) - self.held
        if sources:
            edges = LiveParents(self.rows)
            sources.difference_update(dependency_order(edges, keep))
            if sources:
                sources.intersection_update(dependency_order(edges, parents))
                keep.extend(sorted(sources))
        return keep

    def check(self, rows, touched):
        """Check the final batch. A new ancestor can strand an untouched join."""
        if not self.foreign:
            return
        local = self.local.copy()
        changed = set()
        for n in touched:
            row, old = rows[n], self.rows.get(n)
            active = not row.get("retired")
            if active and row.get("result_refs") and n not in self.foreign:
                local.add(n)
            else:
                local.discard(n)
            if not active or not old:
                continue
            if old.get("retired") or set(row["value"].get("depends_on", ())) != set(
                old["value"].get("depends_on", ())
            ):
                changed.add(n)
        if not changed and (local - self.local).isdisjoint(self.rows):
            # New leaves cannot change an earlier path. Even in a batch of
            # new choices, an unavailable path must cross an old parent.
            for n in touched:
                if n not in self.rows:
                    for p in rows[n]["value"].get("depends_on", ()):
                        if p in self.held:
                            raise unavailable(n, p)
            return
        after = WorkspacePaths(rows, local, self.foreign)
        for n in touched:
            if (n not in self.rows or n in changed) and n in after.held:
                parent = next(
                    p for p in rows[n]["value"]["depends_on"] if p in after.held
                )
                raise unavailable(n, parent)
        mixed = after.held & after.here
        if mixed and (conflicts := mixed - (self.held & self.here)):
            raise ValueError(
                f"{label(min(conflicts))} would combine reports from different working directories. "
                "Keep the inputs separate or use a navigation link. No changes saved."
            )


def unavailable(n, parent):
    return ValueError(
        f"{label(n)} cannot depend on unavailable {label(parent)}. "
        "Use the original working directory or a navigation link. No changes saved."
    )
