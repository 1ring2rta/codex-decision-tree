"""Select an explicit assignment or accept a checked result without running Codex."""

import argparse
from dataclasses import dataclass, replace
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
from uuid import UUID

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import agent_results
import result_sources
from components import read_items, reference
from context_pages import (
    choice,
    material_card,
    recent_releases,
    release_packet,
    scoped_quote,
)
from context_selector import (
    DecisionIndex,
    dependency_order,
    dependency_schedule,
    dependents,
    refresh_first,
    select_context,
    split_work,
)
from decision_index import graph_index
from graph import MAX_WORK, card_ids, label
from handoff_changes import accepted_changes, explain
from patch_paths import relative_path
from wording import clean


def names(items, limit=None):
    if (
        not isinstance(items, list)
        or limit is not None
        and not 1 <= len(items) <= limit
        or not all(
            isinstance(n, str) and re.fullmatch(r"[a-zA-Z0-9_.-]{1,96}", n)
            for n in items
        )
        or len(set(items)) != len(items)
    ):
        raise ValueError("Expected distinct node IDs")
    return tuple(items)


def hold(item):
    if not isinstance(item, dict) or set(item) != {"status", "reason", "source"}:
        raise ValueError("A hold needs status, reason and source")
    if item["status"] not in ("paused", "waiting", "needs_review"):
        raise ValueError("Unknown hold status")
    return {key: clean(item[key], 512) for key in ("status", "reason", "source")}


def partition(parents, work, holds):
    if not isinstance(holds, dict) or holds.keys() - parents.keys():
        raise ValueError("Unknown hold owner")
    reasons = {node: hold(item) for node, item in holds.items()}
    ready, causes = split_work(parents, work, reasons)
    blocked = [
        {"id": root, "by": [dict(id=n, **reasons[n]) for n in path]}
        for root, path in causes.items()
    ]
    return ready, blocked


@dataclass(frozen=True, slots=True)
class Refresh:
    """An explicit request from the operator, never taken from worker JSON."""

    node: str
    # A recheck binds the exact accepted packet before any file access.
    # The accepted node will no longer be first in the refresh order.
    accepted: bool = False

    def __post_init__(self):
        names([self.node], 1)

    def reachable(self, parents, ready, extra=()):
        """Only an active work path or a pending citation can reach a report."""
        return self.node in dependency_order(parents, (*ready, *extra))


def review_sources(board, blocked, declared, *, accepted=False):
    """Trace only citations that are still strictly upstream of a local review.

    An explicit hold on a work path takes precedence over a lost citation.
    Pending choices, navigation links and unrelated inputs cannot lend scope.
    """
    if not blocked or not board.citing or not board.results:
        return ()
    owners = set()
    for entry in blocked:
        causes = [item["id"] for item in entry["by"]]
        if any(name in declared for name in causes):
            continue
        ids = [int(name[1:]) for name in causes]
        if any(
            board.selection_rows[n].get("result_hold")
            or board.selection_rows[n].get("correction")
            for n in ids
        ):
            continue
        owners.update(ids)
    if not owners or owners.isdisjoint(board.citing):
        return ()
    sources = board.pending_citations.sources(sorted(owners), accepted=accepted)
    return tuple(dict.fromkeys(sources))


def project_path(path):
    """A hint is data, never an instruction to resolve or open a path."""
    if (
        not isinstance(path, str)
        or relative_path(Path.cwd(), path) != path
        or "\\" in path
        or re.match(r"^[A-Za-z]:", path)
        or path.startswith("~")
    ):
        raise ValueError("Expected a relative project path")
    return path


def paths(values):
    if not isinstance(values, list) or not values:
        raise ValueError("Expected a nonempty list of paths")
    result = [project_path(p) for p in values]
    if len(set(result)) != len(result):
        raise ValueError("Duplicate path")
    return result


