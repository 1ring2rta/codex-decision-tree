"""Record and implement a new choice in one response, in either tool order."""

from contextlib import closing
import json
from pathlib import Path
import re
import runpy
import sqlite3
from unittest.mock import patch

import implementation as project
from long_project import compact, decision
import terminal as tui
from workspace import back_to_chat, context, focus_graph, graph


PLAN = {
    "Build the dashboard.": ("Show a timeline", "dashboard.py"),
    "Add a separate log viewer.": ("Show warnings first", "logs.py"),
    "Add an independent export command.": ("Compress the archive", "export.py"),
}


class Provider(project.Provider):
    def reply(self, request):
        last = request["input"][-1]
        if last.get("role") == "user" and tui.active(request):
            text = last["content"][0]["text"]
            if text in PLAN:
                tui.requests.append(request)
                choice, path = PLAN[text]
                args = dict(decisions=[decision(choice)])
                edit = project.tool(
                    request, "apply_patch", project.write_file(path, "# " + choice)
                )
                if path == "logs.py":
                    return tui.record_call(request, path, args), edit
                args["patched_paths"] = [path]
                return edit, tui.record_call(request, path, args)
        return super().reply(request)


def fields(schema):
    """Collect the names and types within one array of tool arguments."""
    item = schema["items"]
    return {
        name: field["type"]
        for variant in item.get("anyOf", [item])
        for name, field in variant["properties"].items()
    }


def check_declaration(request):
    # The CLI can simplify an MCP schema before sending it to the model.
    # A scripted call can still succeed even when its fields disappeared.
    source = Path(__file__).resolve().parents[1] / "plugin/mcp.py"
    schema = runpy.run_path(str(source))["TOOL"]["inputSchema"]["properties"]
    tools = {t.get("name"): t for t in request["tools"]}
    if "mcp__codex_decisions" in tools:
        (record,) = tools["mcp__codex_decisions"]["tools"]
        assert "patched_paths" in record["description"]
        sent = record["parameters"]["properties"]
        assert set(schema) == set(sent)
        assert sent["patched_paths"]["items"]["type"] == "string"
        for key in ("decisions", "intents"):
            assert fields(sent[key]) == fields(schema[key])
    else:
        guidance, _, signature = tools["exec"]["description"].partition(
            "mcp__codex_decisions__record_decision("
        )
        assert "patched_paths" in guidance
        signature = signature.partition("): Promise")[0]
        assert "patched_paths?: Array<string>" in signature
        assert set(schema) <= set(re.findall(r"\b(\w+)\??:", signature))
        for key in ("decisions", "intents"):
            group = re.search(rf"\b{key}\??: Array<(\{{.*?\}})>;", signature)
            assert group, key
            names = set(re.findall(r"\b(\w+)\??:", group[1]))
            assert fields(schema[key]).keys() <= names
            assert "unknown" not in group[1]


def run():
    tui.start()
    tui.send("/decisions on")
    graph()
    expected = {}
    for n, (prompt, (choice, path)) in enumerate(PLAN.items(), 1):
        request = project.send(prompt, 2)
        if n == 1:
            check_declaration(request)
        assert (tui.repo / path).read_text() == "# " + choice + "\n"
        result = next(
            item
            for item in tui.requests[-1]["input"]
            if item.get("call_id") == "call_" + path and "output" in item
        )
        receipt = tui.record_result(dict(input=[result]))
        assert receipt.get("saved") == [dict(id=n, revision=1)], receipt
        card = f"D{n:02}"
        tui.wait_for("Working · " + card)
        expected[card] = path

    (thread,) = (tui.home / "decisions").iterdir()
    compact()
    tui.check_exit()
    with closing(sqlite3.connect(thread / "board.sqlite3")) as db:
        rows = db.execute("SELECT path,nodes,fresh FROM patch_paths ORDER BY seq")
        assert list(rows) == [
            (name, json.dumps([card]), 1) for card, name in expected.items()
        ]
    tui.tmux("kill-session", "-t", "test")
    tui.start("resume", thread.name)
    tui.wait_for("Working · D03")
    for card in ("D03", "D01", "D02"):
        if card != "D03":
            focus_graph(command="/decision " + card)
            back_to_chat()
            tui.wait_for("Next input · " + card)
        packet = context(project.send("Which file implements this choice?"))
        assert packet["work"] == [card]
        assert packet["past_patches"] == [dict(path=expected[card], nodes=[card])]
    tui.check_exit()
    print(
        "PASS  both tool orders restored one file per choice after compaction and resume"
    )


if __name__ == "__main__":
    with patch.object(tui, "Provider", Provider):
        tui.run(run, patches=True)
