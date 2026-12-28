"""Identify local edits behind an expired result without keeping its packet."""

from contextlib import closing
from dataclasses import replace
import json
import sqlite3

import agent_results
from context_selector import dependency_order
from decision_index import intent_evidence


def stamp(board, index, n, *, include_report):
    """Direct inputs only. Changes inherited from a parent belong to that parent."""
    rules = intent_evidence(
        n,
        index.intents.get(n, ()),
        board.intents,
        board.intent_text_versions,
        board.intent_releases,
    )
    # The fingerprint includes the declared edges. A retired parent can
    # disappear from the live set while the declared edges stay identical.
    absent = sorted(p for p in index.parents[n] if p not in index.parents)
    record = board.results.get(n) if include_report else None
    return agent_results.digest((index.versions[n], absent, rules, record))[:24]


def snapshot(board, index, packet, item):
    """Bind this report to node-local versions in the acceptance transaction."""
    (owner,) = packet["work"]
    group = next(g for g in packet["dependency_groups"] if owner in g)
    # A later peer in a cycle can depend on this report. Only earlier
    # peers that actually supported it belong to the comparison.
    skip = {int(name[1:]) for name in group}
    if len(skip) > 1:
        earlier = set(item.get("peers", ()))
        for n in tuple(skip):
            if (
                n != int(owner[1:])
                and n in index.result_inputs
                and agent_results.identity(board.results[n]) in earlier
            ):
                skip.remove(n)
    inputs = {
        n: stamp(board, index, n, include_report=n not in skip)
        for n in dependency_order(index.parents, [int(owner[1:])])
    }
    return dict(project=index.project_version, inputs=inputs, skip=sorted(skip))


def changes(board, index, owner, previous, stamps):
    """Only name the owner's current prerequisites, even in a joint selection."""
    # Older writers may omit the side record entirely. Incomplete records
    # must not turn an unknown cause into a project or decision edit.
    if not isinstance(previous, dict):
        return ()
    earlier = previous.get("inputs")
    skip = previous.get("skip")
    if not (
        isinstance(earlier, dict)
        and str(owner) in earlier
        and isinstance(skip, list)
        and owner in skip
        and all(type(n) is int and str(n) in earlier for n in skip)
        and isinstance(previous.get("project"), str)
        and len(previous["project"]) == len(index.project_version)
        and all(isinstance(v, str) and len(v) == 24 for v in earlier.values())
    ):
        return ()
    changed = []
    if previous["project"] != index.project_version:
        changed.append(None)
    skip = set(skip)
    for n in dependency_order(index.parents, [owner]):
        old = earlier.get(str(n))
        if not old:
            # The changed join is visible. A newly added path has no
            # previous input version for this assignment.
            continue
        key = n, n not in skip
        if key not in stamps:
            stamps[key] = stamp(board, index, n, include_report=key[1])
        if stamps[key] != old:
            changed.append(n)
    return tuple(changed)


def read(board, index, missing):
    """Read only stale, selected results, at most once per graph revision."""
    found = dict.fromkeys(missing, ())
    uri = board.db.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=0.35)) as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='result_inputs'"
        ).fetchone():
            return found
        stamps = {}
        # Resolve the latest event *before* the join. A newer acceptance
        # from an older client must never inherit a prior result's causes.
        for start in range(0, len(missing), 128):
            nodes = missing[start : start + 128]
            placeholders = ",".join(["(?)"] * len(nodes))
            rows = db.execute(
                f"""WITH selected(node) AS (VALUES {placeholders})
                    SELECT node, versions FROM selected JOIN result_inputs ON seq=(
                        SELECT MAX(seq) FROM agent_results AS r
                        WHERE cutoff=? AND workspace=? AND r.node=selected.node AND seq<=?)""",
                (*nodes, board.cutoff, board.files.workspace, board.result_version),
            ).fetchall()
            for n, raw in rows:
                try:
                    previous = json.loads(raw)
                except (TypeError, ValueError, RecursionError):
                    continue
                found[n] = changes(board, index, n, previous, stamps)
    return found


def explain(board, index, selection, cache):
    """Include a route only when current graph evidence supports it."""
    selected = [
        n for n in selection.order if selection.result_status.get(n) == "inputs_changed"
    ]
    if missing := [n for n in selected if n not in cache]:
        try:
            cache.update(read(board, index, missing))
        except sqlite3.OperationalError:
            # Diagnostics are optional. Keep the stale status and retry
            # on the next request instead of caching a temporary failure.
            pass
    found = {n: cache[n] for n in selected if cache.get(n)}
    return replace(selection, result_changes=found) if found else selection
