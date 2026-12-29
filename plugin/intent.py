"""Exact user quotations scoped to one map. The board owns the transaction."""

from dataclasses import dataclass, field
from functools import cached_property
from types import MappingProxyType
import json
from uuid import uuid4

from context_selector import (
    adjacent_relations,
    dependents,
    remaining_scopes,
    replacement_choices,
)
from reviews import live_sources, read_receipt
from wording import TypedEdit, mark_wording, quote_spans

INLINE_CANDIDATES = 32
REVIEW_PAGE_BYTES = 4096
SCOPE_CHANGE = (
    "Keep the rule on its direct targets. To change scope, retire it with "
    "the user's release_quote and add a separately quoted rule in the same batch."
)
_OUTER_QUOTES = {'"': '"', "'": "'", "“": "”", "‘": "’", "「": "」", "『": "』"}


def _last_review(nodes, rows):
    """A local hide or a missing card cannot give another review ownership."""
    lost = [rows.get(n, {}) for n in nodes]
    if lost and all(row.get("retired") and row.get("retired_at") for row in lost):
        return max(lost, key=lambda row: row["retired_at"]).get("review_owner")


def read(db, cutoff, rows):
    """Separate live constraints from quotes awaiting a replacement scope."""
    active, detached = {}, {}
    tables = {
        row[0]
        for row in db.execute(
            """SELECT name FROM sqlite_master WHERE type='table'
           AND name IN ('intents','intent_text_versions')"""
        )
    }
    if "intents" not in tables:
        return active, detached, None
    # Narrowing a quote advances its write revision. The same text remains
    # valid evidence on its other nodes, including after restart.
    versions = {}
    fields = "id,revision,quote,nodes"
    if "intent_text_versions" in tables:
        query = f"""SELECT {fields},text_revision FROM intents
            LEFT JOIN intent_text_versions USING(id,revision)"""
    else:
        query = f"SELECT {fields},NULL FROM intents"
    query += " WHERE cutoff=? AND quote IS NOT NULL ORDER BY id"
    for number, revision, quote, raw, text_revision in db.execute(query, (cutoff,)):
        if text_revision is not None:
            versions[number] = text_revision
        item = dict(id=number, revision=revision, quote=quote)
        nodes = json.loads(raw)
        if nodes:
            live = [n for n in nodes if n in rows and not rows[n].get("retired")]
            if not live:
                if owner := _last_review(nodes, rows):
                    item["nodes"] = nodes
                    detached.setdefault(owner, {})[number] = item
                continue
            item["nodes"] = live
        else:
            item["project"] = True
        active[number] = item
    return active, detached, versions


@dataclass(frozen=True)
class Release:
    seq: int
    ref: int
    revision: int
    nodes: tuple[int, ...]
    quote: str | None


class ReleaseIndex:
    """Separate path versions from the withdrawals worth showing to Main."""

    def __init__(self):
        self.version = None
        self.latest = {}
        self._by_rule = {}

    def notices(self, intents):
        """Mask a withdrawal only where the exact rule is active again."""
        if not self._by_rule:
            return {}
        active = {
            (node, item["quote"])
            for item in intents.values()
            for node in item.get("nodes", (None,))
        }
        visible = {}
        for key, event in reversed(self._by_rule.items()):
            if key not in active:
                visible.setdefault(key[0], []).append(event)
        return visible

    def read(self, db, cutoff):
        tables = {
            name
            for (name,) in db.execute(
                """SELECT name FROM sqlite_master WHERE type='table'
                   AND name IN ('intent_releases','intent_edits','reverted_turns')"""
            )
        }
        # Older maps only record the former text. A split or a move is
        # indistinguishable from a release there, so never infer one.
        if not {"intent_releases", "intent_edits"} <= tables:
            return {}
        end = db.execute("SELECT MAX(seq) FROM intent_releases").fetchone()[0]
        withdrawn, live = None, ""
        if "reverted_turns" in tables:
            withdrawn = db.execute("SELECT MAX(rowid) FROM reverted_turns").fetchone()[
                0
            ]
            live = """AND e.editor NOT IN (SELECT turn FROM reverted_turns)
                      AND e.source NOT IN (SELECT turn FROM reverted_turns)"""
        version = cutoff, withdrawn, end
        if version == self.version:
            return self.latest
        latest, by_rule, after = {}, {}, 0
        if (
            self.version
            and self.version[:2] == version[:2]
            and self.version[2]
            and end
            and end > self.version[2]
        ):
            latest, after = self.latest.copy(), self.version[2]
            by_rule = self._by_rule.copy()
        rows = db.execute(
            f"""SELECT r.seq,r.id,r.revision,r.nodes,r.quote,e.quote
                FROM intent_releases r JOIN intent_edits e USING(id,revision)
                JOIN intents i ON i.id=r.id
                WHERE i.cutoff=? AND r.seq>? {live} ORDER BY r.seq""",
            (cutoff, after),
        )
        for seq, ref, revision, raw, quote, previous in rows:
            release = Release(seq, ref, revision, tuple(json.loads(raw)), quote)
            for node in release.nodes or (None,):
                latest[node] = release
                # Keep the original wording private. It is used for exact
                # equality only, including across repeated off/on cycles.
                key = (node, previous)
                by_rule.pop(key, None)
                by_rule[key] = release
        self._by_rule = by_rule
        self.version, self.latest = version, latest
        return latest


