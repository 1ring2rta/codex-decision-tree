"""Resolve the same causal inputs for a request, a handoff and a graph write."""

from dataclasses import dataclass, field, replace
import hashlib

import agent_results
from context_pages import packed
from context_selector import (
    DecisionIndex,
    dependency_order,
    dependency_schedule,
    refresh_first,
)
from graph import LiveParents, decision_parents, fingerprint, unfinished_reviews
from questions import AnswerVersions


def rule_index(parents, intents):
    """Index quote ownership without computing reply versions for every path."""
    scoped, project = {}, []
    for ref, item in sorted(intents.items()):
        if item.get("project"):
            project.append(ref)
        for n in item.get("nodes", ()):
            if n in parents:
                scoped.setdefault(n, []).append(ref)
    return DecisionIndex(parents, {}, intents=scoped, project_intents=tuple(project))


def intent_evidence(node, refs, intents, text_versions, releases):
    # Adding and then releasing a rule can leave the same active quotes
    # as before. Only a rewind should recover those earlier answers.
    result = [(ref, text_versions.get(ref, intents[ref]["revision"])) for ref in refs]
    if releases and node in releases:
        release = releases[node]
        result.append(("released", release.ref, release.revision))
    return result


def graph_index(
    rows,
    intents,
    text_versions=None,
    *,
    releases=None,
    reviews=None,
    recoverable=None,
    results=None,
):
    """Fold effective input versions over the dependency DAG in one pass."""
    parents = decision_parents(rows)
    direct = {n: fingerprint(row) for n, row in rows.items()}
    review = frozenset(n for n, row in rows.items() if row.get("needs_review"))
    rules = rule_index(parents, intents)
    text_versions = text_versions or {}

    def digest(value):
        return hashlib.sha256(packed(value).encode()).hexdigest()[:24]

    def evidence(node, refs):
        return intent_evidence(node, refs, intents, text_versions, releases)

    # A loop has one external prerequisite set. Its members must invalidate
    # together without recursive hashing. Numeric IDs make ties deterministic.
    shared = digest(evidence(None, rules.project_intents))
    paths = {}
    result_inputs = {}
    result_bases = {}
    result_status = {}
    citations = {}
    blocked = set()
    for group in dependency_schedule(parents, sorted(parents)):
        members = set(group)
        inputs = []
        for n in sorted(group):
            row = rows[n]
            # Binding a different measurement can change the meaning of
            # the same wording. Keep old maps and navigation hashes stable.
            if refs := row.get("result_refs"):
                direct[n] = digest((direct[n], refs))
                if n not in review and not row.get("correction"):
                    citations[n] = agent_results.cited(row)
            if n in review and not row.get("result_hold"):
                if changed := row.get("review_input_change", {}).get("changed_results"):
                    citations[n] = changed
            inputs.append(
                (
                    n,
                    direct[n],
                    n in review,
                    evidence(n, rules.intents.get(n, ())),
                    [(p, paths.get(p)) for p in sorted(parents[n]) if p not in members],
                )
            )
        version = "path:" + digest((shared, inputs))
        if results:
            if any(
                n in review
                or rows[n].get("correction")
                or any(p in blocked for p in parents[n])
                for n in group
            ):
                blocked.update(group)
            else:
                base = version
                version = agent_results.fold(group, base, results, result_inputs)
                if version != base:
                    result_bases.update(dict.fromkeys(group, base))
                for n in group:
                    if n in results and n not in result_inputs:
                        result_status[n] = (
                            "withdrawn"
                            if "withdrawn" in results[n]
                            else "inputs_changed"
                        )
        for n in group:
            paths[n] = version
    sources = {}
    if review:
        sources = reviews.sources if reviews is not None else unfinished_reviews(rows)
    return replace(
        rules,
        versions=direct,
        review=review,
        path_versions=paths,
        answer_versions=AnswerVersions(paths, rows),
        review_sources=sources,
        recoverable=recoverable or {},
        result_inputs=result_inputs,
        result_bases=result_bases,
        result_status=result_status,
        result_citations=citations,
        project_version=shared,
    )


