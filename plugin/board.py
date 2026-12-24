"""Thread-local decisions. The on-disk schema is shared with the original Rust sidebar."""

from contextlib import closing, contextmanager
import json
import sqlite3
import unicodedata
from uuid import UUID

STAGES = {"planned": "Planned", "running": "In progress", "applied": "Applied"}
RULES = """Decision tracking is ON. Main must briefly use the codex_decisions MCP tool record_decision for consequential choices beyond explicit or clearly implied user intent, ideally before acting. Include scope cuts, defaults, assumptions and omissions that change outcomes. Choose optional nested groups. Skip routine steps, secrets and private reasoning. Write decision content in the user's language. Batch related choices. Never ask for approval just to log or treat a record as authorization. After incorporating corrections update the same id with the latest revision. Read with decisions=[] if needed."""
OFF = "Decision tracking is OFF. Do not use record_decision."


def processed(row):
    # Earlier boards only stored explicit agreement. A correction now also
    # leaves the pending list, without implying agreement with the choice.
    return row.get("processed", row["aligned"])


def clean(text, limit):
    if (
        not isinstance(text, str)
        or not text.strip()
        or len(text) > limit
        or any(
            unicodedata.category(c) in {"Cc", "Cs", "Zl", "Zp"}
            or unicodedata.bidirectional(c)
            in {"LRE", "RLE", "LRO", "RLO", "PDF", "LRI", "RLI", "FSI", "PDI"}
            for c in text
        )
    ):
        raise ValueError(f"Enter one line of length 1–{limit}")
    return text.strip()


def parse(changes):
    if not isinstance(changes, list) or len(changes) > 32:
        raise ValueError("Expected up to 32 decisions")
    for row in changes:
        if not isinstance(row, dict) or set(row) - {
            "id",
            "revision",
            "group",
            "decision",
            "reason",
            "impact",
            "stage",
        }:
            raise ValueError("Unexpected decision fields")
        group = row.get("group", [])
        number, revision = row.get("id"), row.get("revision")
        if not isinstance(group, list) or len(group) > 12 or row["stage"] not in STAGES:
            raise ValueError("Invalid group or stage")
        if number is not None or revision is not None:
            if any(type(v) is not int or v <= 0 for v in (number, revision)):
                raise ValueError("Updates need id and revision")
        value = dict(
            group=[clean(x, 64) for x in group],
            decision=clean(row["decision"], 240),
            reason=clean(row["reason"], 400),
            impact=clean(row["impact"], 400),
            stage=row["stage"],
        )
        yield number, revision, value


class Board:
    def __init__(self, home, thread):
        self.thread = str(UUID(thread))
        self.path = home / "decisions" / self.thread
        self.flag = self.path / "enabled"
        self.db = self.path / "board.sqlite3"
        self.rows = {}
        self.seq = 0
        if self.enabled:
            self.refresh()

    @property
    def enabled(self):
        return self.flag.is_file()

    @contextmanager
    def write(self, setup=False):
        if not setup and not self.enabled:
            raise ValueError("Tracking is off")
        with closing(sqlite3.connect(self.db, timeout=0.35)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if not setup:
                if not self.enabled:
                    raise ValueError("Tracking is off")
                self.load(db)
            yield db
            db.commit()
            self.load(db)

    def toggle(self, on):
        if not on and not self.enabled:
            return
        self.path.mkdir(mode=0o700, parents=True, exist_ok=True)
        with self.write(setup=True) as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY,
                id INTEGER NOT NULL, payload TEXT NOT NULL, created INTEGER NOT NULL
                DEFAULT (CAST(strftime('%s','now') AS INTEGER)))"""
            )
            db.execute("CREATE INDEX IF NOT EXISTS by_id ON events(id,seq)")
            if on:
                self.flag.write_bytes(b"1")
            else:
                self.flag.unlink(missing_ok=True)

    def load(self, db):
        # One latest event per id on cold start, then only deltas.
        query = (
            "SELECT seq,payload FROM events WHERE seq>? ORDER BY seq"
            if self.seq
            else "SELECT seq,payload FROM events WHERE seq IN "
            "(SELECT MAX(seq) FROM events GROUP BY id) ORDER BY seq"
        )
        for seq, payload in db.execute(query, (self.seq,) if self.seq else ()):
            row = json.loads(payload)
            self.rows[row["id"]] = row
            self.seq = seq

    def refresh(self):
        if self.db.exists():
            with closing(sqlite3.connect(self.db, timeout=0.35)) as db:
                self.load(db)

    @staticmethod
    def append(db, row):
        db.execute(
            "INSERT INTO events(id,payload) VALUES(?,?)",
            (row["id"], json.dumps(row, ensure_ascii=False, separators=(",", ":"))),
        )

    def check(self, number, revision):
        old = self.rows.get(number)
        if not old or old["revision"] != revision:
            raise ValueError("Decision changed. Review it again.")
        return old

    def record(self, args):
        if not self.enabled:
            raise ValueError("Decision tracking is off")
        changes = list(parse(args["decisions"]))
        if not changes:
            after = args.get("after_id", 0)
            if type(after) is not int or after < 0:
                raise ValueError("Invalid after_id")
            self.refresh()
            return {
                "total": len(self.rows),
                "records": [
                    {
                        "processed": processed(r),
                        **{
                            k: r[k] for k in ("id", "revision", "aligned", "correction")
                        },
                        **r["value"],
                    }
                    for key in sorted(k for k in self.rows if k > after)[:12]
                    for r in [self.rows[key]]
                ],
            }
        saved = []
        with self.write() as db:
            rows = self.rows.copy()
            for number, revision, value in changes:
                aligned = False
                handled = False
                if number:
                    old = rows.get(number)
                    if not old or old["revision"] != revision:
                        raise ValueError("Stale decision, read latest revision")
                    if not old["correction"] and old["value"] == value:
                        saved.append(dict(id=number, revision=revision))
                        continue
                    aligned = (
                        old["aligned"] and value["decision"] == old["value"]["decision"]
                    )
                    handled = processed(old)
                else:
                    old = next(
                        (
                            r
                            for r in rows.values()
                            if r["value"]["group"] == value["group"]
                            and r["value"]["decision"] == value["decision"]
                        ),
                        None,
                    )
                    if old:
                        saved.append(dict(id=old["id"], revision=old["revision"]))
                        continue
                    number, revision = max(rows, default=0) + 1, 0
                rows[number] = dict(
                    id=number,
                    revision=revision + 1,
                    value=value,
                    correction=None,
                    aligned=aligned,
                    processed=handled,
                )
                self.append(db, rows[number])
                saved.append(dict(id=number, revision=revision + 1))
        return {"saved": saved}

    def change(self, row, **updates):
        with self.write() as db:
            current = self.check(row["id"], row["revision"])
            new = dict(current, **updates, revision=current["revision"] + 1)
            self.append(db, new)
        return new