def _release(db, item, nodes):
    """Store the change, never copy the old rule or the surrounding message."""
    db.execute(
        """CREATE TABLE IF NOT EXISTS intent_releases (
        seq INTEGER PRIMARY KEY, id INTEGER NOT NULL,
        revision INTEGER NOT NULL, nodes TEXT NOT NULL, quote TEXT)"""
    )
    db.execute(
        "INSERT INTO intent_releases(id,revision,nodes,quote) VALUES(?,?,?,?)",
        (
            item["id"],
            item["revision"] + 1,
            json.dumps(sorted(nodes)),
            item["release_quote"],
        ),
    )


def changed_scopes(before, before_versions, after, after_versions):
    """Return nodes where live evidence changed. None denotes project scope."""

    def evidence(entries, versions):
        # A narrower scope advances the write revision even where the
        # original quote remains in force. Match the selector's text version.
        return {
            (n, ref, versions.get(ref, item["revision"]))
            for ref, item in entries.items()
            for n in item.get("nodes", (None,))
        }

    old = evidence(before, before_versions)
    new = evidence(after, after_versions)
    return {n for n, _, _ in old ^ new}


def scoped(entries, selected, *, text_versions=None):
    """Restrict multi-card references to the part of a selection they cover."""
    result = {}
    seen = set()
    for number, item in entries.items():
        nodes = tuple(n for n in item.get("nodes", ()) if n in selected)
        if not nodes and not item.get("project"):
            continue
        # Distinct scopes can collapse after clipping. Keep the earliest
        # verified reference for an identical quotation and effective scope.
        pair = item["quote"], nodes
        if pair not in seen:
            seen.add(pair)
            if text_versions and number in text_versions:
                item = dict(item, revision=text_versions[number])
            result[number] = dict(item, nodes=list(nodes)) if nodes else item
    return result


def create_table(db):
    db.execute(
        """CREATE TABLE IF NOT EXISTS intents (
            id INTEGER PRIMARY KEY, cutoff INTEGER NOT NULL, revision INTEGER NOT NULL,
            turn TEXT NOT NULL, quote TEXT, nodes TEXT NOT NULL,
            UNIQUE(cutoff,quote,nodes))"""
    )


def inherit(source, cutoff, target, entries, text_versions):
    """Copy verified evidence once into a fresh trial, retaining source turns."""
    if not entries:
        return
    create_table(target)
    target.execute(
        """CREATE TABLE inherited_intents (
            id INTEGER PRIMARY KEY, revision INTEGER NOT NULL, nodes TEXT NOT NULL)"""
    )
    for number, item in entries.items():
        revision = item["revision"]
        nodes = json.dumps(item.get("nodes", []))
        original = source.execute(
            "SELECT turn,quote FROM intents WHERE id=? AND revision=? AND cutoff=?",
            (number, revision, cutoff),
        ).fetchone()
        if not original or original[1] != item["quote"]:
            raise ValueError("User constraint changed. Reopen the trial.")
        target.execute(
            "INSERT INTO intents(id,cutoff,revision,turn,quote,nodes) VALUES(?,0,?,?,?,?)",
            (number, revision, *original, nodes),
        )
        text_revision = text_versions.get(number, revision)
        if text_revision != revision:
            _remember_version(target, number, revision, text_revision)
        target.execute(
            "INSERT INTO inherited_intents(id,revision,nodes) VALUES(?,?,?)",
            (number, text_revision, nodes),
        )


def inherited(db):
    """The launch snapshot stores references only, even after a quote retires."""
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='inherited_intents'"
    ).fetchone():
        return {}
    return {
        number: (revision, json.loads(nodes))
        for number, revision, nodes in db.execute(
            "SELECT id,revision,nodes FROM inherited_intents ORDER BY id"
        )
    }


def review_routes(db, cutoff, rows, detached):
    """Find a live review for each quote while retaining its original scope."""
    routes, origins = {}, {}

    def source_for(receipt):
        # An unresolved quote can predate the latest edit of its source.
        if entry := read_receipt(db, cutoff, receipt):
            number, span, base = entry
            origins[receipt] = span, base
            return number

    for original, target in live_sources(detached, rows, source_for):
        routes.setdefault(target, {})[original] = origins[original]
    return routes


