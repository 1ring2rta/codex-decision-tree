"""Explain an already refused assignment using only the selected packets."""

from collections import defaultdict


# Only use field names from the local format. Never print an arbitrary key
# from the packet supplied by a worker. Put the full path history last.
FIELDS = (
    "thread",
    "workspace",
    "work",
    "user_intent",
    "released_intent",
    "earlier_releases",
    "access",
    "agent_results",
    "withdrawn_results",
    "choices",
    "nodes",
    "material",
    "past_patches",
    "dependency_groups",
    "path_versions",
)


def by_id(rows, key="id"):
    """A duplicate or malformed row is ambiguous. Omit its field's hints."""
    if not isinstance(rows, list):
        return None
    result = {}
    for row in rows:
        if not isinstance(row, dict):
            return None
        name = row.get(key)
        if not isinstance(name, str) or name in result:
            return None
        result[name] = row
    return result


def scoped_rules(packet, *, releases):
    # New notices can push the previous first notice into earlier_releases.
    # Compare both slots together, once per affected owner. A change in a
    # shared rule's membership alone leaves its other owners unchanged.
    if releases:
        rows = packet.get("earlier_releases", [])
        if not isinstance(rows, list):
            return None
        if "released_intent" in packet:
            rows = [packet["released_intent"], *rows]
    else:
        rows = packet.get("user_intent", [])
        if by_id(rows) is None:
            return None
    rules = defaultdict(set)
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            return None
        quote = row.get("release_quote" if releases else "quote", "")
        if not isinstance(quote, str):
            return None
        if row.get("project") is True and "nodes" not in row:
            owners = [None]
        else:
            owners = row.get("nodes")
            if not isinstance(owners, list) or not all(
                isinstance(n, str) for n in owners
            ):
                return None
        for owner in owners:
            rules[owner].add((row["id"], quote))
    return rules


def changed_owners(left, right, visible):
    if left is None or right is None:
        return []
    return sorted(n for n in visible if left.get(n) != right.get(n))


def report_change(entry, before, after, visible):
    old = by_id(before.get("agent_results", []), "node")
    new = by_id(after.get("agent_results", []), "node")
    owners = changed_owners(old, new, visible)
    if owners:
        entry["owners"] = owners
        if added := [n for n in owners if n not in old]:
            entry["added"] = added
        if missing := [n for n in owners if n not in new]:
            entry["unavailable"] = missing


def preview(after, changes, limit):
    """Prefer direct edits over downstream reports lost because of them."""
    focus = {}
    unavailable = set(changes.get("agent_results", {}).get("unavailable", []))
    for name, entry in changes.items():
        if name == "path_versions":
            continue
        for node in entry.get("owners", ()):
            if name != "agent_results" or node not in unavailable:
                focus[node] = None
    targets = list(focus) or sorted(unavailable)
    if (
        any(e.get("project") for e in changes.values())
        or not 1 <= len(targets) <= limit
    ):
        targets = after["work"]
    return after["thread"] + "/" + "+".join(targets)


def explain(before, after, fields, limit):
    """Locate differences without treating propagated versions as direct edits.

    The current selection is the only source of navigable card IDs. The
    worker packet can contain arbitrary text, stale IDs and malformed rows.
    """
    result = dict(status="changed", work=after["work"])
    changed = set(fields)
    changes = {key: dict(field=key) for key in FIELDS if key in changed}
    if changed - changes.keys():
        changes["packet"] = dict(field="packet")
    same_thread = "thread" in after and after["thread"] == before.get("thread")
    if "thread" in changes or "workspace" in changes:
        # IDs in another project or checkout can have different meanings.
        result["changes"] = list(changes.values())
        return result

    visible = set(after.get("nodes", after.get("path_versions", {})))
    if "agent_results" in changes:
        report_change(changes["agent_results"], before, after, visible)

    if same_thread:
        for key in ("user_intent", "released_intent", "earlier_releases"):
            if key not in changes:
                continue
            releases = key != "user_intent"
            old = scoped_rules(before, releases=releases)
            new = scoped_rules(after, releases=releases)
            if old is not None and new is not None:
                if old.get(None) != new.get(None):
                    changes[key]["project"] = True
                if ids := changed_owners(old, new, visible):
                    changes[key]["owners"] = ids
            if releases:
                break

        if "choices" in changes:
            old = by_id(before.get("choices", []))
            new = by_id(after["choices"])
            # result_status is derived. A lost report can leave the
            # decision, its dependencies and all its citations intact.
            if old is not None:
                ids = [
                    n
                    for n in changed_owners(old, new, visible)
                    if n not in old
                    or any(
                        old[n].get(k) != new[n].get(k)
                        for k in ("decision", "depends_on", "uses_results")
                    )
                ]
                if ids:
                    changes["choices"]["owners"] = ids
        material = {
            row["id"]
            for row in after.get("material", ())
            if row.get("reply_status") != "outside_selection"
        }
        visible.update(material)
        if "material" in changes:
            old = by_id(before.get("material", []))
            new = by_id(after.get("material", []))
            if ids := changed_owners(old, new, material):
                changes["material"]["owners"] = ids

    for key in ("nodes", "access", "path_versions", "withdrawn_results"):
        if key not in changes:
            continue
        old, new = before.get(key, {}), after.get(key, {})
        if isinstance(old, dict):
            changes[key]["owners"] = changed_owners(old, new, visible)
            if outside := len(old.keys() - visible):
                changes[key]["outside_selection"] = outside

    if same_thread and visible.issuperset(after["work"]):
        result["preview_at"] = preview(after, changes, limit)
    result["changes"] = list(changes.values())
    return result
