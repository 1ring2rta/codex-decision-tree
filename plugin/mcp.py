"""Small stdio MCP adapter. The parent owns the board and verifies the active thread."""

import json
import socket
import sys

REFERENCE = {
    "id": {"type": "integer", "minimum": 1},
    "revision": {"type": "integer", "minimum": 1},
}
INTENT = {
    **REFERENCE,
    "quote": {"type": "string", "minLength": 1, "maxLength": 240},
    "nodes": {
        "type": "array",
        "description": "Direct scope. To amend a shared quote on just some of its nodes, name only those IDs. The other nodes keep the original quote.",
        "items": REFERENCE["id"],
        "minItems": 1,
        "maxItems": 8,
        "uniqueItems": True,
    },
    "project": {
        "type": "boolean",
        "enum": [True],
        "description": "Quote a project instruction independently of node rules. To switch scope, retire with release_quote and add the new rule in one batch.",
    },
    "source": {
        "type": "string",
        "enum": ["history"],
        "description": "Only when invited on the first map. Verify an exact quote from a completed earlier user message.",
    },
    "retire": {
        "type": "boolean",
        "enum": [True],
        "description": "Release a constraint only where obsolete. In a full review use former IDs from the quote's nodes for a partial release. Omit nodes only to retire the entire quote. A restore_cursor cannot release constraints.",
    },
    "release_quote": {
        "type": "string",
        "minLength": 1,
        "maxLength": 240,
        "description": "Required to retire a live rule. Quote this turn's explicit withdrawal, including words outside the repeated rule. Keep the rule if unclear. Omit for detached quotes in review.",
    },
    "retire_nodes": {
        "type": "array",
        "description": "Full review only. When moving the quote to live nodes, release these obsolete former IDs in the same write. A candidate cannot also cover a released path.",
        "items": REFERENCE["id"],
        "minItems": 1,
        "maxItems": 8,
        "uniqueItems": True,
    },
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
        "description": "Replace the list of outgoing navigation links. Omit to keep existing links. Use suggest_link to add one.",
    },
    "suggest_link": {
        "type": "object",
        "description": "Add a navigation link immediately, preserving existing links. Explain the shared rule or tradeoff. It changes neither the working context nor the review scope.",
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
        "description": "IDs of direct causal prerequisites. Omit to keep existing prerequisites. [] clears prerequisites.",
    },
    "uses_results": {
        "type": "array",
        "items": REFERENCE["id"],
        "maxItems": 8,
        "uniqueItems": True,
        "description": "Numeric source IDs of agent_results this choice relies on, e.g. [2] for D02. Read them in the selection or this pending choice's review. Each must be upstream via depends_on. [] removes earlier citations.",
    },
    "decision": {
        "type": "string",
        "maxLength": 240,
        "description": "An open choice Main made that materially affects project direction or the final deliverable.",
    },
    "restore_quote": {
        "type": "string",
        "minLength": 1,
        "maxLength": 240,
        "description": "Only to restore a choice replaced by a graph edit. On a full revision, quote the latest delivered chat request explicitly asking to restore it. Omit if unclear.",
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
    "description": 'Main only, when tracking is ON. Record an unspecified choice only if another viable path would materially change project direction or the final deliverable. Skip requests, progress and results. Replace a user-corrected choice using only id, revision and decision. Keep compatible dependents, repair choices and dependencies under their existing IDs, retire only obsolete choices. Read with decisions=[] and one request cursor, or optional after_id for the whole map. On portable goal continuation, read decisions=[] with work_cursor="current" and return the new work_cursor on writes.',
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
                                "review": {"type": "string", "enum": ["keep"]},
                                "depends_on": {
                                    **FIELDS["depends_on"],
                                    "description": "Keep the wording and replace its prerequisites with these live IDs. [] makes it independent. A changed input set can return reviews for previously settled dependents.",
                                },
                            },
                            "required": ["id", "revision", "review", "depends_on"],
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
            "after_id": {
                "type": "integer",
                "minimum": 0,
                "description": "Read decisions=[] with after_id=0 for the map, or add review_id for one review. Continue with next_after_id until absent. Finish any record_cursor before relying on that choice.",
            },
            "workspace_repair": {
                "type": "object",
                "description": "With decisions=[] alone, copy workspace_repair from an unavailable join. Preview IDs to keep, connect directly or disconnect in this directory. Finish record_cursor pages before comparing. A read changes nothing. Apply only on explicit user request.",
                "properties": REFERENCE,
                "required": ["id", "revision"],
                "additionalProperties": False,
            },
            "record_cursor": {
                "type": "string",
                "maxLength": 32,
                "description": "With decisions=[] alone, read the remaining fields of one large record. Merge fields by ID and revision. Append array slices in offset order. Follow record_cursor until absent. If it expires, reread the list starting with after_id one less than that ID.",
            },
            "intents": {
                "type": "array",
                "maxItems": 8,
                "description": "Quote an exact constraint from a current user message. Only during initial organization when explicitly invited, use source=history for an earlier constraint. Scope it to nodes or project=true. Never infer, paraphrase or quote secrets. Use the intent's own id and revision for updates. In the active review, move a detached quote with just id, revision and nodes from its candidates.",
                "items": {
                    "type": "object",
                    "properties": INTENT,
                    "additionalProperties": False,
                    "anyOf": [
                        {"required": fields, "maxProperties": len(fields)}
                        for fields in (
                            ["quote", "nodes"],
                            ["quote", "project"],
                            ["quote", "nodes", "source"],
                            ["quote", "project", "source"],
                            ["id", "revision", "quote", "nodes"],
                            ["id", "revision", "quote", "project"],
                            ["id", "revision", "nodes"],
                            ["id", "revision", "nodes", "retire_nodes"],
                            ["id", "revision", "retire"],
                            ["id", "revision", "retire", "nodes"],
                            ["id", "revision", "retire", "release_quote"],
                            ["id", "revision", "retire", "nodes", "release_quote"],
                        )
                    ],
                },
            },
            "branch_cursor": {
                "type": "string",
                "maxLength": 56,
                "description": 'With decisions=[] alone, use "current" to find branches started from exactly the saved working cards, for example after an interruption. Follow the returned branch_cursor as needed. Navigation only. Let the user select a branch. Shared origins do not identify a turn or a prerequisite.',
            },
            "work_cursor": {
                "type": "string",
                "maxLength": 32,
                "description": 'For a portable goal continuation without a fresh selection, use decisions=[] and work_cursor="current" alone. Use the returned work_cursor on writes to work from that selection. Each such write returns an updated selection and cursor. Never reuse one from an earlier turn.',
            },
            "reply_detail": {
                "description": "With decisions=[] alone, expand truncated prior_replies by their visible turn IDs. Use one string to page a long answer or continue with the returned token. Use {turns:[...]} to compare up to four within 8 KiB. Optional match_line keeps complete lines containing the same exact phrase in each reply, plus the ends.",
                "anyOf": [
                    {"type": "string", "minLength": 1, "maxLength": 128},
                    {
                        "type": "object",
                        "properties": {
                            "turns": {
                                "type": "array",
                                "items": {
                                    "type": "string",
                                    "minLength": 1,
                                    "maxLength": 128,
                                },
                                "minItems": 1,
                                "maxItems": 4,
                                "uniqueItems": True,
                            },
                            "match_line": {
                                "type": "string",
                                "minLength": 1,
                                "maxLength": 128,
                            },
                        },
                        "required": ["turns"],
                        "additionalProperties": False,
                    },
                ],
            },
            "reply_cursor": {
                "type": "string",
                "maxLength": 56,
                "description": "With decisions=[], read the next page in prior_replies. Pass compare_replies too to carry candidates. Each page replaces the previous supplement. The tool returns counts and the next reply_cursor, if any.",
            },
            "compare_replies": {
                "type": "array",
                "items": {"type": "string", "minLength": 1, "maxLength": 128},
                "minItems": 1,
                "maxItems": 8,
                "uniqueItems": True,
                "description": "With decisions=[], compare compacted excerpts in the next prior_replies. Use card IDs like D09 or C02 for the latest direct results, or turn IDs shown there for exact excerpts. Add reply_cursor to compare them with the next page.",
            },
            "patch_cursor": {
                "description": "With decisions=[], read remaining file hints for this selection or review. To filter, supply the initial cursor and a literal path substring. Follow returned cursors unchanged. Keep edit groups separate. Verify current files.",
                "anyOf": [
                    {"type": "string", "maxLength": 56},
                    {
                        "type": "object",
                        "properties": {
                            "cursor": {"type": "string", "maxLength": 56},
                            "match_path": {
                                "type": "string",
                                "minLength": 1,
                                "maxLength": 256,
                            },
                        },
                        "required": ["cursor", "match_path"],
                        "additionalProperties": False,
                    },
                ],
            },
            "material_cursor": {
                "type": "string",
                "maxLength": 56,
                "description": "With decisions=[] only, read remaining notes and discussion on the selected paths. Copy material_cursor from this request or its preceding page. Reassemble reply_parts by id and reply_part. Stop when absent.",
            },
            "review_cursor": {
                "type": "string",
                "maxLength": 56,
                "description": 'Use decisions=[] and this cursor alone. A selection cursor reads pending choices and their review_changes as history only. Check missing_input_count before keeping a choice. With "current", recover this turn\'s open_reviews after compaction, then read by review_id. Follow review_cursor until absent.',
            },
            "recovery_cursor": {
                "type": "string",
                "maxLength": 56,
                "description": "With decisions=[] alone, read unplaced user quotes and eligible nodes on this selection. previous_quote is historical evidence only. Follow recovery_cursor until absent. A large set of candidates can span pages.",
            },
            "restore_cursor": {
                "type": "string",
                "maxLength": 32,
                "description": "Restore an unchanged quote only when it still applies. Use decisions=[], this page's restore_cursor and intents with only id, revision and nodes listed on that page. Include work_cursor for a work lookup. For shared quotes, pending=true means other paths still need review.",
            },
            "decision_cursor": {
                "type": "string",
                "maxLength": 56,
                "description": "With decisions=[] alone, read choices, cited agent_results, work_blockers, result_changes, refresh_first hints and remaining dependencies. Follow decision_cursor until absent. Prerequisites in a review are read-only. Only its pending choices may cite review_only results.",
            },
            "intent_cursor": {
                "type": "string",
                "maxLength": 56,
                "description": "With decisions=[] alone, read active quotes then withdrawals for this selection or review. intent_page echoes the requested cursor. Follow the result's intent_cursor until absent. Review pages list only matching nodes. For other_node_count, specify nodes to preserve other owners.",
            },
            "after_intent_id": {
                "type": "integer",
                "minimum": 0,
                "description": "Use decisions=[] and after_intent_id=0 to read user quotations. Add the active review_id to read only its detached quotes. Continue with next_after_intent_id.",
            },
            "candidate_page": {
                "type": "object",
                "description": "Use decisions=[] and the active review_id to compare current candidates for one detached quote. Add former_id from its nodes to read that former decision and only its candidates. Treat previous_decision as history. For shared quotes, replaces lists all former IDs covered by a move. Copy next_candidate_page here to continue.",
                "properties": {
                    "intent_id": REFERENCE["id"],
                    "former_id": REFERENCE["id"],
                    "cursor": {"type": "string", "maxLength": 96},
                },
                "required": ["intent_id"],
                "additionalProperties": False,
            },
            "replacement_result": {
                "type": "object",
                "description": "Use decisions=[] and the active review_id to inspect one current report for a pending choice. Copy its id and revision and a numeric source from its lost_results. Only that choice may cite this read. If unavailable, refresh_first can name upstream reports to revisit. Keep drops the old citation. To adopt the report, revise the choice with explicit uses_results.",
                "properties": {**REFERENCE, "source": REFERENCE["id"]},
                "required": ["id", "revision", "source"],
                "additionalProperties": False,
            },
            "review_id": {
                "type": "integer",
                "minimum": 1,
                "description": "With decisions=[] and review_id, read pending records. Continue via after_id=next_after_id. Long reviews group other_workspace records under unavailable_count and unavailable_example. Return to the original directory to resolve them. Read prerequisites in live_context or via decision_cursor. lost_results identifies citations that no longer support that choice, even if a newer report has the same ID. All pages share one intent_cursor. intent_batch supplies its first page when present. Chat rewrites can supply patch_cursor. Only pending records can be resolved by review_id.",
            },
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
