"""Small stdio MCP adapter. The parent owns the board and verifies the active thread."""

import json
import socket
import sys

FIELDS = {
    "id": {"type": "integer", "minimum": 1},
    "revision": {"type": "integer", "minimum": 1},
    "decision": {"type": "string", "maxLength": 240},
    "group": {
        "type": "array",
        "items": {"type": "string", "maxLength": 64},
        "maxItems": 12,
    },
    "reason": {"type": "string", "maxLength": 400},
    "impact": {"type": "string", "maxLength": 400},
    "stage": {"type": "string", "enum": ["planned", "running", "applied"]},
}
TOOL = {
    "name": "record_decision",
    "description": "Only when decision tracking is ON for Main. Record choices, update by id and revision, or read a page with decisions=[] and optional after_id.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "decisions": {
                "type": "array",
                "maxItems": 32,
                "items": {
                    "type": "object",
                    "properties": FIELDS,
                    "required": ["decision", "reason", "impact", "stage"],
                    "additionalProperties": False,
                },
            },
            "after_id": {"type": "integer", "minimum": 0},
        },
        "required": ["decisions"],
        "additionalProperties": False,
    },
    "annotations": {"destructiveHint": False, "openWorldHint": False},
}


def call(params):
    if params.get("name") != "record_decision":
        raise ValueError("Unknown tool")
    thread = (params.get("_meta") or {}).get("threadId")
    if not thread:
        raise ValueError("Missing Codex thread metadata")
    request = json.dumps([thread, params["arguments"]], ensure_ascii=False).encode()
    with socket.socket(socket.AF_UNIX) as pipe:
        pipe.settimeout(5)
        pipe.connect(sys.argv[1])
        pipe.sendall(request + b"\n")
        with pipe.makefile("rb") as reader:
            return json.loads(reader.readline(512 * 1024))


def main():
    for raw in sys.stdin.buffer:
        message = json.loads(raw)
        if "id" not in message:
            continue
        method, params = message.get("method"), message.get("params", {})
        reply = dict(jsonrpc="2.0", id=message["id"])
        if method == "initialize":
            reply["result"] = dict(
                protocolVersion=params["protocolVersion"],
                capabilities={"tools": {}},
                serverInfo={"name": "codex-decisions", "version": "1.0.0"},
            )
        elif method == "tools/list":
            reply["result"] = {"tools": [TOOL]}
        elif method == "tools/call":
            try:
                result = call(params)
            except (OSError, ValueError, KeyError) as exc:
                result = {"error": str(exc)}
            reply["result"] = dict(
                isError="error" in result,
                content=[
                    {"type": "text", "text": json.dumps(result, ensure_ascii=False)}
                ],
            )
        elif method == "ping":
            reply["result"] = {}
        else:
            reply["error"] = {"code": -32601, "message": "Method not found"}
        print(json.dumps(reply, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
