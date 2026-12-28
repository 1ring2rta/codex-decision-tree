"""Only explicit, currently selected and digest-covered reads can be verified."""

from contextlib import chdir
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4
import warnings
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "plugin"), str(ROOT / "tests")]

from board import Board
from compose import Composer
import handoff
from handoff import change_result, check, recheck, select
from handoff_test import PAUSED, TOOL, choice
import verify_inputs


class Verification(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(TemporaryDirectory())
        self.home = Path(tmp)
        self.enterContext(patch.dict(os.environ, CODEX_HOME=tmp))
        repo = self.home / "repo"
        repo.mkdir()
        self.enterContext(chdir(repo))
        self.path = Path("fold.csv")
        self.path.write_bytes(b"participant,correct\n8,1\n")
        self.input = dict(
            path=str(self.path), sha256=sha256(self.path.read_bytes()).hexdigest()
        )
        self.plan = dict(
            work=["worker", "independent"],
            nodes=dict(
                data=dict(text="Read selected inputs", files=["unselected.csv"]),
                worker=dict(text="Check the score", depends_on=["data"]),
                independent=dict(text="Other branch"),
            ),
            access=dict(
                data=dict(allowed_read=[self.input], citation_only=["source.log"]),
                independent=dict(
                    allowed_read=[dict(path="private.csv", sha256="0" * 64)]
                ),
                worker=dict(write_under=["out"]),
            ),
        )

    def packet(self):
        return select(self.plan, "worker")["handoff"]

    def verify(self, status, code):
        response = check(self.plan, self.packet(), verify_inputs=True)
        self.assertEqual(response["status"], status)
        (item,) = response["inputs"]
        self.assertEqual(item["status"], code)
        return item

    def archive(self, *, member="fold.csv", add=None, whole=True):
        path = Path("report.zip")
        with ZipFile(path, "w", compression=ZIP_DEFLATED) as z:
            z.writestr(member, self.path.read_bytes())
            z.writestr("unselected.csv", b"OTHER")
            if add:
                z.writestr(add, b"DIFFERENT")
        self.input.update(path=str(path), allowed_read_members=["fold.csv"])
        if whole:
            self.input["sha256"] = sha256(path.read_bytes()).hexdigest()
        else:
            self.input.pop("sha256")
        return path

    def test_no_implicit_reads_and_no_use_of_sent_paths(self):
        with patch.object(verify_inputs, "regular_file", side_effect=AssertionError):
            sent = self.packet()
            self.assertEqual(check(self.plan, sent)["status"], "current")
            change_result(self.plan, sent, "One result")
            fake = deepcopy(sent)
            fake["access"]["data"]["allowed_read"][0]["path"] = "other.csv"
            self.assertEqual(
                check(self.plan, fake, verify_inputs=True)["status"], "changed"
            )
            with self.assertRaisesRegex(ValueError, "changed"):
                change_result(self.plan, fake, "Other result", verify_inputs=True)
            held = dict(self.plan, holds=dict(data=PAUSED))
            self.assertEqual(check(held, sent, verify_inputs=True)["status"], "blocked")
            self.assertEqual(
                check(dict(self.plan, work=["independent"]), sent, verify_inputs=True)[
                    "status"
                ],
                "unavailable",
            )

    def test_reads_are_deduplicated_and_restricted_to_selected_inputs(self):
        self.plan["access"]["worker"]["allowed_read"] = [self.input]
        with patch.object(
            verify_inputs, "regular_file", wraps=verify_inputs.regular_file
        ) as opened, patch.object(
            verify_inputs, "sha256", wraps=verify_inputs.sha256
        ) as hashes:
            self.verify("current", "verified")
            hashes.assert_called_once()
            # The second open checks only that the same file is still there.
            self.assertEqual(
                [c.args for c in opened.call_args_list], [("fold.csv",)] * 2
            )
        old = self.packet()
        self.path.write_bytes(b"changed")
        self.assertEqual(check(self.plan, old)["status"], "current")
        self.verify("unverified", "file_changed")
        with self.assertRaisesRegex(ValueError, "unverified"):
            change_result(self.plan, old, "Changed", verify_inputs=True)

    def test_input_replaced_during_another_read_cannot_authorize_a_return(self):
        original = self.path.read_bytes()
        extra = Path("labels.csv")
        extra.write_bytes(b"labels")
        self.plan["access"]["data"]["allowed_read"].append(
            dict(path=str(extra), sha256=sha256(extra.read_bytes()).hexdigest())
        )
        sent = self.packet()
        digest = verify_inputs.sha256

        def swap(stream):
            value = digest(stream)
            if value == sha256(b"labels").hexdigest():
                replacement = Path("new.csv")
                replacement.write_bytes(b"replacement")
                replacement.replace(self.path)
            return value

        with patch.object(verify_inputs, "sha256", swap):
            result = check(self.plan, sent, verify_inputs=True)
            self.assertEqual(result["status"], "unverified")
            self.assertEqual(
                result["inputs"][0], dict(path="fold.csv", status="unreadable")
            )
            self.assertEqual(result["inputs"][1]["status"], "verified")
            self.path.write_bytes(original)
            with self.assertRaisesRegex(ValueError, "unverified"):
                change_result(self.plan, sent, "Late", verify_inputs=True)
        self.assertNotIn("results", self.plan)

    def test_unpinned_reads_and_empty_declarations_are_not_checks(self):
        self.input.pop("sha256")
        with patch.object(verify_inputs, "regular_file", side_effect=AssertionError):
            self.verify("unverified", "missing_digest")
            self.plan["access"]["data"].pop("allowed_read")
            result = check(self.plan, self.packet(), verify_inputs=True)
            self.assertEqual(result["status"], "unverified")
            self.assertEqual(result["inputs"], [])

    def test_zip_exact_member_whole_and_per_member_pins(self):
        path = self.archive()
        opened = []
        original = ZipFile.open

        def track(archive, info, *args, **kwargs):
            opened.append(info.filename)
            return original(archive, info, *args, **kwargs)

        with patch.object(ZipFile, "open", track):
            item = self.verify("current", "verified")
            (member,) = item["members"]
            self.assertEqual(opened, ["fold.csv"])
            self.assertEqual(member["checked_by"], "archive_sha256")
            self.assertEqual(
                member["sha256"], sha256(self.path.read_bytes()).hexdigest()
            )
            self.input["member_sha256"] = {"fold.csv": member["sha256"]}
            pinned = self.verify("current", "verified")
            self.assertEqual(pinned["members"][0]["checked_by"], "member_sha256")
            self.input["member_sha256"]["fold.csv"] = "0" * 64
            self.verify("unverified", "member_changed")
            path.write_bytes(b"not a zip")
            self.verify("unverified", "file_changed")
            self.assertEqual(opened, ["fold.csv"] * 3)

    def test_member_only_never_hashes_the_whole_container(self):
        self.archive(whole=False)
        self.input["member_sha256"] = {
            "fold.csv": sha256(self.path.read_bytes()).hexdigest()
        }
        with patch.object(
            verify_inputs, "sha256", wraps=verify_inputs.sha256
        ) as hashes:
            self.verify("current", "verified")
            self.assertEqual(hashes.call_count, 1)
        self.input["allowed_read_members"].append("unselected.csv")
        self.verify("unverified", "missing_digest")

    def test_ambiguous_missing_symlink_and_invalid_archives(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            self.archive(add="fold.csv")
        self.verify("unverified", "invalid_member")
        self.archive(member="FOLD.csv")
        self.verify("unverified", "missing_member")
        link = ZipInfo("fold.csv")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        path = self.archive(member=link)
        self.verify("unverified", "invalid_member")
        path.write_bytes(b"unreadable archive")
        self.input["sha256"] = sha256(path.read_bytes()).hexdigest()
        self.verify("unverified", "unreadable")

    def test_symlinks_relative_paths_nonfiles_and_missing_files(self):
        Path("alias.csv").symlink_to(self.path)
        Path("alias").symlink_to(Path.cwd(), target_is_directory=True)
        Path("folder").mkdir()
        os.mkfifo("pipe")
        for name in ("alias.csv", "alias/fold.csv", "folder", "pipe", "missing"):
            self.input["path"] = name
            self.verify("unverified", "unreadable")
        for name in (
            "../fold.csv",
            "a/../fold.csv",
            "/abs",
            ".env.private",
            ".ssh/id",
            "a//b",
        ):
            self.input["path"] = name
            with self.assertRaises(ValueError):
                self.packet()

    def test_changed_graph_during_file_read_never_receives_a_result(self):
        b = Board(self.home, str(uuid4()), cwd=Path.cwd())
        b.toggle(True)
        b.record(dict(decisions=[choice("Use the initial file")]))
        plan = dict(
            thread=b.thread,
            work=["D01"],
            access={"D01": dict(allowed_read=[self.input])},
        )
        packet = select(plan)["handoff"]
        original = verify_inputs.verify

        def edit_during_read(current):
            output = original(current)
            b.record(
                dict(decisions=[dict(choice("Switch the file"), id=1, revision=1)])
            )
            return output

        with patch.object(verify_inputs, "verify", edit_during_read):
            with self.assertRaisesRegex(ValueError, "changed"):
                change_result(plan, packet, "Late", verify_inputs=True)
        self.assertNotIn("agent_results", select(plan)["handoff"])

    def test_cli_verify_and_refuse_attach_without_altering_files(self):
        path, packet = Path("plan.json"), Path("sent.json")
        path.write_text(json.dumps(self.plan))
        packet.write_text(json.dumps(self.packet()))
        args = [TOOL, "--handoff", path, "--verify-inputs"]
        ok = subprocess.check_output([*args, "--check", packet])
        self.assertEqual(json.loads(ok)["status"], "current")
        attached = subprocess.check_output(
            [*args, "--attach", packet], input=b"Check complete\n"
        )
        self.assertIn("worker", json.loads(attached)["results"])
        self.path.unlink()
        for command, status in [("--check", 1), ("--attach", 2), ("--for", 2)]:
            result = subprocess.run(
                [*args, command, packet], input=b"Nothing", capture_output=True
            )
            self.assertEqual(result.returncode, status, result.stderr)
            if command == "--check":
                self.assertEqual(json.loads(result.stdout)["status"], "unverified")
            else:
                self.assertFalse(result.stdout)
            self.assertNotIn("Traceback", result.stderr.decode())
        self.assertEqual(json.loads(path.read_text()), self.plan)

    def accept(self):
        sent = self.packet()
        self.plan = change_result(self.plan, sent, "Accepted", verify_inputs=True)
        return sent

    def test_recheck_distinguishes_a_supplied_result_from_a_file_check(self):
        self.plan["work"].extend(["data", "report"])
        self.plan["nodes"]["report"] = dict(text="Explain it", depends_on=["worker"])
        source = select(self.plan, "data")["handoff"]
        self.plan = change_result(self.plan, source, "Private findings")
        sent = self.accept()
        self.plan = change_result(
            self.plan, select(self.plan, "report")["handoff"], "Later explanation"
        )
        expected = [
            dict(node="data", packet_sha256=handoff.packet_digest(source, None))
        ]
        checked = recheck(self.plan, sent)
        self.assertEqual(checked["supplied_results"], expected)
        self.assertNotIn("Private findings", str(checked))
        self.assertNotIn("Later explanation", str(checked))
        self.assertEqual([i["path"] for i in checked["inputs"]], ["fold.csv"])
        self.path.unlink()
        missing = recheck(self.plan, sent, withdraw_changed=True)
        self.assertEqual(missing["status"], "unverified")
        self.assertEqual(missing["supplied_results"], expected)
        self.path.write_bytes(b"Changed")
        withdrawn = recheck(self.plan, sent, withdraw_changed=True)
        self.assertEqual(withdrawn["status"], "withdrawn")
        self.assertEqual(withdrawn["supplied_results"], expected)
        self.assertEqual(recheck(withdrawn["plan"], source)["status"], "mismatch")

    def test_recheck_excludes_the_previous_self_and_later_cycle_results(self):
        self.plan["work"].append("data")
        self.plan["nodes"]["data"]["depends_on"] = ["worker"]
        first = self.accept()
        peer = select(self.plan, "data")["handoff"]
        self.plan = change_result(self.plan, peer, "First peer")
        self.assertNotIn("supplied_results", recheck(self.plan, first))
        replacement = self.packet()
        self.assertEqual(len(replacement["agent_results"]), 2)
        self.plan = change_result(self.plan, replacement, "Second answer")
        for step in range(2):
            report = recheck(self.plan, replacement)
            self.assertEqual(report["status"], "current")
            self.assertNotIn("supplied_results", report)
            if not step:
                self.plan = change_result(
                    self.plan, select(self.plan, "data")["handoff"], "First peer"
                )

    def test_changed_input_has_no_synthetic_result_or_withdrawal_fields(self):
        self.plan["work"].append("data")
        self.plan = change_result(
            self.plan, select(self.plan, "data")["handoff"], "Private data"
        )
        sent = self.accept()
        self.plan = change_result(self.plan, self.packet(), None)
        self.assertEqual(recheck(self.plan, sent)["reason"], "withdrawn")
        sent = self.accept()
        self.input["sha256"] = "0" * 64
        changed = deepcopy(self.plan)
        with patch.object(verify_inputs, "verify", side_effect=AssertionError):
            receipt = recheck(self.plan, sent, withdraw_changed=True)
        self.assertEqual(
            receipt,
            dict(
                status="unavailable",
                reason="inputs_changed",
                work=["worker"],
                changes=[
                    dict(field="access", owners=["data"]),
                    dict(field="agent_results", owners=["data"], unavailable=["data"]),
                ],
            ),
        )
        self.assertEqual(changed, self.plan)
        self.assertNotIn("Private", str(self.packet()))

    def test_malformed_plan_receipt_does_not_identify_an_input(self):
        issued = self.accept()
        self.plan["nodes"]["data"]["text"] = "Alternate source"
        for fields in (
            dict(dependency_groups=[]),
            dict(dependency_groups=[None]),
            dict(nodes=None),
            dict(agent_results=[{}]),
        ):
            sent = dict(issued, **fields)
            self.plan["results"]["worker"]["packet_sha256"] = handoff.packet_digest(
                sent, None
            )
            with patch.object(verify_inputs, "verify", side_effect=AssertionError):
                self.assertEqual(
                    recheck(self.plan, sent, withdraw_changed=True),
                    dict(
                        status="unavailable", work=["worker"], reason="inputs_changed"
                    ),
                )

    def test_changed_standalone_decision_excludes_propagated_node_versions(self):
        self.plan["work"].append("data")
        self.plan = change_result(
            self.plan, select(self.plan, "data")["handoff"], "Data"
        )
        sent = self.accept()
        self.plan["nodes"]["data"]["text"] = "Use an alternate source"
        report = recheck(self.plan, sent)
        self.assertEqual(report["changes"][-1], dict(field="nodes", owners=["data"]))
        self.assertNotIn("preview_at", report)
        self.assertNotIn("worker", str(report["changes"]))

    def test_recheck_separates_earlier_and_later_reports_in_a_cycle(self):
        self.plan["work"].append("data")
        self.plan["nodes"]["data"]["depends_on"] = ["worker"]

        def report(value):
            self.plan = change_result(
                self.plan, select(self.plan, "data")["handoff"], value
            )

        report("Earlier data")
        sent = self.accept()
        report("Replaced early data")
        self.assertEqual(
            recheck(self.plan, sent)["changes"],
            [dict(field="agent_results", owners=["data"])],
        )
        self.plan = change_result(self.plan, self.packet(), None)
        self.plan = change_result(self.plan, select(self.plan, "data")["handoff"], None)
        self.accept()
        report("Later data")
        sent = self.packet()
        self.plan = change_result(self.plan, sent, "New calculation")
        self.assertEqual(recheck(self.plan, sent)["status"], "current")
        self.plan["nodes"]["worker"]["text"] = "New rule"
        self.assertEqual(
            recheck(self.plan, sent)["changes"],
            [dict(field="nodes", owners=["worker"])],
        )

    def test_no_receipts_for_an_ineligible_or_replaced_assignment(self):
        self.plan["work"].append("data")
        original = select(self.plan, "data")["handoff"]
        self.plan = change_result(self.plan, original, "Earlier answer")
        issued = self.accept()
        held = dict(self.plan, holds={"worker": PAUSED})
        self.assertNotIn("supplied_results", recheck(held, issued))
        self.assertNotIn("supplied_results", recheck(self.plan, self.packet()))
        self.plan = change_result(
            self.plan, select(self.plan, "data")["handoff"], "Revised answer"
        )
        receipt = recheck(self.plan, issued)
        self.assertEqual(receipt["status"], "unavailable")
        self.assertNotIn("supplied_results", receipt)

    def test_recheck_uses_the_outgoing_packet_and_preserves_other_paths(self):
        sent = self.accept()
        initial = deepcopy(self.plan)
        sibling = select(self.plan, "independent")
        self.assertEqual(check(self.plan, sent)["status"], "changed")
        self.assertEqual(
            recheck(self.plan, sent, withdraw_changed=True)["status"], "current"
        )
        self.path.write_bytes(b"revised")
        report = recheck(self.plan, sent)
        self.assertEqual(report["status"], "mismatch")
        self.assertEqual(
            report["inputs"], [dict(path="fold.csv", status="file_changed")]
        )
        self.assertNotIn("private.csv", str(report))
        self.assertNotIn("plan", report)
        current = self.packet()
        withdrawn = recheck(self.plan, sent, withdraw_changed=True)
        self.assertEqual(withdrawn["status"], "withdrawn")
        updated = withdrawn["plan"]
        self.assertEqual(updated, change_result(self.plan, current, None))
        self.assertEqual(select(updated, "independent"), sibling)
        self.assertEqual(self.plan, initial)
        self.assertEqual(
            recheck(updated, sent, withdraw_changed=True)["status"], "unavailable"
        )
        with self.assertRaisesRegex(ValueError, "changed"):
            change_result(updated, sent, "Late reply")

    def test_recheck_only_uses_named_members_and_ignores_other_changes(self):
        path = self.archive(whole=False)
        self.input["member_sha256"] = {
            "fold.csv": sha256(self.path.read_bytes()).hexdigest()
        }
        sent = self.accept()
        with ZipFile(path, "w") as archive:
            archive.writestr("fold.csv", self.path.read_bytes())
            archive.writestr("elsewhere.txt", "Changed data")
        with patch.object(
            verify_inputs, "sha256", wraps=verify_inputs.sha256
        ) as hashes:
            result = recheck(self.plan, sent, withdraw_changed=True)
            self.assertEqual(result["status"], "current")
            self.assertEqual(hashes.call_count, 1)
        with ZipFile(path, "w") as archive:
            archive.writestr("fold.csv", b"new values")
        receipt = recheck(self.plan, sent, withdraw_changed=True)
        self.assertEqual(receipt["status"], "withdrawn")
        self.assertEqual(
            receipt["inputs"],
            [dict(path="report.zip", member="fold.csv", status="member_changed")],
        )

    def test_recheck_missing_duplicate_and_unreadable_member_are_inconclusive(self):
        path = self.archive(whole=False)
        self.input["member_sha256"] = {
            "fold.csv": sha256(self.path.read_bytes()).hexdigest()
        }
        sent = self.accept()

        def unchanged(reason):
            result = recheck(self.plan, sent, withdraw_changed=True)
            self.assertEqual(result["status"], "unverified")
            self.assertEqual(result["inputs"][0]["status"], reason)
            self.assertNotIn("plan", result)

        with ZipFile(path, "w") as archive:
            archive.writestr("FOLD.csv", b"other")
        unchanged("missing_member")
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            with ZipFile(path, "w") as archive:
                archive.writestr("fold.csv", b"one")
                archive.writestr("fold.csv", b"two")
        unchanged("invalid_member")
        path.write_bytes(b"not a zip")
        unchanged("unreadable")
        path.unlink()
        unchanged("unreadable")

    def test_changed_archive_digest_with_missing_member_is_inconclusive(self):
        path = self.archive()
        sent = self.accept()

        def expect(status, reason):
            receipt = recheck(self.plan, sent, withdraw_changed=True)
            self.assertEqual(receipt["status"], status)
            self.assertEqual(receipt["inputs"][0]["status"], reason)
            self.assertEqual("plan" in receipt, status == "withdrawn")

        with ZipFile(path, "w") as z:
            z.writestr("not-selected.csv", b"first")
        expect("unverified", "missing_member")
        path.write_bytes(b"partial archive")
        expect("unverified", "unreadable")
        with ZipFile(path, "w") as z:
            z.writestr("fold.csv", b"different")
        expect("withdrawn", "file_changed")

    def test_recheck_missing_input_takes_priority_over_a_partial_mismatch(self):
        extra = Path("extra.csv")
        extra.write_bytes(b"extra")
        self.plan["access"]["worker"]["allowed_read"] = [
            dict(path=str(extra), sha256=sha256(b"extra").hexdigest())
        ]
        sent = self.accept()
        extra.unlink()
        self.path.write_bytes(b"new")
        receipt = recheck(self.plan, sent, withdraw_changed=True)
        self.assertEqual(receipt["status"], "unverified")
        self.assertEqual(
            {x["status"] for x in receipt["inputs"]}, {"file_changed", "unreadable"}
        )
        self.assertNotIn("plan", receipt)

    def test_recheck_checks_other_members_after_detecting_an_earlier_mismatch(self):
        path = self.archive(whole=False)
        self.input["allowed_read_members"].append("second.csv")
        self.input["member_sha256"] = {
            "fold.csv": sha256(self.path.read_bytes()).hexdigest(),
            "second.csv": sha256(b"correct").hexdigest(),
        }
        with ZipFile(path, "a") as z:
            z.writestr("second.csv", b"correct")
        sent = self.accept()
        with ZipFile(path, "w") as z:
            z.writestr("fold.csv", b"bad")
        receipt = recheck(self.plan, sent, withdraw_changed=True)
        self.assertEqual(receipt["status"], "unverified")
        self.assertEqual(receipt["inputs"][0]["status"], "missing_member")
        self.assertNotIn("plan", receipt)

    def test_recheck_rejects_displaced_path_during_a_second_hash(self):
        backup = Path("original.csv")
        backup.write_bytes(self.path.read_bytes())
        extra = Path("background.csv")
        extra.write_bytes(b"second")
        self.plan["access"]["data"]["allowed_read"].append(
            dict(path=str(extra), sha256=sha256(b"second").hexdigest())
        )
        sent = self.accept()
        self.path.write_bytes(b"temporary")
        original = verify_inputs.sha256

        def restore(stream):
            value = original(stream)
            if value == sha256(b"second").hexdigest():
                backup.replace(self.path)
            return value

        with patch.object(verify_inputs, "sha256", restore):
            result = recheck(self.plan, sent, withdraw_changed=True)
        self.assertEqual(result["status"], "unverified")
        self.assertNotIn("plan", result)
        self.assertEqual(recheck(self.plan, sent)["status"], "current")

    def test_recheck_delayed_result_cannot_withdraw_an_identical_reissue(self):
        sent = self.accept()
        withdrawn = change_result(self.plan, self.packet(), None)
        next_packet = select(withdrawn, "worker")["handoff"]
        self.plan = change_result(withdrawn, next_packet, "Accepted")
        self.path.write_bytes(b"new")
        with patch.object(verify_inputs, "regular_file", side_effect=AssertionError):
            old = recheck(self.plan, sent, withdraw_changed=True)
            self.assertEqual(old["status"], "changed")
            self.assertEqual(old["reason"], "different_assignment")
        self.assertEqual(
            recheck(self.plan, next_packet, withdraw_changed=True)["status"],
            "withdrawn",
        )

    def test_recheck_changed_scopes_and_stale_assignments_never_open_files(self):
        sent = self.accept()
        active = self.packet()
        stale = deepcopy(sent)
        stale["access"]["data"]["allowed_read"][0]["path"] = "new.csv"
        with patch.object(verify_inputs, "regular_file", side_effect=AssertionError):
            for packet in (stale, active):
                self.assertEqual(recheck(self.plan, packet)["status"], "changed")
            self.assertEqual(
                recheck(dict(self.plan, work=["independent"]), sent)["status"],
                "unavailable",
            )
            self.assertEqual(
                recheck(dict(self.plan, holds={"data": PAUSED}), sent)["status"],
                "blocked",
            )
            self.plan["nodes"]["data"]["text"] = "Other source"
            self.assertEqual(recheck(self.plan, sent)["status"], "unavailable")

    def test_recheck_empty_and_unpinned_assignments_cannot_be_withdrawn(self):
        self.input.pop("sha256")
        with patch.object(verify_inputs, "regular_file", side_effect=AssertionError):
            for files in ([self.input], []):
                self.plan["access"]["data"]["allowed_read"] = files
                sent = self.packet()
                after = change_result(self.plan, sent, "Manually accepted")
                out = recheck(after, sent, withdraw_changed=True)
                self.assertEqual(out["status"], "unverified")
                if not files:
                    self.assertEqual(out["reason"], "no_selected_files")
                self.assertNotIn("plan", out)

    def test_recheck_exact_cli_bytes_and_flag_combinations(self):
        path = Path("input.json")
        path.write_text(json.dumps(self.plan))
        args = [TOOL, "--handoff", path]
        raw = subprocess.check_output([*args, "--for", "worker"])
        sent = Path("sent.json")
        saved = raw.replace(b"\n", b"\r\n")
        sent.write_bytes(saved)
        accepted = subprocess.check_output(
            [*args, "--attach", sent, "--verify-inputs"], input=b"Good"
        )
        path.write_bytes(accepted)
        self.path.write_bytes(b"new")

        def run(content, code):
            p = subprocess.run(
                [*args, "--recheck", "-", "--withdraw-changed"],
                input=content,
                capture_output=True,
            )
            self.assertEqual(p.returncode, code, p.stderr)
            return json.loads(p.stdout)

        self.assertEqual(run(raw, 1)["status"], "changed")
        report = run(saved, 0)
        self.assertEqual(report["status"], "withdrawn")
        self.assertEqual(report["packet_sha256"], sha256(saved).hexdigest())
        self.assertEqual(path.read_bytes(), accepted)
        for opts in (
            ["--withdraw-changed"],
            ["--check", sent, "--withdraw-changed"],
            ["--recheck", sent, "--verify-inputs"],
            ["--recheck", sent, "--detach", sent],
            ["--recheck", sent, "--result", "-"],
        ):
            p = subprocess.run([*args, *opts], input=b"", capture_output=True)
            self.assertEqual(p.returncode, 2)
            self.assertFalse(p.stdout)
            self.assertNotIn(b"Traceback", p.stderr)


class SavedChecks(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, CODEX_HOME=str(home)))
        self.enterContext(chdir(home))
        self.path = Path("score.csv")
        self.path.write_bytes(b"data")
        b = self.board = Board(home, str(uuid4()), cwd=home)
        b.toggle(True)
        b.record(
            dict(
                decisions=[
                    choice("Recorded predictions"),
                    choice("Average by participant", 1),
                    choice("Summarize the result", 2),
                    choice("Check the labels", 1, links=[2]),
                ]
            )
        )
        self.plan = dict(
            thread=b.thread,
            work=["D02", "D04"],
            access={
                "D01": dict(
                    allowed_read=[
                        dict(path=str(self.path), sha256=sha256(b"data").hexdigest())
                    ]
                ),
                "D02": dict(write_under=["report"]),
                "D04": dict(allowed_read=[dict(path="skip.csv", sha256="0" * 64)]),
            },
        )
        self.sent = self.packet()
        change_result(self.plan, self.sent, "Measured 93.79%", verify_inputs=True)
        self.c = Composer(b)
        self.c.use([3])
        self.c.project("write", 128000)
        self.received = self.c.cache.basis.results

    def packet(self):
        return select(self.plan, "D02")["handoff"]

    def cite(self, count=1):
        self.board.record(
            dict(
                decisions=[
                    choice(f"Scale {i} at 93.79%", 3, uses_results=[2])
                    for i in range(count)
                ]
                + [choice("Vector format", 3), choice("Chart caption", 5)]
            ),
            received_results=self.received,
        )

    def recheck(self, **opts):
        return recheck(self.plan, self.sent, withdraw_changed=True, **opts)

    def test_live_join_is_rechecked_under_lock_after_file_verification(self):
        b = self.board
        b.record(dict(decisions=[choice("Combine audits", 2, 4), choice("Publish", 5)]))
        plan = dict(
            thread=b.thread, work=["D06"], access={"D01": self.plan["access"]["D01"]}
        )

        def move(*parents):
            b.refresh()
            b.record(
                dict(
                    decisions=[
                        dict(
                            id=5,
                            revision=b.rows[5]["revision"],
                            depends_on=list(parents),
                        )
                    ]
                )
            )

        def accept_during_edit(packet, *parents):
            digest = verify_inputs.sha256

            def intervene(stream):
                move(*parents)
                return digest(stream)

            with patch.object(verify_inputs, "sha256", side_effect=intervene) as reads:
                result = change_result(plan, packet, "Combined", verify_inputs=True)
            self.assertEqual(reads.call_count, 1)
            self.assertEqual(result["status"], "attached")

        issued = select(plan)["handoff"]
        accept_during_edit(issued, 4, 2)
        self.assertEqual(recheck(plan, issued)["status"], "current")
        active = select(plan)["handoff"]
        move(2, 4)
        self.assertEqual(change_result(plan, active, None)["status"], "detached")
        self.assertEqual(check(plan, issued)["status"], "changed")
        fresh = select(plan)["handoff"]
        with self.assertRaisesRegex(handoff.AssignmentChanged, "blocked"):
            accept_during_edit(fresh, 2)
        self.assertEqual(check(plan, fresh)["status"], "blocked")
        self.assertEqual(recheck(self.plan, self.sent)["status"], "current")

    def test_reordered_join_still_checks_access_before_opening_any_file(self):
        b = self.board
        b.record(dict(decisions=[choice("Combine audits", 2, 4)]))
        plan = dict(thread=b.thread, work=["D05"], access=self.plan["access"])
        issued = select(plan)["handoff"]
        b.record(dict(decisions=[dict(id=5, revision=1, depends_on=[4, 2])]))
        moved = dict(plan, access={"D05": dict(write_under=["elsewhere"])})
        with patch.object(verify_inputs, "regular_file", side_effect=AssertionError):
            result = check(moved, issued, verify_inputs=True)
            self.assertEqual(
                result["changes"], [dict(field="access", owners=["D01", "D04", "D05"])]
            )
            with self.assertRaisesRegex(ValueError, "changed"):
                change_result(moved, issued, "Late answer", verify_inputs=True)
            self.assertEqual(
                check(dict(plan, holds={"D02": PAUSED}), issued, verify_inputs=True)[
                    "status"
                ],
                "blocked",
            )

    def test_separate_current_plans_never_pool_file_access(self):
        target = Path("policy.txt")
        target.write_text("Check the threshold")
        analysis = dict(
            thread=self.board.thread,
            work=["D03"],
            access={
                "D03": dict(
                    allowed_read=[
                        dict(
                            path=str(target),
                            sha256=sha256(target.read_bytes()).hexdigest(),
                        )
                    ]
                )
            },
        )
        sent = select(analysis)["handoff"]
        self.assertNotIn("score.csv", str(sent))
        change_result(analysis, sent, "Above the cutoff", verify_inputs=True)
        self.path.write_bytes(b"replacement")
        earlier = handoff.packet_digest(self.sent, None)
        reading = []
        original = verify_inputs.regular_file

        def opened(path):
            reading.append(path)
            return original(path)

        with patch.object(verify_inputs, "regular_file", side_effect=opened):
            checked = recheck(analysis, sent, withdraw_changed=True)
        self.assertEqual(set(reading), {str(target)})
        self.assertEqual(checked["status"], "current")
        self.assertEqual(
            checked["supplied_results"], [dict(node="D02", packet_sha256=earlier)]
        )
        self.assertNotIn("score.csv", str(checked))
        self.assertNotIn("93.79%", str(checked))
        self.assertEqual(self.recheck()["status"], "withdrawn")
        self.assertEqual(recheck(analysis, sent)["status"], "unavailable")

    def test_no_selected_files_can_still_identify_the_supplied_version(self):
        other = dict(thread=self.board.thread, work=["D03"])
        sent = select(other)["handoff"]
        change_result(other, sent, "A judgement based on the report")
        with patch.object(verify_inputs, "regular_file", side_effect=AssertionError):
            report = recheck(other, sent, withdraw_changed=True)
        self.assertEqual(report["status"], "unverified")
        self.assertEqual(report["reason"], "no_selected_files")
        self.assertEqual(
            report["supplied_results"],
            [dict(node="D02", packet_sha256=handoff.packet_digest(self.sent, None))],
        )
        self.assertEqual(report["inputs"], [])

    def test_preview_is_read_only_and_commit_reopens_only_consumers(self):
        self.cite()
        b = self.board
        self.c.use([7, 6])
        initial = b.seq
        sibling = select(self.plan, "D04")
        self.path.write_bytes(b"correction")
        self.assertEqual(recheck(self.plan, self.sent)["status"], "mismatch")
        with patch.object(verify_inputs, "regular_file", side_effect=AssertionError):
            self.assertIn("93.79%", str(self.c.project("preview", 128000)))
            self.assertEqual(b.seq, initial)
            self.assertIn("93.79%", str(self.packet()))
        out = self.recheck()
        self.assertEqual(out["status"], "withdrawn")
        self.assertEqual(out["opened_reviews"], ["D05"])
        self.assertNotIn("plan", out)
        self.assertNotIn("93.79%", str(out))
        self.assertNotIn("skip.csv", str(out))
        after = self.c.project("after", 128000)["context"]
        self.assertNotIn("93.79%", str(after))
        self.assertEqual(after["choices"][1]["decision"], "Vector format")
        self.assertEqual(after["work"], ["D07", "D06"])
        self.assertEqual(b.reviews.pending(5), [5, 7])
        self.assertEqual(select(self.plan, "D04"), sibling)
        self.assertEqual(self.recheck()["status"], "unavailable")
        b.refresh()
        self.assertEqual(b.seq, initial + 2)

    def test_recheck_limits_opened_ids_and_keeps_all_reviews_on_disk(self):
        self.cite(12)
        self.path.write_bytes(b"revision")
        report = self.recheck()
        self.board.refresh()
        opened = report["opened_reviews"]
        self.assertEqual(len(opened), 8)
        self.assertEqual(report["omitted_review_count"], 4)
        self.assertEqual(len(self.board.reviews.at_source), 12)

    def test_newer_result_wins_while_inputs_are_being_read(self):
        self.path.write_bytes(b"new results")
        original = verify_inputs.sha256

        def replace(stream):
            # A second SQLite writer must be free to run during a long hash.
            change_result(self.plan, self.packet(), "Updated")
            return original(stream)

        with patch.object(verify_inputs, "sha256", replace):
            result = self.recheck()
        self.assertEqual(result["status"], "changed")
        self.assertEqual(self.packet()["agent_results"][0]["text"], "Updated")

    def test_concurrent_unrelated_return_during_selection_retries_before_reading(self):
        self.path.write_bytes(b"new data")
        audit = select(self.plan, "D04")["handoff"]
        moves = [
            lambda: change_result(self.plan, audit, "New audit"),
            lambda: self.board.record(
                dict(decisions=[dict(id=2, revision=1, links=[4])])
            ),
        ]
        original = handoff.saved

        def race(board, *args, **kwargs):
            packet = original(board, *args, **kwargs)
            if board.read_only and moves:
                moves.pop(0)()
            return packet

        with patch.object(handoff, "saved", race), patch.object(
            verify_inputs, "sha256", wraps=verify_inputs.sha256
        ) as hashes:
            self.assertEqual(self.recheck()["status"], "withdrawn")
            self.assertFalse(moves)
            self.assertEqual(hashes.call_count, 1)
        self.assertIn("New audit", str(select(self.plan, "D04")))

    def test_concurrent_replacement_during_selection_rejects_before_opening_files(self):
        original = handoff.saved
        active = self.packet()
        changes = [lambda: change_result(self.plan, active, "New result")]

        def race(board, *args, **kwargs):
            packet = original(board, *args, **kwargs)
            if board.read_only and changes:
                changes.pop()()
            return packet

        with patch.object(handoff, "saved", race), patch.object(
            verify_inputs, "regular_file", side_effect=AssertionError
        ):
            self.assertEqual(self.recheck()["reason"], "different_assignment")
        self.assertEqual(self.packet()["agent_results"][0]["text"], "New result")

    def test_never_opens_files_if_the_selected_snapshot_keeps_changing(self):
        original = handoff.saved

        def race(board, *args, **kwargs):
            packet = original(board, *args, **kwargs)
            self.board.record(
                dict(decisions=[choice(f"Another branch {self.board.seq}")])
            )
            return packet

        with patch.object(handoff, "saved", race), patch.object(
            verify_inputs, "regular_file", side_effect=AssertionError
        ):
            with self.assertRaisesRegex(ValueError, "Graph changed"):
                self.recheck()
        self.assertIn("93.79%", str(self.packet()))

    def test_same_measurement_from_new_input_cannot_be_withdrawn_by_old_receipt(self):
        self.cite()
        old = deepcopy(self.plan)
        new_file = Path("revised.csv")
        new_file.write_bytes(b"correction with unchanged mean")
        self.plan["access"]["D01"]["allowed_read"] = [
            dict(path=str(new_file), sha256=sha256(new_file.read_bytes()).hexdigest())
        ]
        issued = self.packet()
        saved = change_result(self.plan, issued, "Measured 93.79%", verify_inputs=True)
        self.assertEqual(saved["opened_reviews"], ["D05"])
        self.board.refresh()
        self.assertEqual(self.board.reviews.pending(5), [5, 7])
        self.assertEqual(recheck(self.plan, issued)["status"], "current")
        self.path.write_bytes(b"replaced")
        with patch.object(verify_inputs, "regular_file", side_effect=AssertionError):
            earlier = recheck(old, self.sent, withdraw_changed=True)
            self.assertEqual(earlier["reason"], "different_assignment")
        self.assertEqual(recheck(self.plan, issued)["status"], "current")
        self.assertNotIn("revised.csv", str(self.board.results))

    def test_identical_confirmation_preserves_the_first_receipt_and_chart(self):
        self.cite()
        original = self.packet()["agent_results"][0]
        self.board.record(dict(decisions=[dict(id=2, revision=1, links=[4])]))
        self.board.refresh()
        before = self.board.read_version
        repeated = change_result(
            self.plan, self.packet(), original["text"], verify_inputs=True
        )
        self.assertEqual(repeated["retained_packet_sha256"], original["packet_sha256"])
        self.assertNotIn("opened_reviews", repeated)
        self.board.refresh()
        self.assertEqual(self.board.read_version, before)
        self.assertEqual(self.recheck()["status"], "current")
        self.assertFalse(self.board.reviews.pending(5))

    def test_late_older_receipt_cannot_withdraw_the_same_text_reissued(self):
        self.path.write_bytes(b"new")

        def reissue():
            change_result(self.plan, self.packet(), None)
            change_result(self.plan, self.packet(), "Measured 93.79%")
            return self.plan

        self.assertEqual(self.recheck(reload_plan=reissue)["status"], "changed")
        self.assertEqual(self.packet()["agent_results"][0]["text"], "Measured 93.79%")
        with patch.object(verify_inputs, "regular_file", side_effect=AssertionError):
            self.assertEqual(self.recheck()["reason"], "different_assignment")

    def test_assignment_scope_and_live_holds_checked_before_read(self):
        with patch.object(verify_inputs, "regular_file", side_effect=AssertionError):
            for field in ("allowed_read", "citation_only", "write_under"):
                moved = deepcopy(self.plan)
                moved["access"]["D02"][field] = (
                    [dict(path="unknown", sha256="a" * 64)]
                    if field == "allowed_read"
                    else ["elsewhere"]
                )
                response = recheck(moved, self.sent, withdraw_changed=True)
                self.assertEqual(response["reason"], "access")
                self.assertEqual(response["preview_at"], self.board.thread + "/D02")
                self.assertEqual(
                    response["changes"], [dict(field="access", owners=["D02"])]
                )
            self.assertEqual(
                recheck(dict(self.plan, workspace="new"), self.sent)["reason"],
                "workspace",
            )
            self.assertEqual(
                recheck(dict(self.plan, holds={"D01": PAUSED}), self.sent)["status"],
                "blocked",
            )
            self.assertEqual(
                recheck(dict(self.plan, access={}), self.sent)["status"], "changed"
            )
            self.board.correct(self.board.rows[1], "New split")
            self.assertEqual(self.recheck()["status"], "blocked")

    def test_late_replacement_has_no_redirect_to_the_new_assignment(self):
        for withdraw in (False, True):
            with self.subTest(confirmed_mismatch=withdraw):
                sent = self.sent if not withdraw else self.next_packet
                if withdraw:
                    self.path.write_bytes(b"mismatch")

                def replace():
                    self.next_packet = self.packet()
                    change_result(self.plan, self.next_packet, "New " + str(withdraw))
                    return self.plan

                answer = recheck(
                    self.plan, sent, withdraw_changed=True, reload_plan=replace
                )
                self.assertEqual(
                    answer,
                    dict(status="changed", work=["D02"], reason="changed_during_check"),
                )
                self.assertEqual(
                    self.packet()["agent_results"][0]["text"], "New " + str(withdraw)
                )

    def test_scope_change_points_to_the_changed_input_owner(self):
        moved = deepcopy(self.plan)
        moved["access"]["D01"]["allowed_read"][0]["path"] = "private.csv"
        with patch.object(verify_inputs, "verify", side_effect=AssertionError):
            receipt = recheck(moved, self.sent, withdraw_changed=True)
        self.assertEqual(receipt["preview_at"], self.board.thread + "/D01")
        self.assertEqual(receipt["changes"], [dict(field="access", owners=["D01"])])
        self.assertNotIn("private.csv", str(receipt))
        self.assertEqual(self.recheck()["status"], "current")

    def test_permission_change_or_new_hold_during_verification_prevents_write(self):
        self.path.write_bytes(b"new data")
        for changed, status in [
            (dict(access={}), "changed"),
            (dict(holds={"D01": PAUSED}), "blocked"),
            (dict(work=["D04"]), "unavailable"),
        ]:
            with self.subTest(changes=changed):
                receipt = self.recheck(reload_plan=lambda: dict(self.plan, **changed))
                self.assertEqual(receipt["status"], status)
                self.assertIn("93.79%", str(self.packet()))

    def test_links_and_a_different_result_do_not_block_withdrawal(self):
        self.cite()
        self.path.write_bytes(b"changed")

        def edit():
            self.board.record(
                dict(decisions=[dict(id=2, revision=1, key=True, links=[4])])
            )
            change_result(self.plan, select(self.plan, "D04")["handoff"], "Independent")
            return self.plan

        self.assertEqual(self.recheck(reload_plan=edit)["status"], "withdrawn")
        self.assertEqual(
            select(self.plan, "D04")["handoff"]["agent_results"][0]["text"],
            "Independent",
        )
        self.board.refresh()
        self.assertEqual(self.board.rows[2]["value"]["links"], [4])
        self.assertEqual(self.board.reviews.pending(5), [5, 7])

    def test_another_directory_and_disabled_thread_never_open_input(self):
        other = Path("elsewhere")
        other.mkdir()
        with patch.object(verify_inputs, "regular_file", side_effect=AssertionError):
            with chdir(other):
                self.assertEqual(self.recheck()["status"], "unavailable")
            self.board.toggle(False)
            with self.assertRaisesRegex(ValueError, "enabled"):
                self.recheck()

    def test_fresh_packet_with_result_does_not_substitute_for_receipt(self):
        active = self.packet()
        with patch.object(verify_inputs, "regular_file", side_effect=AssertionError):
            self.assertEqual(
                recheck(self.plan, active, withdraw_changed=True)["reason"],
                "different_assignment",
            )
        self.path.unlink()
        self.assertEqual(self.recheck()["status"], "unverified")
        self.assertEqual(self.packet(), active)


if __name__ == "__main__":
    unittest.main()
