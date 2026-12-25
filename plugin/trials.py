"""Explicit local alternatives. No Git work or model calls on normal turns."""

from contextlib import closing, contextmanager
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import subprocess
from uuid import UUID

from board import Board, clean, replacement
from components import plain
from graph import Graph, tag, validate


def git(directory, *args, data=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1", LC_ALL="C")
    try:
        result = subprocess.run(
            ["git", "-C", str(directory), "-c", "core.hooksPath=/dev/null", *args],
            env=env,
            input=data or b"",
            capture_output=True,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError("Git unavailable or timed out. Check the worktree.") from exc
    if result.returncode:
        detail = plain(result.stderr.decode(errors="replace")).strip()
        raise ValueError(detail[:240] or "Git history diverged from the trial base.")
    return result.stdout


def repository(directory):
    return Path(
        os.fsdecode(git(directory, "rev-parse", "--show-toplevel").rstrip(b"\n"))
    ).resolve()


def head(directory):
    return git(directory, "rev-parse", "--verify", "HEAD").strip().decode("ascii")


def alternatives(board, root=None):
    if not board.db.is_file():
        return []
    with closing(sqlite3.connect(board.db, timeout=0.35)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='trials'").fetchone():
            return []
        query = "SELECT id,payload FROM trials"
        if root is not None:
            query += " WHERE root=?"
        return [
            Trial(board, *record)
            for record in db.execute(
                query + " ORDER BY id", () if root is None else (root,)
            )
        ]


def save(board, row, text, picks, parts):
    text = clean(text, 240)
    root = row["id"]
    nodes = list(dict.fromkeys([root, *picks]))
    if len(nodes) > 8:
        raise ValueError("Select up to eight cards including this decision.")
    with board.write() as db:
        source = board.check(root, row["revision"])
        if source["value"]["decision"] == text:
            raise ValueError("Choose a different alternative.")
        if source.get("correction"):
            raise ValueError("Finish the current edit first.")
        material = {}
        for node in nodes:
            if parts.root(node) not in board.rows or board.rows[parts.root(node)].get(
                "retired"
            ):
                raise ValueError("Selection changed. Reopen the map.")
            while node < 0 and node not in material:
                item = parts.items[node]
                if item["state"] == "pending":
                    raise ValueError("Wait for the selected reply first.")
                material[node] = item
                node = item["parent"]
        # The immutable journal already holds the decision snapshot. Only
        # explicitly selected notes and answers need a separate copy.
        db.execute(
            """CREATE TABLE IF NOT EXISTS trials (
            id INTEGER PRIMARY KEY, root INTEGER NOT NULL, payload TEXT NOT NULL)"""
        )
        payload = json.dumps(
            dict(
                root=root,
                revision=row["revision"],
                text=text,
                nodes=nodes,
                material=list(material.values()),
                seq=board.seq,
                cutoff=board.cutoff,
                state="saved",
                thread=None,
            )
        )
        number = db.execute(
            "INSERT INTO trials(root,payload) VALUES (?,?)", (root, payload)
        ).lastrowid
    return Trial(board, number, payload)


class Trial:
    def __init__(self, board, number, payload):
        self.board, self.number = board, number
        self.data = json.loads(payload)
        self.root = self.data["root"]
        self.name = f"T{number:02}"
        self.token = f"{board.thread}/{number}"
        self.home = board.path.parent.parent
        self.folder = board.path / "trials" / str(number)
        self.tree = self.folder / "worktree"

    @classmethod
    def find(cls, home, token):
        thread, number = token.split("/")
        board = Board(home, thread)
        if not board.enabled or not number.isdecimal():
            raise ValueError("No active trial for this thread.")
        with closing(sqlite3.connect(board.db, timeout=0.35)) as db:
            row = db.execute(
                "SELECT payload FROM trials WHERE id=?", (int(number),)
            ).fetchone()
        if not row:
            raise ValueError("Unknown trial.")
        return cls(board, int(number), row[0])

    def snapshot(self):
        with closing(sqlite3.connect(self.board.db, timeout=0.35)) as db:
            rows = db.execute(
                """SELECT payload FROM events WHERE seq IN
                (SELECT MAX(seq) FROM events WHERE id>0 AND seq>? AND seq<=? GROUP BY id)
                ORDER BY id""",
                (self.data["cutoff"], self.data["seq"]),
            )
            return {r["id"]: r for r in (json.loads(p) for p, in rows)}

    def update(self, db, **updates):
        new = dict(self.data, **updates)
        result = db.execute(
            "UPDATE trials SET payload=? WHERE id=? AND payload=?",
            (json.dumps(new), self.number, json.dumps(self.data)),
        )
        if not result.rowcount:
            raise ValueError("Trial changed. Reopen alternatives.")
        self.data = new

    def archive(self, restore=False):
        with self.locked(), self.board.write() as db:
            self.update(db, archived=not restore)

    @contextmanager
    def locked(self):
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (self.folder / "lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError(
                    "This trial is already open. Close its session first."
                ) from exc
            yield

    def prepare(self, cwd):
        if self.data.get("archived") or self.data["state"] == "merged":
            raise ValueError("This trial is closed.")
        if "base" in self.data:
            self.check_tree()
            return
        repo = repository(cwd)
        if self.tree.resolve().is_relative_to(repo):
            raise ValueError("The trial directory must be outside the repository.")
        base = head(repo)
        print(
            f"{self.name} · Detached worktree at {base[:12]} · Local edits stay in the original checkout.",
            flush=True,
        )
        git(repo, "worktree", "add", "--detach", str(self.tree), base)
        with self.board.write() as db:
            self.update(db, repo=str(repo), base=base, state="ready")

    def check_tree(self):
        repo = Path(self.data["repo"])
        if (
            not (self.tree / ".git").is_file()
            or repository(self.tree) != self.tree.resolve()
        ):
            raise ValueError(
                "Trial worktree missing. Check its path before continuing."
            )
        common = ("rev-parse", "--path-format=absolute", "--git-common-dir")
        if repository(repo) != repo or git(repo, *common) != git(self.tree, *common):
            raise ValueError("The trial and original checkout no longer match.")
        return repo

    def attach(self, thread):
        """Seed a new, empty native thread once. Never copy conversation history."""
        child = Board(self.home, thread)
        if child.path.exists() or self.data["thread"] or "base" not in self.data:
            raise ValueError("Expected a fresh trial session.")
        draft = self.data.get("draft")
        if draft:
            Board.fork(self.home, draft, thread)
        if not child.enabled:
            self.seed(child)
        (child.path / "trial").write_text(str(self.number))
        with self.board.write() as db:
            self.update(db, draft=str(UUID(thread)))

    def seed(self, child):
        rows = self.snapshot()
        affected = set(Graph(rows).affected(self.root))
        child.toggle(True)
        with child.write() as db:
            for n, row in rows.items():
                for k in (
                    "review_span",
                    "review_owner",
                    "merge_repo",
                    "link_hint",
                    "dismissed_links",
                ):
                    row.pop(k, None)
                if n == self.root:
                    row.update(
                        value=replacement(row, self.data["text"]),
                        processed=True,
                        aligned=False,
                        needs_review=False,
                        revision=row["revision"] + 1,
                    )
                elif n in affected or row["correction"]:
                    row["needs_review"] = True
                    row["revision"] += 1
                row["correction"] = None
                child.append(db, row)
            if self.data["material"]:
                from components import create_table

                create_table(db)
                for item in self.data["material"]:
                    db.execute(
                        """INSERT INTO components(id,root,parent,text,state,answer,also)
                        VALUES(:id,:root,:parent,:text,:state,:answer,:also)""",
                        dict(item, also="[]"),
                    )
            db.execute("CREATE TABLE working(nodes TEXT NOT NULL)")
            db.execute(
                "INSERT INTO working VALUES(?)", (json.dumps(self.data["nodes"]),)
            )
        child.flag.write_bytes(b"1")

    def bind(self, thread):
        # Native sessions are resumable only once the first turn starts.
        if self.data.get("draft") != thread:
            return
        with self.board.write() as db:
            self.update(db, thread=thread, draft=None, state="open")


class Merge:
    """A preview binds both decision revisions and both Git tips."""

    def __init__(self, trial):
        self.trial = trial
        if trial.data.get("archived") or trial.data["state"] != "open":
            raise ValueError("Open the trial first.")
        self.board = Board(trial.home, trial.board.thread)
        self.child = Board(trial.home, trial.data["thread"])
        if not self.child.enabled:
            raise ValueError("Enable the trial map before merging.")
        self.repo = trial.check_tree()
        self.base = trial.data["base"]
        self.tip = head(trial.tree)
        self.original = head(self.repo)
        self.check()
        args = (
            "--no-ext-diff",
            "--no-textconv",
            "--no-color",
            "--src-prefix=a/",
            "--dst-prefix=b/",
            self.base,
            self.tip,
            "--",
        )
        self.patch = git(trial.tree, "diff", "--binary", "--full-index", *args)
        self.stat = git(trial.tree, "diff", "--stat", *args).decode(errors="replace")
        if self.patch:
            git(self.repo, "apply", "--check", "--index", "--binary", data=self.patch)
        self.plan()

    def check(self):
        for directory, name, tip in (
            (self.repo, "Original", self.original),
            (self.trial.tree, "Trial", self.tip),
        ):
            if git(
                directory,
                "status",
                "--porcelain",
                "--untracked-files=normal",
                "--ignore-submodules=none",
            ):
                raise ValueError(
                    f"{name} checkout has local edits. Commit or move them before merging."
                )
            if head(directory) != tip:
                raise ValueError(f"{name} HEAD changed. Preview again.")
            git(directory, "merge-base", "--is-ancestor", self.base, tip)

    def plan(self):
        base = self.trial.snapshot()
        rows = self.board.rows
        child = self.child.rows
        root = self.trial.root
        if not base.keys() <= child.keys() or child[root].get("retired"):
            raise ValueError(
                "The trial map was cleared or its starting decision retired."
            )
        new = sorted(child.keys() - base.keys())
        mapping = {n: self.board.high_id + i for i, n in enumerate(new, 1)}
        changed = [root]
        for n, old in base.items():
            if n != root and (
                child[n]["value"] != old["value"]
                or bool(child[n].get("retired")) != bool(old.get("retired"))
            ):
                changed.append(n)
        graph = Graph(rows)
        scope = dict.fromkeys(changed)
        for n in changed:
            scope.update(dict.fromkeys(graph.affected(n)))
        required = set(changed)
        required.update(n for n in self.trial.data["nodes"] if n > 0)
        required.update(item["root"] for item in self.trial.data["material"])
        for n in changed + new:
            required.update(child[n]["value"].get("depends_on", ()))
        queue = list(required)
        while queue:
            for n in base.get(queue.pop(), {}).get("value", {}).get("depends_on", ()):
                if n not in required:
                    required.add(n)
                    queue.append(n)
        for n in required & base.keys():
            if rows.get(n) != base[n]:
                raise ValueError(
                    f"{tag(n)} changed in the original. Review it before combining routes."
                )
        self.updates = {}
        for n, added in [(i, False) for i in scope] + [(i, True) for i in new]:
            old = None if added else rows[n]
            from_trial = added or n in changed
            row = child[n] if from_trial else old
            if row["correction"] or (old and old["correction"]):
                raise ValueError(f"Resolve the pending edit on {tag(n)} first.")
            number = mapping[n] if added else n
            value = row["value"].copy()
            for field in ("depends_on", "links"):
                if from_trial and field in value:
                    value[field] = [mapping.get(p, p) for p in value[field]]
            updated = dict(
                old or {},
                id=number,
                revision=old["revision"] + 1 if old else 1,
                value=value,
                retired=bool(row.get("retired")),
                needs_review=not row.get("retired"),
                aligned=row["aligned"],
                processed=row.get("processed", row["aligned"]),
                correction=None,
            )
            if not old and row.get("derived_from"):
                updated["derived_from"] = [
                    mapping.get(p, p) for p in row["derived_from"] if p > 0
                ]
            updated["review_owner"] = self.board.seq + 1
            self.updates[number] = updated
        validate({**rows, **self.updates})
        self.updates[root]["review_span"] = [self.board.seq + 1, len(self.updates)]
        self.updates[root]["merge_repo"] = str(self.repo)
        self.versions = (self.board.seq, self.child.seq)

    def apply(self):
        trial = self.trial
        with trial.locked():
            trial.check_tree()
            self.check()
            with self.child.write(), self.board.write() as db:
                if self.versions != (self.board.seq, self.child.seq):
                    raise ValueError("Decision map changed. Preview the merge again.")
                for row in self.updates.values():
                    self.board.append(db, row)
                previous = trial.data
                trial.update(db, state="merged", tip=self.tip)
                # No commit, checkout, reset, or destructive conflict resolution.
                # A failed atomic apply rolls back the pending SQLite writes.
                if self.patch:
                    try:
                        git(self.repo, "apply", "--index", "--binary", data=self.patch)
                    except ValueError:
                        trial.data = previous
                        raise
