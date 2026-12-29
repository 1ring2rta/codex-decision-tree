"""Remember where a local patch landed. Never open a project file here."""

from collections import defaultdict, deque
from dataclasses import dataclass, field as data_field, replace
from functools import cached_property
from hashlib import sha256
from itertools import chain, islice
import json
from pathlib import PurePosixPath
import sqlite3
from uuid import uuid4

from components import read_items
from context_pages import (
    REPAIR_BYTES,
    cursor_bytes,
    material_version,
    packed,
    projected_bytes,
    revision,
    tool_bytes,
)
from graph import CARD, label

MAX_PATHS = 8
PAGE_PATHS = 12
MAX_BYTES = 1024
MAX_TURN = 64
MAX_OWNERS = 16
MAX_ITEM = 1024 * 1024
MAX_HISTORY = 1024
PATH_HEADER = len(',"past_patches":[]')
SHARED_HEADER = len(',"also_patched_by":[]')


def included(packet):
    """All source groups already sent, including secondary edits to a shared path."""
    return {
        (item["path"], tuple(group))
        for item in packet.get("past_patches", ())
        for group in (item["nodes"], *item.get("also_patched_by", ()))
    }


def fit_groups(refs, room, limit):
    """Pack whole groups. A path may continue on a later page with other owners."""
    rows = {}
    consumed = 0
    for path, nodes in refs:
        row = rows.get(path)
        if row is None:
            if len(rows) == limit:
                break
            item = dict(path=path, nodes=list(nodes))
            cost = max(tool_bytes(item), projected_bytes(item)) + 2
        else:
            cost = tool_bytes(nodes) + 2
            if "also_patched_by" not in row:
                cost += tool_bytes({"also_patched_by": []})
        if cost > room:
            break
        if row is None:
            rows[path] = item
        else:
            row.setdefault("also_patched_by", []).append(list(nodes))
        room -= cost
        consumed += 1
    return list(rows.values()), consumed


