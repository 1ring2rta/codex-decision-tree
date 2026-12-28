"""Confirm the report first, drop a rule, then lose the write to compaction."""

from threading import Event
from unittest.mock import patch

import focused_review
import implementation as project
import patch_pages
from reconnect import saved
from review_inputs import record
from review_path import CHANGE, QUOTE, event_for
from stock_handoff import mentions_graph, wait_for_stock
import terminal as tui
from workspace import context, focus_graph, graph

AXES = "Label the axes."
LEGEND = "Keep the label order in the legend."
SEED = f"{focused_review.SEED} {AXES} {LEGEND}"
REPORT = "Report score intervals"
FINISHED = Event()


def setup(request):
    result = yield record(
        request,
        *focused_review.SCRIPT[focused_review.SEED]["decisions"],
        intents=[
            dict(quote=QUOTE, nodes=[6]),
            dict(quote=AXES, nodes=[7]),
            dict(quote=LEGEND, nodes=[4]),
        ],
    )
    assert len(tui.record_result(result)["saved"]) == 7


def change(request):
    result = yield record(request, *focused_review.SCRIPT[CHANGE]["decisions"])
    assert len(tui.record_result(result)["reviews"]) == 1


def check(packet):
    assert packet["work"] == ["D07", "D01"]
    assert [c["id"] for c in packet["choices"]] == ["D07", "D01", "D05", "D03", "D02"]
    report = packet["choices"][0]
    assert report["decision"] == REPORT and report["revision"] == 3
    assert report["depends_on"] == ["D05"]
    (rule,) = packet["user_intent"]
    assert rule["nodes"] == ["D07"] and rule["quote"] == AXES
    assert LEGEND not in str(packet) and QUOTE not in str(packet)


def review(first):
    assert event_for(first)["review_path"] == 7
    initial = context(first)
    assert initial["choices"][0]["review_from"] == "D01" and LEGEND in str(initial)
    # Keep the report but remove D04. Only the scoring path remains.
    after = yield record(first, dict(focused_review.keep(7)[0], depends_on=[5]))
    assert Provider.compacted
    assert not any(
        row.get("type") in ("function_call_output", "custom_tool_call_output")
        and "saved" in str(row)
        for row in after["input"]
    )
    if not tui.portable:
        check(context(after))
    elif "code_mode_only" in tui.opts:
        # The surviving user item still shows the old report. The version
        # of D02 alone cannot tell Main that D04 left this path.
        after = yield record(after, dict(id=2, revision=2, review="keep"))
        conflict = tui.record_result(after)
        assert "Inputs changed" in conflict["error"] and "saved" not in conflict
        assert "work_cursor" not in conflict
        check(conflict["decision_context"])
    # Recover without passing a receipt or cursor from the discarded write.
    recovered = yield record(after, review_cursor="current")
    receipt = tui.record_result(recovered)
    (entry,) = receipt["open_reviews"]
    assert entry["review_path"] == 7 and entry["read_only_tip"]
    assert entry["review_count"] == 3 and entry["graph_edit"]
    assert ("decision_context" in receipt) == tui.portable
    assert "work_cursor" not in receipt
    packet = receipt["decision_context"] if tui.portable else context(recovered)
    check(packet)
    page = yield record(recovered, review_id=entry["review_id"])
    data = tui.record_result(page)
    rows = data["records"]
    assert [r["id"] for r in rows] == [2, 3, 5]
    # The list's quote cursor must survive another lookup on the same graph.
    same = yield record(page, review_cursor="current")
    assert tui.record_result(same) == receipt
    quotes = yield record(same, intent_cursor=data["intent_cursor"])
    (rule,) = tui.record_result(quotes)["intents"]
    assert rule["nodes"] == [7] and rule["quote"] == AXES
    keep = [dict(id=r["id"], revision=r["revision"], review="keep") for r in rows]
    rejected = yield record(quotes, *keep, dict(id=7, revision=3, review="keep"))
    assert "review path" in tui.record_result(rejected)["error"]
    done = yield record(rejected, *keep)
    result = tui.record_result(done)
    assert result["saved"] == [dict(id=n, revision=3) for n in [2, 3, 5]]
    packet = result["decision_context"] if tui.portable else context(done)
    check(packet)
    assert all("decision" in row for row in packet["choices"])
    closed = yield record(done, review_cursor="current")
    assert tui.record_result(closed) == dict(open_reviews=[], review_total=0)
    FINISHED.set()


class Provider(patch_pages.Provider):
    compacted = False

    def respond(self, i, item, *, pressure=False):
        if getattr(self.server, "pressure", False):
            self.server.pressure = False
            self.server.checkpoint = pressure = True
        super().respond(i, item, pressure=pressure)

    def reply(self, request):
        items = request["input"]
        if "CONTEXT CHECKPOINT COMPACTION" in str(items[-1]):
            if getattr(self.server, "checkpoint", False):
                self.server.checkpoint = False
                write = tui.record_result(dict(input=items[:-1]))
                assert write["saved"] == [dict(id=7, revision=3)]
                if tui.portable:
                    check(write["decision_context"])
                Provider.compacted = True
            return "Continue the open review."
        return super().reply(request)

    def reader(self, text, request):
        if text == SEED:
            return setup(request)
        if text == CHANGE:
            return change(request)
        if text and text.startswith("Review D01\n"):
            self.server.pressure = True
            return review(request)


def run():
    tui.start()
    tui.send("/decisions on")
    graph()
    project.send(SEED, 2)
    tui.wait_for("Working · D06 + D07")
    focus_graph("Home", "Right", "Down")
    tui.choose("Work from here")
    tui.wait_for("Working · D06")
    project.send(CHANGE, 2)
    (thread,) = (tui.home / "decisions").iterdir()
    focus_graph("End")
    tui.wait_for("┏◇ D07")
    tui.choose("Review this path")
    tui.wait_for("Enter Review this path")
    tui.key("Enter")
    assert FINISHED.wait(25)
    tui.wait_for(f"Local response {len(tui.requests)}")
    assert saved(thread) == [6]
    project.restart(thread, work="D06")
    packet = context(project.send("Check the export requirements."))
    assert packet["work"] == ["D06"]
    assert packet["choices"][0]["review_from"] == "D01"
    assert QUOTE in str(packet) and AXES not in str(packet)
    tui.send("/decisions off")
    wait_for_stock(thread)
    assert not mentions_graph(project.send("Continue in stock Codex.")["tools"])
    tui.check_exit()
    print(
        "PASS  confirmed D07, recovered D02 D03 D05, removed D04 rule, resumed D06 and stock CLI"
    )


if __name__ == "__main__":
    with patch.object(tui, "Provider", Provider):
        tui.run(run)
