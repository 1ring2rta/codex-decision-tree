"""A second instruction changes the reporting rule during a format review."""

import json
import sys
from unittest.mock import patch

import implementation as project
from long_project import decision
import patch_pages
from reconnect import REVIEW, saved
from review_inputs import DETAIL, SUMMARY, record, verify_report, write_report
from review_path import event_for
from review_reconnect import continue_review
import terminal as tui
from workspace import back_to_chat, context, focus_graph


OLD = "Use a short summary only at 90% accuracy or higher"
NEW = "Use a short summary only at 95% accuracy or higher"
SEED = "Prepare validation and benchmark reports. " + OLD + "."
FORMAT = "Switch the validation report to Markdown."
AWAY = False
PLAN = dict(
    decisions=[
        decision("Split by person", key=True),
        decision("Score the validation split", 1),
        decision("Write validation results in plain text"),
        decision(SUMMARY, 2, 3),
        decision("Run the benchmark separately"),
    ],
    intents=[dict(quote=OLD, nodes=[2, 5])],
)


def open_report(request):
    opened = yield record(request, decision("Use Markdown", id=3, revision=1))
    (review,) = tui.record_result(opened)["reviews"]
    if AWAY:
        return
    owner = review["review_id"]
    listed = yield record(opened, review_id=owner)
    page = tui.record_result(listed)
    (report,) = page["records"]
    assert (report["id"], report["revision"]) == (4, 2)
    read = yield record(listed, intent_cursor=page["intent_cursor"])
    (rule,) = tui.record_result(read)["intents"]
    assert rule == dict(id=1, revision=1, quote=OLD, nodes=[2], other_node_count=1)
    Provider.prior = owner, report, rule
    if not GRAPH:
        yield from change_rule(read)


def change_rule(request):
    update = dict(id=1, revision=1, quote=NEW, nodes=[5 if OTHER else 2])
    changed = yield record(request, intents=[update])
    (rule,) = tui.record_result(changed)["saved_intents"]
    assert rule["retained"] == dict(id=1, revision=2, nodes=[2 if OTHER else 5])
    if not GRAPH:
        yield from finish(changed)


def finish(request):
    owner, report, rule = Provider.prior
    scope = {} if GRAPH else dict(review_id=owner)
    delayed = dict(id=report["id"], revision=report["revision"], review="keep")
    response = yield record(request, delayed, **scope)
    result = tui.record_result(response)
    if OTHER:
        # Only the benchmark changed. The original validation read is valid.
        assert result == dict(saved=[dict(id=4, revision=3)])
    else:
        assert "Stale decision D04" in result["error"] and "saved" not in result
        page = result["current_review"]
        (report,) = page["records"]
        assert report["revision"] == 3 and report["needs_review"]
        response = yield record(response, intent_cursor=page["intent_cursor"])
        data = tui.record_result(response)
        assert data["review_id"] == owner
        (rule,) = data["intents"]
        assert rule == dict(id=2, revision=1, nodes=[2], quote=NEW)
    # Use the quote returned by the tool. The command reads the predictions
    # on disk, with the same score and program for either placement.
    ran, output = yield from write_report(response, dict(decision=rule["quote"]))
    if not OTHER:
        assert "3 901/986" in output
        update = decision(DETAIL, 2, 3, id=report["id"], revision=report["revision"])
        done = yield record(ran, update, **scope)
        assert tui.record_result(done) == dict(saved=[dict(id=4, revision=4)])


def finish_from_graph(request):
    # The operator is working on the benchmark, but the review belongs to
    # validation. Use only what arrived with the review, before any retry.
    support = next(
        json.loads(item["output"])
        for item in reversed(request["input"])
        if item.get("name") == "decision_continuity"
    )
    (rule,) = support["user_intent"]
    assert rule["nodes"] == ["D02"]
    assert context(request)["work"] == ["D03"]
    (pending,) = event_for(request)["review"]
    ran, output = yield from write_report(request, dict(decision=rule["quote"]))
    if "3 901/986" in output:
        update = decision(DETAIL, 2, 3, **pending)
    else:
        update = dict(pending, review="keep")
    done = yield record(ran, update)
    assert tui.record_result(done) == dict(
        saved=[dict(id=4, revision=pending["revision"] + 1)]
    )