@dataclass(frozen=True)
class PatchPages:
    """File hints for one delivered selection. No file contents or project reads."""

    field = "patch_cursor"
    revision: tuple
    generation: object
    refs: tuple[tuple[str, tuple[str, ...]], ...]
    review: bool
    notes: dict[int, int] = data_field(default_factory=dict)
    anchors: frozenset = frozenset()
    distances: tuple = ()
    files: "PathIndex | None" = data_field(default=None, compare=False, repr=False)
    snapshot: int | None = data_field(default=None, compare=False)
    review_id: int | None = None
    key: str = data_field(default_factory=lambda: uuid4().hex, compare=False)
    issued: set[int] = data_field(default_factory=lambda: {0}, compare=False)

    @classmethod
    def for_chat(cls, board, receipt, roots, hidden, *, path=None):
        """Only the rewrite and its pending choices can contribute files."""
        refs = board.files.groups(roots, hidden)
        if path:
            refs = board.files.near_work(refs, path.distances())
        return cls(
            revision(board),
            board.files.generation,
            tuple(refs),
            review=True,
            review_id=receipt,
        )

    @classmethod
    def for_cards(
        cls, board, refs, parts, anchors, previous, *, review=False, distances=()
    ):
        if not refs:
            return None
        notes = {}
        if parts.items:
            for _, group in refs:
                for name in group:
                    if name[0] == "C":
                        n = -int(name[1:])
                        if n not in notes:
                            notes[n] = material_version(parts.items[n])
        page = cls(
            revision(board),
            board.files.generation,
            tuple(refs),
            review,
            notes,
            frozenset(anchors),
            distances,
            board.files,
            snapshot=board.read_version,
        )
        return next((old for old in previous if old == page), page)

    @cached_property
    def ordered(self):
        # Eligibility and material versions are fixed on delivery. Rank only
        # after a read has checked the index generation for this cursor.
        if not self.distances:
            return self.refs
        return tuple(self.files.near_work(self.refs, dict(self.distances)))

    @cached_property
    def by_card(self):
        # Give a joint patch one hint even if its cards span multiple pages.
        groups = defaultdict(list)
        for ref in self.ordered:
            for name in ref[1]:
                if name in self.anchors:
                    groups[name].append(ref)
                    break
        return groups

    def cursor(self, start=0):
        return f"{self.key}:{start}"

    @property
    def count(self):
        return len(self.refs)

    def current(self, board):
        if board.files.generation is not self.generation:
            return False
        if self.notes and self.snapshot != board.read_version:
            # A change in an unrelated note need not invalidate a selection.
            # Bound each check even on a long chain of nested discussions.
            nodes = iter(self.notes)
            while batch := tuple(islice(nodes, 32)):
                items = read_items(board, batch)
                if any(
                    n not in items or material_version(items[n]) != self.notes[n]
                    for n in batch
                ):
                    return False
        return True

    @cached_property
    def searches(self):
        # Only a query with another page needs a continuation. Leave ordinary
        # projections and single-page searches free of additional receipts.
        return {}

    def search(self, board, match):
        """Narrow the already authorized groups before ranking any paths."""
        if not isinstance(match, str) or not (
            0 < len(match) <= 256 and match.isprintable() and match.strip()
        ):
            raise ValueError("Expected a literal path fragment in match_path")
        if match in self.searches:
            return self.searches[match].page(board, 0)
        page = replace(
            self,
            refs=tuple(ref for ref in self.refs if match in ref[0]),
            key=uuid4().hex,
            issued={0},
        )
        data = page.page(board, 0)
        if self.field in data:
            if len(self.searches) == 4:
                self.searches.pop(next(iter(self.searches)))
            self.searches[match] = page
        return data

    def page(self, board, start):
        if start not in self.issued:
            raise ValueError("Invalid patch_cursor position")
        if not self.current(board):
            raise ValueError(
                "File history or material changed. Use the latest patch_cursor."
            )
        result = dict(patch_group_total=self.count)
        if self.review:
            result["review_only"] = True
        if self.review_id is not None:
            result["review_id"] = self.review_id
        rows, count = fit_groups(
            islice(self.ordered, start, None), 8192 - 192, PAGE_PATHS
        )
        if not count and self.count:
            raise ValueError("File group exceeds the page size")
        result["past_patches"] = rows
        end = start + count
        if end < self.count:
            self.issued.add(end)
            result[self.field] = self.cursor(end)
        return result

    def suggest(self, board, result):
        """Use spare space on text pages, without consuming the separate index."""
        if not self.current(board):
            return
        matches = [
            self.by_card[row["id"]]
            for key in ("choices", "material", "pending")
            for row in result.get(key, ())
            if "reply_part" not in row and row["id"] in self.anchors
        ]
        if not matches and not self.review:
            return
        if self.review:
            result[self.field] = self.cursor()
        if not matches:
            return
        room = 8192 - max(tool_bytes(result), projected_bytes(result))
        rows, _ = fit_groups(
            chain.from_iterable(matches), min(room, MAX_BYTES) - 32, MAX_PATHS
        )
        if rows:
            result["past_patches"] = rows


def relative_path(root, raw):
    """Keep lexical paths relative to the actual thread cwd, even across resumes."""
    if not root or not isinstance(raw, str) or not raw or len(raw) > 4096:
        return None
    path = PurePosixPath(raw)
    if path.is_absolute():
        if not path.is_relative_to(root):
            return None
        path = path.relative_to(root)
    name = path.as_posix()
    if not path.parts or not name.isprintable() or len(name.encode()) > 256:
        return None
    for part in path.parts:
        if part in (
            "..",
            ".git",
            ".codex",
            ".ssh",
            ".gnupg",
            ".env",
        ) or part.startswith(".env."):
            return None
    return name


