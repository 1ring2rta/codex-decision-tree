"""Find the files for a returned report and its successor after a restart."""

import json
from unittest.mock import patch

import implementation as project
import terminal as tui
from long_project import decision
from reconnect import saved
from return_result import handoff
from stock_handoff import mentions_graph, wait_for_stock
from workspace import context, graph


RULE = "Round the mean to two decimal places."
FILES = "Find the implementation files."
ANSWERS = "Read the earlier conclusions."
STOCK = "Continue in ordinary chat."
WORK = ("D23", "D24")
STEPS = {
    "Choose a split.": [decision("Hold out participants")],
    "Choose a score.": [decision("Calculate the mean accuracy", 1)],
    "Compare scores.": [decision("Compare the mean to the reference", 2)],
    "Add controls.": [
        decision(
            f"Apply control {i} to the last comparison. "
            "Keep every participant in the same fold. Match both the number "
            "of trials and the number of examples in each fold. "
            "Report the score for each participant separately.",
            i - 1,
        )
        for i in range(4, 23)
    ],
    "Publish both views.": [
        decision("Plot the controlled comparison", 22),
        decision("Audit the split", 1),
    ],
}
SCOPES = {("D01",): 18, ("D02",): 7, ("D03",): 7, ("D22",): 18, WORK: 2}


def names(nodes):
    return [f"{nodes[0]}/part_{i}.py" for i in range(SCOPES[nodes])]


class Provider(project.Provider):
    def reply(self, request):
        last = request["input"][-1]
        prompt = last["content"][0]["text"] if last.get("role") == "user" else None
        if not request.get("tools") or (not tui.active(request) and prompt != STOCK):
            return "Local project"
        tui.requests.append(request)
        number = str(len(tui.requests))
        if prompt in STEPS:
            args = dict(decisions=STEPS[prompt])
        elif prompt == RULE:
            args = dict(decisions=[], intents=[dict(quote=RULE, nodes=[2])])
        elif prompt in (FILES, ANSWERS):
            field = "patch_cursor" if prompt == FILES else "reply_cursor"
            args = dict(decisions=[], **{field: context(request)[field]})
        elif prompt == project.BUILD:
            paths = names(tuple(context(request)["work"]))
            edits = "".join(f"*** Add File: {path}\n+pass\n" for path in paths)
            return project.tool(
                request, "apply_patch", "*** Begin Patch\n" + edits + "*** End Patch\n"
            )
        else:
            return "Local response " + number + " " + "Checked all folds. " * 18
        return tui.record_call(request, number, args)


def run():
    tui.opts += ["-c", "model_context_window=32000"]
    tui.start()
    tui.send("/decisions on")
    graph()
    for prompt, nodes in zip(STEPS, SCOPES, strict=True):
        project.send(prompt, 2)
        assert "error" not in tui.record_result(), tui.record_result()
        tui.wait_for("Working · " + " + ".join(nodes))
        request = project.send(project.BUILD, 2)
        assert context(request)["work"] == list(nodes)
        assert all((tui.repo / name).is_file() for name in names(nodes))
    (thread,) = (tui.home / "decisions").iterdir()
    plan = thread.name + "/" + "+".join(WORK)
    audit = handoff(plan, "--for", "D24")

    def attach(node, text, *, refresh=False):
        args = (plan, "--refresh", node) if refresh else (thread.name + "/" + node,)
        task = handoff(*args) if refresh else handoff(*args, "--for", node)
        receipt = tui.home / "task.json"
        receipt.write_text(json.dumps(task))
        assert handoff(*args, "--attach", receipt, text=text)["status"] == "attached"

    def read(node):
        packet = context(project.send(FILES, 2))
        assert packet["work"] == list(WORK)
        assert handoff(plan).get("refresh_first") == [node]
        assert [r["id"] for r in packet["choices"] if r.get("refresh_first")] == [node]
        page = tui.record_result()
        assert "patch_cursor" in page
        visible = {
            r["path"]: r["nodes"]
            for result in (packet, page)
            for r in result.get("past_patches", ())
        }
        for scope in (WORK, (node,)):
            for name in names(scope):
                assert visible.get(name) == list(scope), (name, visible)
        assert saved(thread) == [23, 24]
        print("First lookup covered both working cards and", node)

    attach("D02", "Mean 93.785%")
    attach("D03", "Comparison before rounding")
    project.send(RULE, 2)
    assert "saved_intents" in tui.record_result()
    project.restart(thread, work=" + ".join(WORK))
    read("D02")
    attach("D02", "Mean 93.79%", refresh=True)
    read("D03")
    attach("D03", "Comparison after rounding", refresh=True)
    assert "refresh_first" not in handoff(plan)
    assert handoff(plan, "--for", "D24") == audit
    current = context(project.send("Check both views."))
    assert current["work"] == list(WORK)
    number = len(tui.requests)
    project.restart(thread, work=" + ".join(WORK))
    if not tui.portable:
        before = context(project.send(ANSWERS, 2))
        assert "prior_replies" not in before
        rows = context(tui.requests[-1])["prior_replies"]
        assert rows[0]["nodes"] == list(WORK), rows
        assert rows[0]["text"].startswith(f"Local response {number} ")
        assert any(r["nodes"] == ["D01"] for r in rows)
        assert not any(r["nodes"] in (["D02"], ["D03"]) for r in rows)
    assert saved(thread) == [23, 24]
    tui.send("/decisions off")
    wait_for_stock(thread)
    assert not mentions_graph(project.send(STOCK)["tools"])
    tui.check_exit()
    print("PASS  two reports, shared files, compaction, resume and stock handoff")


if __name__ == "__main__":
    with patch.object(tui, "Provider", Provider):
        tui.run(run, patches=True)
