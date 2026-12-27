"""Open an old mixed graph in the real CLI and repair two independent joins."""

from contextlib import chdir
import os
from pathlib import Path
import sys
from unittest.mock import patch

import terminal as tui
from harness import IntentProvider, RECORDS, turn
from long_project import compact, decision
from reconnect import saved
from stock_handoff import mentions_graph, wait_for_stock
from workspace import back_to_chat, context, focus_graph, graph
from workspace_review import read

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugin"))
from agent_results import received
from board import Board
from compose import Composer
from handoff import change_result, select

SEED = "Plan the validation figures."
READ = "Which dependencies could I repair here?"
APPLY = "Apply the proposed repair for D08."
LOCAL = "The second checkout scored 89%."
OTHER = "The first checkout scored 92%."
WRITES = {
    SEED: dict(
        decisions=[decision("Split by person"), decision("Measure accuracy", 1)]
    ),
    READ: dict(decisions=[]),
}


class Provider(IntentProvider):
    def arguments(self, request):
        args = super().arguments(request)
        if args is WRITES[READ]:
            item = context(request)["choices"][0]
            return dict(decisions=[], workspace_repair=item["workspace_repair"])
        return args


def old_graph(thread):
    # Seed the old events while Codex is closed. Current writes already prevent
    # these joins. Exercise both the inherited and the directly cited case.
    other = tui.root / "first"
    other.mkdir()

    def report(root, text):
        with chdir(root):
            plan = dict(thread=thread.name, work=["D02"])
            change_result(plan, select(plan)["handoff"], text)
            return Board(tui.home, thread.name, cwd=root)

    def write(board, *items):
        packet = Composer(board).portable_selection([2])[0]
        board.record(dict(decisions=list(items)), received_results=received(packet))

    with patch.dict(os.environ, CODEX_HOME=str(tui.home)):
        a = report(other, OTHER)
        write(
            a,
            decision("Use the first scale", 2, uses_results=[2]),
            decision("Show the old legend", 3),
        )
        b = report(tui.repo, LOCAL)
        write(b, decision("Use the second scale", 2, uses_results=[2]))
        write(
            b,
            decision("Overlay the estimates", 5, key=True),
            decision("Export the chart", 6),
            decision("Label the estimate", 1, 2, uses_results=[2]),
            decision("Add the caption", 8),
        )
        with b.write() as db:
            for n, parents in ((6, [5, 4]), (8, [1, 4])):
                row = b.rows[n]
                b.append(
                    db,
                    dict(row, revision=2, value=dict(row["value"], depends_on=parents)),
                )
        Composer(b).use([8])


def run():
    tui.start()
    tui.send("/decisions on")
    graph()
    turn(SEED)
    (thread,) = (tui.home / "decisions").iterdir()
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")
    old_graph(thread)
    before = read(thread)

    def resume():
        tui.start("resume", thread.name)
        graph()
        tui.wait_for("Working · D08")
        assert saved(thread) == [8]

    resume()
    request = turn(READ, "D08")
    assert (
        any(r.get("name") == "decision_context" for r in request["input"])
        == tui.portable
    )
    packet = context(request)
    # D02 is still a live input here. The held choice cannot replace its
    # result with the one from the first checkout.
    assert packet["agent_results"][0]["text"] == LOCAL and OTHER not in str(packet)
    assert "Label the estimate" not in str(packet)
    ref = packet["choices"][0]["workspace_repair"]
    assert ref == dict(id=8, revision=2)
    preview = tui.record_result()
    assert preview == dict(
        **ref, status="preview", keep=[1], connect=[2], disconnect=[4]
    ), preview
    compact()
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")
    resume()
    assert read(thread) == before
    count = len(tui.requests)
    focus_graph("Home")
    tui.choose("Explore project", "Next key decision")
    tui.wait_for("┏★ D06")
    for key in ("Escape", "Enter"):
        tui.choose("Repair dependencies")
        tui.wait_for("Enter Apply repair")
        for text in ("Keep", "D05", "Use the second scale", "Disconnect", "D04"):
            assert text in tui.screen(), text
        assert "Show the old legend" not in tui.screen()
        assert read(thread) == before and saved(thread) == [8]
        tui.key(key)
        tui.wait_for("↑↓←→ Move")
    back_to_chat()
    assert len(tui.requests) == count
    after = read(thread)
    assert after[6]["value"] == dict(before[6]["value"], depends_on=[5])
    assert after[7]["needs_review"] and after[8] == before[8]
    assert saved(thread) == [8]
    # Browsing D06 previews it for the next typed message. Resume from
    # the saved D08 position to apply its separate proposal.
    tui.wait_for("Next input · D06")
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")
    resume()
    assert read(thread) == after
    print(
        "Local repair verified after preview, cancellation, compaction and three resumes."
    )

    RECORDS[APPLY] = dict(
        decisions=[dict(**ref, depends_on=preview["keep"] + preview["connect"])]
    )
    turn(APPLY, "D08")
    done = read(thread)
    assert done[8]["value"] == dict(before[8]["value"], depends_on=[1, 2])
    assert done[8]["result_refs"] == before[8]["result_refs"]
    assert done[9]["needs_review"] and done[7] == after[7]
    assert done[3] == before[3] and done[4] == before[4]
    selected = context(turn("Which score is still in use?", "D08"))
    assert selected["agent_results"][0]["text"] == LOCAL and OTHER not in str(selected)
    tui.send("/decisions off")
    wait_for_stock(thread)
    count = len(tui.requests)
    tui.send("Continue without the map.")
    tui.wait_for(f"Local response {count + 1}")
    assert not mentions_graph(tui.requests[-1]["tools"])
    tui.check_exit()
    print(
        "PASS  scoped preview, exact repair, downstream review, original result and stock CLI"
    )


if __name__ == "__main__":
    with patch.object(tui, "Provider", Provider), patch.dict(RECORDS, WRITES):
        tui.run(run)
