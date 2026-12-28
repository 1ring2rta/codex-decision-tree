"""Refresh one stale report through its current work plan, without rewriting it."""

from contextlib import chdir
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "plugin"), str(ROOT / "tests")]

import agent_results
from board import Board
from components import Components
from compose import Composer
from handoff import (
    AssignmentChanged,
    PlanFile,
    Refresh,
    change_result,
    check,
    recheck,
    select,
)
from handoff_test import PAUSED, TOOL, WAITING, choice
import verify_inputs


class RefreshPlan(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(chdir(self.root))
        self.enterContext(patch.dict(os.environ, CODEX_HOME=str(self.root)))
        self.path = Path("scores.csv")
        self.path.write_bytes(b"test")
        self.file = dict(path=self.path.name, sha256=sha256(b"test").hexdigest())

    def cli(self, *args, status=0, data=None):
        p = subprocess.run(
            [TOOL, "--handoff", *args], capture_output=True, input=data, timeout=12
        )
        self.assertEqual(p.returncode, status, p.stderr)
        self.assertNotIn(b"Traceback", p.stderr)
        if status == 2:
            self.assertFalse(p.stdout)
            return
        self.assertFalse(p.stderr)
        return p.stdout

    def offline(self):
        plan = dict(
            work=["mean", "gap", "chart", "audit", "release"],
            nodes={
                "data": dict(text="Use the recorded predictions"),
                "mean": dict(text="Compute accuracy", depends_on=["data"]),
                "gap": dict(text="Compare accuracy", depends_on=["mean"]),
                "chart": dict(text="Plot the gap", depends_on=["gap"]),
                "audit": dict(text="Private audit", links=["mean"]),
                "release": dict(text="Publication", depends_on=["chart"]),
            },
            access={
                "mean": dict(write_under=["scores"]),
                "data": dict(allowed_read=[self.file], write_under=["raw"]),
                "audit": dict(allowed_read=[dict(path="private.csv")]),
                "chart": dict(write_under=["figures"]),
            },
            holds={"release": PAUSED},
        )
        for name in ("mean", "gap", "chart", "audit"):
            plan = change_result(
                plan, select(plan, name)["handoff"], "Original " + name
            )
        plan["work"] = ["release", "chart", "audit"]
        plan["nodes"]["mean"]["text"] = "Give each participant equal weight"
        return plan

    def test_cli_round_trip_only_uses_the_original_plan(self):
        plan = self.offline()
        initial = deepcopy(plan)
        audit = select(plan, "audit")["handoff"]
        file = Path("plan.json")
        file.write_text(json.dumps(plan))
        self.cli(file, "--for", "mean", status=2)
        self.cli(file, "--refresh", "gap", status=2)
        self.cli(file, "--refresh", "mean", "--for", "chart", status=2)
        self.cli(file, "--refresh", "audit", status=2)
        for i, node in enumerate(("mean", "gap", "chart")):
            self.assertEqual(json.loads(self.cli(file))["refresh_first"], [node])
            args = (file, "--refresh", node)
            raw = self.cli(*args)
            packet = json.loads(raw)
            self.assertEqual(packet, select(dict(plan, work=[node]))["handoff"])
            self.assertNotIn("private", str(packet))
            self.assertNotIn("refresh_first", packet)
            self.assertNotIn("release", str(packet))
            if i == 0:
                self.assertEqual(
                    packet["access"],
                    {
                        "mean": dict(write_under=["scores"]),
                        "data": dict(allowed_read=[self.file]),
                    },
                )
            else:
                self.assertNotIn(
                    "scores", str(packet.get("access", {}).get("mean", {}))
                )
            sent = Path(node + ".json")
            sent.write_bytes(raw)
            receipt = json.loads(self.cli(*args, "--check", sent, "--verify-inputs"))
            self.assertEqual(receipt["status"], "current")
            if i == 0:
                self.cli(file, "--attach", sent, status=2, data=b"Old scope")
                self.cli(*args, "--detach", sent, status=2)
                self.cli(
                    file,
                    "--refresh",
                    "gap",
                    "--attach",
                    sent,
                    status=2,
                    data=b"Different scope",
                )
            plan = json.loads(
                self.cli(
                    *args,
                    "--attach",
                    sent,
                    "--verify-inputs",
                    data=("New " + node).encode()
                )
            )
            self.assertEqual(plan["work"], initial["work"])
            self.assertEqual(plan["holds"], initial["holds"])
            self.assertEqual(select(plan, "audit")["handoff"], audit)
            file.write_text(json.dumps(plan))
            self.cli(*args, status=2)
            self.cli(*args, "--attach", sent, status=2, data=b"Too late")
            verified = json.loads(self.cli(*args, "--recheck", sent))
            self.assertEqual(verified["packet_sha256"], sha256(raw).hexdigest())
            self.assertEqual(verified["status"], "current")
        self.assertNotIn("refresh_first", select(plan))
        self.assertEqual(select(plan)["blocked"], select(initial)["blocked"])
        self.path.write_bytes(b"changed")
        receipt = json.loads(
            self.cli(
                file,
                "--refresh",
                "mean",
                "--recheck",
                "mean.json",
                "--withdraw-changed",
            )
        )
        self.assertEqual(receipt["status"], "withdrawn")
        self.assertEqual(receipt["plan"]["work"], plan["work"])
        self.assertEqual(select(receipt["plan"])["refresh_first"], ["gap"])

    def test_cycle_start_recomputed_after_every_return(self):
        plan = dict(
            work=["a", "b", "c"],
            nodes={
                "a": dict(text="Sample", depends_on=["b"]),
                "b": dict(text="Balance", depends_on=["a"]),
                "c": dict(text="Compare", depends_on=["b"]),
            },
        )
        for n in plan["work"]:
            plan = change_result(plan, select(plan, n)["handoff"], "Old " + n)
        plan["work"] = ["c"]
        plan["nodes"]["a"]["text"] = "Stratified sample"
        for n in ("a", "b", "c"):
            self.assertEqual(select(plan)["refresh_first"], [n])
            for other in set(plan["nodes"]) - {n}:
                self.assertIsNone(select(plan, refresh=Refresh(other))["handoff"])
            route = Refresh(n)
            packet = select(plan, refresh=route)["handoff"]
            plan = change_result(plan, packet, "New " + n, refresh=route)
        self.assertNotIn("refresh_first", select(plan))

    def test_only_current_paths_can_be_verified(self):
        plan = self.offline()
        route = Refresh("mean")
        packet = select(plan, refresh=route)["handoff"]
        for branch in (["audit"], ["release"]):
            changed = dict(plan, work=branch)
            with patch.object(verify_inputs, "verify", side_effect=AssertionError):
                self.assertNotIn("refresh_first", select(changed))
                self.assertEqual(
                    check(changed, packet, refresh=route, verify_inputs=True)["status"],
                    "unavailable",
                )
                with self.assertRaises(AssignmentChanged):
                    change_result(
                        plan, packet, "Late", refresh=route, reload_plan=lambda: changed
                    )
        delayed = dict(plan, holds={**plan["holds"], "gap": WAITING})
        for fn in (check, change_result):
            kwargs = dict(
                verify_inputs=True, refresh=route, reload_plan=lambda: delayed
            )
            if fn == check:
                self.assertEqual(fn(plan, packet, **kwargs)["status"], "unavailable")
            else:
                with self.assertRaises(AssignmentChanged):
                    fn(plan, packet, "Delayed", **kwargs)
        # Another active route to the same prerequisite still admits it.
        joint = dict(plan, work=["chart", "gap"], holds={"chart": PAUSED})
        self.assertEqual(select(joint, refresh=route)["handoff"], packet)

    def test_merge_preserves_an_independent_return_but_rejects_a_changed_destination(
        self,
    ):
        plan = self.offline()
        route = Refresh("mean")
        sent = select(plan, refresh=route)["handoff"]
        sibling = change_result(
            plan, select(plan, "audit")["handoff"], "Updated labels"
        )
        both = change_result(
            plan, sent, "Recomputed mean", refresh=route, reload_plan=lambda: sibling
        )
        self.assertEqual(both["results"]["audit"], sibling["results"]["audit"])
        moved = deepcopy(plan)
        moved["access"]["mean"]["write_under"] = ["moved-output"]
        with patch.object(verify_inputs, "verify", side_effect=AssertionError):
            receipt = check(moved, sent, refresh=route, verify_inputs=True)
            self.assertEqual(receipt["status"], "changed")
            self.assertNotIn("moved-output", str(receipt))
            with self.assertRaises(AssignmentChanged):
                change_result(
                    plan, sent, "Late", refresh=route, reload_plan=lambda: moved
                )

    def saved(self):
        b = Board(self.root, str(uuid4()), cwd=self.root)
        b.toggle(True)
        b.record(
            dict(
                decisions=[
                    choice("Record the window labels"),
                    choice("Score", 1),
                    choice("Compare", 2),
                    choice("Plot", 3),
                    choice("Audit", 1, links=[2]),
                    choice("Independent score", 1),
                ]
            )
        )
        plan = dict(
            thread=b.thread,
            work=["D04", "D05"],
            access={
                "D01": dict(allowed_read=[self.file]),
                "D02": dict(write_under=["scores"]),
                "D04": dict(allowed_read=[dict(path="chart.txt")]),
                "D05": dict(write_under=["private"]),
            },
        )
        for n in ("D02", "D03", "D06"):
            task = dict(plan, work=[n])
            change_result(task, select(task)["handoff"], "Prior " + n)
        b.refresh()
        c = Composer(b)
        c.use([5])
        return b, c, plan

    def expire(self, b):
        quote = "Apply participant weights"
        b.record(
            dict(decisions=[], intents=[dict(quote=quote, nodes=[2, 6])]),
            turn="rule",
            texts=(quote,),
        )
        b.refresh()

    def test_live_edit_after_file_read_removes_the_only_route(self):
        b, c, plan = self.saved()
        self.expire(b)
        route = Refresh("D02")
        packet = select(plan, refresh=route)["handoff"]
        old = b.results[2]
        original = verify_inputs.sha256

        def intervene(stream):
            actual = original(stream)
            b.record(dict(decisions=[dict(id=4, revision=1, depends_on=[6])]))
            return actual

        with patch.object(verify_inputs, "sha256", intervene), self.assertRaises(
            AssignmentChanged
        ):
            change_result(
                plan, packet, "Late result", refresh=route, verify_inputs=True
            )
        b.refresh()
        self.assertEqual(b.results[2], old)
        self.assertEqual(Composer(b).work, c.work)
        self.assertIsNone(select(plan, refresh=route)["handoff"])

    def test_pause_during_board_write_rolls_back_only_the_return(self):
        b, c, plan = self.saved()
        self.expire(b)
        route = Refresh("D02")
        packet = select(plan, refresh=route)["handoff"]
        target = Path("plan.json")
        target.write_text(json.dumps(plan))
        reader = PlanFile(target)
        before = deepcopy(b.results)
        original = agent_results.append

        def pause(*args, **kwargs):
            original(*args, **kwargs)
            target.write_text(json.dumps(dict(plan, holds={"D04": PAUSED})))

        with patch.object(agent_results, "append", pause), self.assertRaises(
            AssignmentChanged
        ):
            change_result(
                reader(), packet, "Already paused", refresh=route, reload_plan=reader
            )
        b.refresh()
        self.assertEqual(before, b.results)
        self.assertEqual(Composer(b).work, c.work)
        self.assertNotIn("refresh_first", select(reader()))
        self.assertEqual(select(plan)["refresh_first"], ["D02"])

    def test_note_allows_its_causal_inputs_without_sharing_the_note(self):
        b, c, plan = self.saved()
        Components(b).add(4, b.rows[4], "Private comparison", also=[(6, b.rows[6])])
        plan["work"] = ["C01"]
        plan["access"]["C01"] = dict(write_under=["draft"])
        self.expire(b)
        self.assertEqual(select(plan)["refresh_first"], ["D02"])
        self.assertIsNone(select(plan, refresh=Refresh("D06"))["handoff"])
        with self.assertRaisesRegex(ValueError, "Only a decision"):
            select(plan, refresh=Refresh("C01"))
        route = Refresh("D02")
        packet = select(plan, refresh=route)["handoff"]
        self.assertEqual(packet, select(dict(plan, work=["D02"]))["handoff"])
        self.assertNotIn("material", packet)
        self.assertNotIn("draft", str(packet))
        change_result(plan, packet, "Reviewed", refresh=route)
        self.assertEqual(select(plan)["refresh_first"], ["D03"])
        self.assertEqual(Composer(b).work, c.work)

    def test_older_packet_cannot_withdraw_a_new_report(self):
        plan = self.offline()
        route = Refresh("mean")
        packet = select(plan, refresh=route)["handoff"]
        plan = change_result(plan, packet, "First update", refresh=route)
        plan["nodes"]["mean"]["text"] = "Use balanced accuracy"
        fresh = select(plan, refresh=route)["handoff"]
        plan = change_result(plan, fresh, "Second update", refresh=route)
        self.path.write_bytes(b"changed")
        with patch.object(verify_inputs, "verify", side_effect=AssertionError):
            receipt = recheck(plan, packet, refresh=route, withdraw_changed=True)
            self.assertEqual(receipt["reason"], "different_assignment")
            self.assertNotIn("plan", receipt)
            paused = dict(plan, holds={"chart": PAUSED, "release": PAUSED})
            self.assertEqual(
                recheck(paused, fresh, refresh=route, withdraw_changed=True)["status"],
                "unavailable",
            )
        self.assertEqual(plan["results"]["mean"]["text"], "Second update")

    def test_pending_owners_only_route_to_lost_citations(self):
        b, c, plan = self.saved()
        sent = select(plan, "D04")["handoff"]
        row = b.rows[4]
        b.record(
            dict(
                decisions=[
                    dict(
                        row["value"],
                        id=4,
                        revision=row["revision"],
                        depends_on=[3, 6],
                        uses_results=[3],
                    )
                ]
            ),
            received_results=agent_results.received(sent),
        )
        self.expire(b)
        b.prepare_results()
        audit = select(plan, "D05")["handoff"]
        review = b.reviews.pending(4)
        self.assertEqual(review, [4])
        blocked = dict(plan, work=["D04"])
        stored = b.db.read_bytes()
        view = select(blocked)
        self.assertIsNone(view["handoff"])
        self.assertEqual(view["refresh_first"], ["D02"])
        self.assertIsNone(select(plan, refresh=Refresh("D06"))["handoff"])
        for n in ("D01", "D02", "D03", "D04"):
            paused = dict(plan, holds={n: PAUSED})
            self.assertNotIn("refresh_first", select(paused))
            self.assertIsNone(select(paused, refresh=Refresh("D02"))["handoff"])
        self.assertEqual(b.db.read_bytes(), stored)
        for n in ("D02", "D03"):
            route = Refresh(n)
            self.assertEqual(select(plan)["refresh_first"], [n])
            packet = select(plan, refresh=route)["handoff"]
            self.assertEqual(packet, select(dict(plan, work=[n]))["handoff"])
            self.assertNotIn("D06", str(packet))
            self.assertNotIn("chart.txt", str(packet))
            self.assertEqual(check(plan, packet, refresh=route)["status"], "current")
            result = change_result(
                plan, packet, "Now " + n, refresh=route, verify_inputs=True
            )
            self.assertEqual(result, dict(status="attached", work=[n]))
            b.refresh()
            self.assertEqual(b.reviews.pending(4), review)
            self.assertEqual(select(plan, "D05")["handoff"], audit)
            self.assertEqual(recheck(plan, packet, refresh=route)["status"], "current")
        self.assertNotIn("refresh_first", select(plan))
        self.assertIsNone(select(blocked)["handoff"])
        self.assertEqual(Composer(b).work, c.work)
        elsewhere = self.root / "other"
        elsewhere.mkdir()
        with chdir(elsewhere), patch.object(
            verify_inputs, "verify", side_effect=AssertionError
        ):
            self.assertIsNone(select(plan, refresh=route)["handoff"])
            self.assertEqual(
                recheck(plan, packet, refresh=route)["status"], "unavailable"
            )


if __name__ == "__main__":
    unittest.main()