@dataclass(frozen=True)
class FormerScope:
    """A verified choice from before the change, including paths with no neighbors."""

    revision: int
    decision: str
    relations: dict
    wording: dict = field(default_factory=dict)

    @cached_property
    def nodes(self):
        return tuple(self.relations)


@dataclass
class Recovery:
    """Index the live neighbors of detached quotes without activating them."""

    by_node: dict = field(default_factory=dict)
    by_source: dict = field(default_factory=dict)
    quotes: dict = field(default_factory=dict)
    relations: dict = field(default_factory=dict)
    paths: dict = field(default_factory=dict)
    former: dict = field(default_factory=dict)

    def add(self, source, entries):
        self.by_source[source] = dict(sorted(entries.items()))
        scopes = {}
        for ref, entry in entries.items():
            if entry["candidates"]:
                self.quotes[ref] = entry
                _, refs = scopes.setdefault(
                    tuple(entry["nodes"]), (entry["candidates"], {})
                )
                refs[ref] = source
        # Most reports on a wide branch have the same set of eligible quotes.
        # Copy the shared mapping only where different scopes intersect.
        for nodes, refs in scopes.values():
            shared = MappingProxyType(refs)
            for node in nodes:
                current = self.by_node.get(node)
                if current is None:
                    self.by_node[node] = shared
                elif isinstance(current, MappingProxyType):
                    self.by_node[node] = current | refs
                else:
                    current.update(refs)

    @cached_property
    def snapshot(self):
        # Local to one board snapshot. A cursor never grants review access.
        return uuid4().hex

    def continuation(self, ref, offset, former=None):
        page = dict(intent_id=ref)
        key = f"{self.snapshot}:{ref}"
        if former is not None:
            page["former_id"] = former
            key += f":{former}"
        return dict(page, cursor=f"{key}:{offset}")

    def grant(self, ref, nodes):
        """The page limits targets. Keep the original paths local for the write."""
        return dict(
            revision=self.quotes[ref]["revision"],
            candidates=nodes,
            paths=self.paths.get(ref),
        )

    def compare(self, source, request, rows):
        """Return only current choices eligible for this quote in this review."""
        if not isinstance(request, dict) or set(request) - {
            "intent_id",
            "former_id",
            "cursor",
        }:
            raise ValueError(
                "Use candidate_page with intent_id, optional former_id and cursor"
            )
        ref = request.get("intent_id")
        if type(ref) is not int or ref not in self.by_source.get(source, {}):
            raise ValueError("Choose a quote in the active review")
        entry = self.by_source[source][ref]
        nodes = entry["candidates"]
        relations = self.relations[ref]
        former = request.get("former_id")
        if "former_id" in request:
            if (
                type(former) is not int
                or former not in entry["nodes"]
                or former not in self.former
            ):
                raise ValueError(
                    "Choose a verified former node of this quote in the active review"
                )
            origin = self.former[former]
            nodes, relations = origin.nodes, origin.relations
        start = 0
        if "cursor" in request:
            token = request["cursor"]
            if not isinstance(token, str) or len(token) > 96:
                raise ValueError("Invalid candidate cursor")
            offset = token.rpartition(":")[2]
            if not offset.isascii() or not offset.isdecimal():
                raise ValueError("Invalid candidate offset")
            start = int(offset)
            if not 0 < start < len(nodes) or request != self.continuation(
                ref, start, former
            ):
                raise ValueError(
                    "Candidate list changed. Read this quote again without the cursor."
                )
        result = dict(
            intent_id=ref,
            revision=entry["revision"],
            candidate_count=len(nodes),
            candidates=[],
        )
        if former is not None:
            result["former"] = dict(
                id=former,
                revision=origin.revision,
                previous_decision=origin.decision,
                **origin.wording,
            )
        # Allow for the continuation including a former node and 64-bit IDs.
        room = (
            REVIEW_PAGE_BYTES
            - 224
            - len(json.dumps(result, ensure_ascii=False).encode())
        )
        for n in nodes[start : start + 12]:
            row = rows[n]
            card = dict(
                id=n,
                revision=row["revision"],
                decision=row["value"]["decision"],
                relation=relations[n],
            )
            mark_wording(card, row)
            if paths := self.paths.get(ref):
                card["replaces"] = [
                    old for old, choices in paths.items() if n in choices
                ]
            room -= len(json.dumps(card, ensure_ascii=False).encode()) + 2
            if room < 0:
                break
            result["candidates"].append(card)
        end = start + len(result["candidates"])
        if end < len(nodes):
            if end == start:
                raise ValueError("Candidate exceeds the page size")
            result["next_candidate_page"] = self.continuation(ref, end, former)
        return result


