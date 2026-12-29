"""Read-only graph handoffs, independent of Codex and credentials."""

import csv
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import subprocess
import statistics
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugin"))

from board import Board
from components import Components, read_items
from compose import Composer
from handoff import check, project, thread_plan
from patch_paths import TurnPatches

TOOL = ROOT / "bin/codex-decision-tree"
PAUSED = dict(status="paused", reason="Owner paused", source="Owner status")
WAITING = dict(status="waiting", reason="No release", source="Version log")


def choice(text, *parents, **fields):
    return dict(
        decision=text,
        reason="Reason",
        impact="Effect",
        depends_on=list(parents),
        **fields,
    )


class Handoff(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.thread = str(uuid4())
        self.b = b = Board(self.home, self.thread, cwd=Path.cwd())
        b.toggle(True)
        b.record(
            dict(
                decisions=[
                    choice("Keep the original inputs"),
                    choice("Draft for review", 1),
                    choice("Release the review", 2),
                    choice("Recompute the statistic", 1, links=[3]),
                ]
            )
        )
        b.record(dict(decisions=[choice("Check individual groups", 4)]), origins=[3])
        b.record(
            dict(
                decisions=[],
                intents=[
                    dict(project=True, quote="Local only"),
                    dict(nodes=[2, 4], quote="Preserve originals"),
                    dict(nodes=[2], quote="Private draft rule"),
                ],
            ),
            texts=("Local only. Preserve originals. Private draft rule.",),
            turn="seed",
        )
        Composer(b).use((3,))

    def invoke(self, arg, text=None, success=True, endpoint=None):
        opts = ["--for", endpoint] if endpoint is not None else []
        result = subprocess.run(
            [TOOL, "--handoff", arg, *opts],
            text=True,
            input=text,
            capture_output=True,
            env=dict(CODEX_HOME=str(self.home), PATH="/usr/bin:/bin"),
        )
        if not success:
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("Traceback", result.stderr)
            self.assertFalse(result.stdout)
            return
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def record_files(self, *extra):
        patches = TurnPatches()
        for name, nodes in (
            ("safe.py", (1,)),
            ("joint.py", (2, 4)),
            ("draft.py", (2,)),
            *extra,
        ):
            patches.begin(dict(id=name, status="inProgress"), nodes)
            changes = [dict(path=name, kind=dict(type="update"))]
            patches.complete(
                Path.cwd(), dict(id=name, status="completed", changes=changes)
            )
        with self.b.write() as db:
            patches.store(db, "edit", self.b.files.workspace)

    def test_read_live_graph_filters_holds_links_origin_and_overlapping_files(self):
        self.record_files()
        plan = dict(thread=self.thread, work=["D03", "D05"], holds={"D02": PAUSED})
        old = self.b.db.read_bytes()
        packet = self.invoke("-", json.dumps(plan))
        self.assertEqual(
            packet["blocked"], [dict(id="D03", by=[dict(id="D02", **PAUSED)])]
        )
        data = packet["handoff"]
        self.assertEqual(data["work"], ["D05"])
        self.assertEqual(data["dependency_groups"], [["D01"], ["D04"], ["D05"]])
        self.assertEqual(data["past_patches"], [dict(path="safe.py", nodes=["D01"])])
        self.assertEqual(
            data["user_intent"],
            [
                dict(id="I01", revision=1, project=True, quote="Local only"),
                dict(id="I02", revision=1, nodes=["D04"], quote="Preserve originals"),
            ],
        )
        for forbidden in ("draft", "D02", "D03", "joint", "paused", "review"):
            self.assertNotIn(forbidden, json.dumps(data))
        self.assertEqual(Composer(self.b).work, (3,))
        self.assertEqual(old, self.b.db.read_bytes())
        ready = self.invoke(self.thread + "/D03+D05")
        self.assertEqual(ready["blocked"], [])
        self.assertIn("joint.py", str(ready["handoff"]))

    def test_one_tip_drops_sibling_inputs_and_upstream_output_dirs(self):
        tip = dict(write_under=["reports/check"])
        source = dict(
            path="data.zip", allowed_read_members=["tables/one.csv"], sha256="f" * 64
        )
        parent = dict(citation_only=["README · Table 1"], allowed_read=[source])
        plan = dict(
            thread=self.thread,
            work=["D02", "D04", "D05"],
            holds={"D02": PAUSED},
            access={
                "D01": dict(**parent, write_under=["parent"]),
                "D02": dict(allowed_read=[dict(path="private.csv")]),
                "D04": dict(write_under=["upstream"]),
                "D05": tip,
            },
        )
        text = json.dumps(plan)
        data = self.invoke("-", text, endpoint="D05")
        self.assertEqual(data["work"], ["D05"])
        self.assertEqual(data["access"], {"D01": parent, "D05": tip})
        self.assertNotIn("blocked", data)
        self.assertNotIn("private", json.dumps(data))
        self.assertEqual(
            self.invoke("-", text, endpoint="D04")["access"]["D04"],
            plan["access"]["D04"],
        )
        for endpoint in ("D01", "D02", "D03", "D02+D05", "D99"):
            self.invoke("-", text, success=False, endpoint=endpoint)
        self.assertEqual(
            self.invoke(self.thread + "/D03+D05", endpoint="D05")["work"], ["D05"]
        )

    def test_independent_scopes_must_agree_before_combining(self):
        data = dict(path="bundle.zip", allowed_read_members=["a", "b"])
        plan = dict(
            work=["study", "test"],
            nodes={
                "study": dict(text="Summarize the two tables"),
                "test": dict(text="Test the archive reader"),
            },
            access={
                "study": dict(allowed_read=[data]),
                "test": dict(allowed_read=[dict(path="bundle.zip")]),
            },
        )
        self.invoke("-", json.dumps(plan), success=False)
        self.assertEqual(
            self.invoke("-", json.dumps(plan), endpoint="study")["access"],
            {"study": plan["access"]["study"]},
        )
        plan["access"]["test"]["allowed_read"] = [
            dict(data, allowed_read_members=["b", "a"])
        ]
        self.assertEqual(
            project(plan)["handoff"]["access"]["test"], plan["access"]["study"]
        )
        for invalid in (
            dict(path="../x"),
            dict(path="/tmp/y"),
            dict(path="C:/users/a"),
            dict(path="data", sha256="bad"),
            dict(path="a", secret=True),
            dict(data, allowed_read_members=[]),
            dict(data, allowed_read_members=["../readme"]),
            dict(data, allowed_read_members=["b", "b"]),
            dict(data, allowed_read_members=["a\\b"]),
        ):
            plan["access"]["study"]["allowed_read"] = [invalid]
            with self.assertRaises(ValueError):
                project(plan)

    def test_standalone_read_scope_stays_with_its_owners(self):
        plan = dict(
            work=["locked", "ready", "second"],
            nodes={
                "locked": dict(text="Embargoed"),
                "ready": dict(
                    text="First check", depends_on=["input"], links=["locked"]
                ),
                "input": dict(text="Validation"),
                "second": dict(text="Other work"),
            },
            holds={"locked": PAUSED},
            access={
                "input": dict(
                    allowed_read=[dict(path="reports.json")], write_under=["old"]
                ),
                "ready": dict(write_under=["new"]),
                "second": dict(write_under=["elsewhere"]),
                "locked": dict(citation_only=["confidential"]),
            },
        )
        packet = self.invoke("-", json.dumps(plan), endpoint="ready")
        self.assertEqual(set(packet["nodes"]), {"ready", "input"})
        self.assertEqual(
            packet["access"],
            {
                "input": dict(allowed_read=[dict(path="reports.json")]),
                "ready": dict(write_under=["new"]),
            },
        )
        self.invoke("-", json.dumps(plan), endpoint="locked", success=False)
        self.invoke("-", json.dumps(plan), endpoint="input", success=False)
        for key, value in (
            ("write_under", ["../"]),
            ("write_under", "reports"),
            ("allowed_reads", []),
            ("citation_only", [None]),
        ):
            plan["access"]["ready"] = {key: value}
            with self.assertRaises(ValueError):
                project(plan)

    def test_real_review_blocks_dependents_only_and_off_cannot_be_reopened(self):
        self.b.record(
            dict(decisions=[dict(choice("Revise the draft", 1), id=2, revision=1)]),
            turn="change",
        )
        data = self.invoke(self.thread + "/D03+D05")
        self.assertEqual(data["blocked"][0]["by"][0]["status"], "needs_review")
        self.assertEqual(data["handoff"]["work"], ["D05"])
        self.assertIsNone(self.invoke(self.thread + "/D03")["handoff"])
        self.b.disable_native()
        self.invoke(self.thread + "/D05", success=False)
        self.assertTrue(self.b.stock.is_file())
        self.assertFalse(self.b.enabled)

    def verify(self, plan, packet, status):
        sent = self.home / "sent.json"
        sent.write_text(json.dumps(packet))
        result = subprocess.run(
            [TOOL, "--handoff", "-", "--check", sent],
            input=json.dumps(plan),
            text=True,
            capture_output=True,
            env=dict(CODEX_HOME=str(self.home), PATH="/usr/bin:/bin"),
        )
        self.assertEqual(
            result.returncode, 0 if status == "current" else 1, result.stderr
        )
        data = json.loads(result.stdout)
        self.assertEqual(data["status"], status)
        return data

    def test_check_saved_versions_excludes_navigation_and_other_owners(self):
        b = self.b
        plan = dict(thread=self.thread, work=["D02", "D05"], holds={"D02": PAUSED})
        previous = self.invoke("-", json.dumps(plan), endpoint="D05")
        self.assertEqual(previous["thread"], self.thread)
        self.assertEqual(set(previous["path_versions"]), {"D01", "D04", "D05"})
        b.change(b.rows[1], processed=True, aligned=True)
        updated = self.invoke("-", json.dumps(plan), endpoint="D05")
        self.assertTrue(
            next(r for r in updated["choices"] if r["id"] == "D01")["aligned"]
        )
        self.verify(plan, previous, "current")
        self.assertEqual(updated["path_versions"], previous["path_versions"])
        b.record(dict(decisions=[dict(id=5, revision=1, links=[2])]))
        self.assertNotEqual(b.rows[5]["revision"], 1)
        b.record(
            dict(
                decisions=[],
                intents=[
                    dict(
                        id=2,
                        revision=1,
                        nodes=[2],
                        retire=True,
                        release_quote="Release only the draft rule.",
                    )
                ],
            ),
            texts=("Release only the draft rule.",),
            turn="draft",
        )
        self.verify(plan, previous, "current")
        b.record(
            dict(
                decisions=[],
                intents=[
                    dict(
                        id=2,
                        revision=2,
                        retire=True,
                        release_quote="Lift that restriction.",
                    )
                ],
            ),
            texts=("Lift that restriction.",),
            turn="lift",
        )
        data = self.verify(plan, previous, "changed")
        changes = {row["field"]: row for row in data["changes"]}
        self.assertEqual(changes["path_versions"]["owners"], ["D04", "D05"])
        self.assertIn("released_intent", changes)
        self.assertIn("user_intent", changes)
        self.assertNotIn("restriction", str(data))
        snapshot = self.invoke("-", json.dumps(plan), endpoint="D05")
        self.assertEqual(snapshot["released_intent"]["nodes"], ["D04"])
        b.revert_turns({"lift"})
        self.verify(plan, previous, "current")
        b.record(
            dict(decisions=[dict(choice("Revise the statistic", 1), id=4, revision=1)]),
            turn="edit",
        )
        self.assertEqual(self.verify(plan, previous, "blocked")["by"][0]["id"], "D05")
        self.verify(dict(plan, work=["D02"]), previous, "unavailable")

    def test_reorder_preserves_selected_note_and_regenerates_file_hints(self):
        b = self.b
        b.record(dict(decisions=[choice("Join reports", 3, 5)]))
        parts = Components(b)
        parts.add(6, b.rows[6], "Review both tables")
        parts.add(6, b.rows[6], "Private sibling")
        self.record_files(("review.py", (3,)), ("groups.py", (5,)))
        plan = dict(thread=self.thread, work=["C01"])
        before = self.invoke(self.thread + "/C01", endpoint="C01")
        self.assertNotIn("Private sibling", str(before))
        b.record(dict(decisions=[dict(id=6, revision=1, depends_on=[5, 3])]))
        current = self.invoke(self.thread + "/C01", endpoint="C01")
        self.assertNotEqual(before["dependency_groups"], current["dependency_groups"])
        self.assertNotEqual(before["past_patches"], current["past_patches"])
        self.assertEqual(before["material"], current["material"])
        self.verify(plan, before, "current")
        self.verify(plan, current, "current")
        with patch.dict("os.environ", CODEX_HOME=str(self.home)):
            for field in (
                "past_patches",
                "dependency_groups",
                "choices",
                "user_intent",
            ):
                with self.subTest(field=field):
                    altered = deepcopy(before)
                    altered[field].reverse()
                    self.assertEqual(
                        check(plan, altered)["changes"], [dict(field=field)]
                    )
            altered = deepcopy(before)
            altered["material"][0]["note"] = "Changed note"
            self.assertEqual(
                check(plan, altered)["changes"],
                [dict(field="material", owners=["C01"])],
            )
        self.assertEqual(Composer(b).work, (3,))

    def test_independent_plan_keeps_its_declared_order(self):
        plan = dict(
            work=["chart"],
            nodes=dict(
                score=dict(text="Estimate"),
                reference=dict(text="Reference"),
                chart=dict(text="Plot", depends_on=["score", "reference"]),
            ),
        )
        before = project(plan)["handoff"]
        plan["nodes"]["chart"]["depends_on"].reverse()
        self.assertEqual(check(plan, before)["status"], "changed")

    def test_check_projects_compares_only_the_actual_endpoint(self):
        source = dict(
            path="folds.zip",
            allowed_read_members=["train.csv"],
            member_sha256={"train.csv": "0" * 64},
            fields={"group": "same person across visits"},
        )
        plan = dict(
            workspace="report",
            work=["fit", "release"],
            nodes={
                "data": dict(text="Preprocessed records"),
                "fit": dict(text="Fit a baseline", depends_on=["data"]),
                "release": dict(text="Create the final model"),
            },
            access={
                "data": dict(allowed_read=[source], write_under=["archive"]),
                "fit": dict(write_under=["results"]),
            },
        )
        previous = self.invoke("-", json.dumps(plan), endpoint="fit")
        plan["nodes"]["release"]["text"] = "Change a different model"
        plan["nodes"]["fit"]["links"] = ["release"]
        plan["access"]["data"]["write_under"] = ["elsewhere"]
        self.verify(plan, previous, "current")
        for field, value in (
            ("fields", {"group": "site identifier"}),
            ("allowed_read_members", ["train.csv", "other.csv"]),
            ("member_sha256", {"train.csv": "1" * 64}),
        ):
            with patch.dict(source, {field: value}):
                data = check(plan, previous)
                self.assertEqual(
                    data["changes"], [dict(field="access", owners=["data"])]
                )
        plan["access"]["fit"]["write_under"] = ["new"]
        data = self.verify(plan, previous, "changed")
        self.assertEqual(data["changes"], [dict(field="access", owners=["fit"])])
        plan["holds"] = {"data": WAITING}
        self.assertEqual(
            self.verify(plan, previous, "blocked")["by"], [dict(id="data", **WAITING)]
        )
        for bad in ({"test.csv": "f" * 64}, {"train.csv": "NO"}, {}):
            with patch.dict(plan, holds={}), patch.dict(source, member_sha256=bad):
                with self.assertRaises(ValueError):
                    check(plan, previous)

    def test_material_is_explicit_scoped_and_current(self):
        parts = Components(self.b)
        one = parts.add(4, self.b.rows[4], "Selected")
        parts.add(one, self.b.rows[4], "Child")
        parts.add(4, self.b.rows[4], "Sibling")
        joint = parts.add(
            4, self.b.rows[4], "Question from another path", also=[(2, self.b.rows[2])]
        )
        parts.add(joint, self.b.rows[4], "Copy the joined material")
        data = self.invoke(self.thread + "/C02")["handoff"]
        self.assertEqual(
            [item["note"] for item in data["material"]], ["Child", "Selected"]
        )
        self.assertNotIn("Sibling", json.dumps(data))
        plan = dict(thread=self.thread, work=["C02", "D05"], holds={"C01": WAITING})
        self.assertEqual(self.invoke("-", json.dumps(plan))["handoff"]["work"], ["D05"])
        hidden = self.invoke(self.thread + "/C04")["handoff"]
        self.assertNotIn("Question", str(hidden))
        self.assertIn("outside_selection", str(hidden))
        restricted = self.invoke(
            "-",
            json.dumps(
                dict(
                    thread=self.thread,
                    work=["C04", "C05"],
                    access={
                        "C04": dict(citation_only=["sensitive"]),
                        "C05": dict(allowed_read=[dict(path="private")]),
                    },
                )
            ),
        )
        self.assertNotIn("Copy", str(restricted))
        self.assertNotIn("access", restricted["handoff"])
        self.assertIn("Copy", str(self.invoke(self.thread + "/C05+D02")))

    def test_concurrent_update_is_rejected(self):
        Components(self.b).add(4, self.b.rows[4], "Input note")

        def update(board):
            items = read_items(board)
            self.b.record(dict(decisions=[choice("Concurrent edit")]))
            return items

        with patch("handoff.read_items", side_effect=update):
            with self.assertRaisesRegex(ValueError, "Graph changed"):
                thread_plan(self.home, dict(thread=self.thread, work=["C01"]))

    def test_local_assignments_do_not_start_the_chat_runtime(self):
        # A fresh process catches transitive imports that this suite already
        # loaded to create the saved graph.
        script = """
import sys
sys.path.insert(0, sys.argv.pop(1))
sys.modules["compose"] = sys.modules["bridge"] = None
if sys.argv[1] == "-":
    sys.modules["board"] = None
import handoff
sys.exit(handoff.main())
"""
        plan = (ROOT / "docs/validation/handoff.json").read_text()
        for arg, text in (("-", plan), (self.thread + "/D03", None)):
            packet = subprocess.check_output(
                [sys.executable, "-IS", "-c", script, str(ROOT / "plugin"), arg],
                env=dict(CODEX_HOME=str(self.home), PATH="/usr/bin:/bin"),
                text=True,
                input=text,
            )
            self.assertEqual(json.loads(packet), self.invoke(arg, text))

    def test_workspace_project_with_explicit_evidence_and_a_waiting_owner(self):
        plan = dict(
            work=["publication", "analysis"],
            nodes={
                "owner": dict(text="Confidential earlier review"),
                "release": dict(text="Assign the next draft", depends_on=["owner"]),
                "publication": dict(text="Invite readers", depends_on=["release"]),
                "source": dict(
                    kind="evidence", text="Frozen input", files=["folds.json"]
                ),
                "analysis": dict(
                    text="Test transfer", depends_on=["source"], links=["release"]
                ),
            },
            holds={"owner": PAUSED, "release": WAITING},
        )
        f = self.home / "handoff.json"
        f.write_text(json.dumps(plan))
        out = self.invoke(str(f))
        self.assertEqual(
            out["blocked"][0]["by"],
            [dict(id="release", **WAITING), dict(id="owner", **PAUSED)],
        )
        self.assertNotIn("Confidential", json.dumps(out))
        self.assertNotIn("release", json.dumps(out["handoff"]))
        self.assertEqual(out["handoff"]["nodes"]["source"], plan["nodes"]["source"])
        plan["holds"]["owner"]["status"] = "ready"
        self.invoke("-", json.dumps(plan), success=False)
        self.invoke("-", '{"work":[],"work":["bad"]}', success=False)
        self.invoke(self.thread + "/D01+D99", success=False)
        self.invoke(self.thread + "/D01+D01", success=False)
        for filename in ("../data.txt", "/etc/file", ".env", "unverified/../file"):
            with self.assertRaises(ValueError):
                project(
                    dict(work=["a"], nodes={"a": dict(text="test", files=[filename])})
                )

    def test_offline_example_matches_the_recorded_predictions(self):
        planfile = ROOT / "docs/validation/handoff.json"
        sent = self.invoke(str(planfile), endpoint="score")
        self.assertEqual(set(sent["nodes"]), {"recording", "split", "score"})
        self.assertNotIn("publish", str(sent))
        (data,) = sent["access"]["recording"]["allowed_read"]
        self.assertEqual(data["path"], "docs/validation/predictions.csv")
        source = ROOT / data["path"]
        self.assertEqual(
            hashlib.sha256(source.read_bytes()).hexdigest(), data["sha256"]
        )
        people = {}
        with source.open() as stream:
            for row in csv.DictReader(stream):
                people.setdefault(row["participant"], []).append(
                    row["person_prediction"] == row["actual"]
                )
        self.assertEqual((len(people), sum(map(len, people.values()))), (21, 7352))
        self.assertEqual(
            f"{statistics.mean(map(statistics.mean,people.values())):.2%}", "93.79%"
        )
        self.assertEqual(
            f"{statistics.mean(x for v in people.values() for x in v):.2%}", "93.85%"
        )
        plan = json.loads(planfile.read_text())
        self.assertEqual(check(plan, sent)["status"], "current")
        plan["nodes"]["score"]["text"] = "Give each window one vote."
        self.assertEqual(
            check(plan, sent)["changes"], [dict(field="nodes", owners=["score"])]
        )
        self.invoke(str(planfile), endpoint="publish", success=False)


if __name__ == "__main__":
    unittest.main()
