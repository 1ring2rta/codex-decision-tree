"""Read a different set of blocking decisions for each selected path."""

from unittest.mock import patch

import terminal as tui
from harness import IntentProvider, RECORDS, turn
from long_project import compact
from reconnect import saved
from return_result import handoff
from stock_handoff import mentions_graph, wait_for_stock
from workspace import context, graph
from workspace_repair import Board, Composer, LOCAL, OTHER, SEED, WRITES, old_graph
from workspace_review import read

ASK = "Which of the three exports need the first report?"
WORK = ("D10", "D11", "D12", "D05")
SCALES = range(13, 120)


class Provider(IntentProvider):
    def arguments(self, request):
        args = super().arguments(request)
        if args is RECORDS[ASK]:
            cursor = context(request).get("decision_cursor")
            if cursor:
                return dict(decisions=[], decision_cursor=cursor)
        return args


def seed(thread):
    old_graph(thread)
    b = Board(tui.home, thread.name, cwd=tui.repo)
    # An old export combines many scales with two joins. The first two
    # exports each need only one of those paths. D05 can still proceed.
    with b.write() as db:
        for n, parents in (
            (10, [4]),
            (11, [7]),
            (12, [4, 6, 9, *SCALES]),
            *((n, [2]) for n in SCALES),
        ):
            row = b.rows[3 if n in SCALES else 7]
            value = dict(row["value"], decision=f"Hidden scale {n}", depends_on=parents)
            b.append(db, dict(row, id=n, value=value))
    Composer(b).use([10, 11, 12, 5])


def run():
    tui.start()
    tui.send("/decisions on")
    graph()
    turn(SEED)
    (thread,) = (tui.home / "decisions").iterdir()
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")
    seed(thread)
    before = read(thread)
    wide = {"D03", "D06", "D08", *(f"D{n:02}" for n in SCALES)}
    for attempt in range(2):
        tui.start("resume", thread.name)
        graph()
        assert saved(thread) == [10, 11, 12, 5]
        assignment = handoff(thread.name + "/" + "+".join(WORK))
        assert assignment["handoff"] == handoff(thread.name + "/D05")["handoff"]
        assert [item["id"] for item in assignment["blocked"]] == list(WORK[:3])
        packet = context(turn(ASK, *WORK))
        page = tui.record_result()
        assert packet["agent_results"][0]["text"] == LOCAL
        assert "review_cursor" not in packet
        for response in (packet, page):
            assert OTHER not in str(response) and "Hidden scale" not in str(response)
        causes = {}
        for row in packet.get("work_blockers", []) + page.get("work_blockers", []):
            if row["id"] == "D12":
                assert row["total"] == len(wide)
            causes.setdefault(row["id"], []).extend(row["by"])
        assert set(causes) == set(WORK[:3]), causes
        assert causes["D10"] == ["D03"] and causes["D11"] == ["D06"]
        assert causes["D12"][0] == "D06"
        assert len(causes["D12"]) == len(wide) and set(causes["D12"]) == wide
        assert read(thread) == before and saved(thread) == [10, 11, 12, 5]
        if not attempt:
            compact()
            tui.check_exit()
            tui.tmux("kill-session", "-t", "test")
    print(
        "Verified three blocked exports, 110 distinct causes and the independent packet."
    )
    count = len(tui.requests)
    tui.send("/decisions off")
    wait_for_stock(thread)
    tui.send("Continue in chat.")
    tui.wait_for(f"Local response {count+1}")
    assert not mentions_graph(tui.requests[-1]["tools"])
    tui.check_exit()
    print("PASS  per-path blockers, decision cursor, compaction, resume and stock CLI")


if __name__ == "__main__":
    with patch.object(tui, "Provider", Provider), patch.dict(
        RECORDS, {SEED: WRITES[SEED], ASK: dict(decisions=[])}
    ):
        tui.run(run)
