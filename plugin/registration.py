"""Reserve the decision tool name only in an eligible foreground thread."""

import asyncio

from bootstrap import PrivateReads

CONTEXT = "codex_decisions"
IN_USE = "Read-only · MCP name codex_decisions is in use"
DISABLED = "Read-only · codex_decisions is disabled in MCP settings"
UNVERIFIED = "Read-only · Cannot verify MCP settings. Resume to retry."


def conflict(config):
    """Recognize nested settings and per-request dotted overrides."""
    if not isinstance(config, dict):
        return UNVERIFIED
    name = "mcp_servers." + CONTEXT
    servers = config.get("mcp_servers", {})
    if not isinstance(servers, dict):
        return UNVERIFIED
    if CONTEXT in servers or name in config:
        entry = servers.get(CONTEXT, config.get(name))
        if isinstance(entry, dict) and entry.get("enabled") is False:
            return DISABLED
        return IN_USE
    if config.get(name + ".enabled") is False:
        return DISABLED
    if any(key.startswith(name + ".") for key in config):
        return IN_USE
    return ""


class Registration(PrivateReads):
    async def directory(self, params, fresh, writer, board, current):
        if params.get("cwd") is not None:
            return params["cwd"]
        if fresh:
            return "."
        # An initial resume may load project settings from a different
        # checkout. Ask for metadata only, never guess from the launcher cwd.
        thread = params.get("threadId")
        if not thread or params.get("history") is not None or params.get("path"):
            return None
        if board and board.thread == thread:
            return str(current)
        result = await self.request(
            writer, "thread/read", threadId=thread, includeTurns=False
        )
        saved = result.get("thread")
        if isinstance(saved, dict) and saved.get("id") == thread:
            return saved.get("cwd")
        return None

    async def attach(self, request, server, writer, board, current):
        params = request.get("params") or {}
        config = params.get("config")
        if config is None:
            config = {}
        if reason := conflict(config):
            return reason
        try:
            async with asyncio.timeout(2):
                cwd = await self.directory(
                    params, request["method"] == "thread/start", writer, board, current
                )
                if not isinstance(cwd, str) or not cwd.strip():
                    return UNVERIFIED
                result = await self.request(
                    writer, "config/read", includeLayers=False, cwd=cwd
                )
                if reason := conflict(result.get("config")):
                    return reason
        except (TimeoutError, OSError, RuntimeError, ValueError):
            return UNVERIFIED

        if "mcp_servers" in config:
            config["mcp_servers"][CONTEXT] = server
        else:
            config["mcp_servers." + CONTEXT] = server
        params["config"] = config
        request["params"] = params
        return ""
