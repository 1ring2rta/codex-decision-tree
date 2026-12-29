"""Explicit local alternatives. No Git work or model calls on normal turns."""

from contextlib import closing, contextmanager
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import subprocess
from uuid import UUID

import intent
from board import Board, clean
from components import plain, read_items, reference
from compose import graph_index
from context_pages import material_version
from context_selector import dependency_order, select_context
from graph import Graph, tag, validate
from reconcile import mark_inherited
from wording import read_row, replacement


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
        board.check_review_workspace(root)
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

    def roots(self):
        """Resolve explicitly selected notes to their owning decisions."""
        material = {-item["id"]: item["root"] for item in self.data["material"]}
        return tuple(dict.fromkeys(material.get(n, n) for n in self.data["nodes"]))

    def material_ids(self):
        return {-item["id"] for item in self.data["material"]}

    def source_versions(self, rows, inherited):
        """Check the live project and saved paths before clipping outside rules."""
        original = self.board
        if original.cutoff != self.data["cutoff"]:
            return {}
        tags = original.intent_text_versions
        releases = original.intent_releases
        live = graph_index(
            original.selection_rows,
            original.intents,
            tags,
            releases=releases,
            results=original.results,
        )
        saved = graph_index(
            rows, original.intents, tags, releases=releases, results=original.results
        )
        # A clean trial inherits active rules only. Translate the verified
        # original evidence to the trial's own starting versions.
        local = graph_index(rows, inherited, tags)
        versions = {}
        for item in self.data["material"]:
            for raw, expected in item.get("reply_meta", {}).get("sources", {}).items():
                n = int(raw)
                if (
                    not expected
                    or n in saved.review
                    or n in live.review
                    or not live.matches_source(n, expected)
                    or not saved.matches_source(n, expected)
                ):
                    continue
                versions[raw, expected] = (
                    local.path_versions[n]
                    if saved.path_versions[n] == expected
                    else local.answer_versions[n]
                )
        return versions

    def material_at_launch(self, rows, selected, inherited):
        """Translate only verified answer sources to the trial's smaller scope."""
        visible = selected | self.material_ids()
        versions = None
        for item in self.data["material"]:
            # The trial has no pending model call from the original thread.
            if item["state"] in ("pending", "sent"):
                item = dict(item, state="interrupted", answer="", reply_meta={})
            meta = item.get("reply_meta", {})
            if sources := meta.get("sources"):
                if versions is None:
                    versions = self.source_versions(rows, inherited)
                # An empty version never matches. Preserve the question and
                # original answer locally, even if the source is no longer live.
                translated = {}
                for raw, version in sources.items():
                    translated[raw] = versions.get((raw, version), "")
                meta = dict(meta, sources=translated)
            yield dict(
                item,
                also=json.dumps([n for n in item.get("also", ()) if n in visible]),
                reply_meta=json.dumps(meta),
            )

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
                """SELECT seq,payload FROM events WHERE seq IN
                (SELECT MAX(seq) FROM events WHERE id>0 AND seq>? AND seq<=? GROUP BY id)
                ORDER BY id""",
                (self.data["cutoff"], self.data["seq"]),
            )
            cards = (read_row(db, self.data["cutoff"], *event) for event in rows)
            return {r["id"]: r for r in cards}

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
        with self.board.write() as db:
            if not child.enabled:
                self.seed(child, db)
            (child.path / "trial").write_text(str(self.number))
            self.update(db, draft=str(UUID(thread)))

    def seed(self, child, source):
        rows = self.snapshot()
        graph = Graph(rows)
        affected = [self.root, *graph.affected(self.root)]
        selected = set(dependency_order(graph.parents, self.roots()))
        inherited = {}
        if self.board.cutoff == self.data["cutoff"]:
            inherited = intent.scoped(self.board.intents, selected)
        material = list(self.material_at_launch(rows, selected, inherited))
        copied = self.material_ids()
        child.toggle(True)
        with child.write() as db:
            if inherited:
                intent.inherit(
                    source,
                    self.board.cutoff,
                    db,
                    inherited,
                    self.board.intent_text_versions,
                )
            missing = {}
            for n, row in rows.items():
                if refs := row.pop("result_refs", None):
                    if n != self.root and not row.get("retired"):
                        missing[n] = list(map(int, refs["sources"]))
                for k in (
                    "review_span",
                    "review_base",
                    "review_owner",
                    "review_loss",
                    "review_input_change",
                    "merge_repo",
                    "merge_roots",
                    "merge_inputs",
                    "retired_at",
                    "retired_in",
                    "link_hint",
                    "dismissed_links",
                ):
                    row.pop(k, None)
                # A later trial note can reuse the ID of a note left behind
                # in the original. Do not let it acquire an unrelated edge.
                if origins := row.pop("derived_from", ()):
                    kept = [ref for ref in origins if ref > 0 or ref in copied]
                    if kept:
                        row["derived_from"] = kept
                if row["correction"]:
                    row["needs_review"] = True
                    row["revision"] += 1
                row["correction"] = None
                child.append(db, row)
            # Give the trial its own receipt. A retirement can now recover
            # an inherited quote even if the user reopens the trial later.
            owner = len(rows) + 1
            for n in affected:
                row = rows[n]
                row.update(review_owner=owner, revision=row["revision"] + 1)
                if n == self.root:
                    row.pop("edit", None)
                    row.pop("edit_source", None)
                    row.update(
                        value=replacement(row, self.data["text"]),
                        processed=True,
                        aligned=False,
                        needs_review=False,
                        review_span=[owner, len(affected)],
                    )
                else:
                    row["needs_review"] = True
                child.append(db, row)
            # The checkout has no right to another workspace's results.
            # Resolve this before the first request, even on a selected
            # parallel path outside the edited decision's normal review.
            child.append_result_reviews(db, rows, missing)
            if material:
                from components import create_table

                create_table(db)
                db.executemany(
                    """INSERT INTO components(id,root,parent,text,state,answer,also,reply_meta)
                        VALUES(:id,:root,:parent,:text,:state,:answer,:also,:reply_meta)""",
                    material,
                )
            mark_inherited(db)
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
    """Bind the preview to both Git tips, decisions and relevant constraints."""

    def __init__(self, trial):
        self.trial = trial
        if trial.data.get("archived") or trial.data["state"] != "open":
            raise ValueError("Open the trial first.")
        self.board = Board(trial.home, trial.board.thread, cwd=trial.board.files.root)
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
        roots = self.trial.roots()
        copied = self.trial.material_ids()
        required = set(changed).union(roots)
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
            if old and n in changed:
                self.board.check_review_workspace(n)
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
            for field in ("edit", "edit_source"):
                if field in row:
                    updated[field] = row[field]
                else:
                    updated.pop(field, None)
            if not old and row.get("derived_from"):
                origins = [
                    mapping.get(p, p)
                    for p in row["derived_from"]
                    if p > 0 or p in copied
                ]
                if origins:
                    updated["derived_from"] = origins
            updated["review_owner"] = self.board.seq + 1
            updated.pop("review_loss", None)
            updated.pop("review_input_change", None)
            if old and value["decision"] != old["value"]["decision"]:
                updated.pop("result_refs", None)
            if updated.get("retired") and not (old or {}).get("retired"):
                updated["retired_at"] = self.board.seq + 1 + len(self.updates)
                updated["retired_in"] = self.board.seq + 1
            elif not updated.get("retired"):
                updated.pop("retired_at", None)
                updated.pop("retired_in", None)
            self.updates[number] = updated
        merged = {**rows, **self.updates}
        validate(merged)
        self.board.check_connections(merged, self.updates)
        self.updates[root]["review_span"] = [self.board.seq + 1, len(self.updates)]
        self.updates[root].pop("review_base", None)
        self.updates[root]["merge_repo"] = str(self.repo)
        self.updates[root]["merge_roots"] = roots
        self.updates[root]["merge_inputs"] = self.trial.data["nodes"]
        self.versions = (self.board.seq, self.child.seq)
        # Compute each side's reachable IDs separately. A new trial card
        # and an unrelated new original card can have the same number.
        original = set(scope).union(required.intersection(base))
        self.original_scope = set(dependency_order(graph.parents, original))
        trial_nodes = (original & base.keys()).union(new)
        self.trial_scope = set(dependency_order(Graph(child).parents, trial_nodes))
        self.constraints = self.read_constraints()
        self.material, self.outdated = self.review_material()
        with closing(sqlite3.connect(self.child.db, timeout=0.35)) as db:
            self.inherited = intent.inherited(db)

    def review_material(self):
        """Check the original cards against the proposed post-merge map."""
        ids = self.trial.material_ids()
        if not ids:
            return (), ()
        board = self.board
        items = read_items(board, ids)
        index = graph_index(
            {**board.rows, **self.updates},
            board.intents,
            board.intent_text_versions,
            releases=board.intent_releases,
            results=board.results,
        )
        selection = select_context(
            index,
            self.trial.data["nodes"],
            material={n: reference(item) for n, item in items.items()},
        )
        versions = tuple((n, material_version(items[n])) for n in selection.material)
        outdated = tuple(n for n in selection.material if n in selection.outdated)
        return versions, outdated

    def read_constraints(self):
        return (
            intent.scoped(
                self.board.intents,
                self.original_scope,
                text_versions=self.board.intent_text_versions,
            ),
            intent.scoped(
                self.child.intents,
                self.trial_scope,
                text_versions=self.child.intent_text_versions,
            ),
        )

    def constraint_changes(self):
        """Compare each checkout with the trial's starting references."""
        for side, entries in zip(("Original", "Trial"), self.constraints):
            for number, item in entries.items():
                previous = self.inherited.get(number)
                if previous is None:
                    yield side, number, "only", item
                elif previous != (item["revision"], item.get("nodes", [])):
                    yield side, number, "changed", item
            for number in self.inherited:
                if number not in entries:
                    yield side, number, "no longer applies", None

    def apply(self):
        trial = self.trial
        with trial.locked():
            trial.check_tree()
            self.check()
            with self.child.write(), self.board.write() as db:
                # A new rule can also advance the pending decisions it affects.
                # Explain the constraint change when both checks fail.
                if self.read_constraints() != self.constraints:
                    raise ValueError(
                        "User constraints changed. Preview the merge again."
                    )
                if self.versions != (self.board.seq, self.child.seq):
                    raise ValueError("Decision map changed. Preview the merge again.")
                if self.review_material() != (self.material, self.outdated):
                    raise ValueError(
                        "Selected material changed. Preview the merge again."
                    )
                self.board.check_connections(
                    {**self.board.rows, **self.updates}, self.updates
                )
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