class Provider(patch_pages.Provider):
    def reader(self, text, request):
        if text == (FORMAT if GRAPH else FORMAT + " " + CHANGE):
            return open_report(request)
        if text == CHANGE:
            return change_rule(request)
        if text == "Review D03\n" + REVIEW:
            assert event_for(request)["review"] == [
                dict(id=4, revision=2 if OTHER else 3)
            ]
            return finish_from_graph(request) if AWAY else finish(request)


def run():
    project.start_project()
    focus_graph("Home", "Right", "Right")
    tui.wait_for("┏◇ D04")
    tui.choose("Work from here")
    tui.wait_for("Working · D04")
    if GRAPH:
        project.send(FORMAT, 2 if AWAY else 4)
    else:
        project.send(FORMAT + " " + CHANGE, 8 if OTHER else 10)
    (thread,) = (tui.home / "decisions").iterdir()
    if GRAPH:
        project.restart(thread)
        project.send(CHANGE, 2)
        project.restart(thread)
        tui.wait_for("Review from D03")
        if AWAY:
            focus_graph("End")
            tui.wait_for("┏◇ D05")
            tui.choose("Work from here")
            tui.wait_for("Working · D05")
            focus_graph("Home", "Right", "Right")
            tui.wait_for("┏◇ D04")
        else:
            focus_graph()
        tui.choose("Review from D03")
        continue_review(4 if AWAY or OTHER else 6)
    if AWAY:
        assert saved(thread) == [5]
        project.restart(thread, work="D05")
        last = context(project.send("Continue working here."))
        assert last["work"] == ["D05"]
        (rule,) = last["user_intent"]
        assert rule["nodes"] == ["D05"] and rule["quote"] == (NEW if OTHER else OLD)
        focus_graph("Home", "Right", "Right")
        tui.wait_for("┏◇ D04")
        back_to_chat()
    else:
        project.restart(thread)
    final = context(project.send("Continue from the report."))
    assert final["work"] == ["D04"] and saved(thread) == [4]
    choices = {r["id"]: r for r in final["choices"]}
    assert set(choices) == {"D01", "D02", "D03", "D04"}
    assert choices["D04"]["decision"] == (SUMMARY if OTHER else DETAIL)
    assert choices["D04"]["revision"] == (3 if OTHER else 4)
    (rule,) = final["user_intent"]
    assert rule["nodes"] == ["D02"] and rule["quote"] == (OLD if OTHER else NEW)
    verify_report(not OTHER)
    focus_graph("End")
    tui.wait_for("┏◇ D05")
    tui.key("Escape")
    tui.wait_for("Next input · D05")
    sibling = context(project.send("Check the benchmark."))
    (rule,) = sibling["user_intent"]
    assert rule["nodes"] == ["D05"] and rule["quote"] == (NEW if OTHER else OLD)
    tui.check_exit(inline="--no-alt-screen" in tui.opts)
    print("PASS  the report used its own current rule and the benchmark kept its scope")


if __name__ == "__main__":
    AWAY = "--away" in sys.argv
    GRAPH, OTHER = AWAY or "--graph" in sys.argv, "--other" in sys.argv
    CHANGE = (
        ("For the benchmark only. " if OTHER else "For validation only. ") + NEW + "."
    )
    sys.argv[:] = [s for s in sys.argv if s not in ("--graph", "--other", "--away")]
    with (
        patch.object(tui, "Provider", Provider),
        patch.object(project, "SEED", SEED),
        patch.object(project, "PLAN", PLAN),
    ):
        tui.run(run, patches=True)
