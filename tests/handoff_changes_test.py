"""Find the inputs that moved while a worker was using an earlier packet."""

from contextlib import chdir
from copy import deepcopy
import json
import os
from pathlib import Path
import pty
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "plugin"), str(ROOT / "tests")]

from board import Board
from components import Components
from compose import Composer
from handoff import AssignmentChanged, change_result, check, recheck, select
from handoff_test import PAUSED, TOOL, choice
import verify_inputs


class ChangedAssignment(unittest.TestCase):
    def setUp(self):
        home = self.enterContext(TemporaryDirectory())
        self.enterContext(chdir(home))
        self.enterContext(patch.dict(os.environ, CODEX_HOME=home))
        self.thread = str(uuid4())
        self.board = b = Board(Path(home), self.thread, cwd=Path.cwd())
        b.toggle(True)
        b.record(
            dict(
                decisions=[
                    choice("Hold out participants"),
                    choice("Measure the mean", 1),
                    choice("Set a reference", 1),
                    choice("Compare", 2, 3),
                    choice("Draw the chart", 4),
                    choice("Audit the labels", 1),
                ]
            )
        )
        self.plan = dict(thread=self.thread, work=["D05", "D06", "D02", "D03", "D04"])
        self.view = Composer(b)
        self.view.use([5, 6])

    def issue(self, node="D05"):
        return select(self.plan, node)["handoff"]

    def report(self, node, text):
        change_result(self.plan, self.issue(node), text)

    def rule(self, *nodes, text="Private requirement"):
        scope = dict(nodes=list(nodes)) if nodes else dict(project=True)
        result = self.board.record(
            dict(decisions=[], intents=[dict(quote=text, **scope)]),
            texts=(text,),
            turn=str(uuid4()),
        )
        return result["saved_intents"][0]

    def release(self, rule, *nodes):
        text = "Private withdrawal"
        item = dict(rule, retire=True, release_quote=text)
        if nodes:
            item["nodes"] = list(nodes)
        self.board.record(
            dict(decisions=[], intents=[item]), texts=(text,), turn=str(uuid4())
        )

    def changes(self, sent, expected):
        original = deepcopy(sent)
        with patch.object(verify_inputs, "regular_file", side_effect=AssertionError):
            receipt = check(self.plan, sent, verify_inputs=True)
        self.assertEqual(receipt["status"], "changed")
        self.assertNotIn("Private", str(receipt))
        self.assertNotIn("inputs", receipt)
        self.assertEqual(receipt["preview_at"], self.thread + "/" + expected)
        self.assertEqual(sent, original)
        self.assertEqual(self.view.work, (5, 6))
        return {item["field"]: item for item in receipt["changes"]}

    def accept_chart(self):
        sent = self.issue()
        change_result(self.plan, sent, "Private chart")
        return sent

    def stale(self, sent, expected):
        snapshot = deepcopy(sent)
        before = self.board.db.read_bytes()
        with patch.object(verify_inputs, "verify", side_effect=AssertionError):
            receipt = recheck(self.plan, sent, withdraw_changed=True)
        self.assertEqual(receipt["status"], "unavailable")
        self.assertEqual(receipt["reason"], "inputs_changed")
        self.assertEqual(receipt["preview_at"], self.thread + "/" + expected)
        self.assertNotIn("Private", str(receipt))
        self.assertNotIn("packet_sha256", str(receipt))
        self.assertNotIn("inputs", receipt)
        self.assertNotIn("plan", receipt)
        self.assertEqual(sent, snapshot)
        self.assertEqual(self.board.db.read_bytes(), before)
        self.assertEqual(self.view.work, (5, 6))
        return {item["field"]: item for item in receipt["changes"]}

    def test_recheck_distinguishes_a_direct_rule_from_lost_reports(self):
        self.report("D02", "Private mean")
        self.report("D03", "Private target")
        self.report("D04", "Private comparison")
        audit = self.issue("D06")
        sent = self.accept_chart()
        self.rule(2, 4)
        fields = self.stale(sent, "D02+D04")
        self.assertEqual(
            list(fields), ["user_intent", "agent_results", "path_versions"]
        )
        self.assertEqual(fields["user_intent"]["owners"], ["D02", "D04"])
        self.assertEqual(fields["agent_results"]["unavailable"], ["D02", "D04"])
        self.assertEqual(fields["path_versions"]["owners"], ["D02", "D04"])
        self.assertEqual(self.issue("D06"), audit)

    def test_recheck_ignores_the_previous_self_and_the_receiving_version(self):
        self.report("D03", "Private target 90%")
        self.report("D05", "Earlier chart")
        sent = self.accept_chart()
        self.assertIn("Earlier chart", str(sent))
        self.report("D03", "Private target 94%")
        fields = self.stale(sent, "D03")
        self.assertEqual(
            fields["agent_results"], dict(field="agent_results", owners=["D03"])
        )
        self.assertEqual(fields["path_versions"]["owners"], ["D03", "D04"])
        self.assertNotIn("D05", str(fields))
        self.assertNotIn("choices", fields)

    def test_recheck_after_reissue_ignores_the_old_withdrawal(self):
        self.report("D05", "Previous chart")
        self.report("D05", None)
        sent = self.accept_chart()
        self.assertEqual(sent["choices"][0]["result_status"], "withdrawn")
        self.rule(3)
        fields = self.stale(sent, "D03")
        self.assertNotIn("withdrawn_results", fields)
        self.assertNotIn("D05", str(fields))

    def test_recheck_tells_a_withdrawn_prerequisite_from_a_lost_comparison(self):
        self.report("D03", "Target")
        self.report("D04", "Comparison")
        sent = self.accept_chart()
        self.report("D03", None)
        fields = self.stale(sent, "D03")
        self.assertEqual(fields["withdrawn_results"]["owners"], ["D03"])
        self.assertEqual(fields["agent_results"]["unavailable"], ["D03", "D04"])

    def test_recheck_uses_project_scope_and_handles_a_released_rule(self):
        sent = self.accept_chart()
        self.rule()
        self.assertTrue(self.stale(sent, "D05")["user_intent"]["project"])
        rule = self.rule(2, 4, text="Private precision")
        sent = self.accept_chart()
        self.release(rule, 4)
        fields = self.stale(sent, "D04")
        self.assertEqual(fields["released_intent"]["owners"], ["D04"])
        self.assertEqual(fields["user_intent"]["owners"], ["D04"])

    def test_recheck_keeps_receipt_identity_even_if_both_charts_are_stale(self):
        old = self.accept_chart()
        self.rule(2)
        fresh = self.accept_chart()
        self.rule(3, text="New rule")
        self.stale(fresh, "D03")
        self.assertEqual(
            recheck(self.plan, old),
            dict(status="unavailable", work=["D05"], reason="different_assignment"),
        )
        self.assertNotIn("Private chart", str(self.issue()))
        self.report("D05", None)
        self.assertEqual(
            recheck(self.plan, fresh),
            dict(status="unavailable", work=["D05"], reason="withdrawn"),
        )

    def test_stale_recheck_never_routes_across_workspaces_or_blocked_paths(self):
        sent = self.accept_chart()
        self.rule(3)
        other = Path("another")
        other.mkdir()
        with chdir(other):
            self.assertEqual(recheck(self.plan, sent)["reason"], "no_current_result")
        copy = str(uuid4())
        self.board.copy_to(copy)
        for plan in (
            dict(self.plan, holds={"D01": PAUSED}),
            dict(self.plan, thread=copy),
            dict(self.plan, workspace="another"),
            dict(self.plan, work=["D06"]),
        ):
            response = recheck(plan, sent, withdraw_changed=True)
            self.assertIn(response["status"], ("blocked", "unavailable"))
            self.assertNotIn("preview_at", response)
            self.assertNotIn("changes", response)
            self.assertNotIn("Private", str(response))

    def test_recheck_binds_the_original_cli_bytes_even_after_a_rule_change(self):
        data = json.dumps(self.issue(), indent=2).replace("\n", "\r\n").encode()
        args = [TOOL, "--handoff", self.thread + "/D05"]
        sent = Path("chart.json")
        sent.write_bytes(data)
        subprocess.run(
            [*args, "--attach", sent],
            input=b"Private chart",
            capture_output=True,
            timeout=10,
            check=True,
        )
        self.rule(3)
        for raw, valid in ((data, True), (data + b"\n", False)):
            result = subprocess.run(
                [*args, "--recheck", "-", "--withdraw-changed"],
                input=raw,
                capture_output=True,
                timeout=10,
            )
            self.assertEqual(result.returncode, 1)
            self.assertFalse(result.stderr)
            receipt = json.loads(result.stdout)
            self.assertNotIn("Private", str(receipt))
            if valid:
                self.assertEqual(receipt["preview_at"], self.thread + "/D03")
            else:
                self.assertEqual(
                    receipt,
                    dict(
                        status="unavailable",
                        work=["D05"],
                        reason="different_assignment",
                    ),
                )

    def test_a_shared_rule_distinguishes_two_edits_with_the_same_affected_path(self):
        # D02 alone and D02 + D07 have identical path_versions owner lists.
        for first in range(7, 53, 32):
            self.board.record(
                dict(
                    decisions=[
                        choice(f"Part {n}", 5 if n == 7 else n - 1)
                        for n in range(first, min(first + 32, 53))
                    ]
                )
            )
        self.plan["work"].append("D52")
        sent = self.issue("D52")
        audit = self.issue("D06")
        rule = self.rule(2, 7)
        fields = self.changes(sent, "D02+D07")
        self.assertEqual(fields["user_intent"]["owners"], ["D02", "D07"])
        self.assertEqual(len(fields["path_versions"]["owners"]), 49)
        both = self.issue("D52")
        self.release(rule, 7)
        one = self.changes(sent, "D02+D07")
        self.assertEqual(one["path_versions"], fields["path_versions"])
        self.assertEqual(one["user_intent"]["owners"], ["D02"])
        self.assertEqual(one["released_intent"]["owners"], ["D07"])
        later = self.changes(both, "D07")
        self.assertEqual(later["user_intent"]["owners"], ["D07"])
        self.assertEqual(self.issue("D06"), audit)

    def test_report_replaced_and_earlier_answer_unavailable(self):
        self.report("D02", "Private mean")
        self.report("D04", "Private verdict")
        sent = self.issue()
        self.report("D02", "Private new estimate")
        fields = self.changes(sent, "D02")
        self.assertEqual(
            fields["agent_results"],
            dict(field="agent_results", owners=["D02", "D04"], unavailable=["D04"]),
        )
        self.assertNotIn("owners", fields["choices"])
        self.assertEqual(fields["path_versions"]["owners"], ["D02", "D04", "D05"])
        with self.assertRaises(AssignmentChanged) as failure:
            change_result(self.plan, sent, "Late answer", verify_inputs=True)
        self.assertIn("--at " + self.thread + "/D02", str(failure.exception))
        self.assertNotIn("Private", str(failure.exception))

    def test_added_and_withdrawn_reports(self):
        original = self.issue()
        self.report("D02", "Private mean")
        self.report("D03", "Private reference")
        fields = self.changes(original, "D02+D03")
        self.assertEqual(fields["agent_results"]["added"], ["D02", "D03"])
        sent = self.issue()
        self.report("D02", None)
        fields = self.changes(sent, "D02")
        self.assertEqual(fields["agent_results"]["unavailable"], ["D02"])
        self.assertEqual(fields["agent_results"]["owners"], ["D02"])

    def test_partial_replacement_leaves_the_other_owner_intact(self):
        shared = self.rule(2, 3, 6)
        sent = self.issue()
        audit = self.issue("D06")
        text = "Private new rule"
        self.board.record(
            dict(decisions=[], intents=[dict(shared, quote=text, nodes=[3])]),
            texts=(text,),
            turn="replace",
        )
        self.assertEqual(self.changes(sent, "D03")["user_intent"]["owners"], ["D03"])
        self.assertEqual(check(self.plan, audit)["status"], "current")

    def test_new_release_does_not_relabel_the_previous_notice(self):
        one = self.rule(2)
        two = self.rule(3, text="Private reference requirement")
        self.release(one)
        sent = self.issue()
        self.release(two)
        fields = self.changes(sent, "D03")
        self.assertEqual(fields["released_intent"]["owners"], ["D03"])
        self.assertNotIn("owners", fields["earlier_releases"])

    def test_project_rule_or_too_many_inputs_previews_the_original_task(self):
        sent = self.issue()
        rule = self.rule()
        self.assertTrue(self.changes(sent, "D05")["user_intent"]["project"])
        self.release(rule)
        self.assertTrue(self.changes(sent, "D05")["released_intent"]["project"])
        self.board.record(
            dict(decisions=[choice(f"Part {n}", n - 1) for n in range(7, 16)])
        )
        self.plan["work"].append("D15")
        sent = self.issue("D15")
        self.rule(*range(7, 15))
        ids = [f"D{n:02}" for n in range(7, 15)]
        self.assertEqual(
            self.changes(sent, "+".join(ids))["user_intent"]["owners"], ids
        )
        self.rule(15, text="Private extra rule")
        self.assertEqual(
            self.changes(sent, "D15")["user_intent"]["owners"], ids + ["D15"]
        )

    def test_changed_choice_and_new_edges_are_local_to_the_current_selection(self):
        sent = self.issue()
        self.board.record(dict(decisions=[dict(id=5, revision=1, depends_on=[2])]))
        fields = self.changes(sent, "D05")
        self.assertEqual(fields["choices"]["owners"], ["D05"])
        self.assertEqual(fields["path_versions"]["outside_selection"], 2)
        self.assertNotIn("D03", str(fields))
        self.assertNotIn("D04", str(fields))
        before = self.issue()
        self.board.record(dict(decisions=[dict(id=5, revision=2, depends_on=[2, 3])]))
        fields = self.changes(before, "D03+D05")
        self.assertEqual(fields["choices"]["owners"], ["D03", "D05"])

    def test_private_or_malformed_packet_cannot_add_an_address(self):
        self.report("D02", "Private score")
        self.rule(3)
        sent = self.issue()
        for key, rows in [
            ("agent_results", [dict(node="D06", text="Private")]),
            ("agent_results", [dict(node={})]),
            ("agent_results", [sent["agent_results"][0]] * 2),
            ("user_intent", [dict(id="I01", nodes=[[]], quote="Private")]),
            ("user_intent", [sent["user_intent"][0]] * 2),
            ("path_versions", dict(sent["path_versions"], D06="absent")),
            ("access", {"D06": dict(allowed_read=[{"path": "Private"}])}),
            ("Private field", "Private text"),
        ]:
            with self.subTest(key=key):
                invalid = dict(sent, **{key: rows})
                result = check(self.plan, invalid)
                self.assertEqual(result["status"], "changed")
                self.assertNotIn("D06", str(result))
                self.assertNotIn("Private", str(result))
                with self.assertRaises(AssignmentChanged):
                    change_result(self.plan, invalid, "Rejected")

    def test_one_material_path_does_not_invite_an_outside_discussion(self):
        b = self.board
        parts = Components(b)
        parts.add(2, b.rows[2], "Private discussion", also=[(6, b.rows[6])])
        self.plan["work"].append("C01")
        original = self.issue("C01")
        self.assertEqual(original["material"][0]["reply_status"], "outside_selection")
        self.rule(2)
        receipt = check(self.plan, original)
        self.assertEqual(receipt["status"], "changed")
        self.assertNotIn("preview_at", receipt)
        self.assertNotIn("Private", str(receipt))

    def test_different_workspace_thread_and_blocked_tasks_never_suggest_a_preview(self):
        sent = self.issue()
        self.rule(3)
        other = str(uuid4())
        self.board.copy_to(other)
        for plan in (
            dict(self.plan, thread=other),
            dict(self.plan, workspace="other"),
            dict(self.plan, holds={"D04": PAUSED}),
            dict(self.plan, work=["D03"]),
        ):
            response = check(plan, sent)
            self.assertNotEqual(response["status"], "current")
            self.assertNotIn("preview_at", response)
            self.assertNotIn("Private", str(response))

    def test_standalone_result_names_its_source_with_no_chat_address(self):
        plan = dict(
            work=["score", "report"],
            nodes=dict(
                score=dict(text="Calculate"),
                report=dict(text="Compare", depends_on=["score"]),
            ),
        )
        first = select(plan, "report")["handoff"]
        updated = change_result(plan, select(plan, "score")["handoff"], "Private mean")
        result = check(updated, first)
        self.assertEqual(
            result,
            dict(
                status="changed",
                work=["report"],
                changes=[
                    dict(field="agent_results", owners=["score"], added=["score"])
                ],
            ),
        )
        latest = select(updated, "report")["handoff"]
        changed = change_result(
            updated, select(updated, "score")["handoff"], "Private replacement"
        )
        self.assertEqual(
            check(changed, latest)["changes"],
            [dict(field="agent_results", owners=["score"])],
        )

    def test_cli_direction_in_a_pipe_is_machine_readable_and_read_only(self):
        sent = Path("issued.json")
        sent.write_text(json.dumps(self.issue()))
        self.rule(2, 4)
        start = self.board.db.read_bytes()
        args = [TOOL, "--handoff", self.thread + "/D05"]
        receipt = subprocess.run(
            [*args, "--check", sent], capture_output=True, text=True, timeout=10
        )
        self.assertEqual(receipt.returncode, 1)
        self.assertFalse(receipt.stderr)
        address = json.loads(receipt.stdout)["preview_at"]
        self.assertEqual(address, self.thread + "/D02+D04")
        refused = subprocess.run(
            [*args, "--attach", sent],
            capture_output=True,
            input="Late",
            text=True,
            timeout=10,
        )
        self.assertEqual(refused.returncode, 2)
        self.assertIn("--at " + address, refused.stderr)
        self.assertFalse(refused.stdout)
        self.assertEqual(start, self.board.db.read_bytes())

    def test_terminal_ends_with_the_address_and_leaves_json_untouched(self):
        sent = Path("issued.json")
        sent.write_text(json.dumps(self.issue()))
        self.rule(2, 4)
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        result = subprocess.run(
            [TOOL, "--handoff", self.thread + "/D05", "--check", sent],
            stdout=slave,
            stderr=slave,
            timeout=10,
        )
        self.assertEqual(result.returncode, 1)
        text = os.read(master, 4096).decode().replace("\r", "")
        receipt, summary, command = text.rstrip().rsplit("\n", 2)
        self.assertEqual(
            json.loads(receipt), check(self.plan, json.loads(sent.read_text()))
        )
        self.assertIn("D05 · User rules D02, D04", summary)
        self.assertEqual(
            command.strip(), "codex-decision-tree --at " + self.thread + "/D02+D04"
        )
        self.assertNotIn("Private", text)


if __name__ == "__main__":
    unittest.main()