def _review_paths(before, rows, db, base):
    """Follow only the receipt's original causal edges and their inputs."""
    parents = {old["id"]: (old["value"] or {}).get("depends_on", ()) for old in before}
    # A prerequisite outside the receipt may itself have retired since
    # this edit. Cross it only along edges that existed before the edit.
    # Today's edges could bring in new work or an unrelated sibling.
    inputs = [p for links in parents.values() for p in links]
    while inputs:
        n = inputs.pop()
        if n in parents or n not in rows:
            continue
        parents[n] = ()
        if rows[n].get("retired") and rows[n].get("retired_at", 0) >= base:
            event = db.execute(
                "SELECT payload FROM events WHERE id=? AND seq<? ORDER BY seq DESC LIMIT 1",
                (n, base),
            ).fetchone()
            if event:
                parents[n] = (json.loads(event[0]).get("value") or {}).get(
                    "depends_on", ()
                )
                inputs.extend(parents[n])
    retired = {n for n in parents if rows.get(n, {}).get("retired")}
    children = dependents(parents)
    return parents, retired, children


def replacements(pending, routes, rows, *, db, cutoff, snapshot, index=None):
    """One review owns a quote. Each former target has its own dependency history."""
    scopes = {}
    for ref, item in pending.items():
        scopes.setdefault(tuple(item["nodes"]), []).append(ref)

    # An earlier loss can belong to a different review. Only verified
    # receipts with a live route supply evidence, never a reversible hide.
    earlier = {
        owner
        for lost in scopes
        for n in lost
        if (owner := rows[n].get("review_owner")) and owner not in routes
    }
    spans = dict(routes)
    if earlier:
        for verified in review_routes(db, cutoff, rows, earlier).values():
            spans.update(verified)

    history = {}
    choices = {}
    verified = set()

    def path(span, base):
        start = span[0]
        if start not in history:
            before = snapshot(span, base)
            history[start] = (
                {r["id"]: r for r in before},
                _review_paths(before, rows, db, base),
            )
        return history[start]

    def neighbors(n):
        row = rows[n]
        owner = row.get("review_owner")
        if owner not in spans:
            return {}
        original, edges = path(*spans[owner])
        if n not in original:
            # A report can join a review later when it loses an input.
            loss = row.get("review_loss")
            if not loss:
                return {}
            original, edges = path(loss["span"], loss["base"])
            if n not in original:
                return {}
        old = original[n]
        if not old.get("value"):
            return {}
        verified.add(n)
        parents, retired, children = edges
        adjacent = adjacent_relations(parents, (n,), retired, children=children)
        eligible = {
            node: relation
            for node, relation in adjacent.items()
            if node in rows
            and not rows[node].get("needs_review")
            and not rows[node].get("correction")
        }
        if index is not None:
            wording = {}
            mark_wording(wording, old)
            index.former[n] = FormerScope(
                old["revision"], old["value"]["decision"], eligible, wording
            )
        return eligible

    result = {}
    for lost, refs in scopes.items():
        for n in lost:
            if n not in choices:
                choices[n] = neighbors(n)
        paths = {n: choices[n] for n in lost} if len(lost) > 1 else None
        candidates = replacement_choices(paths) if paths else choices[lost[0]]
        nodes = list(candidates) if index is not None else None
        former = frozenset(n for n in lost if n in verified)
        for ref in refs:
            if index is None:
                # Inside the transaction, only validated targets and their
                # coverage are needed. The scope map never enters the prompt.
                result[ref] = dict(
                    revision=pending[ref]["revision"],
                    candidates=candidates,
                    paths=paths,
                    former=former,
                )
            else:
                index.relations[ref] = candidates
                if paths:
                    index.paths[ref] = paths
                result[ref] = dict(pending[ref], candidates=nodes)
    return result


def page(entries, after_id=0, *, budget=REVIEW_PAGE_BYTES, recovery=None):
    """Keep every quote intact on both map and review reads."""
    if type(after_id) is not int or after_id < 0:
        raise ValueError("Invalid after_intent_id")
    result = dict(intents=[], intent_total=len(entries))
    items = result["intents"]
    budget -= 144
    for item in entries.values():
        if item["id"] <= after_id:
            continue
        if recovery is not None:
            nodes = item["candidates"]
            item = dict(
                item, nodes=list(item["nodes"]), candidates=nodes[:INLINE_CANDIDATES]
            )
            if len(nodes) > INLINE_CANDIDATES:
                item["candidate_count"] = len(nodes)
                item["next_candidate_page"] = recovery.continuation(
                    item["id"], INLINE_CANDIDATES
                )
        budget -= len(json.dumps(item, ensure_ascii=False).encode()) + 2
        if len(items) == 12 or budget < 0:
            result["next_after_intent_id"] = items[-1]["id"] if items else after_id
            break
        items.append(item)
    return result


def _valid_ids(nodes):
    return (
        isinstance(nodes, list)
        and 1 <= len(nodes) <= 8
        and all(type(n) is int and n > 0 for n in nodes)
        and len(set(nodes)) == len(nodes)
    )


