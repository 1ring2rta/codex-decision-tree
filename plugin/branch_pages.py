"""Browse saved branches without changing a selection or issuing a work receipt."""

from uuid import uuid4

from context_pages import tool_bytes
from context_selector import dependency_order, direct_branches
from graph import LiveParents, is_key, label
from record_pages import PAGE_BYTES


def branches(rows, work, candidates):
    """Use original addresses, including notes and every member of a join."""
    return direct_branches(
        work,
        (
            (n, rows[n].get("derived_from", ()))
            for n in candidates
            if n in rows and not rows[n].get("retired")
        ),
    )


def origin_preview(board, work, hidden, limit):
    """Offer a complete starting set only if it recovers a missing shared edit."""
    files = board.files
    if not files.by_node or not work or len(work) >= limit:
        return
    rows = board.selection_rows
    parents = LiveParents(rows)
    origins = rows.get(work[0], {}).get("derived_from", ())
    if not origins or any(n not in parents for n in (*work, *origins)):
        return
    scope = set(origins)
    if any(set(rows[n].get("derived_from", ())) != scope for n in work[1:]):
        return
    # Check the precise joint ownership first. A file on a more distant
    # dependency alone should never suggest adding a whole branch.
    shared = [ref for ref in files.groups(origins, hidden) if len(ref[1]) == len(scope)]
    if not shared:
        return
    current = set(dependency_order(parents, work))
    add = tuple(n for n in origins if n not in current)
    if not add or len(work) + len(add) > limit:
        return
    extra = set(dependency_order(parents, add)) - current
    for n in current | extra:
        row = rows[n]
        if row.get("needs_review") or row.get("result_hold") or row.get("correction"):
            return
    seen = {path for path, _ in files.groups(current, hidden)}
    missing = sorted((r for r in shared if r[0] not in seen), key=files.recency.get)
    if missing:
        paths = {path for path, _ in files.groups(current | extra, hidden)} - seen
        return add, len(extra), len(paths), tuple(path for path, _ in missing[:2])


def describe(n, row):
    """Only show the current choice. A preview cannot supply a cited result."""
    item = dict(id=label(n), revision=row["revision"])
    if row.get("result_hold"):
        if ref := row.get("workspace_repair"):
            item["workspace_repair"] = ref.copy()
        return dict(item, status="unavailable")
    if row.get("needs_review"):
        return dict(item, status="needs_review")
    if row.get("correction"):
        item["status"] = "user_edit"
    if is_key(row):
        item["key"] = True
    item["decision"] = row["value"]["decision"]
    return item


class BranchPages:
    def __init__(self, version, work, rows):
        self.version = version
        # A retired join may expose thousands of inputs. Match all of them
        # and bound only the repeated header.
        self.sources = list(map(label, work[:8]))
        self.omitted = len(work) - len(self.sources)
        self.nodes = sorted(branches(rows, work, rows), reverse=True)
        self.key = uuid4().hex

    def page(self, rows, cursor):
        start = 0
        if cursor != "current":
            key, _, offset = cursor.partition(":")
            if not (
                key == self.key
                and offset.isascii()
                and offset.isdecimal()
                and 0 < int(offset) < len(self.nodes)
            ):
                raise ValueError(
                    'Branches changed. Read again with branch_cursor="current".'
                )
            start = int(offset)
        items = []
        data = dict(
            navigation_only=True,
            from_work=self.sources,
            branch_count=len(self.nodes),
            branches=items,
        )
        if self.omitted:
            data["omitted_work_count"] = self.omitted
        # Reserve the longest possible cursor before adding any item. Include
        # the extra escaping when Code Mode embeds the JSON in another string.
        room = PAGE_BYTES - tool_bytes(
            dict(data, branch_cursor=self.key + ":0000000000000000000")
        )
        for n in self.nodes[start : start + 12]:
            item = describe(n, rows[n])
            cost = tool_bytes(item) + 2
            if cost > room:
                if items:
                    break
                # A long user edit may exceed a page by itself.
                item["decision_preview"] = item.pop("decision")[:240]
                items.append(item)
                break
            items.append(item)
            room -= cost
        end = start + len(items)
        if end < len(self.nodes):
            data["branch_cursor"] = f"{self.key}:{end}"
        return data