@dataclass
class PendingCitations:
    """Keep read permissions and refresh hints separate for each pending choice."""

    losses: dict[int, list[int]] = field(default_factory=dict)
    replacements: dict[tuple[int, int], str] = field(default_factory=dict)
    unavailable: set[tuple[int, int]] = field(default_factory=set)
    status: dict[int, str] = field(default_factory=dict)

    def sources(self, owners, *, accepted=False):
        """Only a recheck of an existing receipt can follow a live replacement."""
        for n in owners:
            for p in self.losses.get(n, ()):
                if (n, p) in self.unavailable and self.status[p] == "inputs_changed":
                    yield p
                elif accepted and (n, p) in self.replacements:
                    yield p

    def hints(self, parents, owners, source=None):
        """Restrict the review to lost reports still upstream of these choices."""
        if not self.unavailable:
            return {}, ()
        roots = {
            p: self.status[p]
            for n in owners
            for p in self.losses.get(n, ())
            if (source is None or p == source) and (n, p) in self.unavailable
        }
        # A withdrawal can explain the missing citation. It never requests
        # a new report, even when its own inputs are now stale.
        stale = [n for n in roots if roots[n] == "inputs_changed"]
        if not stale:
            return roots, ()
        order = tuple(dependency_order(parents, stale))
        roots.update((n, self.status[n]) for n in order if n in self.status)
        return roots, refresh_first(parents, dependency_schedule(parents, order), roots)


def lost_results(rows, choices, results, intents, versions, releases, *, pending=None):
    """Match citations to live results on strict causal predecessors.

    A choice cannot depend on a report computed from itself. Accumulate
    the cited source IDs as bits per group, before adding the group's own
    sources. Joins and feedback loops need no per-choice graph walks.
    For pending reviews, also index any current upstream replacements
    without delivering the reports or crediting them to the old choices.
    """
    parents = LiveParents(rows)
    sources = {n: rows[n]["result_refs"]["sources"] for n in choices}
    ids = sorted({int(p) for refs in sources.values() for p in refs})
    # The assignment depends only on its own inputs. Avoid hashing the
    # whole project inside a write transaction for a single early result.
    scope = {n: rows[n] for n in dependency_order(parents, ids)}
    index = graph_index(scope, intents, versions, releases=releases, results=results)
    active = {
        p: agent_results.identity(results[p]) for p in ids if p in index.result_inputs
    }
    if pending is not None:
        pending.status = index.result_status
    if not active and not (pending is not None and index.result_status):
        return {n: list(map(int, refs)) for n, refs in sources.items()}
    bits = {p: 1 << i for i, p in enumerate(ids)}
    missing = {}
    covered = {}
    for group in dependency_schedule(parents, dependency_order(parents, choices)):
        upstream = local = 0
        for n in group:
            local |= bits.get(n, 0)
            for p in parents[n]:
                upstream |= covered.get(p, 0)
        for n in group:
            covered[n] = upstream | local
            for key, version in sources.get(n, {}).items():
                p = int(key)
                current = active.get(p) if upstream & bits[p] else None
                if not current or current != version:
                    missing.setdefault(n, []).append(p)
                    if pending is not None and upstream & bits[p]:
                        if current:
                            pending.replacements[n, p] = current
                        elif p in index.result_status:
                            pending.unavailable.add((n, p))
    return missing


def cited_reports(board, source, pending, inputs):
    """Recover only original, still usable reports cited in this review."""
    if (
        not pending
        or not board.citing
        or not board.results
        or not board.files.workspace
    ):
        return ()
    rows = board.selection_rows
    workspace = board.files.workspace
    # Pending choices can still have valid evidence from another branch.
    # A pending prerequisite belongs to a different review and is status only.
    candidates = [n for n in pending if n in board.citing] + [
        n for n in inputs if n in board.citing and not rows[n].get("needs_review")
    ]
    # The revised source is already on the receipt, so the prerequisite
    # traversal omits it. Its confirmed citations can guide its children.
    if source in board.citing and not rows[source].get("needs_review"):
        candidates.append(source)
    owners = [
        n
        for n in candidates
        if not rows[n].get("correction")
        and not rows[n].get("result_hold")
        and rows[n]["result_refs"]["workspace"] == workspace
    ]
    if not owners:
        return ()
    # selection_rows already withheld invalid settled choices. Use the
    # same per-choice check as the visible records for pending citations.
    missing = board.review_losses
    return tuple(
        dict.fromkeys(
            source
            for n in owners
            for source in agent_results.cited(rows[n])
            if source not in missing.get(n, ())
        )
    )