def _nodes(nodes, rows):
    if not _valid_ids(nodes) or any(
        n not in rows or rows[n].get("retired") for n in nodes
    ):
        raise ValueError("Use project=true or 1–8 distinct live decision IDs")
    return json.dumps(sorted(nodes))


def check_targets(updates, rows, inspected):
    """Only moves to previously inspected choices depend on their revisions."""
    for item in updates:
        if not isinstance(item, dict) or set(item) - {"retire_nodes"} != {
            "id",
            "revision",
            "nodes",
        }:
            continue
        _nodes(item["nodes"], rows)
        for node in item["nodes"]:
            if node in inspected and rows[node]["revision"] != inspected[node]:
                raise ValueError(
                    f"Candidate D{node:02} changed. Read candidate_page for this quote again."
                )


def _rule_words(text):
    """Compare quotation boundaries only. Keep the exact evidence in storage."""
    text = text.strip()
    while len(text) > 1:
        # Preserve an ellipsis or a dot used as a path, pattern or argument.
        if (text[-1] == "。" and text[-2] != "。") or (
            text[-1] == "." and not text[-2].isspace() and text[-2] not in "./\\*="
        ):
            text = text[:-1].rstrip()
        elif _OUTER_QUOTES.get(text[0]) == text[-1]:
            text = text[1:-1].strip()
        else:
            break
    return text


def _check_quote(quote, texts):
    if (
        not isinstance(quote, str)
        or not quote.strip()
        or len(quote) > 240
        or not any(text.find(quote, a, b) >= 0 for text, a, b in quote_spans(texts))
    ):
        raise ValueError(
            "Quote up to 240 exact consecutive characters of a current user message"
        )


def _covered_until(text, rule, at, size):
    """End of the rightmost copy containing text[at:at+size], or zero."""
    width = len(rule)
    match = text.rfind(rule, max(0, at + size - width), at + width)
    return match + width if match >= 0 else 0


def _withdrawal_words(quote, old_quote, texts):
    """Require a letter or number outside all copies of the previous rule."""
    rule = _rule_words(old_quote)
    if not rule:
        return True
    if _rule_words(quote) == rule:
        return False
    for text, start, end in quote_spans(texts):
        pos = start
        while (at := text.find(quote, start, end)) >= 0:
            # Look beyond the typed span for an old rule completed by editing
            # a suggestion. Only the exact typed passage can supply new words.
            pos = max(at, pos)
            while pos < at + len(quote):
                if not text[pos].isalnum():
                    pos += 1
                    continue
                # Skip to the end of the rightmost copy covering this character.
                covered = _covered_until(text, rule, pos, 1)
                if not covered:
                    return True
                pos = covered
            # The next occurrence must reach at least one unchecked character.
            start = pos - len(quote) + 1
    return False


def _validate(item, rows, texts):
    if not isinstance(item, dict):
        raise ValueError("Expected an intent object")
    keys = set(item)
    if keys & {"id", "revision"}:
        if any(
            type(item.get(k)) is not int or not 0 < item[k] < 2**63
            for k in ("id", "revision")
        ):
            raise ValueError("Intent updates need an id and revision")
        keys -= {"id", "revision"}
        if item.get("retire") is True and keys <= {"retire", "nodes", "release_quote"}:
            # A release has no destination. Validate its source IDs against
            # the exact quote and review after checking the write revision.
            if "release_quote" in item:
                _check_quote(item["release_quote"], texts)
            return None, "[]"
        if keys in ({"nodes"}, {"nodes", "retire_nodes"}):
            return None, _nodes(item["nodes"], rows)

    quote = item.get("quote")
    _check_quote(quote, texts)
    if keys == {"quote", "project"} and item["project"] is True:
        return quote, "[]"
    if keys != {"quote", "nodes"}:
        raise ValueError("Use project=true or 1–8 distinct live decision IDs")
    return quote, _nodes(item["nodes"], rows)


def _version_table(db):
    """Keep previous adapters and pre-split databases readable without migration."""
    db.execute(
        """CREATE TABLE IF NOT EXISTS intent_text_versions (
        id INTEGER PRIMARY KEY, revision INTEGER NOT NULL, text_revision INTEGER NOT NULL)"""
    )


def _remember_version(db, number, revision, text_revision):
    _version_table(db)
    db.execute(
        """INSERT OR REPLACE INTO intent_text_versions(id,revision,text_revision)
           VALUES(?,?,?)""",
        (number, revision, text_revision),
    )


