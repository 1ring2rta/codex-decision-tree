"""Keep decisions editable when one thread is opened in several directories."""

from dataclasses import dataclass
from functools import cached_property

import agent_results
from context_selector import dependency_order, dependents, nearest_causes, work_blockers
from graph import LiveParents, label


@dataclass(frozen=True)
class WorkspaceRepair:
    """One local proposal. Keep the old order and append any restored sources."""

    id: int
    revision: int
    keep: tuple[int, ...]
    connect: tuple[int, ...]
    disconnect: tuple[int, ...]

    def edit(self):
        return dict(
            id=self.id,
            revision=self.revision,
            depends_on=[*self.keep, *self.connect],
        )


class WorkspacePaths:
    """Index two sets of paths, regardless of the number of other checkouts."""

    def __init__(self, rows, local, foreign):
        self.rows = rows
        self.local = local
        self.foreign = foreign
        self._plans = {}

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

    @cached_property
    def nearest(self):
        """Prefer a repair at the same distance. IDs keep ties stable on resume."""
        if not self.foreign:
            return {}
        return nearest_causes(
            self.children, (*sorted(self.repairable), *sorted(self.foreign))
        )

    def inherited(self, n):
        """A temporary hold may cover a separate, persistent reason to wait."""
        if n not in self.held or n in self.foreign or n in self.repairable:
            return False
        row = self.rows[n]
        return not (
            row.get("correction") or row.get("needs_review") or row.get("result_refs")
        )

    def blockers(self, n):
        """Use the request selector when opening or following a graph link."""
        return work_blockers(
            LiveParents(self.rows), self.held, [(n, n)], self.nearest
        ).get(n, ())

    @cached_property
    def repairable(self):
        """Find the joins once. Only a requested plan traces cited sources."""
        if not self.foreign or not self.local:
            return frozenset()
        eligible = set()
        for n in self.held & self.here:
            row = self.rows[n]
            if n in self.foreign or row.get("correction"):
                continue
            parents = row["value"].get("depends_on", ())
            # Descendants of a mixed join may inherit both sets of reports
            # through one parent. Disconnecting it would lose both paths.
            # An existing local citation still belongs here if its source
            # has since been withdrawn. Its own review handles that loss.
            if n in self.local or any(
                p in self.here and p not in self.held for p in parents
            ):
                eligible.add(n)
        return frozenset(eligible)

    def plan(self, n):
        """Split one old join without creating a new reference to a report."""
        if n not in self.repairable:
            return None
        if n in self._plans:
            return self._plans[n]
        row = self.rows[n]
        parents = row["value"].get("depends_on", ())
        keep = tuple(p for p in parents if p not in self.held)
        disconnect = tuple(p for p in parents if p in self.held)

        # The only path to an already cited, local report may pass through
        # the other checkout. Offer a direct edge to that same source.
        sources = (
            set(agent_results.cited(row)) - self.held if n in self.local else set()
        )
        if sources:
            edges = LiveParents(self.rows)
            sources.difference_update(dependency_order(edges, keep))
            if sources:
                sources.intersection_update(dependency_order(edges, parents))
        plan = WorkspaceRepair(
            n, row["revision"], keep, tuple(sorted(sources)), disconnect
        )
        self._plans[n] = plan
        return plan

    def repair(self, n):
        """Return the exact allowed dependency list for existing clients."""
        if plan := self.plan(n):
            return [*plan.keep, *plan.connect]
        return None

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
