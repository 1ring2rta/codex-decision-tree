"""Keep user MCP settings intact across a real graph, resume and stock handoff."""

import json
from pathlib import Path
import sys


def extension():
    """A user-owned stdio service with a tool distinct from the graph tool."""
    for line in sys.stdin:
        message = json.loads(line)
        if "id" not in message:
            continue
        if message["method"] == "initialize":
            result = dict(
                protocolVersion=message["params"]["protocolVersion"],
                capabilities=dict(tools={}),
                serverInfo=dict(name="existing", version="1"),
            )
        elif message["method"] == "tools/list":
            tool = dict(
                name="existing_tool",
                description="A configured extension",
                inputSchema=dict(type="object", properties={}),
            )
            result = dict(tools=[tool])
        else:
            result = {}
        print(
            json.dumps(dict(jsonrpc="2.0", id=message["id"], result=result)), flush=True
        )


if __name__ == "__main__" and sys.argv[1:2] == ["--extension"]:
    extension()
    sys.exit(0)

import terminal as tui
from stock_handoff import mentions_graph, wait_for_stock
from workspace import context, graph


def stop():
    tui.check_exit()
    tui.tmux("kill-session", "-t", "test")


def probe(text, history, *, existing=True):
    count = len(tui.requests)
    tui.send(text)
    tui.wait_for(f"Local response {count+1}")
    request = tui.requests[-1]
    tools = json.dumps(request["tools"])
    assert ("existing_tool" in tools) == existing
    assert "record_decision" not in tools
    assert request["input"][-1]["content"][0]["text"] == text
    assert not mentions_graph(request.get("instructions"))
    for item in request["input"]:
        if mentions_graph(item):
            assert history.get(item.get("id")) == item, item


def server_config():
    path = tui.home / "config.toml"
    original = path.read_text()
    args = ["-IS", str(Path(__file__).resolve()), "--extension"]
    fields = [f"command={json.dumps(sys.executable)}", f"args={json.dumps(args)}"]
    tool = "\n".join(fields)
    setting = "mcp_servers.codex_decisions={" + ",".join(fields) + "}"
    tui.start("-c", setting)
    assert "Read-only" not in tui.screen()
    tui.send("/decisions on")
    tui.wait_for("MCP name codex_decisions is in use")
    probe("Use the configured extension.", {})
    stop()

    # An unrelated service can coexist with tracking.
    path.write_text(original + "\n[mcp_servers.other]\n" + tool)
    tui.start(reopen=True)
    graph()
    tui.send("create-item")
    tui.wait_for("Working · D01")
    tui.wait_for("Local response 3")
    tools = json.dumps(tui.requests[-1]["tools"])
    assert "existing_tool" in tools and "record_decision" in tools
    history = {item["id"]: item for item in tui.requests[-1]["input"] if item.get("id")}
    (thread,) = (tui.home / "decisions").iterdir()
    flag = (thread / "enabled").read_bytes()
    stop()

    # Start in a different checkout. Only the resumed project's MCP settings
    # apply, including changes made while the TUI was closed.
    elsewhere = tui.root / "elsewhere"
    (elsewhere / ".git").mkdir(parents=True)
    path.write_text(original + f'\n[projects."{elsewhere}"]\ntrust_level="trusted"\n')
    project = tui.repo / ".codex" / "config.toml"
    project.parent.mkdir(exist_ok=True)
    project.write_text("[mcp_servers.codex_decisions]\n" + tool)
    tui.repo = elsewhere
    tui.start("resume", thread.name)
    graph()
    tui.wait_for("Read-only")
    assert tui.cursor()[2]
    tui.send("/decision")
    tui.wait_for("Esc Chat")
    tui.wait_for("Enter Actions")
    tui.wait_for("Use CSV only")
    tui.key("Enter")
    tui.wait_for("View details")
    assert "Explore project" not in tui.screen()
    assert (
        "Turn on tracking" not in tui.screen() and "Edit decision" not in tui.screen()
    )
    tui.key("Escape", "Escape")
    tui.wait_for("/decision Graph")
    assert tui.cursor()[2] and "Next input" not in tui.screen()
    tui.send("/decisions clear")
    tui.wait_for("MCP name codex_decisions is in use")
    probe("Continue with the original tools.", history)
    assert (thread / "enabled").read_bytes() == flag
    stop()

    other = elsewhere / ".codex" / "config.toml"
    other.parent.mkdir(exist_ok=True)
    project.rename(other)
    tui.start("resume", thread.name)
    graph()
    tui.send("Use the original selection.")
    tui.wait_for("Local response 5")
    assert context(tui.requests[-1])["work"] == ["D01"]
    assert "existing_tool" not in json.dumps(tui.requests[-1]["tools"])
    history = {item["id"]: item for item in tui.requests[-1]["input"] if item.get("id")}
    stop()

    tui.repo = project.parent.parent
    path.write_text(
        original + "\n[mcp_servers.codex_decisions]\nenabled=false\n" + tool
    )
    tui.start("resume", thread.name)
    tui.send("/decisions on")
    tui.wait_for("codex_decisions is disabled")
    probe("Keep the service disabled.", history, existing=False)
    tui.send("/decisions off")
    wait_for_stock(thread)
    assert (thread / "stock").is_file() and not (thread / "enabled").exists()
    probe("Continue in stock Codex.", history, existing=False)
    tui.check_exit()
    print(
        "PASS  user, project and CLI settings, read-only map, automatic recovery, stock handoff"
    )


if __name__ == "__main__":
    tui.run(server_config)