def _before_edit(db, number, revision, editor, previous):
    """Bind the prior rule to the write that supersedes it, including scope changes."""
    if previous is None:
        # Revision zero means this placement created a new reference to
        # older evidence. Its creation belongs to the editor, not the user
        # turn that supplied the words. Older readers skip a withdrawn source.
        previous = ("", editor, "[]")
    _version_table(db)
    version = db.execute(
        "SELECT text_revision FROM intent_text_versions WHERE id=? AND revision=?",
        (number, revision),
    ).fetchone()
    text_revision = version[0] if version else revision
    db.execute(
        """CREATE TABLE IF NOT EXISTS intent_edits (
        id INTEGER NOT NULL, revision INTEGER NOT NULL, editor TEXT NOT NULL,
        prior INTEGER NOT NULL CHECK(prior < revision), quote TEXT NOT NULL,
        source TEXT NOT NULL, nodes TEXT NOT NULL, text_revision INTEGER NOT NULL,
        PRIMARY KEY(id,revision))"""
    )
    db.execute(
        "INSERT INTO intent_edits VALUES(?,?,?,?,?,?,?,?)",
        (number, revision + 1, editor, revision, *previous, text_revision),
    )
    return text_revision


def revert(db, tables):
    """Undo only the uninterrupted run of confirmed edits at each rule's head."""
    restore = {}
    if "intent_edits" in tables:
        heads = db.execute(
            """SELECT id,revision FROM intents JOIN intent_edits USING(id,revision)
               WHERE editor IN (SELECT turn FROM reverted_turns)"""
        )
        for number, revision in heads:
            prior = revision
            while previous := db.execute(
                """SELECT prior,quote,source,nodes,text_revision FROM intent_edits
                   WHERE id=? AND revision=? AND editor IN (SELECT turn FROM reverted_turns)""",
                (number, prior),
            ).fetchone():
                prior = previous[0]
                restore[number] = (revision + 1, *previous)

    # Release unique (map, quote, scope) keys before restoring any rule.
    db.execute(
        """UPDATE intents SET quote=NULL,revision=revision+1
           WHERE quote IS NOT NULL AND turn IN (SELECT turn FROM reverted_turns)"""
    )
    db.executemany(
        "UPDATE intents SET quote=NULL,revision=? WHERE id=?",
        ((entry[0], n) for n, entry in restore.items()),
    )
    for number, entry in restore.items():
        revision, prior, quote, source, nodes, text_revision = entry
        if not prior:
            # The new reference did not exist before this placement.
            continue
        # A surviving duplicate already carries the same evidence. A quote
        # from a withdrawn source must never become active again.
        if not db.execute(
            """UPDATE OR IGNORE intents SET turn=?,quote=?,nodes=?
               WHERE id=? AND ? NOT IN (SELECT turn FROM reverted_turns)""",
            (source, quote, nodes, number, source),
        ).rowcount:
            continue
        _remember_version(db, number, revision, text_revision)
        # A second rewind can still reach the preceding edit. Never reuse
        # the old write revision, which may still be in a tool call.
        db.execute(
            """INSERT INTO intent_edits
               SELECT id,?,editor,prior,quote,source,nodes,text_revision
               FROM intent_edits WHERE id=? AND revision=?""",
            (revision, number, prior),
        )


def _rescope(db, cutoff, number, revision, old_quote, nodes, text_revision=None):
    """Move or narrow a verified quote, reusing any exact match at its destination."""
    duplicate = db.execute(
        "SELECT id,revision FROM intents WHERE cutoff=? AND quote=? AND nodes=?",
        (cutoff, old_quote, nodes),
    ).fetchone()
    if duplicate:
        # Only retire the superseded reference. Rewinding this move must
        # keep the independently recorded reference and its source intact.
        db.execute(
            "UPDATE intents SET quote=NULL,revision=revision+1 WHERE id=?", (number,)
        )
        return dict(id=duplicate[0], revision=duplicate[1])
    db.execute(
        "UPDATE intents SET revision=revision+1,nodes=? WHERE id=?", (nodes, number)
    )
    if text_revision is not None:
        _remember_version(db, number, revision + 1, text_revision)
    return dict(id=number, revision=revision + 1)


def _evidence(item, rows, texts, turn, cutoff, review, historical):
    """Attribute only verified history or the delivered user's own words."""
    source_turn = turn
    evidence = texts
    if isinstance(item, dict) and "source" in item:
        proposal = item.get("quote")
        if (
            item["source"] != "history"
            or not isinstance(proposal, str)
            or not historical
            or proposal not in historical
            or "id" in item
            or "revision" in item
            or cutoff
            or review
        ):
            raise ValueError("A historical quote needs a verified original message")
        source = historical[proposal]
        source_turn = source.turn
        if not isinstance(source_turn, str) or not source_turn or source_turn == turn:
            raise ValueError("Expected an earlier source turn")
        evidence = (source.text,)
        item = {k: v for k, v in item.items() if k != "source"}
    quote, nodes = _validate(item, rows, evidence)
    return quote, nodes, source_turn, evidence


