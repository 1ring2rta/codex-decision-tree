"""Small stdio MCP adapter. The parent owns the board and verifies the active thread."""

import json
import socket
import sys

REFERENCE = {
    "id": {"type": "integer", "minimum": 1},
    "revision": {"type": "integer", "minimum": 1},
}
FIELDS = {
    **REFERENCE,
    "title": {
        "type": "string",
        "maxLength": 48,
        "description": "Short outcome for the map, such as ‘Store locally’, ideally 2–4 words.",
    },
    "key": {
        "type": "boolean",
        "description": "Mark a choice that steers the project or constrains many later decisions. The user can override this.",
    },
    "links": {
        "type": "array",
        "items": {"type": "integer", "minimum": 1},
        "uniqueItems": True,
        "description": "IDs of related decisions or revisits. These links support navigation only.",
    },
    "suggest_link": {
        "type": "object",
        "description": "Propose one missing related link for local review. Explain the specific shared rule or tradeoff. No edge is added until confirmed.",
        "properties": {
            "id": REFERENCE["id"],
            "reason": {"type": "string", "minLength": 1, "maxLength": 120},
        },
        "required": ["id", "reason"],
        "additionalProperties": False,
    },
    "depends_on": {
        "type": "array",
        "items": {"type": "integer", "minimum": 1},
        "uniqueItems": True,
        "description": "IDs of direct causal prerequisites. Omit to preserve links on update. [] clears links.",
    },
    "decision": {
        "type": "string",
        "maxLength": 240,
        "description": "An open choice Main made that materially affects project direction or the final deliverable.",
    },
    "options": {
        "type": "array",
        "items": {"type": "string", "maxLength": 120},
        "maxItems": 3,
        "uniqueItems": True,
        "description": "Optional short replacements for the edit picker. Prefer known alternatives with distinct outcomes for key decisions. Omit the current choice and Other. Never invent options to fill the list.",
    },
    "group": {
        "type": "array",
        "items": {"type": "string", "maxLength": 64},
        "maxItems": 12,
    },
    "reason": {
        "type": "string",
        "maxLength": 400,
        "description": "Why this choice fits.",
    },
    "impact": {
        "type": "string",
        "maxLength": 400,
        "description": "What this changes for the user.",
    },
}
TOOL = {
    "name": "record_decision",
    "description": "Main only, when tracking is ON. Record an unspecified choice only if another viable path would materially change project direction or the final deliverable. Skip requests, progress and results. Replace a user-corrected choice using only id, revision and decision. For flagged dependents, revise the choice under its ID or review it with keep or retire. Read with decisions=[] and optional after_id.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "decisions": {
                "type": "array",
                "maxItems": 32,
                "items": {
                    "anyOf": [
                        {
                            "type": "object",
                            "properties": FIELDS,
                            "required": ["decision", "reason", "impact"],
                            "additionalProperties": False,
                        },
                        {
                            "type": "object",
                            "properties": {
                                **REFERENCE,
                                "decision": {
                                    "type": "string",
                                    "maxLength": 240,
                                    "description": "The corrected choice in self-contained terms.",
                                },
                            },
                            "required": ["id", "revision", "decision"],
                            "additionalProperties": False,
                        },
                        {
                            "type": "object",
                            "properties": {
                                **REFERENCE,
                                "review": {
                                    "type": "string",
                                    "enum": ["keep", "retire"],
                                },
                            },
                            "required": ["id", "revision", "review"],
                            "additionalProperties": False,
                        },
                        {
                            "type": "object",
                            "properties": {
                                **REFERENCE,
                                **{
                                    k: FIELDS[k]
                                    for k in (
                                        "key",
                                        "links",
                                        "suggest_link",
                                        "depends_on",
                                        "title",
                                        "options",
                                    )
                                },
                            },
                            "required": ["id", "revision"],
                            "minProperties": 3,
                            "additionalProperties": False,
                        },
                    ]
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
                serverInfo={"name": "codex-decision-tree", "version": "1.0.0"},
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
