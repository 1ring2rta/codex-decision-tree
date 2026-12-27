"""Recheck accepted evidence and follow the affected choice through a real CLI."""

from hashlib import sha256
import json
from unittest.mock import patch

import terminal as tui
from cited_result import AXIS, SCORE, WRITES, inspect, repair, save_chart, start_report
from harness import IntentProvider, RECORDS
from reconnect import saved
from return_result import handoff


def run():
    thread = start_report()
    source = tui.repo / "evaluation.csv"
    source.write_bytes(b"metric,value\nparticipant_mean,93.79\n")
    plan = tui.home / "project.json"
    plan.write_text(
        json.dumps(
            dict(
                thread=thread.name,
                work=["D02", "D04"],
                access=dict(
                    D02=dict(
                        allowed_read=[
                            dict(
                                path=source.name,
                                sha256=sha256(source.read_bytes()).hexdigest(),
                            )
                        ],
                        write_under=["private-report"],
                    ),
                    D04=dict(
                        allowed_read=[dict(path="independent.csv", sha256="0" * 64)]
                    ),
                ),
            )
        )
    )
    sent = tui.home / "sent.json"
    sent.write_text(json.dumps(handoff(plan, "--for", "D02")))
    audit = handoff(plan, "--for", "D04")
    assert (
        handoff(plan, "--attach", sent, "--verify-inputs", text=SCORE)["status"]
        == "attached"
    )
    data = save_chart()
    assert "private-report" not in str(data) and source.name not in str(data)

    def verify(*args, status=0):
        receipt = handoff(plan, "--recheck", sent, *args, status=status)
        assert "independent.csv" not in str(receipt) and "private-report" not in str(
            receipt
        )
        assert saved(thread) == [5, 6]
        return receipt

    assert verify()["status"] == "current"
    source.unlink()
    missing = verify("--withdraw-changed", status=1)
    assert missing["status"] == "unverified"
    assert missing["inputs"][0]["reason"] == "missing_file"
    source.write_bytes(b"metric,value\nparticipant_mean,88.00\n")
    assert verify(status=1)["status"] == "mismatch"
    preview, axis = inspect("Check the report before withdrawal.")
    assert (
        axis["decision"] == AXIS and preview["agent_results"] == data["agent_results"]
    )
    receipt = verify("--withdraw-changed")
    assert receipt["status"] == "withdrawn" and receipt["opened_reviews"] == ["D05"]
    assert receipt["inputs"] == [dict(path=source.name, status="file_changed")]
    assert verify("--withdraw-changed", status=1)["status"] == "unavailable"
    handoff(plan, "--attach", sent, text="Older answer", status=2)
    assert handoff(plan, "--for", "D04") == audit
    repair(thread)
    print("PASS  recheck, missing input, selective withdrawal, repair, resume and off")


if __name__ == "__main__":
    with patch.object(tui, "Provider", IntentProvider), patch.dict(RECORDS, WRITES):
        tui.run(run)