def _store(
    db, cutoff, quote, nodes, source_turn, number=None, revision=0, *, placed_by=None
):
    """Insert, revise or reuse a quotation and return its current reference."""
    duplicate = db.execute(
        "SELECT id,revision FROM intents WHERE cutoff=? AND quote=? AND nodes=?",
        (cutoff, quote, nodes),
    ).fetchone()
    if duplicate:
        if number and number != duplicate[0]:
            raise ValueError("Another intent already records this quotation and scope")
        number, revision = duplicate
    elif number:
        revision += 1
        db.execute(
            "UPDATE intents SET revision=?,turn=?,quote=?,nodes=? WHERE id=?",
            (revision, source_turn, quote, nodes, number),
        )
    else:
        revision = 1
        number = db.execute(
            "INSERT INTO intents(cutoff,revision,turn,quote,nodes) VALUES(?,1,?,?,?)",
            (cutoff, source_turn, quote, nodes),
        ).lastrowid
        if placed_by:
            _before_edit(db, number, 0, placed_by, None)
    return dict(id=number, revision=revision)


def _remaining_review(db, cutoff, rows, remaining):
    """A partial resolution must leave a reachable review, even after a transfer."""
    owner = _last_review(remaining, rows)
    routes = review_routes(db, cutoff, rows, (owner,)) if owner else {}
    if not routes:
        raise ValueError(
            "Reopen the remaining review source before resolving part of this quote"
        )
    return next(iter(routes))


def _resolve(db, cutoff, rows, item, nodes, turn, previous, review):
    """Apply a full review or a placement limited to the current work page."""
    number, revision = item["id"], item["revision"]
    old_quote, old_turn, old_nodes = previous
    scopes = json.loads(old_nodes)
    if item.get("retire"):
        targets = ()
        release = item.get("nodes", scopes)
    else:
        targets = item["nodes"]
        if not set(targets).issubset(review["candidates"]):
            raise ValueError("Use only adjacent live decisions listed for this quote")
        release = item.get("retire_nodes", ())

    # A local recovery ticket never carries authority over former nodes.
    if "retire" in item or "retire_nodes" in item:
        if not _valid_ids(release) or not set(release).issubset(
            review.get("former", ())
        ):
            raise ValueError(
                "Release only verified former nodes of this quote in the active review"
            )
    paths = review.get("paths") or {scopes[0]: review["candidates"]}
    remaining = remaining_scopes(paths, targets, release=release)
    source = _remaining_review(db, cutoff, rows, remaining) if remaining else None
    text_revision = _before_edit(db, number, revision, turn, previous)
    if not remaining:
        if targets:
            return _rescope(db, cutoff, number, revision, old_quote, nodes)
        return _store(db, cutoff, None, "[]", turn, number, revision)

    retained = _rescope(
        db, cutoff, number, revision, old_quote, json.dumps(remaining), text_revision
    )
    if not targets:
        return dict(retained, nodes=list(remaining), pending=True, review_from=source)
    placed = _store(db, cutoff, old_quote, nodes, old_turn, placed_by=turn)
    # Show the outstanding review only on an explicit cross-path change.
    # Ordinary recovery stays local to the current working selection.
    if release:
        placed["retained"] = dict(retained, nodes=list(remaining), review_from=source)
    return dict(placed, pending=True)


def _change(db, cutoff, rows, item, quote, nodes, turn, *, review, texts):
    number, revision = item["id"], item["revision"]
    previous = db.execute(
        """SELECT quote,turn,nodes FROM intents
           WHERE id=? AND cutoff=? AND revision=? AND quote IS NOT NULL""",
        (number, cutoff, revision),
    ).fetchone()
    if not previous:
        raise ValueError("Stale intent, read its latest revision")
    old_quote, _, old_nodes = previous
    scopes = json.loads(old_nodes)
    reviewing = review and number in review and review[number]["revision"] == revision
    if scopes and all(rows.get(n, {}).get("retired") for n in scopes) and not reviewing:
        raise ValueError("Resolve a detached quote only in its active review")

    if reviewing and quote is None:
        if "release_quote" in item:
            raise ValueError("A release quote needs a live rule")
        return _resolve(db, cutoff, rows, item, nodes, turn, previous, review[number])
    # Detached rules use the verified review above. A live rule can change
    # only on evidence from the user, even when the edit also changes a card.
    if quote is None:
        if "retire" not in item:
            raise ValueError("Move only a detached quote from this active review")
        withdrawal = item.get("release_quote")
        if not withdrawal or not any(c.isalnum() for c in withdrawal):
            raise ValueError(
                f"Withdrawing I{number:02} requires release_quote from the current user message. "
                "Quote the explicit withdrawal or retry without retiring this rule."
            )
        if not _withdrawal_words(withdrawal, old_quote, texts):
            raise ValueError(
                "Quote the user's withdrawal outside the previous rule. "
                "The full withdrawal may include the rule."
            )
    elif not any(c.isalnum() for c in quote):
        raise ValueError("Quote the replacement rule from the current user message")
    if scopes and item.get("project"):
        raise ValueError(SCOPE_CHANGE)
    if "retire" in item and "nodes" in item:
        _nodes(item["nodes"], rows)
    if "nodes" in item:
        targets = set(item["nodes"])
        if not targets.issubset(scopes):
            raise ValueError(SCOPE_CHANGE)
        remaining = [n for n in scopes if n not in targets]
        if remaining:
            if quote == old_quote:
                return dict(id=number, revision=revision)
            text_revision = _before_edit(db, number, revision, turn, previous)
            retained = _rescope(
                db,
                cutoff,
                number,
                revision,
                old_quote,
                json.dumps(remaining),
                text_revision,
            )
            retained["nodes"] = remaining
            if quote is None:
                _release(db, item, item["nodes"])
                return retained
            # The replacement has independent evidence and its own future edits.
            updated = _store(db, cutoff, quote, nodes, turn)
            return dict(updated, retained=retained)
    if (quote, nodes) == (old_quote, old_nodes):
        return dict(id=number, revision=revision)
    _before_edit(db, number, revision, turn, previous)
    if quote is None:
        _release(db, item, scopes)
    return _store(
        db, cutoff, quote, nodes if quote is not None else "[]", turn, number, revision
    )


