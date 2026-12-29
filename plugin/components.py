"""Local material and discussion branches. Positive IDs belong to decisions."""

from contextlib import closing
import json
import sqlite3
import unicodedata

from context_selector import Material
from graph import label as label
from wording import clean


def plain(text, *, keep_tabs=False):
    # Assistant output is untrusted terminal input, including when redisplayed.
    text = text[:16000]
    if text.isprintable():
        return text
    whitespace = "\n\t" if keep_tabs else "\n"
    return "".join(
        ch
        for ch in text
        if ch in whitespace or not unicodedata.category(ch).startswith("C")
    )


def create_table(db):
    db.execute(
        """CREATE TABLE IF NOT EXISTS components (
        id INTEGER PRIMARY KEY, root INTEGER NOT NULL, parent INTEGER NOT NULL,
        text TEXT NOT NULL, state TEXT NOT NULL, answer TEXT NOT NULL DEFAULT '',
        also TEXT NOT NULL DEFAULT '[]', reply_meta TEXT NOT NULL DEFAULT '{}'
    )"""
    )
    columns = {r[1] for r in db.execute("PRAGMA table_info(components)")}
    for name, default in (("also", "[]"), ("reply_meta", "{}")):
        if name not in columns:
            db.execute(
                f"ALTER TABLE components ADD COLUMN {name} TEXT NOT NULL DEFAULT '{default}'"
            )


def read_items(board, nodes=None):
    """Read a map or a page of explicitly selected local cards."""
    if not board.db.is_file():
        return {}
    uri = board.db.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, timeout=0.35, uri=True)) as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='components'"
        ).fetchone():
            return {}
        db.row_factory = sqlite3.Row
        query = "SELECT * FROM components"
        args = ()
        if nodes is not None:
            args = tuple(-n for n in nodes)
            query += " WHERE id IN (" + ",".join("?" for _ in args) + ")"
        items = {
            -row["id"]: dict(row)
            for row in db.execute(query + " ORDER BY id", args)
            if row["root"] in board.rows
        }
    for item in items.values():
        item["also"] = json.loads(item.get("also", "[]"))
        item["reply_meta"] = json.loads(item.get("reply_meta", "{}"))
    return items


def reference(item):
    # A pending or interrupted answer has no content for a follow-up to use.
    meta = item["reply_meta"] if item["state"] == "done" and item["answer"] else {}
    return Material(
        item["root"],
        item["parent"],
        {int(n): version for n, version in meta.get("sources", {}).items()},
        meta.get("turn"),
    )


class Components:
    """A decision owns each branch. Never include material in the MCP decision log."""

    def __init__(self, board):
        self.board = board
        self.items = {}
        self.links = {}
        self.version = 0
        self.snapshot = None

    def refresh(self, *, if_changed=False):
        if (
            if_changed
            and self.snapshot is not None
            and self.snapshot == self.board.read_version
        ):
            return
        items = read_items(self.board)
        self.snapshot = self.board.read_version
        if items == self.items:
            return
        self.items = items
        self.links = {n: reference(row) for n, row in items.items()}
        self.version += 1

    def root(self, node):
        return node if node > 0 else self.items[node]["root"]

    def add(self, parent, row, text, state="local", also=(), *, sources=None):
        text = clean(text, 1200)
        root = self.root(parent)
        meta = dict(sources={str(n): v for n, v in sources.items()}) if sources else {}
        with self.board.write() as db:
            current = self.board.check(root, row["revision"])
            if row["id"] != root or current.get("retired"):
                raise ValueError("The selected decision changed")
            create_table(db)
            for source, origin in [(parent, row), *also]:
                if self.root(source) != origin["id"] or self.board.check(
                    origin["id"], origin["revision"]
                ).get("retired"):
                    raise ValueError("A selected decision changed")
                if (
                    source < 0
                    and not db.execute(
                        "SELECT 1 FROM components WHERE id=? AND root=?",
                        (-source, origin["id"]),
                    ).fetchone()
                ):
                    raise ValueError("This branch no longer exists")
            other = [s for s, _ in also]
            i = db.execute(
                "INSERT INTO components(root,parent,text,state,also,reply_meta) VALUES(?,?,?,?,?,?)",
                (root, parent, text, state, json.dumps(other), json.dumps(meta)),
            ).lastrowid
        self.items[-i] = dict(
            id=i,
            root=root,
            parent=parent,
            text=text,
            state=state,
            answer="",
            also=other,
            reply_meta=meta,
        )
        self.links[-i] = reference(self.items[-i])
        self.version += 1
        return -i

    def finish(self, node, state, answer="", *, turn=None, sources=None):
        with closing(sqlite3.connect(self.board.db, timeout=0.35)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            create_table(db)
            # Clearing the map while a question is running hides its row
            # until undo. Finish the original row without reopening the map.
            saved = db.execute(
                "SELECT reply_meta FROM components WHERE id=?", (-node,)
            ).fetchone()
            if not saved:
                return
            meta = json.loads(saved[0])
            if turn:
                meta["turn"] = turn
            if state == "done" and answer and sources:
                meta["sources"] = {str(n): v for n, v in sources.items()}
            if len(answer) > 16000:
                meta["truncated"] = True
            answer = plain(answer)
            db.execute(
                "UPDATE components SET state=?,answer=?,reply_meta=? WHERE id=?",
                (state, answer, json.dumps(meta), -node),
            )
        if node in self.items:
            self.items[node].update(state=state, answer=answer, reply_meta=meta)
            self.links[node] = reference(self.items[node])
            self.version += 1
