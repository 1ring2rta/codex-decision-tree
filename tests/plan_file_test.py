"""Read an owner's current plan when a report arrives or a file check ends."""

from contextlib import chdir
from copy import deepcopy
from hashlib import sha256
from io import StringIO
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
from compose import Composer
import handoff
from handoff import PlanFile, change_result, check, recheck, select
from handoff_test import PAUSED, TOOL, choice
import verify_inputs


class PlanChanges(unittest.TestCase):
    def setUp(self):
        home = self.enterContext(TemporaryDirectory())
        self.enterContext(chdir(home))
        self.enterContext(patch.dict(os.environ, CODEX_HOME=home))
        self.file = Path("plan.json")
        self.source = PlanFile(self.file)
        self.plan = json.loads((ROOT / "docs/validation/handoff.json").read_text())
        self.board = Board(Path(home), str(uuid4()), cwd=Path(home))
        self.board.toggle(True)
        self.board.record(
            dict(
                decisions=[
                    choice("Average by participant"),
                    choice("Show the mean", 1),
                    choice("Audit labels"),
                ]
            )
        )
        self.report = dict(thread=self.board.thread, work=["D01", "D03"])
        self.data = Path("metric.csv")
        self.data.write_text("mean\n0.95\n")
        read = dict(
            path=self.data.name,
            sha256=sha256(self.data.read_bytes()).hexdigest(),
        )
        self.report["access"] = {"D01": dict(allowed_read=[read])}
        self.plan["access"] = {"score": dict(allowed_read=[read])}

    def write(self, plan):
        other = self.file.with_suffix(".tmp")
        other.write_text(json.dumps(plan))
        other.replace(self.file)

    def test_plan_is_read_after_the_worker_packet_or_summary(self):
        self.write(self.report)
        issued = select(self.report, "D01")["handoff"]
        packet = Path("issued.json")
        packet.write_text(json.dumps(issued))
        updated = dict(self.report, holds={"D01": PAUSED})
        original = handoff.load_json

        def arrival(path, **opts):
            result = original(path, **opts)
            if path == str(packet):
                self.write(updated)
            return result

        with patch.object(handoff, "load_json", arrival), patch.object(
            verify_inputs, "regular_file", side_effect=AssertionError
        ), patch.object(
            sys,
            "argv",
            ["handoff", str(self.file), "--check", str(packet), "--verify-inputs"],
        ), patch(
            "sys.stdout", new_callable=StringIO
        ) as output:
            self.assertEqual(handoff.main(), 1)
            self.assertEqual(json.loads(output.getvalue())["status"], "blocked")

        self.write(self.report)

        def finish(_):
            self.write(updated)
            return "Late result"

        with patch.object(handoff, "read_summary", finish), patch.object(
            sys, "argv", ["handoff", str(self.file), "--attach", str(packet)]
        ), patch("sys.stderr", new_callable=StringIO) as error, self.assertRaises(
            SystemExit
        ) as exit_code:
            handoff.main()
        self.assertEqual(exit_code.exception.code, 2)
        self.assertIn("blocked", error.getvalue())
        self.assertNotIn("agent_results", select(self.report, "D01")["handoff"])

    def test_changed_plan_after_the_last_byte_discards_the_receipt(self):
        original = verify_inputs.sha256
        for change, status in [
            (dict(holds={"D01": PAUSED}), "blocked"),
            (dict(access={}), "changed"),
            (dict(work=["D03"]), "unavailable"),
        ]:
            with self.subTest(status=status):
                self.write(self.report)
                plan = self.source()
                packet = select(plan, "D01")["handoff"]

                def edit(stream):
                    result = original(stream)
                    self.write(dict(self.report, **change))
                    return result

                with patch.object(verify_inputs, "sha256", side_effect=edit) as reads:
                    receipt = check(
                        plan, packet, verify_inputs=True, reload_plan=self.source
                    )
                self.assertEqual(reads.call_count, 1)
                self.assertEqual(receipt, check(self.source(), packet))
                self.assertEqual(receipt["status"], status)
                self.assertNotIn("inputs", receipt)

    def test_unrelated_edit_survives_in_the_updated_standalone_plan(self):
        self.write(self.plan)
        plan = self.source()
        issued = select(plan, "score")["handoff"]
        other = deepcopy(plan)
        other["nodes"]["inspect"]["text"] = "Use the new audit procedure"
        original = verify_inputs.sha256

        def edit(stream):
            self.write(other)
            return original(stream)

        with patch.object(verify_inputs, "sha256", side_effect=edit) as reads:
            result = change_result(
                plan, issued, "Checked", verify_inputs=True, reload_plan=self.source
            )
        self.assertEqual(reads.call_count, 1)
        self.assertEqual(result["nodes"], other["nodes"])
        self.assertEqual(json.loads(self.file.read_text()), other)
        self.assertEqual(result["results"]["score"]["text"], "Checked")
        self.assertNotIn("results", plan)

    def test_commit_rolls_back_a_report_and_its_reviews_together(self):
        self.write(self.report)
        sent = select(self.report, "D01")["handoff"]
        change_result(self.report, sent, "Initial measurement")
        view = Composer(self.board)
        view.use([2])
        view.project("plot", 128000)
        self.board.record(
            dict(decisions=[choice("Center chart", 2, uses_results=[1])]),
            received_results=view.cache.basis.results,
        )
        insert = agent_results.append
        calls = []

        def owner_update(*args):
            insert(*args)
            calls.append(1)
            self.write(dict(self.report, holds={"D01": PAUSED}))

        active = select(self.report, "D01")["handoff"]
        with patch.object(
            agent_results, "append", owner_update
        ), self.assertRaisesRegex(handoff.AssignmentChanged, "blocked"):
            change_result(self.source(), active, None, reload_plan=self.source)
        self.assertEqual(len(calls), 1)
        self.assertEqual(select(self.report, "D01")["handoff"], active)
        self.board.refresh()
        self.assertFalse(self.board.reviews.pending(4))
        self.assertEqual(Composer(self.board).work, (2,))

    def test_unrelated_pause_during_commit_reuses_one_file_check(self):
        self.write(self.report)
        issued = select(self.report, "D01")["handoff"]
        insert = agent_results.append
        moved = dict(self.report, holds={"D03": PAUSED})

        calls = []

        def move_once(*args):
            calls.append(1)
            insert(*args)
            if len(calls) == 1:
                self.write(moved)

        with patch.object(agent_results, "append", move_once), patch.object(
            verify_inputs, "sha256", wraps=verify_inputs.sha256
        ) as reads:
            receipt = change_result(
                self.source(),
                issued,
                "Checked",
                verify_inputs=True,
                reload_plan=self.source,
            )
        self.assertEqual(receipt["status"], "attached")
        self.assertEqual((len(calls), reads.call_count), (2, 1))
        self.assertEqual(self.source(), moved)
        self.assertEqual(recheck(moved, issued)["status"], "current")
        self.assertEqual(select(moved)["blocked"][0]["id"], "D03")

    def test_paused_during_withdrawal_keeps_the_current_result(self):
        self.write(self.report)
        sent = select(self.report, "D01")["handoff"]
        change_result(self.report, sent, "Accepted")
        accepted = select(self.report, "D01")["handoff"]
        self.data.write_text("changed")
        insert = agent_results.append

        def pause(*args):
            insert(*args)
            self.write(dict(self.report, holds={"D01": PAUSED}))

        with patch.object(agent_results, "append", pause):
            result = recheck(
                self.source(), sent, withdraw_changed=True, reload_plan=self.source
            )
        self.assertEqual(result, check(self.source(), accepted))
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(select(self.report, "D01")["handoff"], accepted)

    def test_repeated_edits_stop_without_a_partial_commit(self):
        self.write(self.report)
        sent = select(self.report, "D01")["handoff"]
        insert = agent_results.append

        def replace(*args):
            insert(*args)
            self.write(self.report)

        with patch.object(
            agent_results, "append", side_effect=replace
        ) as writes, self.assertRaisesRegex(ValueError, "Plan changed"):
            change_result(self.source(), sent, "Late", reload_plan=self.source)
        self.assertEqual(writes.call_count, 3)
        self.assertEqual(select(self.report, "D01")["handoff"], sent)

    def test_plan_replaced_by_a_pipe_is_never_reopened_as_a_stream(self):
        self.write(self.report)
        plan = self.source()
        packet = select(plan, "D01")["handoff"]
        self.file.unlink()
        os.mkfifo(self.file)
        with self.assertRaisesRegex(ValueError, "regular plan"):
            change_result(plan, packet, "Late", reload_plan=self.source)
        self.assertNotIn("agent_results", select(self.report, "D01")["handoff"])

    def test_stdin_snapshot_receives_the_original_result(self):
        packet = Path("packet.json")
        packet.write_text(json.dumps(select(self.plan, "score")["handoff"]))
        answer = Path("summary.txt")
        answer.write_text("Checked\n")
        out = subprocess.check_output(
            [
                TOOL,
                "--handoff",
                "-",
                "--attach",
                packet,
                "--result",
                answer,
                "--verify-inputs",
            ],
            input=json.dumps(self.plan).encode(),
            timeout=10,
        )
        self.assertEqual(json.loads(out)["results"]["score"]["text"], "Checked")


if __name__ == "__main__":
    unittest.main()