def _project_changes(db, cutoff, batch):
    """Snapshot possible owners before a split or edit can obscure their scope."""
    # Repeating an existing project rule is a no-op, including on older maps
    # with both scopes. The unique index covers the exact lookup.
    new = [
        (q, _rule_words(q), evidence)
        for item, q, _, _, evidence in batch
        if item.get("project")
        and not db.execute(
            "SELECT 1 FROM intents WHERE cutoff=? AND quote=? AND nodes='[]'",
            (cutoff, q),
        ).fetchone()
    ]
    if not new:
        return new, {}
    # One scan, with at most eight literal substrings. Keep unrelated rules in SQLite.
    matches = " OR ".join("instr(quote, ?)" for _ in new)
    owners = {
        ref: _rule_words(quote)
        for ref, quote in db.execute(
            "SELECT id,quote FROM intents WHERE cutoff=? AND quote IS NOT NULL "
            f"AND nodes!='[]' AND ({matches})",
            (cutoff, *(words for _, words, _ in new)),
        )
    }
    return new, owners


def _check_project_quote(quote, words, evidence, scoped):
    """A fragment needs one exact occurrence outside all remaining node rules."""
    if words in scoped:
        raise ValueError("This quote has a node scope. " + SCOPE_CHANGE)
    rules = [rule for rule in scoped if words and words in rule]
    if not rules:
        return
    offset = quote.index(words)
    previous = None
    for text, start, end in quote_spans(evidence):
        while (at := text.find(quote, start, end)) >= 0:
            if text is not previous:
                # Short words can match many stored rules. Only look for
                # complete copies once per message, even across typed spans.
                present = [rule for rule in rules if rule in text]
                previous = text
            # Match the exact typed quote, including its punctuation. Compare
            # its core against the full message, even for an edited suggestion.
            for rule in present:
                covered = _covered_until(text, rule, at + offset, len(words))
                if covered:
                    # Skip only matches whose entire core is inside this copy.
                    start = covered - len(words) - offset + 1
                    break
            else:
                return
    raise ValueError(
        "This passage occurs only inside node rules. "
        "Quote an independent project instruction or keep the original scope."
    )


def save(db, cutoff, rows, intents, *, turn, texts, review=None, historical=None):
    """Trust only the turn and plain messages supplied by the active bridge."""
    if not isinstance(intents, list) or len(intents) > 8:
        raise ValueError("Expected up to 8 intents")
    if not intents:
        return []
    if (
        not isinstance(turn, str)
        or not turn.strip()
        or not isinstance(texts, tuple)
        or not all(isinstance(t, (str, TypedEdit)) for t in texts)
    ):
        raise ValueError("No current user message for intent attribution")
    create_table(db)
    batch = [
        (item, *_evidence(item, rows, texts, turn, cutoff, review, historical))
        for item in intents
    ]
    projects, owners = _project_changes(db, cutoff, batch)
    saved = []
    seen = set()
    for item, quote, nodes, source_turn, _ in batch:
        if "id" not in item:
            saved.append(_store(db, cutoff, quote, nodes, source_turn))
            continue
        number = item["id"]
        if number in seen:
            raise ValueError("Update each intent at most once per request")
        seen.add(number)
        saved.append(
            _change(
                db,
                cutoff,
                rows,
                item,
                quote,
                nodes,
                source_turn,
                review=review,
                texts=texts,
            )
        )
        # A partial withdrawal reports the remaining nodes, even when it
        # reused an identical rule with a different ID.
        if "release_quote" in item and "nodes" not in saved[-1]:
            owners.pop(number, None)
    if projects:
        scoped = set(owners.values())
        scoped.update(
            _rule_words(q) for item, q, *_ in batch if q and item.get("nodes")
        )
        for quote, words, evidence in projects:
            _check_project_quote(quote, words, evidence, scoped)
    return saved
