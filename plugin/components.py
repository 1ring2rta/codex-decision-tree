"""Local material and discussion branches. Positive IDs belong to decisions."""

from contextlib import closing
import json
import sqlite3
import unicodedata

from board import clean
from graph import label


def plain(text):
    # Assistant output is untrusted terminal input, including when redisplayed.
    return "".join(
        ch
        for ch in text[:16000]
        if ch == "\n" or not unicodedata.category(ch).startswith("C")
    )


def create_table(db):
    db.execute(
        """CREATE TABLE IF NOT EXISTS components (
        id INTEGER PRIMARY KEY, root INTEGER NOT NULL, parent INTEGER NOT NULL,
        text TEXT NOT NULL, state TEXT NOT NULL, answer TEXT NOT NULL DEFAULT '', also TEXT NOT NULL DEFAULT '[]'
    )"""
    )


class Components:
    """A decision owns each branch. Never include material in the MCP decision log."""

    def __init__(self, board):
        self.board = board
        self.items = {}
        self.version = 0

    def refresh(self):
        if not self.board.db.exists():
            return
        with closing(sqlite3.connect(self.board.db, timeout=0.35)) as db:
            if not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='components'"
            ).fetchone():
                return
            db.row_factory = sqlite3.Row
            self.items = {
                -row["id"]: dict(row)
                for row in db.execute("SELECT * FROM components ORDER BY id")
                if row["root"] in self.board.rows
            }
        for item in self.items.values():
            item["also"] = json.loads(item.get("also", "[]"))
        self.version += 1

    def root(self, node):
        return node if node > 0 else self.items[node]["root"]

    def add(self, parent, row, text, state="local", also=()):
        text = clean(text, 1200)
        root = self.root(parent)
        with self.board.write() as db:
            current = self.board.check(root, row["revision"])
            if row["id"] != root or current.get("retired"):
                raise ValueError("The selected decision changed")
            create_table(db)
            if "also" not in {
                r[1] for r in db.execute("PRAGMA table_info(components)")
            }:
                db.execute(
                    "ALTER TABLE components ADD COLUMN also TEXT NOT NULL DEFAULT '[]'"
                )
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
                "INSERT INTO components(root,parent,text,state,also) VALUES(?,?,?,?,?)",
                (root, parent, text, state, json.dumps(other)),
            ).lastrowid
        self.items[-i] = dict(
            id=i,
            root=root,
            parent=parent,
            text=text,
            state=state,
            answer="",
            also=other,
        )
        self.version += 1
        return -i

    def finish(self, node, state, answer=""):
        answer = plain(answer)
        with closing(sqlite3.connect(self.board.db, timeout=0.35)) as db, db:
            db.execute(
                "UPDATE components SET state=?,answer=? WHERE id=?",
                (state, answer, -node),
            )
        if node in self.items:
            self.items[node].update(state=state, answer=answer)
        self.version += 1

    def context(self, parent, row):
        # Bound additional context even on a deep branch. Siblings and unrelated
        # material are never copied into this message.
        path = []
        while parent < 0 and len(path) < 4:
            item = self.items[parent]
            value = item["text"]
            if item["answer"]:
                value += " / Main: " + item["answer"][:480].replace("\n", " ")
            path.append(f"{label(parent)}  {value[:1200]}")
            parent = item["parent"]
        trail = "\n".join(reversed(path))[-2600:]
        return dict(
            action="ask",
            id=row["id"],
            revision=row["revision"],
            decision=row["value"]["decision"],
            branch=trail,
        )