def locations(root, changes):
    """A rename supersedes the old path. Omit unfamiliar change formats."""
    if not isinstance(changes, list) or len(changes) > MAX_TURN:
        return
    for change in changes:
        if not isinstance(change, dict) or not isinstance(change.get("kind"), dict):
            continue
        path = relative_path(root, change.get("path"))
        kind = change["kind"]
        action = kind.get("type")
        if not path or action not in ("add", "update", "delete"):
            continue
        moved = kind.get("move_path", kind.get("movePath"))
        if action == "update" and moved is not None:
            yield path, "delete"
            path = relative_path(root, moved)
            action = "add"
        if path:
            yield path, action


@dataclass(frozen=True, slots=True)
class EarlyPatch:
    owners: tuple
    fresh: bool
    keep_previous: bool


class TurnPatches:
    """Capture the work at item start. A steer can arrive before completion."""

    def __init__(self, known=()):
        self.started = {}
        self.paths = {}
        self.replaced = set()
        self.known = known
        self.hidden_count = 0
        self.new_input()

    def new_input(self):
        """A later message cannot claim even a still-running earlier patch."""
        self.input_id = object()
        self.pending = {}

    def begin(self, item, nodes, *, eligible=False):
        key = item.get("id")
        if (
            not isinstance(key, str)
            or not 0 < len(key) <= 256
            or item.get("status") != "inProgress"
            or len(self.started) >= MAX_TURN
        ):
            return
        owners = tuple(map(label, nodes)) if len(nodes) <= MAX_OWNERS else ()
        ticket = self.input_id if eligible and len(owners) == len(nodes) else None
        self.started[key] = owners, ticket

    def _put(self, path, nodes):
        scope = (path, frozenset(nodes))
        self.paths.pop(scope, None)
        self.paths[scope] = nodes
        if len(self.paths) > MAX_TURN:
            oldest = next(iter(self.paths))
            del self.paths[oldest]
            self.pending.pop(oldest[0], None)
            if oldest[0] not in self.known and not any(
                name == oldest[0] for name, _ in self.paths
            ):
                self.replaced.discard(oldest[0])

    def complete(self, root, item):
        """Report changes to historical hints without publishing new paths."""
        key = item.get("id")
        start = self.started.pop(key, None) if isinstance(key, str) else None
        if start is None or item.get("status") != "completed":
            return False
        owners, ticket = start
        before = self.hidden_count
        for path, action in locations(root, item.get("changes")):
            earlier = self.pending.pop(path, None)
            if action != "update":
                # A new file at a reused name cuts every older association.
                if path in self.known and path not in self.replaced:
                    self.hidden_count += 1
                for prior in [key for key in self.paths if key[0] == path]:
                    del self.paths[prior]
                if owners or path in self.known:
                    self.replaced.add(path)
                else:
                    self.replaced.discard(path)
            if ticket is self.input_id and action != "delete":
                # An update can have the same name and owners as an earlier
                # input. That earlier edit must survive a later attribution.
                keep = (path, frozenset(owners)) in self.paths
                fresh = action == "add"
                if earlier and not fresh and earlier.owners == owners:
                    keep, fresh = earlier.keep_previous, earlier.fresh
                self.pending[path] = EarlyPatch(owners, fresh, keep)
                if len(self.pending) > MAX_TURN:
                    del self.pending[next(iter(self.pending))]
            if not owners:
                continue
            if action == "update":
                self.paths.pop((path, frozenset()), None)
            # Preserve separate edits across a steer. A single patch made
            # jointly by several cards still needs all of them to be visible.
            self._put(path, owners if action != "delete" else ())
        return self.hidden_count != before

    def check(self, paths, nodes, count):
        owners = tuple(map(label, nodes))
        if (
            not isinstance(paths, list)
            or not 0 < len(paths) <= MAX_TURN
            or len(nodes) + count > MAX_OWNERS
            or any(
                not isinstance(p, str)
                or p not in self.pending
                or self.pending[p].owners != owners
                for p in paths
            )
            or len(set(paths)) != len(paths)
        ):
            raise ValueError(
                "Use distinct relative patched_paths from completed patches on "
                "this input only. Omit the field to keep the original scope."
            )

    def bind(self, paths, nodes):
        """After a successful write, apply the same scope as a subsequent patch."""
        if not nodes or len(nodes) > MAX_OWNERS:
            return
        owners = tuple(map(label, nodes))
        for path, original in tuple(self.pending.items()):
            if path in paths:
                if original.owners and not original.keep_previous:
                    self.paths.pop((path, frozenset(original.owners)), None)
                if original.fresh:
                    self.replaced.add(path)
                self._put(path, owners)
        self.new_input()

    def finish(self, success):
        if not success:
            # A later interruption does not undo an already completed patch.
            self.paths.clear()
            self.replaced.intersection_update(self.known)
        return bool(self.paths or self.replaced)

    def records(self, turn, workspace):
        # A dropped replacement must still hide the previous file. Only
        # names in the bounded incoming index need these deletion records.
        hidden = self.replaced.difference(path for path, _ in self.paths)
        for path in sorted(hidden):
            yield turn, workspace, path, "[]", False
        # Only the earliest retained edit marks a newly created file.
        # That edit may have moved if a later patch repeated its scope.
        fresh = self.replaced.copy()
        for (path, _), nodes in self.paths.items():
            yield turn, workspace, path, packed(nodes), bool(nodes) and path in fresh
            fresh.discard(path)

    def store(self, db, turn, workspace):
        if not workspace or not (self.paths or self.replaced):
            return
        db.execute(
            """CREATE TABLE IF NOT EXISTS patch_paths (
                seq INTEGER PRIMARY KEY, turn TEXT NOT NULL, workspace TEXT NOT NULL,
                path TEXT NOT NULL, nodes TEXT NOT NULL, fresh INTEGER NOT NULL)"""
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS by_workspace ON patch_paths(workspace,seq)"
        )
        db.executemany(
            "INSERT INTO patch_paths(turn,workspace,path,nodes,fresh) VALUES(?,?,?,?,?)",
            self.records(turn, workspace),
        )


