"""Check scoped user instructions in real Codex requests, including after /compact."""

from io import BytesIO
import json
from unittest.mock import patch

import terminal as tui
from workspace import back_to_chat, context, focus_graph, graph, reply


SEED = "Set up the export graph."
CSV = "Keep the original CSV header order."
PROJECT = "Use UTF-8 for every export."
SCHEMA = "Publish the schema under a versioned filename."
CSV_PROMPT = f"Two constraints. {CSV} {PROJECT}"
SCHEMA_PROMPT = f"For schema files only, please follow this rule. {SCHEMA}"
STALE = "Check whether the schema is missing anything."
REWRITE = "Revise CSV quoting while keeping the tag rules."
REPLACEMENT = "Export CSV with all fields quoted"

# Seed the entire graph in one turn. D03 requires D01, while D07 has
# neither a dependency on D01 nor a work origin there.
RECORDS = {
    SEED: dict(decisions=[tui.fixture, *tui.graph_choices()]),
    CSV_PROMPT: dict(
        decisions=[],
        intents=[dict(quote=CSV, nodes=[1]), dict(quote=PROJECT, project=True)],
    ),
    SCHEMA_PROMPT: dict(decisions=[], intents=[dict(quote=SCHEMA, nodes=[7])]),
    # The quote exists in earlier user history but not in this turn.
    STALE: dict(decisions=[], intents=[dict(quote=CSV, nodes=[7])]),
    REWRITE: dict(
        decisions=[
            dict(tui.fixture, id=1, revision=1, decision=REPLACEMENT),
            # Reaffirm the tag rule in the same batch, leaving its text intact.
            dict(tui.graph_choices()[1], id=3, revision=1),
        ]
    ),
}


class IntentProvider(tui.Provider):
    """Script the MCP calls. The usual mock handles replies and summaries."""

    def arguments(self, request):
        last = request["input"][-1]
        prompt = last["content"][0]["text"] if last.get("role") == "user" else None
        return RECORDS.get(prompt)

    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        request = json.loads(raw)
        arguments = self.arguments(request) if request.get("tools") else None
        if arguments is None:
            with patch.object(self, "rfile", BytesIO(raw)):
                return super().do_POST()
        tui.requests.append(request)
        number = str(len(tui.requests))
        item = tui.record_call(request, number, arguments)
        response = dict(id="resp_" + number)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for event in (
            dict(type="response.created", response=response),
            dict(type="response.output_item.done", item=item),
            dict(
                type="response.completed", response=dict(response, status="completed")
            ),
        ):
            self.wfile.write(("data: " + json.dumps(event) + "\n\n").encode())


def turn(prompt, *work, after=()):
    index = len(tui.requests)
    tool = prompt in RECORDS
    tui.send(prompt)
    reply(index + (2 if tool else 1), prompt, *work, tool=tool, after=after)
    if tool:
        result = tui.record_result()
        if prompt == STALE:
            assert "current user" in result.get("error", ""), result
            assert "saved_intents" not in result
        else:
            assert "error" not in result, result
        if prompt in (CSV_PROMPT, SCHEMA_PROMPT):
            ids = (1, 2) if prompt == CSV_PROMPT else (3,)
            assert result["saved_intents"] == [dict(id=n, revision=1) for n in ids]
    return tui.requests[index]


def check(prompt, node, *prerequisites, schema=False):
    # Only the current projection is scoped. In portable mode the native
    # transcript can still contain earlier user messages and tool results.
    request = turn(prompt, node)
    packet = context(request)
    expected = []
    if node != "D07":
        expected.append(dict(id="I01", revision=1, quote=CSV, nodes=["D01"]))
    expected.append(dict(id="I02", revision=1, quote=PROJECT, project=True))
    if schema:
        expected.append(dict(id="I03", revision=1, quote=SCHEMA, nodes=["D07"]))
    assert sorted(packet["user_intent"], key=lambda row: row["id"]) == expected, packet
    order = [*prerequisites, node]
    assert packet["dependency_groups"] == [[n] for n in order], packet
    assert {row["id"] for row in packet["choices"]} == set(order), packet
    return request


def messages(request, role):
    return [
        part["text"]
        for item in request["input"]
        if item.get("role") == role
        for part in item["content"]
        if "text" in part
    ]


def rewrite():
    # D03 itself never changes. Only its prerequisite D01 is rewritten.
    prompt = "Now check the tag format."
    check(prompt, "D03", "D01")
    old = f"Local response {len(tui.requests)}"
    before = turn(REWRITE, "D03")
    assert old in messages(before, "assistant")
    new = f"Local response {len(tui.requests)}"
    after = check("Recheck the tag format.", "D03", "D01")
    choices = {c["id"]: c["decision"] for c in context(after)["choices"]}
    assert choices == {"D03": "Lowercase tags", "D01": REPLACEMENT}
    assert prompt in messages(after, "user")
    replies = messages(after, "assistant")
    assert new in replies
    portable = any(item.get("name") == "decision_context" for item in after["input"])
    assert (old in replies) == portable, replies
    return "portable" if portable else "native"


def harness():
    tui.start()
    tui.send("/decisions on")
    graph()
    seed = turn(SEED)
    tools = [
        tool
        for namespace in seed["tools"]
        if namespace.get("name") == "mcp__codex_decisions"
        for tool in namespace["tools"]
        if tool["name"] == "record_decision"
    ]
    if "code_mode_only" in tui.opts:
        assert not tools and any(t.get("name") == "exec" for t in seed["tools"])
    else:
        (tool,) = tools
        assert "intents" in tool["parameters"]["properties"]
    tui.wait_for("Working · D06 + D07")
    focus_graph("Home")
    tui.wait_for("┏◇ D01")
    back_to_chat()
    turn(CSV_PROMPT, "D01")
    check("Check the CSV export.", "D01")
    focus_graph()
    tui.choose("Explore project", "Next key decision")
    tui.wait_for("┏★ D03")
    back_to_chat()
    mode = rewrite()
    focus_graph("End")
    tui.wait_for("┏◇ D07")
    back_to_chat()
    check("Check the schema independently.", "D07")
    turn(STALE, "D07")
    turn(SCHEMA_PROMPT, "D07")
    check("Check the schema instructions.", "D07", schema=True)

    tui.send("/compact")
    tui.wait_for("Context compacted", 20)
    check("Recall the schema constraints.", "D07", schema=True)
    (thread,) = (tui.home / "decisions").iterdir()
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")
    tui.start("resume", thread.name)
    tui.wait_for("Working · D07")
    check("Resume the schema task.", "D07", schema=True)
    focus_graph("Home")
    tui.wait_for("┏◇ D01")
    back_to_chat()
    check("Return to CSV.", "D01")
    # Native history emits no printable keys. Sending a recalled prompt must
    # still use the card we previewed, with that card's own constraints.
    focus_graph("End")
    tui.wait_for("┏◇ D07")
    back_to_chat()
    tui.key("Up")
    tui.wait_for("› Return to CSV.")
    assert "Working · D01" in tui.screen()
    number = len(tui.requests) + 1
    tui.key("Enter")
    reply(number, "Return to CSV.", "D07")
    recalled = context(tui.requests[-1])
    assert {item["quote"] for item in recalled["user_intent"]} == {PROJECT, SCHEMA}
    tui.wait_for("Working · D07")
    tui.check_exit()
    print(
        f"PASS  {mode} project and node instructions, stale quote rejection, prerequisite order, reply selection, /compact and resume"
    )


if __name__ == "__main__":
    with patch.object(tui, "Provider", IntentProvider):
        tui.run(harness)
