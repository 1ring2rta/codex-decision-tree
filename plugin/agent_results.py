"""Local evidence accepted by Main. No worker output is imported implicitly."""

from hashlib import sha256
import json


def digest(value):
    data = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        allow_nan=False,
        separators=(",", ":"),
    )
    return sha256(data.encode()).hexdigest()


def public_result(node, result):
    """Keep the original packet, paths and any private holds out of the answer."""
    return dict(node=node, text=result["text"], packet_sha256=result["packet_sha256"])


def identity(item):
    return digest((item["packet_sha256"], item["text"]))


def received(packet):
    """Only the actual result summaries in this packet can support a choice."""
    return {
        int(item["node"][1:]): identity(item)
        for item in packet.get("agent_results", ())
    }


def cited(row):
    """Only source IDs are public. Workspace and result versions stay local."""
    return [int(n) for n in row.get("result_refs", {}).get("sources", ())]


def peers(packet, prior):
    """Record earlier results from this cycle without recursively hashing it.

    Each assignment sees all current peers. When replacing an existing result,
    keep its earlier inputs. Later peers used the version being superseded.
    """
    (node,) = packet["work"]
    group = next(g for g in packet["dependency_groups"] if node in g)
    if len(group) == 1:
        return []
    members = set(group)
    earlier = []
    for result in packet.get("agent_results", ()):
        if result["node"] == node:
            return prior.get("peers", [])
        if result["node"] in members:
            earlier.append(identity(result))
    return sorted(earlier)


def fold(group, base, results, live):
    """Only eligible text travels. Every recorded state separates versions."""
    recorded = {n: results[n] for n in group if n in results}
    if not recorded:
        return base
    active = {n: item for n, item in recorded.items() if item.get("basis") == base}
    if any("peers" in item for item in active.values()):
        # Peer lists contain the entire earlier prefix, including indirect inputs.
        present = {identity(item) for item in active.values()}
        active = {
            n: item
            for n, item in active.items()
            if present.issuperset(item.get("peers", ()))
        }
    live.update(dict.fromkeys(active, base))
    # After a rewind two different results can both be unavailable under
    # the same rules. Losing their identity here could reopen a withdrawn
    # assignment. Earlier independent peers still use the shared base.
    return "path:" + digest((base, sorted(recorded.items())))[:24]


def append(db, cutoff, workspace, node, item, inputs=None):
    db.execute(
        """CREATE TABLE IF NOT EXISTS agent_results (
        seq INTEGER PRIMARY KEY, cutoff INTEGER NOT NULL, workspace TEXT NOT NULL,
        node INTEGER NOT NULL, payload TEXT)"""
    )
    db.execute(
        """CREATE INDEX IF NOT EXISTS result_owner
        ON agent_results(cutoff,workspace,node,seq)"""
    )
    event = db.execute(
        "INSERT INTO agent_results(cutoff,workspace,node,payload) VALUES(?,?,?,?)",
        (
            cutoff,
            workspace,
            node,
            json.dumps(item, ensure_ascii=False) if item else None,
        ),
    )
    if inputs is not None:
        # Keep diagnostics out of the result payload. Reading this graph
        # with an older adapter must yield the exact same path versions.
        db.execute(
            "CREATE TABLE IF NOT EXISTS result_inputs (seq INTEGER PRIMARY KEY, versions TEXT NOT NULL)"
        )
        db.execute(
            "INSERT INTO result_inputs VALUES(?,?)",
            (event.lastrowid, json.dumps(inputs, separators=(",", ":"))),
        )


def read(db, cutoff, workspace, previous):
    """Board writes are frequent. Only read summaries after an actual change."""
    if (
        not workspace
        or not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_results'"
        ).fetchone()
    ):
        return 0, {}
    version = (
        db.execute(
            "SELECT MAX(seq) FROM agent_results WHERE cutoff=? AND workspace=?",
            (cutoff, workspace),
        ).fetchone()[0]
        or 0
    )
    if version == previous:
        return version, None
    if not version:
        return 0, {}
    rows = db.execute(
        """SELECT node,payload,seq FROM agent_results WHERE
        seq IN (SELECT MAX(seq) FROM agent_results
        WHERE cutoff=? AND workspace=? GROUP BY node)""",
        (cutoff, workspace),
    )
    # Old databases already store withdrawals as NULL. Use the original
    # event's sequence, never the latest change on some other branch.
    return version, {
        n: json.loads(value) if value is not None else {"withdrawn": seq}
        for n, value, seq in rows
    }