def digest(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError("Expected a lowercase SHA-256 digest")
    return value


def read_input(item):
    if not isinstance(item, dict) or set(item) - {
        "path",
        "allowed_read_members",
        "sha256",
        "member_sha256",
        "fields",
    }:
        raise ValueError("Invalid input description")
    result = dict(path=project_path(item.get("path")))
    if "allowed_read_members" in item:
        result["allowed_read_members"] = sorted(paths(item["allowed_read_members"]))
    if "sha256" in item:
        result["sha256"] = digest(item["sha256"])
    if "member_sha256" in item:
        hashes = item["member_sha256"]
        if (
            not isinstance(hashes, dict)
            or not hashes
            or hashes.keys() - set(result.get("allowed_read_members", ()))
        ):
            raise ValueError("Only selected members can have digests")
        result["member_sha256"] = {
            name: digest(value) for name, value in hashes.items()
        }
    if "fields" in item:
        fields = item["fields"]
        if not isinstance(fields, dict) or not fields:
            raise ValueError("Expected named input fields")
        result["fields"] = {key: clean(fields[key], 512) for key in names(list(fields))}
    return result


def add_access(packet, access, parents, scope):
    """Copy read scopes from prerequisites. A write target belongs to its tip."""
    if not isinstance(access, dict) or access.keys() - parents.keys():
        raise ValueError("Unknown access owner")
    reads = {}
    for name in scope:
        if name not in access:
            continue
        fields = access[name]
        if not isinstance(fields, dict) or set(fields) - {
            "citation_only",
            "allowed_read",
            "write_under",
        }:
            raise ValueError("Invalid access fields")
        chosen = {}
        if "citation_only" in fields:
            cites = fields["citation_only"]
            if not isinstance(cites, list):
                raise ValueError("Expected a list of citations")
            chosen["citation_only"] = [clean(c, 512) for c in cites]
        if "allowed_read" in fields:
            files = fields["allowed_read"]
            if not isinstance(files, list):
                raise ValueError("Expected a list of read inputs")
            chosen["allowed_read"] = []
            for raw in files:
                item = read_input(raw)
                if reads.setdefault(item["path"], item) != item:
                    raise ValueError("Conflicting read scopes for the same input")
                chosen["allowed_read"].append(item)
        if name in packet["work"] and "write_under" in fields:
            chosen["write_under"] = paths(fields["write_under"])
        if chosen:
            packet.setdefault("access", {})[name] = chosen


def thread_plan(
    home,
    plan,
    *,
    change=None,
    issued=None,
    plan_file=None,
    with_result=False,
    refresh=None,
):
    """Read a graph, or compare and write one result in the same transaction."""
    if set(plan) - {"thread", "work", "holds", "access", "workspace"} or not isinstance(
        plan["thread"], str
    ):
        raise ValueError("Expected a thread UUID, work and optional holds or access")
    thread = str(UUID(plan["thread"]))
    work = names(plan.get("work"), MAX_WORK)
    card_ids("+".join(work), MAX_WORK)
    if refresh and card_ids(refresh.node, 1)[0] < 0:
        raise ValueError("Only a decision can receive a refreshed report")
    target = (refresh.node,) if refresh else work
    path = home / "decisions" / thread

    def enabled():
        return (path / "enabled").is_file() and not (path / "stock").exists()

    if not enabled() or not (path / "board.sqlite3").is_file():
        raise ValueError("No enabled graph for this thread")
    # Standalone plans work without a Codex board or a running session.
    from board import Board

    board = Board(home, thread, read_only="" if change else "Handoff", cwd=Path.cwd())
    holds, access = plan.get("holds", {}), plan.get("access", {})
    if not isinstance(holds, dict) or not isinstance(access, dict):
        raise ValueError("Expected holds and access indexed by card")
    if change:
        # A C-card may contain a private note or quote another path. Never
        # promote a result based on that narrower selection to its decision.
        (n,) = card_ids(target[0], MAX_WORK)
        if n < 0:
            raise ValueError("Only a decision assignment can receive a result")
        previous, text, source = change
        with board.write() as db:
            if not enabled():
                raise ValueError("No enabled graph for this thread")
            items = (
                read_items(board)
                if any(s.startswith("C") for s in (*work, *holds, *access))
                else {}
            )
            index = saved_index(board)
            current = saved(
                board,
                items,
                work,
                holds,
                access,
                index=index,
                issued=previous,
                refresh=refresh,
            )
            if packet := current["handoff"]:
                packet["workspace"] = workspace(plan) or board.files.workspace
            require_match(previous, current)
            basis = index.result_bases.get(n, index.path_versions[n])
            prior = board.results.get(n)
            if prior and "withdrawn" in prior:
                prior = None
            item = updated_result(previous, source, text, basis, prior)
            opened = {}
            if item != prior:
                versions = (
                    result_sources.snapshot(board, index, packet, item)
                    if item
                    else None
                )
                agent_results.append(
                    db, board.cutoff, board.files.workspace, n, item, versions
                )
                if board.citing:
                    opened = board.review_results(db, board.rows.copy(), changed=n)
            # The write lock may have taken time to acquire. Roll back and
            # reselect outside the transaction if the owner edited the plan.
            if plan_file and not plan_file.current():
                raise PlanChanged
        receipt = dict(status="attached" if item else "detached", work=list(target))
        if item and item == prior:
            receipt["retained_packet_sha256"] = prior["packet_sha256"]
        if opened:
            # Keep the receipt local and bounded. The full review stays on
            # the graph, including any work outside the worker's selection.
            receipt["opened_reviews"] = [label(n) for n in list(opened)[:MAX_WORK]]
            if len(opened) > MAX_WORK:
                receipt["omitted_review_count"] = len(opened) - MAX_WORK
        return receipt
    material = any(s.startswith("C") for s in (*work, *holds, *access))
    # A concurrent return on any branch changes SQLite's data_version.
    # A check has an earlier receipt to compare against, so it can reread
    # before opening files. An export has no such reference. In that case
    # an intervening edit requires an explicit new selection.
    for _ in range(3 if issued is not None else 1):
        version = board.read_version
        items = read_items(board) if material else {}
        result = saved(
            board, items, work, holds, access, issued=issued, refresh=refresh
        )
        if result["handoff"]:
            result["handoff"]["workspace"] = workspace(plan) or board.files.workspace
        board.refresh()
        if not enabled():
            break
        if board.read_version == version:
            if with_result:
                # A stale result is hidden from the handoff. Use only its
                # local receipt from this same consistent board snapshot.
                (owner,) = card_ids(target[0], MAX_WORK)
                return result, board.results.get(owner) if result["handoff"] else None
            return result
    raise ValueError("Graph changed during handoff. Read it again.")


def saved_index(board):
    return graph_index(
        board.selection_rows,
        board.intents,
        board.intent_text_versions,
        releases=board.intent_releases,
        reviews=board.reviews,
        results=board.results,
    )


def issued_order(index, issued):
    """Replay only permutations of current inputs for one returning worker.

    A join's edge order also determines the order of choices, quotes, reports
    and patch hints. Rebuild those lists from the live graph so an independent
    change to any of them still fails the ordinary packet comparison.
    """
    choices = issued.get("choices")
    if not isinstance(choices, list):
        return index
    requested = {
        item["id"]: item["depends_on"]
        for item in choices
        if isinstance(item, dict)
        and isinstance(item.get("id"), str)
        and isinstance(item.get("depends_on"), list)
        and len(item["depends_on"]) > 1
    }
    if not requested:
        return index
    changed = {}
    for n, parents in index.parents.items():
        if len(parents) < 2 or not (order := requested.get(label(n))):
            continue
        live = {label(p): p for p in parents if p in index.parents}
        if (
            len(order) == len(live)
            and order != list(live)
            and all(isinstance(ref, str) for ref in order)
            and set(order) == live.keys()
        ):
            changed[n] = tuple(live[ref] for ref in order)
    if not changed:
        return index
    return replace(index, parents={**index.parents, **changed})


def saved(board, items, work, holds, access, *, index=None, issued=None, refresh=None):
    index = index or saved_index(board)
    parents = {
        label(n): tuple(
            label(p) for p in deps if not board.rows.get(p, {}).get("retired")
        )
        for n, deps in index.parents.items()
    }
    for n, item in items.items():
        if item["root"] in index.parents:
            parents[label(n)] = (label(item["parent"]),)
    declared = holds
    holds = dict(holds)
    rows = board.selection_rows
    for n in index.parents:
        row = rows[n]
        if row.get("needs_review") or row.get("correction"):
            # Every inherited hold reaches its original cause through
            # parents. Explicit pauses in holds and local reviews remain.
            if row.get(
                "result_hold"
            ) == "other_workspace" and board.workspace_paths.inherited(n):
                continue
            name = label(n)
            source = label(index.review_sources.get(n, n))
            holds.setdefault(
                name,
                dict(
                    status="needs_review",
                    reason=(
                        "Mixed working directories. Preview Repair dependencies on this card."
                        if row.get("workspace_repair")
                        else {
                            "other_workspace": "Cited result belongs to another working directory",
                            "result_changed": "Cited result changed. Reopen this thread to review it.",
                        }.get(row.get("result_hold"), "Open decision review")
                    ),
                    source=(
                        f"{name} revision {row['revision']}"
                        if row.get("result_hold")
                        else f"{source} · {name} revision {row['revision']}"
                    ),
                ),
            )
    ready, blocked = partition(parents, work, holds)
    accepted = refresh is not None and refresh.accepted
    sources = (
        review_sources(board, blocked, declared, accepted=accepted)
        if index.result_status or accepted
        else ()
    )
    extra = ()
    if refresh:
        if not refresh.reachable(parents, ready, map(label, sources)):
            return dict(handoff=None, blocked=[])
        ready, blocked = partition(parents, (refresh.node,), holds)
    elif sources:
        # The full plan can be blocked. Never render the held decision or
        # its other inputs just to recover a report ID.
        order = dependency_order(index.parents, sources)
        groups = dependency_schedule(index.parents, order)
        extra = refresh_first(index.parents, groups, index.result_status)
    if not ready:
        return plan_summary(None, blocked, map(label, extra))
    roots = card_ids("+".join(ready), MAX_WORK)
    material = {n: reference(item) for n, item in items.items()}
    view = index
    if issued is not None and issued.get("thread") == board.thread:
        view = issued_order(index, issued)
    selected = select_context(view, roots, material=material)
    if refresh and not refresh.accepted and roots[0] not in selected.refresh_first:
        return dict(handoff=None, blocked=[])
    scope = set(selected.order)
    packet = dict(
        thread=board.thread,
        work=list(ready),
        path_versions={label(n): index.path_versions[n] for n in selected.order},
        choices=[
            choice(
                n,
                board.rows[n],
                board.rows,
                result_status=selected.result_status.get(n),
            )
            for n in selected.order
        ],
        dependency_groups=[list(map(label, group)) for group in selected.groups],
    )
    if view is not index:
        for n, item in zip(selected.order, packet["choices"]):
            if view.parents[n] != index.parents[n]:
                item["depends_on"] = list(map(label, view.parents[n]))
    if selected.results:
        packet["agent_results"] = [
            agent_results.public_result(label(n), board.results[n])
            for n in selected.results
        ]
    for ref in selected.intents:
        item = scoped_quote(board.intents[ref], scope)
        rule = dict(id=f"I{ref:02}", revision=item["revision"], quote=item["quote"])
        if item.get("project"):
            rule["project"] = True
        else:
            rule["nodes"] = list(map(label, item["nodes"]))
        packet.setdefault("user_intent", []).append(rule)
    packet.update(release_packet(recent_releases(board.release_notices, scope)))
    allowed = scope.union(selected.material)
    # A follow-up to an out-of-scope question can quote its combined answer.
    # Its path hints and input descriptions must stay local as well.
    references = {
        n: (items[n]["parent"], *items[n]["also"], *material[n].sources)
        for n in selected.material
    }
    missing = [n for n, refs in references.items() if not allowed.issuperset(refs)]
    hidden = (
        set(dependency_order(dependents(references), missing)) if missing else set()
    )
    for n in selected.material:
        item = items[n]
        # A discussion can depend on a second path whose text is outside
        # this assignment. A partial answer cannot stand for the whole one.
        if n in hidden:
            card = dict(id=label(n), reply_status="outside_selection")
        else:
            card = material_card(n, item, n in selected.outdated)
            if card.get("reply_status") == "unverified":
                card.pop("reply", None)
        packet.setdefault("material", []).append(card)
    visible = (*selected.order, *(n for n in selected.material if n not in hidden))
    for path, owners in board.files.groups(visible, ()):
        packet.setdefault("past_patches", []).append(
            dict(path=path, nodes=list(owners))
        )
    add_access(packet, access, parents, map(label, visible))
    return plan_summary(packet, blocked, map(label, (*selected.refresh_first, *extra)))


def plan_summary(packet, blocked, first):
    """Keep suggestions outside the exact packet issued to a worker."""
    result = dict(handoff=packet, blocked=blocked)
    if hints := list(dict.fromkeys(first)):
        result["refresh_first"] = hints
    return result


def workspace(plan):
    if "workspace" in plan:
        return names([plan["workspace"]], 1)[0]


def project(plan, *, bases=None, refresh=None):
    """Select standalone project inputs. Copy only fields with defined meaning."""
    if not isinstance(plan, dict) or set(plan) - {
        "nodes",
        "work",
        "holds",
        "access",
        "workspace",
        "results",
        "withdrawn_results",
    }:
        raise ValueError(
            "Expected a project with nodes, work and optional holds or access"
        )
    work = names(plan.get("work"), MAX_WORK)
    nodes = plan.get("nodes")
    if not isinstance(nodes, dict):
        raise ValueError("Expected nodes indexed by ID")
    parents = {}
    for name in names(list(nodes)):
        row = nodes[name]
        if not isinstance(row, dict) or set(row) - {
            "kind",
            "text",
            "depends_on",
            "source",
            "files",
            "links",
        }:
            raise ValueError("Invalid node fields")
        parents[name] = names(row.get("depends_on", []))
    ready, blocked = partition(parents, work, plan.get("holds", {}))
    if refresh:
        if not refresh.reachable(parents, ready):
            return dict(handoff=None, blocked=[])
        ready, blocked = (refresh.node,), []
    selection = select_context(DecisionIndex(parents, {}), ready)
    chosen = {}
    for n in selection.order:
        row = nodes[n]
        entry = dict(
            kind=clean(row.get("kind", "decision"), 48),
            text=clean(row.get("text"), 3200),
        )
        if parents[n]:
            entry["depends_on"] = list(parents[n])
        if "source" in row:
            entry["source"] = clean(row["source"], 512)
        if "files" in row:
            entry["files"] = paths(row["files"])
        chosen[n] = entry
    packet = dict(
        work=list(ready),
        nodes=chosen,
        dependency_groups=list(map(list, selection.groups)),
    )
    if name := workspace(plan):
        packet["workspace"] = name
    add_access(packet, plan.get("access", {}), parents, chosen)
    first = ()
    if "results" in plan or "withdrawn_results" in plan or bases is not None:
        project_results(plan, packet, parents, bases)
        status = {
            n: row["result_status"]
            for n, row in chosen.items()
            if "result_status" in row
        }
        first = refresh_first(parents, selection.groups, status)
    if refresh and not refresh.accepted and refresh.node not in first:
        return dict(handoff=None, blocked=[])
    return plan_summary(packet if ready else None, blocked, first)


def project_results(plan, packet, parents, bases):
    """Fold selected declarations once, independent of other ready endpoints."""
    results = plan.get("results", {})
    if not isinstance(results, dict) or results.keys() - parents.keys():
        raise ValueError("Expected results indexed by node")
    withdrawn = plan.get("withdrawn_results", {})
    if (
        not isinstance(withdrawn, dict)
        or withdrawn.keys() - parents.keys()
        or withdrawn.keys() & results.keys()
    ):
        raise ValueError("Expected withdrawals indexed by node without active results")
    versions, live = {}, {}
    for group in packet["dependency_groups"]:
        members = set(group)
        inputs = []
        for n in sorted(group):
            access = dict(packet.get("access", {}).get(n, {}))
            access.pop("write_under", None)
            inputs.append(
                (
                    n,
                    packet["nodes"][n],
                    access,
                    [(p, versions[p]) for p in parents[n] if p not in members],
                )
            )
        base = agent_results.digest((packet.get("workspace"), inputs))
        recorded = {}
        for n in group:
            if n in withdrawn:
                recorded[n] = {"withdrawn": digest(withdrawn[n])}
            item = results.get(n)
            if n not in results and bases is None:
                continue
            # A destination belongs only to its own assignment, including
            # when its result is later used as a prerequisite.
            destination = plan.get("access", {}).get(n, {}).get("write_under")
            basis = agent_results.digest((base, destination))
            if bases is not None:
                bases[n] = basis
            if n in results:
                if not isinstance(item, dict) or set(item) - {"peers"} != {
                    "text",
                    "basis",
                    "packet_sha256",
                }:
                    raise ValueError("Invalid agent result")
                if "peers" in item:
                    for peer in names(item["peers"]):
                        digest(peer)
                if clean(item["text"], 600) != item["text"]:
                    raise ValueError("Invalid result text")
                digest(item["packet_sha256"])
                if digest(item["basis"]) == basis:
                    recorded[n] = dict(item, basis=base)
                else:
                    recorded[n] = {"unavailable": agent_results.identity(item)}
        version = agent_results.fold(group, base, recorded, live)
        versions.update(dict.fromkeys(group, version))
        # Expose only withdrawals on this path. The receipt distinguishes
        # later withdrawals of identical text from all earlier assignments.
        for n in group:
            if n in withdrawn:
                packet["nodes"][n]["result_status"] = "withdrawn"
                packet.setdefault("withdrawn_results", {})[n] = withdrawn[n]
            elif n in results and n not in live:
                packet["nodes"][n].update(
                    result_status="inputs_changed", result_version=version
                )
    if live:
        packet["agent_results"] = [
            agent_results.public_result(n, results[n])
            for n in packet["nodes"]
            if n in live
        ]


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate key in handoff input")
    return result


def decode_json(raw):
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    return value


def load_json(target, *, receipt=False):
    raw = sys.stdin.buffer.read() if target == "-" else Path(target).read_bytes()
    value = decode_json(raw)
    return (value, sha256(raw).hexdigest()) if receipt else value


class PlanChanged(Exception):
    """Retry a local commit after its plan was replaced."""


class PlanFile:
    """Read a regular plan on demand. Never reopen an input stream."""

    def __init__(self, path):
        self.path = Path(path)
        self.version = None

    def current(self):
        from verify_inputs import identity

        return self.version is not None and identity(self.path.stat()) == self.version

    def __call__(self):
        from verify_inputs import identity

        if self.current():
            return self.plan
        # A pipe substituted during verification must not stall a commit.
        with os.fdopen(os.open(self.path, os.O_RDONLY | os.O_NONBLOCK), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("Expected a regular plan file")
            raw = stream.read()
        if identity(self.path.stat()) != identity(info):
            raise ValueError("Plan changed while reading. Check the assignment again.")
        self.plan = decode_json(raw)
        self.version = identity(info)
        return self.plan


def packet_digest(packet, source):
    """Use the exact bytes from the CLI, or its serialization for local callers."""
    if source is not None:
        return digest(source)
    raw = json.dumps(packet, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    return sha256(raw.encode()).hexdigest()


def select(plan, endpoint=None, *, issued=None, refresh=None):
    work = names(plan.get("work"), MAX_WORK)
    if endpoint is not None:
        if refresh:
            raise ValueError("Choose either --for or --refresh")
        if endpoint not in work:
            raise ValueError("Expected one of the listed work endpoints")
        plan = dict(plan, work=[endpoint])
    return read_plan(plan, issued, refresh=refresh)


def read_plan(plan, issued, *, with_result=False, refresh=None):
    if "thread" in plan:
        home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        return thread_plan(
            home.expanduser(),
            plan,
            issued=issued,
            with_result=with_result,
            refresh=refresh,
        )
    result = project(plan, refresh=refresh)
    if with_result:
        (owner,) = (refresh.node,) if refresh else plan["work"]
        return result, plan.get("results", {}).get(owner) if result["handoff"] else None
    return result


def comparable(packet):
    """Ignore UI edits and changes in ownership outside the selected path."""
    if "thread" not in packet:
        return packet
    result = packet.copy()
    for field in ("choices", "user_intent"):
        if field not in result:
            continue
        if not isinstance(result[field], list) or not all(
            isinstance(row, dict) for row in result[field]
        ):
            raise ValueError("Expected a saved endpoint packet")
        # Accepting wording adds context for a reader, without changing
        # the task or invalidating assignments from an earlier adapter.
        ignored = ("revision", "key")
        if field == "choices":
            ignored += ("aligned", "edit", "edit_source")
        result[field] = [
            {key: value for key, value in row.items() if key not in ignored}
            for row in result[field]
        ]
    return result


def packet_work(previous):
    work = names(previous.get("work"), 1)
    if "dependency_groups" not in previous or not (
        "nodes" in previous or "choices" in previous
    ):
        raise ValueError("Expected the packet printed by --for or --refresh")
    return work


def requested(plan, node, refresh):
    """The worker cannot expand the plan by naming a different endpoint."""
    return (
        node == refresh.node if refresh else node in names(plan.get("work"), MAX_WORK)
    )


def inspect_assignment(plan, previous, verify_inputs, *, refresh=None):
    """Read files only through a matching, currently selected plan."""
    work = packet_work(previous)
    if not requested(plan, work[0], refresh):
        return dict(status="unavailable", work=list(work))
    current = select(
        plan, None if refresh else work[0], issued=previous, refresh=refresh
    )
    result = compare(previous, current)
    if verify_inputs and result["status"] == "current":
        from verify_inputs import verify

        checks = verify(current["handoff"])
        result["inputs"] = checks
        if not checks or any(item["status"] != "verified" for item in checks):
            result["status"] = "unverified"
    return result


def check(plan, previous, *, verify_inputs=False, reload_plan=None, refresh=None):
    result = inspect_assignment(plan, previous, verify_inputs, refresh=refresh)
    if "inputs" in result and (reload_plan or "thread" in plan):
        # Do not return a file receipt for a task that was paused or
        # reassigned during a long read. The second comparison reads no files.
        latest = reload_plan() if reload_plan else plan
        checked = inspect_assignment(latest, previous, False, refresh=refresh)
        if checked["status"] != "current":
            return checked
    return result


def compare(previous, current):
    work = previous["work"]
    if current["blocked"]:
        return dict(status="blocked", work=list(work), by=current["blocked"][0]["by"])
    if current["handoff"] is None:
        return dict(status="unavailable", work=list(work))
    before, after = comparable(previous), comparable(current["handoff"])
    changes = []
    for field in before.keys() | after.keys():
        left, right = before.get(field), after.get(field)
        if (
            field in before
            and field in after
            and left == right
            and (agent_results.digest(left) == agent_results.digest(right))
        ):
            continue
        changes.append(field)
    if changes:
        return explain(before, after, changes, MAX_WORK)
    return dict(status="current", work=list(work))


def preview_hint(comparison):
    """Keep the action within the last screen even on a very long path."""
    address = comparison["preview_at"]
    parts = [comparison["work"][0]]
    labels = {
        "user_intent": "User rules",
        "released_intent": "Released rules",
        "earlier_releases": "Released rules",
        "agent_results": "Reports",
        "withdrawn_results": "Withdrawals",
        "choices": "Decisions",
        "access": "Access",
        "material": "Notes and replies",
    }
    for change in comparison["changes"]:
        name = labels.get(change["field"])
        if name and change.get("project"):
            parts.append(name + " across the project")
        elif name and (owners := change.get("owners")):
            suffix = f" +{len(owners) - 3}" if len(owners) > 3 else ""
            parts.append(name + " " + ", ".join(owners[:3]) + suffix)
    parts.append("Preview current inputs")
    command = "codex-decision-tree"
    if Path.cwd() == Path(__file__).resolve().parents[1]:
        command = "bin/" + command
    return " · ".join(parts) + f"\n  {command} --at {address}"


class AssignmentChanged(ValueError):
    def __init__(self, comparison):
        self.comparison = comparison
        message = (
            f"Assignment {comparison['status']}. Run --check before accepting a result."
        )
        if "preview_at" in comparison:
            message += "\n" + preview_hint(comparison)
        super().__init__(message)


def require_match(previous, current):
    comparison = compare(previous, current)
    if comparison["status"] != "current":
        raise AssignmentChanged(comparison)


def updated_result(previous, source, text, basis, prior):
    if text is None:
        if not prior:
            raise ValueError("No result to detach")
        return None
    peers = agent_results.peers(previous, prior)
    # A saved graph can be used with different external plans. The graph
    # version alone cannot tell whether an identical line came from a
    # different file. Standalone plans already include access in the basis.
    scope = (
        agent_results.digest((previous["workspace"], previous.get("access")))
        if "thread" in previous
        else None
    )
    if (
        prior
        and prior["basis"] == basis
        and prior["text"] == text
        and prior.get("scope") == scope
        and prior.get("peers", []) == peers
    ):
        return prior
    item = dict(text=text, basis=basis, packet_sha256=source)
    if scope is not None:
        item["scope"] = scope
    if peers:
        item["peers"] = peers
    return item


def change_result(
    plan,
    previous,
    text,
    *,
    source=None,
    verify_inputs=False,
    reload_plan=None,
    refresh=None,
):
    """Attach one reviewed line or withdraw it using a fresh assignment packet."""
    (node,) = names(previous.get("work"), 1)
    if not requested(plan, node, refresh):
        raise ValueError("Assignment unavailable")
    if refresh and refresh.accepted != (text is None):
        raise ValueError(
            "Use --refresh to attach a new result or recheck its exact packet"
        )
    if text is not None:
        text = clean(text, 600)
    if verify_inputs:
        # Never take a SQLite writer lock while streaming project files.
        # Recheck the same packet under the lock before committing.
        receipt = inspect_assignment(plan, previous, True, refresh=refresh)
        if receipt["status"] == "changed":
            raise AssignmentChanged(receipt)
        if receipt["status"] != "current":
            raise ValueError(
                f"Assignment {receipt['status']}. Inspect --check with --verify-inputs."
            )
    source = packet_digest(previous, source)
    plan_file = reload_plan if isinstance(reload_plan, PlanFile) else None
    for _ in range(3):
        if reload_plan:
            plan = reload_plan()
            if not requested(plan, node, refresh):
                raise AssignmentChanged(dict(status="unavailable", work=[node]))
        try:
            return commit_result(
                plan, node, previous, text, source, plan_file, refresh=refresh
            )
        except PlanChanged:
            continue
    raise ValueError("Plan changed during handoff. Check the assignment again.")


def commit_result(plan, node, previous, text, source, plan_file, *, refresh=None):
    target = plan if refresh else dict(plan, work=[node])
    if "thread" in plan:
        home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        return thread_plan(
            home.expanduser(),
            target,
            change=(previous, text, source),
            plan_file=plan_file,
            refresh=refresh,
        )
    bases = {}
    require_match(previous, project(target, bases=bases, refresh=refresh))
    results = dict(plan.get("results", {}))
    withdrawn = dict(plan.get("withdrawn_results", {}))
    item = updated_result(previous, source, text, bases[node], results.get(node))
    if item:
        results[node] = item
        withdrawn.pop(node, None)
    else:
        del results[node]
        withdrawn[node] = source
    updated = dict(plan)
    for key, entries in (("results", results), ("withdrawn_results", withdrawn)):
        if entries:
            updated[key] = entries
        else:
            updated.pop(key, None)
    if plan_file and not plan_file.current():
        raise PlanChanged
    return updated


def supplied_results(sent, current):
    """Name matching summaries on the original assignment, without new reads.

    A replacement can include its own older answer. A peer in a feedback
    loop can disappear or be reissued after this worker was sent its task.
    Neither is evidence for this check. Take all output from the live view.
    """
    (owner,) = current["work"]
    earlier = {
        item["node"]: item
        for item in sent.get("agent_results", ())
        if item["node"] != owner
    }
    return [
        dict(node=item["node"], packet_sha256=item["packet_sha256"])
        for item in current.get("agent_results", ())
        if earlier.get(item["node"]) == item
    ]


def inactive_result(sent, source, packet, record):
    """A withdrawn or superseded result cannot authorize a new comparison."""
    (node,) = packet["work"]
    receipt = dict(status="unavailable", work=[node], reason="no_current_result")
    if any(sent.get(k) != packet.get(k) for k in ("thread", "workspace")):
        return receipt
    if (record and "withdrawn" in record) or node in packet.get(
        "withdrawn_results", {}
    ):
        return dict(receipt, reason="withdrawn")
    if not record:
        return receipt
    if record["packet_sha256"] != packet_digest(sent, source):
        return dict(receipt, reason="different_assignment")
    receipt["reason"] = "inputs_changed"
    try:
        changes = accepted_changes(
            comparable(sent), comparable(packet), record, MAX_WORK
        )
    except (KeyError, TypeError, AttributeError, ValueError):
        # A malformed historical packet cannot establish a source.
        return receipt
    return dict(changes, **receipt)


def interrupted_recheck(comparison):
    # The final comparison uses the post-acceptance packet. It can now
    # belong to a different assignment. Never route an old receipt to it.
    if comparison["status"] == "changed":
        return dict(
            status="changed", work=comparison["work"], reason="changed_during_check"
        )
    return comparison


def recheck(
    plan, sent, *, source=None, withdraw_changed=False, reload_plan=None, refresh=None
):
    """Check a result against its original receipt, using only current read scopes.

    Accepting a result itself changes the assignment. Bind the exact outgoing
    packet to the live result first. Use the *post*-acceptance selection for
    the final comparison, including concurrent replacements and reviews.
    """
    from verify_inputs import verify

    (node,) = packet_work(sent)
    work = [node]
    if not requested(plan, node, refresh):
        return dict(status="unavailable", work=work)
    if refresh:
        refresh = replace(refresh, accepted=True)
    current, record = read_plan(
        plan if refresh else dict(plan, work=work),
        sent,
        with_result=True,
        refresh=refresh,
    )
    if current["blocked"]:
        return dict(status="blocked", work=work, by=current["blocked"][0]["by"])
    packet = current["handoff"]
    if packet is None:
        return dict(status="unavailable", work=work)
    accepted = next(
        (r for r in packet.get("agent_results", ()) if r["node"] == node), None
    )
    if not accepted:
        return inactive_result(sent, source, packet, record)
    if accepted["packet_sha256"] != packet_digest(sent, source):
        return dict(status="changed", work=work, reason="different_assignment")
    # In saved threads an external plan can change allowed reads, destinations
    # or the workspace name without changing the local graph version.
    for field in ("thread", "workspace"):
        if packet.get(field) != sent.get(field):
            return dict(status="changed", work=work, reason=field)
    if packet.get("access") != sent.get("access"):
        return dict(explain(sent, packet, ["access"], MAX_WORK), reason="access")

    inputs = verify(packet, confirm_mismatch=True)
    states = {item["status"] for item in inputs}
    if states == {"verified"}:
        status = "current"
    elif states and states <= {"verified", "file_changed", "member_changed"}:
        status = "mismatch"
    else:
        status = "unverified"

    # A plan supplied on stdin is a snapshot. A regular plan file may have
    # changed during the read. Reuse unrelated updates in the returned plan.
    receipt = dict(
        status=status, work=work, packet_sha256=accepted["packet_sha256"], inputs=inputs
    )
    if not inputs:
        receipt["reason"] = "no_selected_files"
    if supplied := supplied_results(sent, packet):
        receipt["supplied_results"] = supplied
    if status == "mismatch" and withdraw_changed:
        try:
            # The normal withdrawal compares the live packet under the
            # board write lock and opens cited decisions in one transaction.
            result = change_result(
                plan, packet, None, reload_plan=reload_plan, refresh=refresh
            )
        except AssignmentChanged as exc:
            return interrupted_recheck(exc.comparison)
        if "thread" in plan:
            receipt.update(result)
        else:
            receipt["plan"] = result
        receipt["status"] = "withdrawn"
    else:
        comparison = check(
            reload_plan() if reload_plan else plan, packet, refresh=refresh
        )
        if comparison["status"] != "current":
            return interrupted_recheck(comparison)
    return receipt


def read_summary(path):
    if path == "-":
        if sys.stdin.isatty():
            raise ValueError("Pipe one reviewed line or specify --result FILE")
        data = sys.stdin.read(603)
    else:
        with Path(path).open(encoding="utf-8") as stream:
            data = stream.read(603)
    return data.removesuffix("\n")


def main():
    parser = argparse.ArgumentParser(
        prog="codex-decision-tree --handoff",
        allow_abbrev=False,
        description="Inspect local work and holds. File declarations grant no permissions. No messages are sent.",
    )
    parser.add_argument(
        "target", help="THREAD/D01+D02, project JSON file or - for stdin"
    )
    mode = parser.add_mutually_exclusive_group()
    parser.add_argument(
        "--refresh",
        type=Refresh,
        metavar="ID",
        help="Issue one refresh_first report from this plan. Repeat --refresh ID with --check, --attach or --recheck. Keeps work and holds in place.",
    )
    mode.add_argument(
        "--for",
        dest="endpoint",
        metavar="ID",
        help="Only the packet for one explicitly listed work endpoint. Fail if held.",
    )
    mode.add_argument(
        "--check",
        metavar="PACKET",
        help="Compare an assignment with current inputs. On a changed path, inspect the owners and open preview_at with --at. Exit 1 if review is needed.",
    )
    mode.add_argument(
        "--recheck",
        metavar="PACKET",
        help="Recheck an accepted result with its original packet. Locate changed inputs before reading files. Matching supplied_results need separate checks.",
    )
    parser.add_argument(
        "--withdraw-changed",
        action="store_true",
        help="With --recheck, withdraw that result only on a confirmed mismatch. Standalone receipts include the updated plan.",
    )
    mode.add_argument(
        "--attach",
        metavar="PACKET",
        help="Check an assignment and attach a reviewed result. Writes the saved thread or prints an updated standalone plan.",
    )
    mode.add_argument(
        "--detach",
        metavar="PACKET",
        help="Withdraw a result using a current --for packet.",
    )
    parser.add_argument(
        "--result",
        metavar="FILE",
        help="One UTF-8 line, up to 600 characters, for --attach. Default: stdin.",
    )
    parser.add_argument(
        "--verify-inputs",
        action="store_true",
        help="With --check or --attach, read and verify the selected allowed_read files and named ZIP members in the current directory.",
    )
    args = parser.parse_args()
    try:
        if args.refresh and (args.endpoint is not None or args.detach is not None):
            raise ValueError(
                "Use --refresh alone or with --check, --attach or --recheck"
            )
        if args.result is not None and args.attach is None:
            raise ValueError("Use --result with --attach")
        if args.verify_inputs and args.attach is None and args.check is None:
            raise ValueError("Use --verify-inputs with --check or --attach")
        source = (args.result or "-") if args.attach is not None else None
        if args.withdraw_changed and args.recheck is None:
            raise ValueError("Use --withdraw-changed with --recheck")
        if (
            args.target,
            args.check,
            args.recheck,
            args.attach,
            args.detach,
            source,
        ).count("-") > 1:
            raise ValueError("Use stdin for only one input")
        addr, sep, cards = args.target.partition("/")
        packet_path = next(
            (
                path
                for path in (args.check, args.attach, args.detach, args.recheck)
                if path is not None
            ),
            None,
        )
        reload_plan = None
        if sep and re.fullmatch(r"[a-fA-F0-9-]{36}", addr):
            plan = dict(thread=str(UUID(addr)), work=cards.split("+"))
        elif (
            (packet_path is not None or args.refresh)
            and args.target != "-"
            and Path(args.target).is_file()
        ):
            reload_plan = PlanFile(args.target)
            # Report malformed plans before waiting for the worker.
            plan = reload_plan()
        else:
            if args.recheck is not None and args.target != "-":
                raise ValueError("Use a regular plan file or - for stdin")
            plan = load_json(args.target)
        # The packet or result may have taken time to arrive. Refresh a
        # regular plan after these reads. Stdin remains a single snapshot.
        if packet_path is not None:
            if args.check is not None:
                sent = load_json(packet_path)
            else:
                sent, checksum = load_json(packet_path, receipt=True)
            text = read_summary(source) if source else None
            if reload_plan:
                plan = reload_plan()
        if args.recheck is not None:
            result = recheck(
                plan,
                sent,
                source=checksum,
                withdraw_changed=args.withdraw_changed,
                reload_plan=reload_plan,
                refresh=args.refresh,
            )
        elif args.attach is not None or args.detach is not None:
            result = change_result(
                plan,
                sent,
                text,
                source=checksum,
                verify_inputs=args.verify_inputs,
                reload_plan=reload_plan,
                refresh=args.refresh,
            )
        elif args.check is not None:
            result = check(
                plan,
                sent,
                verify_inputs=args.verify_inputs,
                reload_plan=reload_plan,
                refresh=args.refresh,
            )
        else:
            result = select(plan, args.endpoint, refresh=args.refresh)
            if reload_plan and not reload_plan.current():
                raise ValueError("Plan changed during selection. Read it again.")
            if args.endpoint is not None or args.refresh:
                if result["blocked"] or not result["handoff"]:
                    if args.refresh:
                        raise ValueError(
                            "Report unavailable for refresh. Check refresh_first in the current plan."
                        )
                    raise ValueError(
                        "Endpoint is blocked. Inspect the full plan locally."
                    )
                result = result["handoff"]
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        if (
            packet_path is None
            and args.endpoint is None
            and not args.refresh
            and result.get("refresh_first")
            and sys.stdout.isatty()
            and sys.stderr.isatty()
        ):
            first = result["refresh_first"][0]
            print(
                f"To update one report, repeat with --refresh={first}", file=sys.stderr
            )
        if args.check is not None or args.recheck is not None:
            if result.get("preview_at") and sys.stdout.isatty() and sys.stderr.isatty():
                print(preview_hint(result), file=sys.stderr)
            return int(result["status"] not in ("current", "withdrawn"))
        return 0
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        sqlite3.Error,
        RecursionError,
    ) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    sys.exit(main())