def entry(root, path, raw, fresh):
    if relative_path(root, path) != path or not isinstance(raw, str) or len(raw) > 512:
        return None
    try:
        nodes = json.loads(raw)
    except ValueError:
        return None
    if (
        not isinstance(nodes, list)
        or len(nodes) > MAX_OWNERS
        or not all(isinstance(n, str) and CARD.fullmatch(n) for n in nodes)
    ):
        return None
    size = projected_bytes(dict(path=path, nodes=nodes)) + 1
    # The same row can be considered by many previews. Charge its group
    # once here instead of encoding JSON on every arrow key.
    return path, tuple(nodes), fresh, size, frozenset(nodes), projected_bytes(nodes)


class PathIndex:
    """Bounded historical locations. A path is a hint to inspect current code."""

    def __init__(self, cwd=None):
        root = PurePosixPath(cwd) if cwd else None
        self.root = (
            root if root and root.is_absolute() and ".." not in root.parts else None
        )
        self.workspace = (
            sha256(str(self.root).encode()).hexdigest() if self.root else None
        )
        self.clear()

    def clear(self):
        self.invalidate()
        self.version = None
        self.rows = deque(maxlen=MAX_HISTORY)
        self.by_node = {}
        self.recency = {}
        self.shared = {}
        self.names = {}
        self.known = frozenset()

    def invalidate(self):
        # A completed replacement hides historical names immediately, even
        # before the turn's withdrawal records reach the database.
        self.generation = object()
        self._scope = None

    def refresh(self, db):
        if not self.root:
            return
        try:
            self._refresh(db)
        except sqlite3.Error:
            # Optional location history must not prevent opening an older map.
            self.clear()

    def _refresh(self, db):
        tables = {
            r[0]
            for r in db.execute(
                "SELECT name FROM sqlite_master WHERE name IN ('patch_paths','reverted_turns')"
            )
        }
        if "patch_paths" not in tables:
            self.clear()
            return
        version = db.execute(
            "SELECT COALESCE(MAX(seq),0) FROM patch_paths WHERE workspace=?",
            (self.workspace,),
        ).fetchone()[0]
        withdrawn, where = None, ""
        if "reverted_turns" in tables:
            withdrawn = db.execute("SELECT MAX(rowid) FROM reverted_turns").fetchone()[
                0
            ]
            where = "AND turn NOT IN (SELECT turn FROM reverted_turns)"
        if self.version == (version, withdrawn):
            return
        # Append only new rows on a normal turn. Rewinds can reveal older
        # names, so rebuild the bounded window when the exclusion set changes.
        after = 0
        if self.version and self.version[1] == withdrawn and self.version[0] <= version:
            after = self.version[0]
        else:
            self.rows.clear()
        rows = db.execute(
            f"""SELECT path,nodes,fresh FROM patch_paths WHERE workspace=? AND seq>? {where}
                ORDER BY seq DESC LIMIT ?""",
            (self.workspace, after, MAX_HISTORY),
        ).fetchall()
        self.rows.extend(entry(self.root, *r) for r in reversed(rows))
        hidden = set()
        groups = defaultdict(dict)
        records = defaultdict(list)
        recency = {}
        for row in reversed(self.rows):
            if row is None:
                continue
            path, nodes, fresh, size, scope, group_size = row
            if path in hidden:
                continue
            if fresh or not nodes:
                hidden.add(path)
            if nodes and scope not in groups[path]:
                # A request can retain hundreds of these pairs until its last
                # page. Share the index's immutable keys across all cursors.
                ref = path, nodes
                recency[ref] = len(recency)
                records[nodes[0]].append((ref, size))
                groups[path][scope] = (nodes, group_size)
        self.by_node = dict(records)
        self.recency = recency
        self.names = {
            int(name[1:]) * (1 if name[0] == "D" else -1): name
            for scopes in groups.values()
            for nodes, _ in scopes.values()
            for name in nodes
        }
        self.known = frozenset(groups)
        self.shared = {
            path: tuple(scopes.values())
            for path, scopes in groups.items()
            if len(scopes) > 1
        }
        self.version = version, withdrawn
        self.invalidate()

    def _entries(self, nodes, hidden):
        """Round-robin the full selection, retaining only complete patch scopes."""
        if not self.by_node:
            return
        names = dict.fromkeys(self.names[n] for n in nodes if n in self.names)
        queues = deque(iter(self.by_node[n]) for n in names if n in self.by_node)
        allowed = set(names)
        while queues:
            entries = queues.popleft()
            for entry in entries:
                path, group = entry[0]
                if path not in hidden and allowed.issuperset(group):
                    yield entry
                    queues.append(entries)
                    break

    def groups(self, nodes, hidden):
        for ref, _ in self._entries(nodes, hidden):
            yield ref

    def work_bytes(self, work, nearby, hidden, limit):
        """Price distinct visible files with at least one working owner."""
        owners = set(map(label, work))
        header = size = PATH_HEADER
        seen = set()
        for (path, group), cost in self._entries(nearby, hidden):
            if path in seen or owners.isdisjoint(group) or header + cost > limit:
                continue
            size += cost
            if size >= limit:
                return limit
            seen.add(path)
        return size if seen else 0

    def _eligible(self, allowed, hidden, sent=()):
        """Iterate eligible groups once when a caller does not need branch order."""
        for owner in allowed:
            for ref, _ in self.by_node.get(owner, ()):
                if (
                    ref[0] not in hidden
                    and ref not in sent
                    and allowed.issuperset(ref[1])
                ):
                    yield ref

    def _owners(self, selection):
        # Pricing, rendering and pagination all inspect the same selection.
        # Keep one set of labels only. In-flight path changes are checked
        # separately on every pass.
        key = selection.order, selection.material, selection.review
        if key != self._scope:
            self._allowed = {
                self.names[n]
                for n in chain(selection.order, selection.material)
                if n in self.names and n not in selection.review
            }
            self._scope = key
        return self._allowed

    def _active(self, selection, hidden, beyond):
        return self._eligible(
            self._owners(selection), hidden, included(beyond) if beyond else ()
        )

    def added_paths(self, current, extra, hidden):
        """One pass counts distinct new paths even when a file has several edits."""
        old = {self.names[n] for n in current if n in self.names}
        both = old | {self.names[n] for n in extra if n in self.names}
        seen, added = set(), set()
        for path, owners in self._eligible(both, hidden):
            (seen if old.issuperset(owners) else added).add(path)
        return added - seen

    def has_active(self, selection, hidden, *, beyond=None):
        """Check the in-memory index without creating pages for a preview."""
        return (
            bool(self.by_node)
            and next(self._active(selection, hidden, beyond), None) is not None
        )

    def near_work(self, refs, distances):
        """Offer distinct paths near work before repeating a shared filename.

        A joint patch may have been recorded with a distant owner first.
        Schedule it under its closest owner without splitting the group or
        revealing any of the other edits excluded by the caller.
        """
        owners = {
            self.names[n]: (hops, i)
            for i, (n, hops) in enumerate(distances.items())
            if n in self.names
        }
        last = (len(distances), len(distances))
        peers = defaultdict(list)
        # One patch can touch many files with exactly the same owners.
        buckets = {}
        for ref in refs:
            group = ref[1]
            bucket = buckets.get(group)
            if bucket is None:
                closest = owners.get(group[0], last)
                for name in group[1:]:
                    closest = min(closest, owners.get(name, last))
                buckets[group] = bucket = peers[closest]
            bucket.append(ref)
        # Visit each owner newest first. The closest owner schedules the
        # file once. Later sources join that file without using another slot.
        by_path = {}
        ordered = []
        for (hops, owner), sources in sorted(peers.items()):
            slot = 0
            for ref in sorted(sources, key=self.recency.__getitem__):
                path = ref[0]
                if path not in by_path:
                    by_path[path] = []
                    ordered.append((hops, slot, owner, by_path[path]))
                    slot += 1
                by_path[path].append(ref)
        ordered.sort()
        # Send one group per path before its other sources. An unusually
        # large history can continue on the next byte-bounded page.
        for i in range(0, len(ordered), PAGE_PATHS):
            batch = ordered[i : i + PAGE_PATHS]
            for _, _, _, entries in batch:
                yield entries[0]
            for _, _, _, entries in batch:
                yield from entries[1:]

    def pages(
        self,
        board,
        packet,
        selection,
        parts,
        hidden,
        previous,
        *,
        get_distances=None,
        reviewable=None,
    ):
        if not self.by_node:
            return None, None
        pending = {self.names[n] for n in selection.review if n in self.names}
        unavailable = {
            self.names[n]
            for n in selection.review
            if n in self.names
            and (
                board.selection_rows[n].get("result_hold")
                or (reviewable is not None and n not in reviewable)
            )
        }
        review = []
        if get_distances and not pending:
            # near_work orders every group by distance and patch recency
            # when read. Avoid scheduling the same files twice.
            live = list(self._active(selection, hidden, packet))
        else:
            sent = included(packet)
            live = []
            for ref in self.groups(chain(selection.order, selection.material), hidden):
                if not unavailable.isdisjoint(ref[1]):
                    continue
                if not pending.isdisjoint(ref[1]):
                    review.append(ref)
                elif ref not in sent:
                    live.append(ref)

        missing = set()
        distances = ()
        if live:
            if get_distances and len(live) > 1:
                # Insertion order breaks ties between equally close owners.
                distances = tuple(get_distances().items())
            missing = {n for _, nodes in live for n in nodes}
            missing.difference_update(
                row["id"] for row in packet["choices"] if "decision" in row
            )
            missing.difference_update(row["id"] for row in packet.get("material", ()))
        return (
            PatchPages.for_cards(
                board, live, parts, missing, previous, distances=distances
            ),
            PatchPages.for_cards(board, review, parts, pending, previous, review=True),
        )

    def review_pages(self, board, packet, source, pending, batch, hidden, *, path=None):
        """Keep an explicit repair scoped to this edit and its affected choices."""
        nodes = (source, *(row["id"] for row in pending))
        skip = (label(source),)
        refs = [ref for ref in self.groups(nodes, hidden) if ref[1] != skip]
        if not refs:
            return ()
        self.attach(
            packet,
            REPAIR_BYTES - projected_bytes(packet) - cursor_bytes("patch_cursor"),
            review=nodes[: len(batch) + 1],
            hidden=hidden,
        )
        sent = included(packet)
        if path:
            refs = self.near_work(refs, path.distances())
        missing = tuple(ref for ref in refs if ref not in sent)
        if not missing:
            return ()
        page = PatchPages(revision(board), self.generation, missing, review=True)
        packet["patch_cursor"] = page.cursor()
        return (page,)

    def _fits(self, owners, hidden, shown, limit):
        """Price the whole active scope, including groups on later choice pages."""
        remaining = min(limit, MAX_BYTES) - PATH_HEADER
        seen = {}
        for name in owners:
            for (path, nodes), cost in self.by_node.get(name, ()):
                if path in hidden or not owners.issuperset(nodes):
                    continue
                if not shown.issuperset(nodes):
                    return False
                if path not in seen:
                    if cost > remaining or len(seen) == MAX_PATHS:
                        return False
                    remaining -= cost
                    seen[path] = nodes
        # Every group is encoded once. The total does not depend on which
        # group is first, so no file ranking or serialization is needed.
        for path, primary in seen.items():
            overhead = SHARED_HEADER
            for group, size in self.shared.get(path, ()):
                if group != primary and owners.issuperset(group):
                    remaining -= overhead + size
                    if remaining < 0:
                        return False
                    overhead = 1
        return bool(seen)

    def attach(self, packet, room, *, review=(), hidden=(), selection=None, extra=0):
        """Fit whole paths after decision text, quotes, material and reply excerpts."""
        if not self.by_node or room + extra < 48:
            return
        owners = self._owners(selection) if selection is not None else None
        if owners is not None and not owners:
            return
        if review:
            # The source already receives its own locations in decision_context.
            shown = list(map(label, review))
        else:
            shown = [c["id"] for c in packet["choices"] if "decision" in c]
            shown.extend(c["id"] for c in packet.get("material", ()))
        allowed = set(shown) if owners is None else owners.intersection(shown)
        if (
            owners
            and room < MAX_BYTES
            and self._fits(owners, hidden, allowed, room + extra)
        ):
            room += extra
        if room < 48:
            return
        skip = (shown[0],) if review else ()
        queues = deque(iter(self.by_node[n]) for n in shown if n in self.by_node)
        remaining = min(room, MAX_BYTES) - PATH_HEADER
        seen = set()
        while queues and len(seen) < MAX_PATHS and remaining > 24:
            entries = queues.popleft()
            for (path, nodes), size in entries:
                if (
                    path in hidden
                    or size > remaining
                    or path in seen
                    or not allowed.issuperset(nodes)
                ):
                    continue
                if nodes == skip:
                    continue
                remaining -= size
                seen.add(path)
                packet.setdefault("past_patches", []).append(
                    dict(path=path, nodes=list(nodes))
                )
                queues.append(entries)
                break
        # Fit distinct files first. Each extra group describes a separate
        # patch and must pass the same visibility check as the primary one.
        if not self.shared:
            return
        for ref in packet.get("past_patches", ()):
            primary = tuple(ref["nodes"])
            overhead = SHARED_HEADER
            for nodes, size in self.shared.get(ref["path"], ()):
                if overhead + len('["D01"]') > remaining:
                    return
                if (
                    size + overhead <= remaining
                    and nodes != primary
                    and nodes != skip
                    and allowed.issuperset(nodes)
                ):
                    ref.setdefault("also_patched_by", []).append(list(nodes))
                    remaining -= overhead + size
                    overhead = 1  # comma before the next group
