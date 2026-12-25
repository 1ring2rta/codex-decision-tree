"""Thread-local working position and model request projections."""

from contextlib import closing
from dataclasses import dataclass
import json
import sqlite3

from components import Components, label, plain
from context_selector import (
    DecisionIndex,
    Reply,
    Selection,
    dependency_order,
    follow_work,
    select_context,
)
from graph import fingerprint, is_key


PORTABLE_WINDOW = 32000
MAX_WORK = 8


@dataclass(frozen=True)
class History:
    replies: tuple[Reply, ...]
    excerpts: dict[str, str]


@dataclass(frozen=True)
class Projection:
    selection: Selection
    context: dict
    recalled: list
    indexed: int

    def request(self):
        return dict(
            context=self.context, omit=list(self.selection.omit), recalled=self.recalled
        )


def packed(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def decision_parents(rows):
    return {
        n: tuple(row["value"].get("depends_on", ()))
        for n, row in rows.items()
        if not row.get("retired")
    }


def closure(rows, roots):
    """Resolve board rows for callers without a precomputed graph."""
    return {n: rows[n] for n in dependency_order(decision_parents(rows), roots)}


def active(row):
    return row and not row.get("retired") and not row.get("needs_review")


def packet(rows, roots, paths, window):
    """Spend a bounded UTF-8 budget on actual choices before background material."""
    budget = max(1024, min(16384, (window or 128000) // 12))
    result = dict(work=[label(n) for n in roots], choices=[])
    available = budget - len(packed(result).encode()) - 70
    for n, row in rows.items():
        value = row["value"]
        item = dict(id=label(n), revision=row["revision"])
        if row.get("needs_review"):
            item["status"] = "needs_review"
        else:
            item["decision"] = value["decision"]
            if row.get("correction"):
                item["status"] = "user_edit"
        if is_key(row):
            item["key"] = True
        if parents := value.get("depends_on"):
            item["depends_on"] = [label(p) for p in parents if p in rows]
        size = len(packed(item).encode()) + 1
        if size > available:
            # Never present a clipped sentence as the complete decision.
            item = dict(id=label(n), revision=row["revision"], status="read_details")
            size = len(packed(item).encode()) + 1
        if size > available:
            break
        result["choices"].append(item)
        available -= size
    if missing := len(rows) - len(result["choices"]):
        result["omitted_count"] = missing
    for node, branch in paths.items():
        size = len(packed(branch).encode()) + 20
        if size <= available:
            result.setdefault("branches", {})[label(node)] = branch
            available -= size
        else:
            result["branches_truncated"] = True
            break
    return result, available


class Composer:
    """Own a work selection, never a separate conversation or model session."""

    def __init__(self, board):
        self.board = board
        self.parts = Components(board)
        self.work = ()
        self.turn = None
        self.epoch = None
        self.focus = ()
        self.created = None
        self.owned = {}
        self.reply = ""
        self.cache = None
        self.index_seq = None
        self.last_window = self.last_epoch = None
        self.history_version = 0
        if board.enabled:
            with closing(sqlite3.connect(board.db, timeout=0.25)) as db:
                if db.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='working'"
                ).fetchone():
                    saved = db.execute("SELECT nodes FROM working").fetchone()
                    if saved:
                        self.work = tuple(json.loads(saved[0]))
            if any(n < 0 for n in self.work):
                self.parts.refresh()
            self.work = self.valid(self.work)

    def valid(self, nodes):
        rows = self.board.rows
        return tuple(
            n
            for n in nodes
            if (n > 0 or n in self.parts.items)
            and self.parts.root(n) in rows
            and not rows[self.parts.root(n)].get("retired")
        )

    @property
    def caption(self):
        return " + ".join(map(label, self.valid(self.work)))

    def use(self, nodes):
        nodes = tuple(dict.fromkeys(nodes))
        if any(n < 0 for n in nodes):
            self.parts.refresh()
        with self.board.write() as db:
            if len(nodes) > MAX_WORK or self.valid(nodes) != nodes:
                raise ValueError("Selection changed. Open the map again.")
            db.execute("CREATE TABLE IF NOT EXISTS working(nodes TEXT NOT NULL)")
            db.execute("DELETE FROM working")
            if nodes:
                db.execute("INSERT INTO working VALUES(?)", (packed(nodes),))
        self.work = nodes
        # An explicit choice during a turn always wins, including reselecting
        # the same card or switching back to full conversation.
        self.created = None
        self.cache = None

    def start(self, turn, once=None):
        if turn != self.turn:
            self.turn = turn
            self.epoch = None
            self.focus = self.valid(self.work)
            self.created = {} if self.focus else None
            self.owned = {}
            self.reply = ""
            self.cache = None
        if once is not None:
            self.created = None
            if any(n < 0 for n in once):
                self.parts.refresh()
            self.focus = self.valid(once)
            self.cache = None

    def changed(self, before, saved):
        # Tool reads, metadata-only edits and duplicate saves claim no history.
        if not self.turn:
            return
        for item in saved:
            n = item["id"]
            row = self.board.rows[n]
            if (
                self.created is not None
                and n not in before
                and tuple(row.get("derived_from", ())) == self.focus
            ):
                self.created[n] = None
            if active(row) and (
                n not in before or fingerprint(row) != fingerprint(before[n])
            ):
                self.owned[n] = fingerprint(row)

    def advance(self, db):
        """Compare against the saved selection under the board write lock."""
        work = self.valid(self.work)
        if not work or work != self.focus:
            return ()
        saved = db.execute("SELECT nodes FROM working").fetchone()
        if not saved or self.valid(json.loads(saved[0])) != work:
            return ()
        new = (
            n
            for n in self.created
            if active(self.board.rows.get(n)) and not self.board.rows[n]["correction"]
        )
        parents = (
            self.index.parents
            if self.index_seq == self.board.seq
            else decision_parents(self.board.rows)
        )
        nodes = follow_work(parents, work, new)
        if nodes == work:
            return ()
        if len(nodes) <= MAX_WORK:
            db.execute("UPDATE working SET nodes=?", (packed(nodes),))
        return nodes

    def finish(self, turn, success):
        if turn != self.turn:
            return
        try:
            if not success or not self.board.enabled:
                return
            owners = {}
            if self.epoch is not None:
                owners = {
                    n: fingerprint(self.board.rows[n])
                    for n in map(self.parts.root, self.valid(self.focus))
                    if active(self.board.rows[n])
                }
                owners.update(self.owned)
            if not owners and not self.created:
                return
            with self.board.write() as db:
                if owners:
                    db.execute(
                        """CREATE TABLE IF NOT EXISTS turn_sources(
                        turn TEXT PRIMARY KEY, owners TEXT NOT NULL, excerpt TEXT NOT NULL,
                        epoch INTEGER NOT NULL)"""
                    )
                    db.execute(
                        "INSERT OR REPLACE INTO turn_sources(turn,owners,excerpt,epoch) VALUES(?,?,?,?)",
                        (turn, packed(owners), plain(self.reply[:400]), self.epoch),
                    )
                nodes = self.advance(db) if self.created else ()
            if owners:
                self.history_version += 1
            if len(nodes) > MAX_WORK:
                return f"Working position unchanged · {len(nodes)} cards exceed the limit of {MAX_WORK}"
            if nodes:
                self.work = nodes
        finally:
            self.turn = None
            self.focus = ()
            self.created = None
            self.owned = {}
            self.cache = None
            self.reply = ""

    def history(self, epoch):
        """Read only completed, attributed replies. An unknown epoch disables replay."""
        with closing(sqlite3.connect(self.board.db, timeout=0.25)) as db:
            if not db.execute(
                "SELECT 1 FROM sqlite_master WHERE name='turn_sources'"
            ).fetchone():
                return History((), {})
            replies, excerpts = [], {}
            for owner, sources, excerpt in db.execute(
                """SELECT turn,owners,CASE WHEN epoch < ? THEN excerpt ELSE '' END
                   FROM turn_sources ORDER BY rowid DESC LIMIT 4096""",
                (epoch,),
            ):
                refs = {int(n): digest for n, digest in json.loads(sources).items()}
                if excerpt:
                    excerpts[owner] = excerpt
                replies.append(Reply(owner, refs, recoverable=bool(excerpt)))
        return History(tuple(replies), excerpts)

    def plan(self, nodes, window, history, *, parts, current=None):
        """Pure with respect to the working position, turn and request cache."""
        selection, context, space = self.context(
            nodes, window, history.replies, current=current, parts=parts
        )
        recalled = []
        for owner in selection.recall:
            pair = [owner, history.excerpts[owner]]
            size = len(packed(pair).encode()) + 1
            if size <= space:
                recalled.append(pair)
                space -= size
                if len(recalled) == 3:
                    break
        return Projection(selection, context, recalled, len(history.replies))

    def project(self, turn, window, epoch=0):
        if not self.board.enabled:
            return {}
        self.start(turn)
        self.epoch = epoch
        self.last_window, self.last_epoch = window, epoch
        nodes = self.valid(self.focus)
        if not nodes:
            return {}
        key = (turn, epoch, nodes, self.board.seq, window, self.parts.version)
        if self.cache and self.cache[0] == key:
            return self.cache[1]
        plan = self.plan(
            nodes, window, self.history(epoch), parts=self.parts, current=turn
        ).request()
        self.cache = (key, plan)
        return plan

    def decision_index(self):
        if self.index_seq != self.board.seq:
            rows = self.board.rows
            self.index = DecisionIndex(
                parents=decision_parents(rows),
                versions={n: fingerprint(row) for n, row in rows.items()},
                review=frozenset(
                    n for n, row in rows.items() if row.get("needs_review")
                ),
            )
            self.index_seq = self.board.seq
        return self.index

    def context(self, nodes, window, replies=(), *, current=None, parts=None):
        parts = parts or self.parts
        selection = select_context(
            self.decision_index(), map(parts.root, nodes), replies, current=current
        )
        rows = {n: self.board.rows[n] for n in selection.order}
        branches = {
            n: parts.context(n, rows[parts.root(n)])["branch"]
            for n in nodes
            if n < 0 and parts.root(n) in rows and parts.root(n) not in selection.review
        }
        context, space = packet(rows, nodes, branches, window)
        return selection, context, space
