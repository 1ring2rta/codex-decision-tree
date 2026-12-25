# Context selector

A host can use [context_selector.py](../plugin/context_selector.py) on its own with Python 3.11 or later. It has no Codex imports, database access, network calls, tokenizer or background process. The selector receives references and version tags. User messages, assistant text, tools, notes, prompts and credentials stay with the host.

~~~text
Working cards ──┐
Decision index ─┼── select_context ── Selection ── host renderer ── request
Reply metadata ─┘                          │
                                           └── local inspection
~~~

## A complete example

Run this in the checkout with `PYTHONPATH=plugin python3`. All identifiers are illustrative.

~~~python
from context_selector import DecisionIndex, Reply, select_context

graph = DecisionIndex(
    parents={"selector": ("compatibility", "history"), "compatibility": (),
             "history": (), "theme": ()},
    versions={"selector": "s1", "compatibility": "c3", "history": "h2", "theme": "t1"},
)
replies = [
    Reply("shared", {"history": "h2", "theme": "t1"}, recoverable=True),
    Reply("old", {"history": "h1"}),
    Reply("style", {"theme": "t1"}),
    Reply("lost", {"compatibility": "c3"}, recoverable=True),
]
plan = select_context(graph, ["selector"], replies)
assert plan.order == ("selector", "compatibility", "history")
assert plan.omit == {"old": "superseded", "style": "outside_selection"}
assert plan.recall == ("lost",)
~~~

The shared reply is relevant to history. A host can keep it when present. Replaying its excerpt after compaction would bring in the theme as well, so the selector leaves it out of recall.

## Contract

- Pass one thread's snapshot at a time. Each live decision appears in `parents`, including leaves. Only causal prerequisites belong in this mapping. Explicitly combined cards are separate roots. The selector traverses roots first and then walks prerequisites breadth first, visiting each ID once. It never follows a browsing link or a downstream edge.
- `versions` maps known decisions to opaque content versions. Keep retired IDs here while they can still be recognized. Leave unknown or cleared IDs out. In this host, changes to decision text or dependencies invalidate old replies. Changing a star or accepting a card preserves useful evidence.
- `review` marks decisions whose previous text is awaiting reassessment. The renderer includes a review marker and withholds the old decision and its attached material.
- Supply one `Reply` per completed response group, in preferred recovery order. Combine its owners into a single mapping. `current` protects the active group. An empty selection skips the reply stream entirely.

| Selection field | Meaning for a host |
| --- | --- |
| `order` | Ordered decision IDs. Fetch the current text within the host's budget. |
| `review` | Selected IDs that need a status marker instead of a choice. |
| `omit` | Candidates for omitting ordinary historical assistant replies, with local reasons. Never delete the originals. |
| `recall` | Candidates for recovery. Recheck absence in the final input before including a bounded excerpt. |

A reply with missing attribution, an unknown owner or a missing version is preserved and never recalled. One matching live owner is enough to keep a shared reply. Every owner must match to recover it. A fully attributed reply with no matching owner can be omitted. The reason codes stay local.

For a prepared index, traversal takes time proportional to the reachable decisions and their outgoing prerequisite edges, plus the number of reply ownership references inspected. The menu uses the same traversal against its cached graph. It never reads reply text to preview the selection.

## Following new work

`follow_work(parents, work, created)` computes the next working position independently of the host. The host passes only live decisions created from this selection during a successful normal turn. An empty working position stays empty. Temporary questions, edits and reviews never advance it. The adapter saves the result at the turn boundary, alongside any reply attribution, after checking that the user's selection still matches.

The function finds terminal groups among the new decisions by walking their explicit prerequisites. It keeps parallel tips in creation order and treats a cycle as one group. If new paths include some working decisions as prerequisites, the other parallel working decisions stay selected. If none do, the new tips replace the original working decisions. Selected notes and discussion cards remain attached. A work origin identifies where a new decision came from and adds no prerequisite of its own.

## Graph preview

The [Context panel](../plugin/preview.py) passes the cursor and explicitly selected cards to the same `Composer.plan` used for native requests. It shows the ordered decisions that fit the host budget, including review and ID-only markers. The comparison uses the saved working position as its baseline. Moving the cursor leaves the working position, active turn and cached request intact.

The panel uses the last known window size or the host default until the first request. It caches a local snapshot of up to 4,096 indexed replies while the graph is open. Estimates refresh after an indexed turn completes or the compaction epoch changes. Recall needs a known epoch and counts candidate excerpts that fit the budget. The native host checks which replies are actually present before applying the plan. Portable mode shows chat-only composition with the full history.

The canvas measures the shortest upstream and downstream paths from the cursor across dependencies and recorded work origins. It treats feedback loops as single steps. The selector receives only dependency edges. Work origins, related links, pending suggestions and screen positions have no effect on selection, version matching or review.

## Adapting to a host

[Composer](../plugin/compose.py) owns the working position, turn boundaries, index cache, SQLite reads, excerpt limits and byte budget. The [bridge](../plugin/bridge.py) and [native adapter](../native/decisions.rs) own transport and message representation. They keep the existing protocol.

| Host capability | Application of the plan |
| --- | --- |
| Can supply extra context on user input | Render selected decisions and explicitly selected material as untrusted data. Keep the complete host history. |
| Can also inspect the final model request | Recheck role, identity, current turn, retention and summary status before omitting anything. Check which prior replies are already present before recall. |
| Cannot identify a safe insertion point or validate the response | Keep the host input unchanged. |

A new model or a smaller window changes the rendering budget. A goal continuation supplies another request. Compaction changes which excerpts are recoverable. None requires a command parser in the selector. Full projection still requires a compatible host adapter. The portable path cannot filter historical messages or intercept automatic continuations.

Run `python3 -IS tests/selector.py` for the isolated policy tests and `python3 tests/preview.py` for the graph and request comparisons. The native integration test `python3 tests/terminal.py bin/codex --compose` exercises the actual model input with a localhost provider.
