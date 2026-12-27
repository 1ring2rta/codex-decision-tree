"""Find the cause of a long blocked path without losing the independent work."""

import json
from unittest.mock import patch

import terminal as tui
from harness import IntentProvider, RECORDS, turn
from long_project import compact
from reconnect import saved
from return_result import handoff
from stock_handoff import mentions_graph, wait_for_stock
from workspace import back_to_chat, context, focus_graph, graph
from workspace_repair import Board, Composer, SEED, WRITES, LOCAL, OTHER, old_graph
from workspace_review import read

INSPECT = "Which input blocks the chart export?"
TIP = 159
WORK = (f"D{TIP}", "D05")


class Provider(IntentProvider):
    def arguments(self, request):
        args = super().arguments(request)
        if args is RECORDS[INSPECT]:
            rows = context(request)["choices"]
            ref = next(
                (r["workspace_repair"] for r in rows if "workspace_repair" in r), None
            )
            if ref:
                return dict(decisions=[], workspace_repair=ref)
        return args


def seed(thread):
    old_graph(thread)
    board = Board(tui.home, thread.name, cwd=tui.repo)
    with board.write() as db:
        # A saved chain predates the cross-directory join check. D06
        # combines reports, while D05 still has its own local report.
        template = board.rows[7]
        parent = 7
        for n in range(10, TIP + 1):
            value = dict(
                template["value"],
                decision=f"Hidden chart detail {n}",
                depends_on=[parent],
                key=n == TIP,
            )
            board.append(db, dict(template, id=n, value=value))
            parent = n
    Composer(board).use([TIP, 5])


def run():
    tui.start()
    tui.send("/decisions on")
    graph()
    turn(SEED)
    (thread,) = (tui.home / "decisions").iterdir()
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")
    seed(thread)
    original = read(thread)
    path = thread.name + "/" + "+".join(WORK)
    for attempt in (1, 2):
        tui.start("resume", thread.name)
        graph()
        tui.wait_for("Working · " + " + ".join(WORK))
        assert saved(thread) == [TIP, 5]
        packet = handoff(path)
        (blocked,) = packet["blocked"]
        assert blocked["id"] == WORK[0] and [r["id"] for r in blocked["by"]] == [
            "D06",
            "D03",
        ]
        assert packet["handoff"]["work"] == ["D05"]
        assert "Repair dependencies" in str(blocked)
        assert "Hidden chart" not in str(packet) and OTHER not in str(packet)
        handoff(path, "--for", WORK[0], status=2)
        sent = tui.home / "sent.json"
        sent.write_text(json.dumps(handoff(path, "--for", "D05")))
        assert handoff(path, "--check", sent)["status"] == "current"
        request = turn(INSPECT, *WORK)
        assert (
            any(r.get("name") == "decision_context" for r in request["input"])
            == tui.portable
        )
        projected = context(request)
        assert [r["id"] for r in projected["choices"][:5]] == [
            *WORK,
            "D02",
            "D01",
            "D06",
        ]
        assert projected["choices"][4]["workspace_repair"] == dict(id=6, revision=2)
        routes = projected.get("work_blockers", [])
        assert routes == [dict(id=WORK[0], by=["D06"])], projected
        assert projected["agent_results"][0]["text"] == LOCAL
        assert "Hidden chart" not in str(projected) and OTHER not in str(projected)
        assert "decision_cursor" in projected
        assert tui.record_result() == dict(
            id=6, revision=2, status="preview", keep=[5], connect=[], disconnect=[4]
        )
        if attempt == 1:
            compact()
            tui.check_exit()
            tui.tmux("kill-session", "-t", "test")
    print(
        "Verified",
        "portable" if tui.portable else "native",
        "work, cited score and repair before and after compaction.",
    )

    count = len(tui.requests)
    focus_graph()
    tui.wait_for(f"┏★ D{TIP}")
    tui.choose("Go to D06")
    tui.wait_for("┏★ D06")
    tui.choose("Repair dependencies")
    tui.wait_for("Enter Apply repair")
    tui.key("Escape")
    tui.wait_for("↑↓←→ Move")
    tui.choose("Explore project", "Return from branch")
    tui.wait_for(f"┏★ D{TIP}")
    back_to_chat()
    assert len(tui.requests) == count
    assert saved(thread) == [TIP, 5] and read(thread) == original
    tui.send("/decisions off")
    wait_for_stock(thread)
    tui.send("Continue in chat.")
    tui.wait_for(f"Local response {count+1}")
    assert not mentions_graph(tui.requests[-1]["tools"])
    tui.check_exit()
    print(
        "PASS  two causes, independent handoff, jump, cancellation, return and stock CLI"
    )


if __name__ == "__main__":
    with patch.object(tui, "Provider", Provider), patch.dict(
        RECORDS, {SEED: WRITES[SEED], INSPECT: dict(decisions=[])}
    ):
        tui.run(run)
