# Context selector

A host can use [context_selector.py](../plugin/context_selector.py) on its own with Python 3.11 or later. It has no Codex imports, database access, network calls, tokenizer or background process. The selector receives graph edges, opaque intent references and version tags. User messages, assistant text, tools, notes, prompts and credentials stay with the host.

~~~text
Working cards ──┐
Decision index ─┼── select_context ── Selection ── host renderer ── request
Reply metadata ─┘                          │
                                           └── local inspection
~~~

For a working CLI example, [inspect two independent assignments and a paused release](handoff.md). The local command calls `split_work` to identify the holds reachable from each explicit endpoint, then runs `select_context` for the requested work. `--check` repeats the selection against a saved packet. The current position in the TUI never participates in this lookup.

## Returned results

Main can [attach a reviewed summary](handoff.md#bring-the-score-back) to a decision. The selector receives opaque IDs for current results in `DecisionIndex.result_inputs`. It returns only owners on the selected dependency paths in `Selection.results`. The renderer reads the matching text and packet digest into `agent_results`. If the first page fills up, `omitted_result_count` and `decision_cursor` let Main read the remaining summaries. Notes still require explicit selection.

Suppose a chart compares twenty baselines and cites D03 for the position of the primary estimate. D03 interprets a score from D02. The [CLI example](../tests/indirect_result.py) shows Main the chart, its style, the interpretation and the score together, even when most of the comparisons need another page.

For Main's requests, `prioritize_results` uses the active choices' `result_citations`. The renderer keeps the working choices and selected material first, followed by results on the work itself and explicit citations. For their prerequisite results it reserves a third of the byte budget or 1 KiB, whichever is larger, limited to the remaining space. Any space left after the choices can hold more summaries. The full selection, user rules, dependency schedule and original `--for` packets keep their existing scope.

If D02 is withdrawn, the chart needs review. The selector brings the withdrawal and the change to D03's inputs near the chart. Pending citations can bring these notices forward. They cannot promote a replacement result.

When a long list of direct inputs would crowd out the working text or a cited result, `dependency_count` marks the list to read via `more_dependencies`. Oversized summaries stay whole. Priority results that did not fit come first on the same `decision_cursor`. Only summaries actually delivered to Main can support a new citation.

The host computes a version for each decision from its wording, effective user rules, review state and prerequisite versions. It checks the saved result against that version before including the result in the version used for replies. Downstream decisions inherit the updated version. Inside a cycle, the members share a base version and each result tracks the earlier results supplied to its assignment. Changing one of those inputs retires later results while keeping independent work. A navigation link or a key marker alone changes neither version.

In a saved thread, the board stores result events separately from decisions and user quotations, scoped to the working directory. A standalone plan also checks the declared access details when selecting stored results. Thread-specific external holds and file declarations apply when that plan is supplied. The live composer uses graph inputs and does not poll external plans or project files. [Recheck external evidence](handoff.md#recheck-an-accepted-result) explicitly when it changes.

The check binds the outgoing packet's exact bytes to the live result, compares the current access declarations, then reads the selected files outside the database lock. It checks file identity again after the last read. If the plan came from a regular file, the command rereads it. Standard input is a snapshot. Only `--withdraw-changed` can commit a mismatch. Under the write lock the board compares the selection made **after acceptance**, including the current result and its prerequisites. A competing answer stops the withdrawal. File checks describe the observed bytes and cannot freeze later changes.

Saved results carry a local digest of the assignment's workspace and selected access. This distinguishes identical text backed by different inputs without storing the input list on the graph. A first confirmation of a result from an older client can establish a new version when the original scope digest is absent.

Withdrawing a result gives its decision a new path version. This prevents a late return from passing the original check and keeps answers from before the first attachment out of recall. The affected choice carries `result_status: "withdrawn"`. A dependent choice that lost an input to its own result carries `inputs_changed`. The same fields travel on later decision pages. A new assignment can supply a replacement. A sibling connected by a navigation link sees none of these changes.

When Main accepts a result in a saved thread, the same transaction records short versions of each decision's direct inputs. These local records contain IDs and digests. They leave existing path versions and worker packets unchanged. On paths with stale results, the host compares the saved versions to the current selection. For example, after a change to the target on D03, Main can see why the chart on D05 expired.

```json
{"result_changes":[{"id":"D05","by":["D03"]}]}
```

Each `by` list names the current cards whose own inputs changed. A project-wide rule appears as `"project"`. The list skips intermediate cards that only inherited a version change. Older reports can have a status alone. If a list includes `total`, append later entries for the same ID from `decision_cursor`. A source ID grants no citation. Only an eligible summary delivered in `agent_results` can support one.

`Selection.refresh_first` lists the earliest stale reports on each independent path. The selector walks the existing prerequisite groups once. It carries a pending refresh through intermediate choices, even those with no reports. In a cycle it picks the lowest stale ID, using numeric order for saved decisions and lexical order for standalone names. Recompute the selection after each return. The [handoff example](handoff.md#which-report-to-update-first) shows how to use the list.

Main sees `refresh_first: true` on the relevant choices, including those reached through `decision_cursor`. In a review the same hint follows lost citations that are still causal prerequisites of a pending choice. A targeted `replacement_result` read can explain an unavailable source with `result_status` and up to 12 starting IDs in `refresh_first`. When `refresh_first_total` appears, read the review prerequisites for the full set. A hint never counts as a report read.

The local handoff command can [issue one of these reports](handoff.md#which-report-to-update-first) with `--refresh ID`. It checks that a permitted path to the report still exists both at dispatch and on return. A pending citation can lead back to its source without sharing the pending decision. Explicit holds still apply. The original work selection stays in place.

The [CLI test](../tests/return_result.py) captures the request after attachment, replacement, switching paths, compaction and resuming the thread. The [goal test](../tests/goal_result.py) withdraws a score while a reply covering two branches is in flight. The native adapter filters obsolete replies with known ownership. Portable mode updates the additional context and retains native history.

### Results cited by a decision

The [saved chart example](handoff.md#when-a-saved-choice-uses-a-result) shows two choices on the same path. Main uses `uses_results` on a full choice to name up to eight distinct numeric source IDs. Each source must be a direct or transitive prerequisite outside the choice's own dependency cycle. A navigation link, a work origin or a quoted reply cannot establish this relationship.

The bridge records the versions in the delivered packet and the result summaries actually returned by `decision_cursor`. A preview grants no citations. A new cursor in the same turn can retain an already read version if it still belongs to the selection. Only the source IDs appear on the choice. The board stores the working directory identifier and a digest of the assignment and its reviewed text locally.

Before committing, the board checks those versions against the [same input calculation](../plugin/decision_index.py) used for requests, including changes to prerequisites or user rules in the proposed batch. A missing or invalid citation cancels the entire write. Rewriting the choice calls for fresh citations. Keeping its wording preserves its references unless Main explicitly supplies a new list or clears them with `[]`.

After a commit, replacing or withdrawing a result can reopen a cited choice and its causal descendants. A change that invalidates the result's own inputs has the same effect. The board writes the review flags with the change, so a reader sees a consistent graph. The old wording remains available as historical evidence. Explicitly keeping a pending choice releases lost citations and retains any current ones. A separate trial checkout must reassess choices that require results it did not inherit.

The map belongs to a thread. Accepted results belong to a working directory within that thread. Opening the same thread elsewhere temporarily marks a cited choice and its causal descendants as `unavailable` with reason `other_workspace`. A preview, a page read and a handoff all use this view without changing the map.

On a blocked path, Main sees the working cards and cited inputs first. The selector then brings forward one cause per affected endpoint, followed by the available choices. It follows dependencies to the nearest decision that cites a report from another directory (`workspace_source`) or offers a repair (`workspace_repair`). At equal distance it prefers a repair, then the lower ID. Shared causes appear once. If the cause needs a page, `decision_cursor` brings its prerequisites forward too. Every selected dependency remains reachable.

The [export example](../tests/workspace_routes.py) has three exports and one independent task. Each export inherits a different set of blockers. A short selection could look like this.

```json
{
  "work": ["D10", "D11", "D12", "D05"],
  "work_blockers": [
    {"id": "D10", "by": ["D03"]},
    {"id": "D11", "by": ["D06"]},
    {"id": "D12", "by": ["D06", "D03", "D08"]}
  ]
}
```

D11 reaches D03 through D06. Main can inspect D06 first. D12 also reaches D03 on a separate path, so both appear. The first ID matches the graph shortcut. Other IDs follow in ascending order. A working card that cites a report or offers a repair already carries its own marker in `choices`. A selected note uses its C number and inherits its owner's blockers. D05 can proceed independently.

After the selected inputs and reports, the request uses spare room for these lists. A partial list carries `total`. Follow `decision_cursor` and append each `by` list to its matching `id` until the cursor ends. Entire rows can appear on later pages. Only an actual `agent_results` entry can support a citation. Check the graph again after a repair, since a newly available input can make a later join repairable.

This also applies to an edit that Main has yet to confirm. The user's original message remains in the conversation. The graph keeps the edit's wording, revision and review ID for the return trip. In a mixed review Main can finish the local choices using their own prerequisites, file history and user constraints. Once only unavailable choices remain, the review reappears in the original directory.

To edit the choice, change its inputs or accept it, return to the original working directory. The adapter checks this inside the write transaction, even if the second checkout has a result at the same ID with the same text. A rejected write saves none of its changes. You can still add navigation links, mark key decisions and continue an independent branch.

The [workspace check](../plugin/workspaces.py) uses the final dependencies in the batch. It rejects a new choice that needs an unavailable input. It also checks existing joins. For instance, a release might already depend on a chart and a table. If the chart cites a result in one directory, citing a result from another directory in the table would make the release unusable in both. The error identifies the affected card. A trial merge checks the remapped IDs before applying the patch.

Back in the original directory, the selector checks the saved version. A current citation needs no repair. If an older client withdrew a result without recording a review, the selector immediately withholds that path. The next live request records the missing review under the write lock. A busy database defers the repair and keeps the old choice out of the selection.

### Repairing an older map

Suppose D08 cites a score at D02 through D04. D04 depends on a report from another checkout. On an older map, D08 may be unavailable in both directories. In the directory that owns D08’s citation, select **Repair dependencies** on D08 or ask Main to preview the change. Opening the map, reading the proposal and cancelling all leave the graph intact.

Main copies the `workspace_repair` reference from the unavailable choice. A query such as `{"decisions":[],"workspace_repair":{"id":8,"revision":2}}` returns only the revision, status and IDs. A long list continues through `record_cursor`.

| Preview | Effect on D08 |
| --- | --- |
| `keep: [1]` | Keep D01 as a direct prerequisite. |
| `connect: [2]` | Restore a direct path to the existing D02 citation. |
| `disconnect: [4]` | Remove the edge to D04. D04 itself stays in the graph. |

After explicit confirmation, Main submits just the ID, revision and `depends_on` with `keep` followed by `connect`. The map’s `repair_depends_on` field gives the same list. The board checks the exact proposal again under the write lock. The [CLI test](../tests/workspace_repair.py) verifies both ways of applying it. The text and citation versions stay intact. A withdrawn report still needs review.

### If an input changes while Main is working

Suppose Main reads a mean accuracy of 93.79% and chooses a chart that starts at 93%. You withdraw the score before Main saves that choice. The chart is still on D03, whose own text and revision have stayed the same.

The adapter keeps the path versions from the request it sent to Main. When `record_decision` opens a write transaction, it checks those versions against the locked board. A changed prerequisite, applicable user rule or reviewed result cancels the whole batch, including any quotes in it. The working position stays on D03. Main gets a chance to reconsider the chart. The adapter never retries the write itself. This check covers graph records. File changes and commands have their own effects.

The check follows the current model request, including a branch that Main just opened. Moving the cursor leaves it alone. A selected discussion can depend on an answer from another branch. In native mode, a joint reply still present in the request can also depend on an unselected branch. The selector returns those extra versions in `Selection.reply_inputs` without bringing the branch into the selection. An unrelated edit or a navigation link leaves the path versions intact.

In native mode the next model request carries the updated selection. For a confirmed portable working position, a conflict returns a fresh `decision_context` and `work_cursor`. Main can use that cursor to submit a revised batch. If another client has moved the working position, the tool reports the change without redirecting the request.

The [concurrent write test](../tests/input_change.py) withdraws the score, updates the independent label audit, then saves a revised report and resumes the thread. It exercises both adapters with a real CLI and a scripted local provider.

### Joining another branch

Suppose Main is writing a report on D01. It looks up the score format on D03. While it works, someone changes a rule on D02, the input to D03. The new rule gives each person equal weight. D03 still says revision 1, and D01 has never depended on the score.

When Main proposes a decision with `depends_on: [1, 3]`, the adapter checks D03 against the version at the start of this input. The comparison runs inside the transaction. The changed rule stops the entire batch, including any new user rules. The tool returns D03, D02 and the applicable rules in `prerequisite_context`. The working position and preview stay put.

Main reads any remaining `intent_cursor` and `decision_cursor` pages and reassesses the report. It can now use D03 or work directly from D02. A portable goal can reuse its current work cursor. If D02 changes again, the next attempt gets the newer evidence. An unrelated edit, a navigation link or an unchanged join costs no extra model request.

The [CLI example](../tests/join_change.py) checks the report before and after the write. The [local tests](../tests/prerequisite_test.py) also cover interrupted delivery, withdrawn results, cycles and compaction.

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
- `versions` maps known decisions to opaque content versions. Keep retired IDs here while they can still be recognized. Leave unknown or cleared IDs out. In this host, changes to decision text or dependencies invalidate old replies. Changing a star or accepting a card preserves useful evidence. A newer reply can also carry a version of its complete dependency path, including the applicable intent revisions. The host folds those versions over the graph once per change. A dependency cycle shares a single version. Older receipts continue to use their direct ownership tags.
- `review` marks decisions whose previous text is awaiting reassessment. The renderer includes a review marker and withholds the old decision and its attached material.
- `review_sources` maps each pending choice to the live edit handling its review. This optional index leaves dependencies and the selection unchanged.
- `recoverable` maps eligible decisions to the IDs of unplaced quotations. Set `allow_recovery=False` for a one-off question or a dedicated review.
- Supply one `Reply` per completed response group, in preferred recovery order. Combine its owners into a single mapping. `current` protects the active group. An empty selection skips the reply stream entirely.

| Selection field | Meaning for a host |
| --- | --- |
| `order` | Ordered decision IDs. Fetch the current text within the host's budget. |
| `groups` | Dependencies first. Members of a feedback loop appear together. |
| `intents` | Applicable constraint IDs in rounds, starting with the project, then the selected cards and their prerequisites. Shared IDs appear once. |
| `material` | Selected note and discussion IDs, beginning with the tips and walking toward each owning decision. |
| `outdated` | Discussions whose original sources have changed. Render the question and its status. |
| `discussions` | Card IDs mapped to original turns that may still supply the answer in the host's current history. |
| `review` | Selected IDs that need a status marker instead of a choice. |
| `review_sources` | Pending IDs and their current review sources when both are already in the selection. |
| `recoverable` | Each unplaced quote ID mapped to its eligible neighbors within the selection, nearest first. These IDs leave active rules and reply versions unchanged. |
| `omit` | Candidates for omitting ordinary historical assistant replies, with local reasons. Never delete the originals. |
| `recall` | Candidates for recovery. Recheck absence in the final input before including a bounded excerpt. |
| `reply_inputs` | Versions contributed by visible replies to this request's write check. |
| `inherited_inputs` | The subset that also affects the validity of the new answer. |
| `recall_targets` | Each eligible reply ID mapped to its selected card IDs. Older records use their decision owners. |
| `visible_targets` | Verified card IDs for replies the host reports as present. A visible answer consumes no excerpt slot. |

A reply with missing attribution, an unknown owner or a missing version is preserved and never recalled. Switching to one branch keeps a shared reply in history while its other sources remain current. For a reply with recorded path versions, one obsolete input invalidates the whole answer, even when another branch still matches. This includes evidence inherited from an earlier discussion. Older replies with direct versions alone keep the one-owner rule. Every owner must match to label or recover a reply. The reason codes stay local.

For a prepared index, traversal takes time proportional to the reachable decisions and their outgoing prerequisite edges, the selected material paths and the number of ownership references inspected. The menu uses the same traversal against its cached graph. The selector only sees IDs and version tags.

## Finding the code behind a choice

In the [file test](../tests/implementation.py), D01 chooses the validation split. D02 calculates accuracy using D01. D03 describes the cohort. After compaction and a restart, the user changes D01. The selection for D01 and the review of D02 carry separate locations.

```json
{
  "work": ["D01"],
  "past_patches": [{"path": "run/settings.py", "nodes": ["D01"]}]
}
```

The review adds `run/score.py` under D02 in `decision_continuity.past_patches`. The independent description stays out of both lists. The path says where a previous patch landed. Main needs to read the current file and check any later edits. A filename grants no permission to open or change it.

The adapter pairs App Server `fileChange` notifications by thread, turn and item ID. By default it uses the selection at tool start. Both the item and the turn must succeed to associate a path with a card. A follow-up sent while the tool runs cannot reassign that patch. The adapter takes no locations from shell commands, model prose or unpaired notifications. It does no repository scan or automatic checkout.

The local index uses relative names within the thread's working directory. It stores a digest of that directory, the turn, the source cards and whether a file was newly created. Rewinding a prompt withdraws its location records along with its other context. It leaves the files on disk. Earlier installations have no locations to recover.

In the [replacement test](../tests/reused_file.py), D01 creates `settings.py` for evaluation. Later, in full conversation, Codex deletes it and uses the name for a publishing config. As soon as Codex confirms a delete, rename or new file at a known name, subsequent projections and portable lookups omit the old associations. The adapter saves those withdrawals even if you interrupt the turn after the patch lands. A new name appears only after a successful turn. In full conversation the index only retires known names. An ordinary edit preserves the file's history.

### When the patch comes first

In the [tool order test](../tests/patch_ownership.py), Main has just built a log viewer on D02. You ask for a separate export command. Main writes `export.py` before recording D03. The patch started on D02. To attach it to the export choice, Main can name the file in the same `record_decision` call that creates D03.

```json
{
  "decisions": [{
    "decision": "Compress the archive",
    "reason": "Exports can exceed the attachment limit",
    "impact": "Readers need an archive tool"
  }],
  "patched_paths": ["export.py"]
}
```

The adapter checks every name against successful patches that started since Codex received the current input. It uses the same source cards as a patch following that batch, including joint selections and explicit dependencies. After compaction and a restart, D03 can find `export.py` and D02 still points only to `logs.py`. The first choice on an empty map can use this field too.

Use exact relative names on the first batch of new choices in ordinary work. For a rename, use the destination. A missing match, a duplicate or an existing decision rejects the batch. Main can retry without `patched_paths` to leave attribution unchanged. Unlisted files retain their original scope. A path from an earlier input cannot be claimed, even if both inputs used the same working card.

The test also inspects the tool definition in the outgoing model request. Codex can simplify a deeply nested schema even when a direct call succeeds. The tool lists the fields of a user requirement once. The [local writer](../plugin/intent.py) checks which combinations are legal and verifies the user's words before committing the batch.

### Two independent edits and a joint edit

D01 writes the split to `settings.py`. During the same turn you move to D03 and ask Codex to add the participant count there. Each card can find the file on its own. At D04, which uses both, Main sees the path once.

```json
{"path":"run/settings.py","nodes":["D03"],"also_patched_by":[["D01"]]}
```

Each group identifies a separate patch. A single patch made with D01 and D03 selected together has `"nodes":["D01","D03"]`. Both must be present to see that entry. Sharing a file creates no dependency. The same visibility rule applies to each additional group, including during a review. Notes and discussions keep their own IDs.

There is a second distinction between starting a branch and depending on it. In the [branch test](../tests/derived_file.py) you start on D03. Main records a new overlap check on D05 that depends on D01, then implements it. Following D05 brings back `overlap.py`. D03 keeps its cohort note. This applies when ordinary work on one card creates a new branch and the starting card is only its origin. Explicit joins, notes, repairs and changes to existing cards keep their original scope. Older joint records remain intact.

Each initial list fits up to eight complete names in 1 KiB, using the remaining request budget after other evidence. Distinct names take priority over additional source groups. The adapter retains up to 64 file and source combinations per turn, plus any records needed to hide replaced files in the previous index. Each directory's index considers the last 1,024 eligible records. The map and transcript share one workspace. Earlier tool results can remain in chat.

### Finding files on a long path

In the [working file test](../tests/inline_file.py), Main implements a report at D52. Someone edits it while Codex is closed. After compaction and resume, the first request includes the path, so Main can read the current report immediately.

The selector reserves room for a file lookup whenever the selection has file history. Once it has placed the decisions, requirements and replies, it can spend that reservation and unused header space on the files themselves. Every eligible path and source group must fit within the file limits, with all its owners visible. If any group still needs a lookup, the selector keeps the cursor and the original file allocation.

In the [D52 example](../tests/patch_pages.py), Main needs the split settings from D01 after compaction. If the first packet omits the path, Main can pass its initial `patch_cursor` to `record_decision` with a literal, case-sensitive fragment of the relative path.

```json
{"decisions":[],"patch_cursor":{"cursor":"<initial patch_cursor>","match_path":"settings.py"}}
```

The lookup searches only the remaining file hints in that selection or review. It preserves each edit's owners. An empty result means no remaining hint matched. Check the current files before relying on any path.

To list every remaining group, pass the original cursor alone.

```json
{"decisions":[],"patch_cursor":"<cursor from the current selection>"}
```

For either lookup, follow the returned `patch_cursor` unchanged until absent. The result contains `past_patches` and `patch_group_total`, the total number of matching groups across pages. A page fits up to 12 distinct names in 8 KiB. A shared path can continue on another page with additional groups. Merge by path and keep each group intact. Each initial cursor keeps up to four paged searches open. To restart an older search, send its fragment with the initial cursor again.

The first lookup starts with the working cards and the reports marked `refresh_first`. Direct inputs follow, then more distant prerequisites. Cards at the same distance take turns, each offering its newest paths first. The selector ranks a joint edit by its closest card and keeps all its sources together. It offers one edit per filename in each batch before filling in other edits to those files.

In the [CLI test](../tests/evidence_order.py), Main is working on a chart and a split audit. A rounding rule invalidates the mean and a comparison based on it. After compaction and resume, the first file lookup covers both working cards and the mean. Once the revised mean arrives, the comparison takes its place, even with 19 intervening controls. The work selection stays on the chart and audit.

The location list is independent of reading text. A decision or material page may already have supplied a matching group. Looking up files leaves the working position, text pages and preview alone. Selecting a decision never grants access to paths owned by a private note on that decision.

Groups that involve a pending choice appear only in a review. Read `review_cursor` for the previous choices on the selected paths. Its `patch_cursor` covers those groups. Opening the full edit gives `decision_continuity` a separate cursor if more affected locations exist. Both lookups mark results with `review_only: true`. The [D01 edit test](../tests/patch_review.py) uses the second route to reach a scorer beyond the first 32 affected choices.

When Main rewrites D01 in ordinary chat, the [review receipt](#what-survives-a-review) can reach D52 even if the working selection ends at D01. Suppose the rewrite returns `review_id: 42`. During this turn Main reads `{"decisions":[],"review_id":42}`. If the review has file history, the response includes a `patch_cursor`. Use that cursor alone with `decisions=[]`. Each file page identifies review 42 and carries `review_only: true`.

This lookup covers D01 and the choices still pending in that review, including those beyond the first page. A joint patch needs all its owners in that set. A second review in the same turn has its own list. After keeping or retiring a choice, read the review again for a fresh cursor. Neither the whole map nor a review number from an earlier turn supplies file locations this way.

Use cursors from the active turn. After a selection, graph or file history change, discard old cursors. A confirmed rename or replacement invalidates the old list immediately. Check the current file before relying on a historical path.

## If the graph disconnects

Suppose you select D02 to check a score. Codex reads a file, then asks the model to interpret it. If the graph disconnects before that second request, the model can see the full conversation, including work from other branches. The reply stays in chat. Selecting a different card leaves it visible, and returning to D02 after compaction won't recall it as evidence for D02.

In native mode the bridge binds each request to the versions and history window sent through the local socket. A preview cannot replace that record. While the selected inputs are missing, the decision tool declines changes to decisions and user rules. A later request with the selection can make a fresh choice. Earlier commits stand. Files still change on disk. Only patches with known owners supply new file hints.

The [disconnect test](../tests/request_delivery.py) checks both sides of a tool call and a failure between two calls. Several calls can share a request. A matching response notification closes it. Compaction has its own notifications. A host that silently loses both a request and its notifications can leave gaps the bridge cannot detect.

## Reply excerpts after compaction

A report depends on a split check and a metric check. The split took one turn. The metric took five. After compaction, the report can recover its own latest reply and one from each check. Changing the split invalidates the old audit and the report that used it. The independent metric check can still return.

`select_context` preserves eligible IDs in the caller's order. For a limited budget, call `select_excerpts` with the same graph, roots and optional material. The host provides the cost of an ID, including any formatting and escaping. In the example above, the only eligible ID fits in 64 bytes.

~~~python
from context_selector import select_excerpts

sizes = {"lost": 48}
assert select_excerpts(graph, plan, ["selector"], 64, sizes.__getitem__) == ("lost",)
~~~

The adapter supplies the newest replies first and budgets up to three ordinary excerpts after decisions, rules and selected material. When space is tight, the selector starts with explicit work, then looks for paths with no reply yet. Linear dependencies stay together until their inputs diverge. A loop counts as one step. A shared prerequisite belongs to its nearest path, with selection order breaking ties. Notes under the same decision can start independent paths.

A reply covering multiple cards takes one slot. When a report is already covered, a reply specific to a missing check takes precedence over a second report about that check. The selector skips excerpts that exceed the remaining budget. The native host still checks whether the original answer is present. Selected **Ask once** answers have their own material budget.

### Whose score was 0.83?

Suppose D01 evaluates logistic regression and D02 evaluates a boosted tree. On each card you ask “Report the validation score.” The first reply says 0.83 and the second says 0.74. The two scores alone cannot tell you which model won.

The host passes the turn IDs of visible assistant messages as `visible` to `select_context`. It can use `visible_targets` to associate a message with its cards. In the native request, `"recent_assistant_nodes":[["D02"],["D01"]]` means D02 earned 0.83. Read the list in chat order, ending at the last assistant message before the graph context. A `null` slot keeps an unknown, protected or partially matched message in place. Only the last assistant message of an attributed turn receives a label.

After compaction, a reply missing from the window can return with its own source IDs. The following example shortens the turn IDs.

~~~json
{
  "prior_replies": [
    {"turn":"b","nodes":["D01"],"text":"Macro F1 is 0.74."},
    {"turn":"a","nodes":["D02"],"text":"Macro F1 is 0.83."}
  ]
}
~~~

The private server sends the IDs of up to 4,096 recent assistant messages over the local socket. It sends a placeholder for each protected or unowned message. The adapter first skips messages that the host will omit. It then labels up to 32 of the remaining messages, using only space left after decisions, user rules, selected material and excerpts. IDs and text share the same UTF-8 budget. A shared excerpt lists every verified card once. A reply on a note keeps its C ID.

When the host reports the complete window, repeated previews can look up visible turns and older replies attached to the selected cards. The index stores positions in the history. Each preview still checks every source of a joint answer. A partial window requires a full scan.

The [comparison test](../tests/reply_sources.py) swaps the two paths while keeping the scores and prompts fixed. It checks both sides of a restart and a run with 34 intervening turns about an unrelated plot.

### Comparing four branches

At D05 you ask which of four classifiers won. Three excerpts fit automatically. One describes the shared setup. The other two give macro F1 scores of 0.74 and 0.69. The best score is missing.

On a native host that reports assistant turn IDs, `omitted_reply_count` tells Main how many eligible excerpts remain. Main can copy `reply_cursor` from the current request and call `record_decision` with `{"decisions":[],"reply_cursor":"…"}`. In the [four-classifier test](../tests/joined_scores.py), the next request adds D01 and D02 to `prior_replies`. Their scores are 0.91 and 0.83. D05 stays selected.

Each source or group of sources gets a turn before a second excerpt from the same group. Visible and automatic answers count toward the first round. Within each round, working cards and the first reports to refresh come first, followed by their inputs in order of distance. At equal distance, individual answers precede shared ones. A shared answer appears once with all its sources.

Each explicit read adds up to 12 excerpts within 8 KiB, including node IDs and JSON escaping. It replaces the previous requested page and keeps the automatic excerpts. The tool returns a count and a continuation when another page exists. The excerpts appear only in the active projection, so the tool transcript carries no copy of their text.

The cursor expires on a new turn, a selection change or a change to the saved evidence. A rewind can remove replies even when every decision stays the same. Changing a prerequisite can invalidate a result while leaving its card in place. Summaries, user messages and ordinary tools can still contain older material.

In the [activity recognition example](validation/README.md#which-activity-had-the-lowest-recall), changing D01 from a window split to a person split changes the weakest class. The same six cards supply fresh scores for both reports.

### Comparing results across pages

Suppose 21 branches report errors by participant. You ask which two people account for the most errors. In the [recorded predictions](validation/README.md#where-did-the-downstairs-errors-come-from), the two largest counts are 38 and 31. In the [CLI test](../tests/compare_replies.py) they land on different pages.

Main can keep the leading two excerpts while it checks the next page. It copies their `turn` values from the current `prior_replies` and passes them with the cursor.

~~~json
{"decisions":[],"reply_cursor":"<next page>","compare_replies":["<first turn>","<second turn>"]}
~~~

The next request contains the original candidates and the next reports. Main can repeat the comparison using just that request. After the last page, the two leading reports are together. A candidate stays for another page only if Main asks for it again.

If you already know which cards to compare, Main can go straight to them in one call.

~~~json
{"decisions":[],"compare_replies":["D09","D03"]}
~~~

Each card ID selects the newest eligible compacted answer from that card alone. A note has its own C ID. To keep an older result or a shared answer, use its exact visible turn. A shared answer retains every verified source. An excerpt already included counts once. This call leaves the page cursor where it was.

Each comparison takes up to eight references. Candidates and new results share the 12-excerpt, 8 KiB supplement. If any reference is unavailable or the comparison leaves no room to advance, the read fails as a whole. The previous view and cursor stay valid while the selection and evidence are unchanged. Main can retry with fewer candidates. The receipt gives the number of distinct candidates. `loaded_reply_count` counts positions consumed from the stream, including a candidate at one of those positions.

### Reading a long answer

The conclusion of a validation report often comes after a table. Both adapters save up to 400 characters per ordinary reply. A longer answer keeps the opening and the conclusion, with `[… omitted …]` between them. A short answer stays intact. The graph records the item ID when available and a checksum of the long answer. The transcript holds the original text.

In the [participant test](../tests/long_reply.py), D08 compares six activities. The excerpt for D04 ends in `901/986 correct.` That identifies the class with the lowest recall. To find the mistakes for person 14, Main needs a row in the middle of that answer.

1. Find the D04 entry in `prior_replies`. Use its `turn` in `{"decisions":[],"reply_detail":"<turn>"}`.
2. Read the same entry in the next model request. The adapter has expanded its text in place. In this example the row shows 38 errors on 45 downstairs windows. All 38 were labeled upstairs.
3. If the receipt includes another `reply_detail`, pass it back to continue. Each read adds at most 8 KiB after escaping. For a longer answer, `reply_part` identifies the turn, page index and whether more text follows. Each page keeps the opening and conclusion.

Only an ordinary excerpt already in the active native request qualifies. The adapter checks the saved dependency versions and reads one final assistant item from the same thread and turn. It verifies the checksum before replacing the excerpt. Older boards can have a 400-character prefix without an item ID or checksum. In that case the adapter requires the final item of the turn to match the entire saved prefix and labels the receipt `verified_by: turn_and_prefix`. The historical row stays unchanged.

The next successful detail read replaces the previous expansion. Another reply page, a changed selection, a new turn or a rewind releases the expanded text. The portable adapter keeps the ordinary transcript and skips this lookup.

### Reading rows from several reports

How many times did the classifier mistake walking or going downstairs for going upstairs? In the [two-report example](validation/README.md#how-many-windows-looked-like-going-upstairs), the answer for participant 14 needs a row from each table. Neither row fits in the initial excerpts.

Main can pass one to four distinct `turn` values from the current truncated `prior_replies`. With `{"decisions":[],"reply_detail":{"turns":["<walking>","<downstairs>"]}}`, the next request includes both originals. If the tables are too large, Main can ask for the same literal string in each one.

~~~json
{"decisions":[],"reply_detail":{"turns":["<walking>","<downstairs>"],"match_line":"Person 14 |"}}
~~~

Each expanded entry keeps the opening, every complete matching line and the conclusion in source order. Overlaps appear once and gaps are marked. Matching is case sensitive. The string can contain up to 128 characters, including spaces and tabs. `reply_lines` pairs each turn with the one-based line numbers in the original, counting from the first line and advancing at each newline. The text keeps tab separators and drops terminal controls.

The group shares 8 KiB, including source labels, line numbers and JSON escapes. If any original fails verification, has no match or exceeds the shared budget, the whole read fails. The last view remains available while the selection and evidence still apply. Main can narrow the match, request fewer reports or page through one turn.

The tool result gives counts. The retrieved lines appear only in the selected model input. Codex retains tool arguments, including the search string, so use a short label such as a participant ID.

## Reconstruct a request

Suppose D01 defines how to split a dataset, D02 assigns folds, D03 scores each window, and D04 chooses features independently. D03 depends on D02, which depends on D01.

1. At D03, the host budgets the cards in proximity order, D03, D02, D01. It supplies `dependency_groups` in the opposite direction, `[["D01"], ["D02"], ["D03"]]`. A constraint scoped to D01 belongs here. A constraint attached only to D04 stays out.
2. Edit D01 to split by participant. Main can replace D02 and keep D03. D03 still scores the same metric, but its old explanation might mention the old folds. A native request excludes an attributed reply whose prerequisite version changed. An unaffected D04 reply is still available when you return to D04.
3. The next normal turn uses the saved working selection. If a review retires every working tip, the host walks back along prerequisite edges to the first surviving choices. A live parallel tip stays selected. A review never switches to an unrelated card simply because it was created later.

The native adapter records the versions used in the last model request of each completed turn. An edit arriving while a response is in flight cannot give that response credit for the new version.

If a review retires the working card and the turn is interrupted, the committed change still stands. The host repairs the saved position on interruption or at restart, before the next request. The interrupted turn contributes no reply and cannot advance to a newly created card.

During ordinary work, including a goal continuation, the next native request in the same turn already uses the surviving paths. Suppose D04 and D05 were two reports based on D02 and D03. The [goal review test](../tests/goal_review.py) retires D04, compacts the thread, restarts, then retires D05. Main sees D02, D03 and D02’s scoring rule before it adds D06. D06 depends on D02, so the next turn starts from D06 and D03. An explicit **Next input** preview waits for a typed message.

Suppose D04 depends on D02 and D05 depends on D03. Work starts at D04 and D05. Retiring D04 leaves D05 as the sole working card. If the same review retires D05 after a restart, the next request starts at D02 and D03. The host remembers the original pair for this review. Selecting a new position, including explicitly choosing D05 alone, or advancing through new work ends that association. The [interrupted review test](../tests/reconnect.py) exercises this sequence in a real terminal.

Retiring a join can expose more than eight inputs. The host keeps them all and lets the next turn advance or combine those paths without increasing their number. The same request budget applies. If the list of working IDs alone would exceed a quarter of the budget, `omitted_work_count` reports the number left out of that list.

The [long project test](../tests/long_project.py) changes the validation split after 28 turns and a restart. It checks the actual requests to a scripted provider before and after two compactions. The evaluator still needs per-participant scores and the independent feature report still has its own working card.

The selection is computed without a terminal. Run `python3 -IS tests/graph_request.py` to check version changes, joins, feedback loops and compact contexts. Run `python3 tests/harness.py bin/codex` to inspect requests delivered to a local scripted provider. Run `python3 tests/goal_resume.py bin/codex --compose` to follow two working cards through a native goal pause, exit and resume. Add `--portable` to the provider tests for a stock-only installation.

### Browsing a saved fork

An interrupted turn can leave new decisions on disk. In the [terminal test](../tests/branches.py), D04, D05 and D06 all start at D01. After a restart Main can call `record_decision` with `{"decisions":[],"branch_cursor":"current"}`. It gets one entry per direct branch, highest ID first. Each page holds up to 12 entries within 8 KiB. Continue with the returned `branch_cursor`. A new turn or changed selection invalidates it.

`direct_branches` compares the original `derived_from` set with every saved working card. A retired member of a join cannot turn it into a match for the remaining card. Newer and older choices can appear together. No turn identity is inferred. A lookup leaves the pending preview alone and supplies no result or work receipt.

The user [picks the chart](guide.md#find-a-saved-branch) at D05. Sending the next instruction selects D05 and its prerequisite D02, including the user's rule about equal weights. D01 and the table stay out of the projection. The portable adapter keeps the original chat history.

### When reviews join

Three reports share a data split. One report also depends on a metric and a sampling rule. You change the metric, then the split. The first review covers that report. The second covers the other reports and the metric itself.

If the reports retire separately, the last withdrawal determines which review supplies the next working inputs. Retiring the metric joins its review to the split review. The next request now includes the sampling rule, even if the reports retired before the metric. The [terminal test](../tests/join_reviews.py) checks both orders across compaction and restart.

The selector uses the original tip order and the live review for each retired tip. A single write can retire tips from several reviews together. The first event of that write identifies the batch in `retired_in`. Separate writes stay separate even when the model makes several tool calls before it reads the graph again. Older records without batch information retain their observed grouping. A manual restoration does not select a card again.

### Switching between portable and native mode

Upgrading Codex can move a thread to **Chat only** until a matching server is available. Portable mode leaves the transcript intact. It records the path versions used to prepare each graph selection and waits for both the host acknowledgement and the corresponding user item. A steer takes effect on delivery. An automatic continuation, an unmatched submission or a turn that also writes decisions leaves its ordinary answer unclassified.

In portable mode, a goal continuation can start with an old selection in its transcript. Main can ask `record_decision` for the current turn’s working cards with `{"decisions":[],"work_cursor":"current"}`. The result contains a bounded `decision_context` with the usual page cursors and a separate `work_cursor`. Reading leaves any preview for the next typed input alone.

For an automatic turn, returning the work cursor with a write establishes which selection Main saw. The tool returns an updated selection and cursor after the write. If refresh fails, the saved IDs still stand and `work_notice` explains the issue. A cursor expires when the turn ends, another input arrives or a newer lookup replaces it. Writes also check the saved position, the review that owns it, the selected key marks and the [versions of the inputs](#if-an-input-changes-while-main-is-working). Without a cursor, choices in a portable goal retain explicit dependencies and leave the working position alone.

On an empty map the lookup returns `"work": []` with any applicable project rules. Returning that cursor lets the first choices start a path. A first card from another client invalidates the empty selection. Choosing the full conversation also prevents automatic following. A delivered ordinary prompt can still start a path without a lookup.

On return to native mode, the selector can use those versions to keep or omit a reply. Portable requests have no window counter. An ordinary portable excerpt becomes eligible for recovery only after the adapter observes a live compaction. The native adapter checks that the original reply is absent before adding the excerpt.

Codex can save a portable graph selection as additional context. On a later native request, the adapter replaces earlier selections it can match to local delivery records. The [host switch test](../tests/host_switch.py) follows the same thread through both directions, compaction and an edit to a prerequisite.

### What survives a review

When Main rewrites a decision in chat, the adapter compares the final text in the tool call with the previous version. It walks the original dependency edges from all changed decisions together. A newly flagged dependent goes to the nearest change, with ties settled by the order of the edits. The walk continues through choices Main reaffirmed or rewrote in the same call. Those choices, new cards and pending user corrections stay out of the review list.

The order of review matters. Main might keep a report format while the scoring rule is still pending. If Main later changes or retires that rule, the report needs another check.

If the report is [still pending](validation/README.md#what-if-main-has-already-read-the-report), it stays in its original review. Its revision advances once per call when a prerequisite changes, even through multiple paths. An edit in the graph lists affected cards that belong to other reviews separately. The new edit only asks Main to resolve its own cards.

A keep, rewrite or retirement based on the old revision fails the whole write. For an active review the error includes `retry_read`, a read starting at the stale card. If the review has one pending card and the response fits in 4 KiB, `current_review` includes that page. Otherwise pass `retry_read` to `record_decision`. Reassess the choice against its current inputs before using the new revision. The read leaves the working selection alone.

Even a [word-for-word confirmation](../tests/review_reconnect.py) can change the result. On confirmation, the adapter compares the set of live direct dependencies against the version that first entered review. This works across separate tool calls, **Accept locally** and a restart. Reordering the inputs or restoring the original set has no effect. A change follows the final edges, so a report that has already moved to another rule stays put. Decisions explicitly handled in the same call keep their outcomes.

For a settled choice the comparison happens when the batch commits. Changing only `depends_on` can reopen a report. A change of inputs alone cannot confirm a choice that also needs review because of an upstream rewrite in that call. A navigation link has no effect on reviews.

A choice can also [adopt a new report](validation/README.md#same-rule-new-evidence) and keep the same wording. The adapter compares the original citations with the final set in the batch. It checks both the assignment and the text of each result. A new, removed or replaced citation follows the current edges. Reading a candidate, reordering sources or dropping an already lost citation leaves earlier confirmations intact.

The review lists source IDs in `input_change.added_results`, `removed_results` and `replaced_results`. The first two name changes in membership. The last identifies a new version at the same ID. These fields describe a choice Main has confirmed. Separately, `changed_results` identifies original evidence that became unavailable and put the citing choice itself on hold. A downstream review can read the confirmed source's current reports through its own `review_id`, including after a restart.

When a call also rewrites text on another card, each walk uses its own version of the graph. Both can pass through the other edit. Distance and then edit order decide who reviews a newly flagged shared result. A follow-up review can include `input_change` with up to four `added` and four `removed` IDs. The counts `more_added` and `more_removed` cover any others. If the preview is full, read the pending list by `review_id`. The IDs explain the change. Only current prerequisites supply context.

| When the metric disappears | What Main sees next |
|---|---|
| You already approved the report | A pending marker. The review retains the previous text and `aligned: true` as evidence of that approval. |
| Main keeps the report in the same call or after the withdrawal | The confirmed report. Its dependencies change only if the call supplies new ones. |
| The report already uses another metric | The report and its plots keep their current inputs. |

Withdrawals follow the dependencies that remain after the whole call. Only choices that still rely on the lost input need a check. A feedback loop can bring the initiating choice back into **Review changes**. Removing the last review source must leave every outstanding choice and quote with a resolution or a live review. Otherwise the call rolls back.

The tool returns a bounded preview of the pending choices under `reviews`. Each list has a `review_id`. Main can page through it with `decisions=[]`, that ID and `after_id=next_after_id`. Within the same turn, the ID also lets Main resolve that list and reconnect detached quotations to eligible cards. Opening a review preserves the working position. After an interruption, **Review changes** opens the stored list on the original card. The [chat test](../tests/chat_review.py) checks the requests before and after compaction and restart.

The [review example](../tests/review_budget.py) changes a benchmark split. Main can read all 16 affected choices after a restart, including one long report. The independent build manifest appears only in the whole map.

In the [two-directory example](../tests/workspace_review.py), D05 changes the layout. Fourteen figure decisions need a report from the original checkout. D20 can proceed here. The list includes D05 and D20 in `records`, plus `unavailable_count: 14` and one `unavailable_example` for D06. The total of 16 includes the user edit and all 14 figures. Lists up to 12 records show every entry. Longer lists reserve the record slots for local choices. To browse individual IDs in this directory, omit `review_id` and read the whole map with `after_id`. In the original checkout the same review ID lists each remaining figure.

If compaction drops the tool response in the middle of a turn, Main can recover the open IDs with `review_cursor="current"`. Each entry in `open_reviews` identifies an edit that reached this turn and still has pending choices or detached quotes. Read the new list by `review_id`. For a `graph_edit`, omit the ID on writes so the original user correction can be resolved together with its dependents. Other edits use their own ID on writes. A cursor returned by the directory continues that directory. A cursor from a working selection still reads [previous choices](#what-survives-a-review).

The lookup leaves the working cards alone. A later turn can reopen the review through **Review changes**. The directory contains no pending text, worker answers or file locations.

| Read | Arguments to `record_decision` |
| --- | --- |
| Open reviews from this turn | `{"decisions":[],"review_cursor":"current"}` |
| First page of review 42 | `{"decisions":[],"review_id":42,"after_id":0}` |
| Latest D03 report for a lost citation on D04 | `{"decisions":[],"review_id":42,"replacement_result":{"id":4,"revision":4,"source":3}}` |
| Read-only decisions used by this review | `{"decisions":[],"decision_cursor":"<cursor from review 42>"}` |
| Current rules for this rewrite | `{"decisions":[],"intent_cursor":"<cursor from review 42>"}` |
| Files for a rewrite in this turn | `{"decisions":[],"patch_cursor":"<cursor from review 42>"}` |
| Quotes that lost their last owner in the active review | `{"decisions":[],"review_id":42,"after_intent_id":0}` |
| First page of the entire map | `{"decisions":[],"after_id":0}` |
| More choices in either list | Keep the same scope and use the returned `next_after_id` as `after_id`. |
| Remaining fields of one large choice | `{"decisions":[],"record_cursor":"…"}` |

Each list page holds up to 12 records within 8 KiB. If a single record exceeds the budget, its decision and status arrive first. Follow its `record_cursor` until absent. Merge `fields` for that ID and revision, appending slices of a long array in `offset` order until its length reaches `total`. After a graph edit or restart, discard any unfinished record and read again from just before its ID. These reads leave the working selection unchanged.

#### Review this path

**Edit an input** sets the scope before sending the first message. The [CLI test](../tests/input_edit.py) opens D07, edits D01 and verifies that D06 stays outside that request. The preview intersects the affected choices with D07’s prerequisites and leaves each existing review with its owner. The adapter checks the preview again under the write lock and records the full impact. The first request carries the selected checks in `decision_event.review`. Until Main acknowledges the correction, a `review_id` read includes D01 as well. After acknowledgement the same read returns just the remaining checks.

`pending_by_edit` walks the report and its live dependencies in order of distance. It groups pending choices in this checkout by the edit that owns them. Each group includes the original change if it still needs confirmation, even when a retired card handed off the review. When the only group already covers the pending card and the entire review, the ordinary review opens the same list.

In the [terminal test](../tests/focused_review.py), D01 changed the split. The user opens **Review this path** on D07 while working at D06. For this turn the work packet starts at D07 and D01. The edit carries `review_path: 7` and lists D07, D05, D03 and D02. D04 supplies a settled input. D06 and its export rule stay out of the review. File groups still need every owner. The saved position stays at D06.

The preview limits reads and writes for this turn. Use `review_cursor="current"` to recover the scoped ID and read its records with `review_id`. Whole-map reads, detached rules and other reviews remain available outside this turn. Graph edits omit `review_id` on writes. A batch that tries to confirm D06 alongside D02 saves neither. If adopting a replacement report renews the source's review, the new ID keeps the same limit. **Review from D01** opens the full history and remaining work.

Main can confirm D07 first. Its rules still name D07 and its current inputs. If D07 switches to using only D04, the next lookup drops D05, D03 and D02. Any choices still pending there stay in the full review. The same limit applies to later writes and replacement report lookups. The original edit stays available if it still needs confirmation.

In the [two-edit example](../tests/confirmed_report.py), the user selects the cohort change D03 on D08. Main gets D08 and D03 as work cards, the rule about units and a single pending choice D04. The edit and `review_cursor="current"` identify D08 with `review_path: 8` and `read_only_tip: true`. A batch that includes D08 fails in full.

If D08 was confirmed, Main sees its wording. If it still belongs to the split change D01, Main sees a pending marker with `review_from: "D01"`. Its previous wording and pending files stay with D01. After checking D04, the user can return to D01 on the same report and check D08 and D02 together.

When Main [confirms D07 and removes D04](../tests/review_refresh.py) during the review, the next native request follows the remaining dependencies. D07 becomes read-only and still owns its rule about axis labels. The legend rule on D04 leaves the selection. The list and its quote pages use the same scope.

Portable Codex can retain the original user item and discard a later tool result during compaction. A successful path edit returns the updated `decision_context`. To recover an open path, Main calls `decisions=[]` with `review_cursor="current"`. The response includes the current selection alongside the review ID. After compaction, a write based on a superseded selection fails as a batch and returns the current inputs for reassessment. These temporary reads never issue a `work_cursor`.

In native mode the reply belongs to D07. D01 can invalidate the reply when its inputs change, but opening D01 or D06 alone cannot bring back the report's answer. This holds for recent replies and excerpts read after compaction. In portable mode Codex still manages the transcript.

#### Review selected paths

In the [two-report test](../tests/selected_paths.py), D04 and D06 share D02, which depends on D01. D07 depends on D01 too. The user is working on D07 when they open `/decision D04+D06` and edit D01.

* **Edit a shared input** lists the intersection of the two sets of prerequisites. The results themselves stay out of the list, even in a cycle.
* The edit flags all downstream work. The request combines the paths to D04 and D06. It includes each pending choice once, with the nearest result first. D07 and its private rule stay out of the request.
* The request carries `review_targets: [4, 6]`. After Main confirms D04 and the session restarts, **Review selected paths** continues the same edit. The review now carries `read_only_targets: [4]`. Main sees both results and can resolve only the remaining checks on these paths.
* When a dependency changes, the next read follows the current inputs of both reports. A pending choice stays eligible only if it was in the preview, still belongs to this edit and still feeds a selected result. An unconfirmed correction stays available at its source.

Each review belongs to one edit. If the reports have no edit in common, open either report’s individual review. The working position stays at D07. The normal [joint reply rules](#whose-score-was-083) apply to the two results.

The same test with `--working` starts at D04 + D06. Here `/decision` alone offers both paths, even after compaction and restart. Opening the menu leaves the next input untouched. If another client changes the saved selection during an edit, confirmation stops with the draft intact. An explicit preview takes precedence over the saved group.

### Inputs from another branch

In the [activity report](validation/README.md#how-much-detail-goes-in-the-report), D04 depends on a score and a reporting policy. Editing the split changes the score. Main needs the current policy to decide whether the short report still fits.

The selector starts at the edited card and the choices still pending in its review. It follows `depends_on` through every branch, skips withdrawn cards and returns each additional input once. A kept choice still appears while another pending choice relies on it. A choice awaiting a different review carries only its status, ID and revision.

Short lists include up to six inputs in `live_context`. Graph edits and **Continue review** can also include working cards there. When the list or its inputs need more space, Main reads the active `review_id` and follows the returned `decision_cursor` separately. These pages carry `review_only: true`, the review ID and a prerequisite-first list of `choices`. Use `more_dependencies` to finish a wide join. A new graph revision requires a fresh read of the review.

Working cards in `live_context` are references. The review takes user requirements from the project, the edit, pending choices, explicit trial inputs and their prerequisites. A navigation link or an unrelated working card contributes no requirements. When a rule spans several branches, each page lists its owners in this review and counts the rest in `other_node_count`. The next ordinary request uses the saved working cards again. See [review isolation tests](../tests/review_input_test.py) and [rule tests](../tests/review_constraint_test.py).

These read-only inputs leave file hints and the scope of writes unchanged.

### Checking a cited report

Suppose D04 cites a reference score at D03. Editing D01 changes the validation split. Main is working at D01, which has no reference score of its own. The D01 review can now return the [accepted D03 summary](validation/README.md#what-if-the-threshold-came-from-a-worker) alongside the choices that need checking.

The review considers citations on its pending choices and confirmed prerequisites. Each source must still be upstream and match the original assignment, text and working directory. Shared sources appear once. A replacement with the same wording and different inputs needs a fresh read and an explicit citation. A navigation link gives no access.

A short response includes `agent_results` with `review_only: true`. Longer lists return the summaries first on the review's `decision_cursor`. Follow it through the remaining prerequisites. Only a pending choice on that review can use the returned summary in `uses_results`. An unread page, a preview and a different review provide no evidence for a new citation. The write checks the current sources again, including any dependency changes in that batch.

The review checks each choice against the version it originally cited. In the [two-cohort example](validation/README.md#same-score-different-people), D04 and D05 both cite D03. The report changed between those two citations.

| Choice | Review fields | Effect of keeping the choice |
| --- | --- | --- |
| D04, the comparison | `"lost_results": [3]` | Keeps the wording and drops the old citation |
| D05, the appendix | `"uses_results": [3]` | Keeps the citation to the current report |

A single choice can have both fields for different sources. A valid report on a later page still counts as current. To use the replacement for D04, read it and explicitly cite it in the revised decision. On a selected path, `review_cursor` only names sources in that selection. `lost_result_count` counts additional lost citations outside it. Open the full review for their IDs. If the citation belongs to another working directory, the card and its dependents carry `other_workspace` there. Return to the original directory to resolve them.

### Inspecting a replacement

Suppose the appendix never used D03. The ordinary review still shows `lost_results: [3]` on D04, but nothing in the review cites the new report. Main can [check the new result for D04](validation/README.md#does-the-new-reference-fit) while you keep working at D01.

Copy the active review ID, the pending choice's ID and revision, and one numeric source from its `lost_results`.

```json
{"decisions":[],"review_id":42,"replacement_result":{"id":4,"revision":4,"source":3}}
```

The answer identifies `replacement_for` and returns one `agent_results` entry if the result still belongs to a strict prerequisite in this working directory. Only D04 at that revision can use this read. The review keeps the original citation marked as lost. If D03 was withdrawn, depends on stale inputs or left the path, the answer says `unavailable`. Main can assess the choice without the citation or leave it pending.

To adopt the new evidence, submit a full revision of D04 with `uses_results: [3]`. The write checks the assignment again. A premature citation cancels the batch and returns a scoped `retry_read` when a replacement is available. Keeping the original wording with `review: "keep"` discards the lost citation even after the lookup. The lookup carries no file access, and its scope ends with the turn or a switch to another selection.

### When a prerequisite is retired

The [report test](../tests/review_handoff.py) starts with a report at D03, waiting for a review of its metric at D02. When an edit to D01 retires D02, the adapter follows the retirement record and lists D03 in the D01 review. A second retirement can move that entry again. Opening an older graph reads the same event log. A manual hide, a navigation link or a missing record cannot transfer a review.

The handoff preserves the original receipt. A review page lists withdrawn prerequisites under `retired_inputs`. On a selected path, `review_cursor` gives only a `missing_input_count` for those inputs. The review adds no edge between D03 and D01. If the report should now depend directly on the split, Main can keep its wording and replace the inputs in one revision.

```json
{"decisions":[{"id":3,"revision":2,"review":"keep","depends_on":[1]}]}
```

An empty list makes D03 independent. Omitting `depends_on` preserves its stored edges. A stale revision or a replacement list containing a retired input rejects the entire write. The next request for D03 follows the saved dependencies and picks up any user rules on that path.

Quotations can also outlive their original scope. Suppose D03 carries a user rule. An edit of D02 retires D03, then an edit of D01 retires D02. The [constraint recovery test](../tests/constraint_route.py) follows the rule to the review on D01 after a restart. The retirement records determine where to open the review. The dependencies at the time of the first edit determine where the quote can go. A later change of parent cannot add a new candidate. Until Main explicitly resolves the quote it stays out of the active selection.

An edit to D03 can supply the old rule “Lowercase tags” alongside the user's correction “Preserve tag case.” Main needs both while checking dependent choices. When the user continues at the independent D07, the correction stays in chat and the temporary review data drops out of the native selection. If the review was interrupted, **Continue review** builds a new list from the unresolved choices.

The adapter keeps a local checksum of each confirmed delivery. The native hook considers only earlier unpinned additional context named `decision_context`, `decision_event` or `decision_continuity`. The turn, type and exact data must match. It checks up to 4,096 candidates against the most recent 4,096 delivery records. User messages, tool results with a call ID, summaries and unrecognized entries stay in the request. Full conversation mode uses the original history. The [edit test](../tests/continuity.py) and [interrupted review test](../tests/reconnect.py) inspect these requests across restarts.

### Editing a previous prompt

With focus in chat and the editor empty, press **Esc** twice. Select a prompt with **← →** and press **Enter** to edit it. Codex rewinds to just before that prompt. Files, decisions, notes and the working position stay in place.

Resending a message headed by `Edit D01`, `Ask C02` or `Review D03` from chat follows the current selection. The heading alone cannot restore a graph action or its record of which words you typed. Main receives the whole message, including any additions. None of it can supply a [user rule](#user-intent) or a withdrawal. Send the rule separately or enter it in a fresh graph edit. An ordinary sentence such as “Review D03 before launch” still counts as user input.

The adapter asks the current App Server for turn IDs from the newest turn back to the selected prompt. It requests no message bodies. After Codex confirms the rewind, the graph stops using excerpts and quoted constraints from those turns. An affected **Ask once** card remains available locally. Its next selection carries the status `reverted` and leaves out the question and answer. Earlier material still follows the usual scope and version checks.

If the withdrawn input replaced “Keep exports uncompressed” with “Always zip the archived exports,” the graph can restore the original rule. It follows the recorded changes to that rule back to the last surviving source, including changes to just one branch. The restored text keeps its original version for matching replies. Its write revision advances so an old tool call cannot overwrite it.

A failed rewind changes nothing. While tracking is on, if the server cannot confirm the whole range, the adapter withdraws only the edited turn and shows a notice. Restoring an older quote requires a saved record of the change. The [rewind test](../tests/rewind.py) checks the next request and a second one after compaction and restart.

### Returning from stock Codex

You can edit an earlier prompt in stock Codex or while the graph is read-only. The next time you resume the thread with the graph launcher, the adapter checks the source turn IDs for saved quotes, edits, discussions and replies. The check asks for turn headers only. It stops as soon as it finds all the sources. A trial can inherit quotes and discussions without their original conversation. Those sources belong to the parent and stay in the trial.

If any source is missing, the adapter reads the full list of IDs in both directions. Both lists must agree. The resumed thread and local evidence must still match the check. Otherwise the graph stays read-only for that session. Resume again to retry. After `/decisions off`, the adapter waits for `/decisions on` before saving any changes. The [return test](../tests/offline_rewind.py) checks both paths with the official CLI.

### Forking a conversation

An ordinary `/fork` copies the current map. A client can also ask the App Server to fork before a specific turn (`beforeTurnId`) or through it (`lastTurnId`). In that case the child keeps the project's decisions, notes and work position. It applies the same rule as a rewind to earlier answers, discussions and quoted constraints. The parent remains unchanged.

For a fork at an earlier turn, the adapter checks the parent's turn IDs and the local database version before copying. If the boundary cannot be verified or the map changes during the check, the fork opens with Codex history alone. Use `/decisions on` there to start a fresh map. The [fork test](../tests/partial_fork.py) exercises both boundaries with the real App Server. The [history tests](../tests/history.py) also cover concurrent edits.

### Reading a long dependency path

At D52 the current task can depend on a split chosen at D01. On a short budget, `select_key_choices` can place the full text of that split beside D52 and its nearest inputs. During this step the adapter protects working choices, review markers, cited evidence, the first half of nearby inputs and a visible input per working choice when available.

Only choices already on this path compete for space. Manual stars come first, followed by processed key decisions. Ties favor decisions with more dependents on this path, then the original order. An automatic key cannot reduce the number of visible key decisions. Only the bytes already assigned to decisions can change hands. User rules, selected material and result summaries retain their allocations.

When an ordinary native request already needs another page, recent work can use up to 1/16 of the existing budget. The adapter prices distinct file hints from the working cards and their visible direct inputs. A joint edit needs all its owners there, including at least one working card. Only more distant, unprocessed choices can move to the next page. Stars, corrections and the sources of visible user rules stay in place. Reviews, explicit material and agent reports keep their usual allocation.

That space can hold [a reply excerpt and file hints](../tests/patch_page_test.py). Compaction can make an excerpt eligible without moving the decision boundary. The first lookup that needs file order ranks the remaining paths. Later reads on the same cursor reuse that order.

The host emits the winning cards in selection order. Their IDs can skip intervening cards. Read the IDs on the cards themselves when rendering **Context** or requesting missing text. The full dependency schedule, reply versions and handoff scope stay the same.

A request can contain the text of D03, an ID for D02 and no entry for D01. `status: "read_details"` marks an ID whose text did not fit. `omitted_count` counts decisions that did not fit even as IDs. When either occurs, the adapter supplies a `decision_cursor`. Main can send `{"decisions":[],"decision_cursor":"…"}` to `record_decision` to read D01 and D02 in prerequisite order. An unrelated D04 stays out, even if a navigation link connects it to D03.

Each page returns `choices` and `decision_total`, the number of missing entries across all pages. Pending choices keep their review markers. Members of a cycle share a `cycle` ID. A long list of direct inputs can continue in `more_dependencies` under the same ID until `dependency_count` is reached. Pages carry up to 12 entries within 8 KiB. Continue with the returned `decision_cursor` until absent. Read user rules separately with `intent_cursor`.

The [page reader](../plugin/context_pages.py) retains ordered references for the active turn. A new path takes effect when Codex consumes the input. A map change, a thread switch or the end of the turn invalidates old cursors. The [long path test](../tests/decision_budget.py) uses 144 interleaved decisions to check that every missing choice arrives exactly once after compaction and resume.

### Inspecting pending choices

Suppose D07 is a report and D01 changed the train/test split. The next request can include this marker on the report.

```json
{"id":"D07","revision":2,"status":"needs_review","review_from":"D01"}
```

Main can call `record_decision` with `{"decisions":[],"review_cursor":"…"}` to inspect pending choices on the selected paths. Each page returns `pending` in prerequisite order and a `pending_total`. Each entry carries `previous_decision` for comparison and the current dependency IDs. The same page limits and cursor lifetime apply. Open the full review to see what happened to branches outside the selection.

What changed at D01? Both a window split and a device split might have been replaced with a person split. The same cursor can return `review_changes` with the original wording from before the edit.

```json
{"review_changes":[{"id":"D01","revision":3,"previous_revision":1,"previous_decision":"Split by window"}]}
```

The current selection supplies the live choice. The older version is historical evidence. If the edit changed dependencies or cited reports, `input_change` names up to eight inputs in scope and counts the rest under `more_…`. A comparison never adds those inputs to the selection. An edit outside the selected paths stays out, and an inaccessible version can return `history_unavailable`. Follow the cursor through the last page, even when a page contains only a comparison. Use [`review_cursor="current"`](#what-survives-a-review) separately to recover a review already open in this turn.

In the [terminal test](../tests/review_path.py), four of five affected choices lead to D07. Main reads those four after compaction and restart. Opening **Review from D01** on D07 shows all five. Continuing that review lets Main check the other branch too. Reading a page alone leaves the working position, decision statuses and quotation scopes unchanged.

## Notes and discussions

For a note C02 attached to C01 under D04, selecting C02 brings in C02, C01 and the decisions starting at D04. Selecting D04 alone brings in neither note. Pass an optional mapping of IDs to `Material(owner, parent, sources, turn)` as `material` to `select_context`. Traversal stops at an owner boundary. A decision under review contributes only its status.

**Ask once** adds `codex_explanation` for the cards you asked about. Each entry contains the reason and impact Codex recorded. Explanations of prerequisites stay out unless you select those cards too. Selecting a card and its note includes the explanation once.

The [question renderer](../plugin/questions.py) first fills spare space after the ordinary selection, including user instructions, file hints, excerpts and cursors. Remaining explanations share up to 512 extra bytes, capped at one eighth of the normal budget. The initial packet stays within 16 KiB. A long explanation can never displace an entry that already fit. The [long path test](../tests/ask_budget.py) checks the opening request at D60 after compaction and restart.

Main can read the selected cards with `decisions=[]` and `after_id=0`, then continue from `next_after_id`. The usual selection cursors cover prerequisites, notes and other active context. Pending choices expose their status.

During the [question](../tests/ask_once.py), the decision tool accepts only those reads. The adapter binds this limit to the graph action and the matching turn. Typing an Ask heading in chat leaves the tool in its ordinary mode. A queued follow-up takes over when Codex delivers the matching user message. The interrupted question cannot claim that reply. This limit leaves native history and file permissions unchanged.

For a new question, the adapter matches the user message to the submitted text and turn. It checks the selected cards, their path and explanation versions, and the discussion leading to each selected question. If the prompt is missing, the graph leaves that chat reply unclassified. If the prompt matches but the inputs cannot be verified, **View details** keeps the local reply. Future selections carry the question and `reply_status: "unverified"`. The native selector excludes the matched reply from subsequent graph requests. Portable mode and `/decisions off` leave the original transcript intact.

The [delivery test](../tests/question_delivery.py) disconnects the graph before or after a tool read. Native mode checks the projection on both sides of the read. Several calls in one batch can share the next projection. Where the App Server reports more responses than the adapter saw requests, that gap also rules out reuse. Usage notifications alone cannot confirm delivery.

A verified answer keeps the path and explanation version of each selected owner. A later change to either marks the answer with `reply_status: "outdated"` in the next selection. Main still gets the question. You can read the original answer locally. Older path-only receipts keep their original checks. Legacy answers without saved versions still carry the text and an `unverified` label. Trials check inherited answers against the trial's own decisions.

A follow-up inherits the sources of current answers along its selected path. Suppose the report and scoring cards jointly led to a session score, then a follow-up proposed the column name `session_score`. Switching to participant scoring invalidates both answers. Checking the score's version adds no extra notes or decisions to the report. A question asked after the change sees the old answer's status and does not inherit its obsolete sources.

[Ask again](../tests/reask.py) lets you revisit an outdated answer. It starts with the original cards and adds any source decisions those cards do not already represent. The confirmation shows the exact selection. A missing source, a pending decision or more than eight targets makes this action unavailable. A change to the selected inputs while the confirmation is open cancels the submission.

After confirmation, the adapter sends the original question through the same read-only decision tool scope as **Ask once**. Extra sources apply to this request only. A successful reply replaces the active answer on the same C card, with its original parent and attachments. Previous versions stay in the local inspector. The native selector can deliver only the active version of a selected answer. Portable mode leaves the host transcript intact.

The adapter matches the delivered question and checks the selected inputs before saving the answer. Native mode checks each model request. Portable mode checks the selection attached to the user input. Both check any cards Main reads through the decision tool. If a read brings in a newer version, the reply stays in chat. The same applies if delivery cannot be verified or another client has already replaced the answer. An edit after the last read can make the new answer **Outdated** on arrival.

An interrupted or failed request leaves the card alone. Rewinding a successful retry restores the most recent retained answer and checks it against the current inputs. The restored answer may still be outdated. The inspector skips versions removed by the rewind, including in a fork with a shorter history.

This also works when the [joint answer is still in native chat](../tests/reply_inheritance.py). The adapter saves the extra source versions with the follow-up if the joint answer appeared in the final model request. A page staged for a later request or replaced before that request contributes nothing. These versions affect whether the answer is current. They add no owners, graph edges or review tasks. The check is conservative because the adapter can see which answers were supplied but cannot tell which ones the model relied on. A portable host supplies no index of visible replies, so the adapter records the sources it can verify from explicit selections.

Creating several cards on an empty map gives their first reply several owners. The same can happen when the whole user message is saved as a single new local rule. A later prompt on one branch can still see that reply. The native adapter checks all of its visible sources before accepting a write. Only explicit additional evidence carries over to the new answer. In the [branch test](../tests/branch_recall.py), changing the split removes its audit and keeps the independent metric checks. Older receipts without this distinction keep the conservative behavior.

In native mode, a completed one-off answer belongs to the discussion card. The host can keep the original turn when present and use the linked answer as a fallback. After compaction, the saved answer travels with the card. A turn that also changed a decision keeps its ordinary decision attribution. Portable mode leaves the host transcript intact.

Ordinary replies on a note path carry a `targets` mapping from the cards in the delivered request to their versioned decisions. A reply to C01 can appear on its child C02. A sibling of C01 has a different path, even when both notes belong to D04. For a reply about two notes, either note can keep the existing reply in view. Recovering its excerpt after compaction requires both notes. Earlier records without targets keep their original decision-level scope.

Complete cards share the request budget with decisions and user rules. When a packet has `omitted_material_count`, pass `decisions=[]` and its `material_cursor` to `record_decision`. Each page carries up to 12 entries within 8 KiB. Follow the returned cursor until absent. A long answer has a `reply_parts` count on the question and numbered `reply_part` entries under the same ID. Local storage keeps up to 16,000 characters of a reply and flags longer answers with `reply_truncated`. A changed card invalidates its pending page. The [material test](../tests/material_budget.py) follows 24 notes and an answer through compaction, restart and a change to the split.

## Decision wording

Suppose you change D01 from “Split by window” to “Group by person.” Main can still read “Split by window” in earlier tool calls. If it copies that choice back onto D01, the adapter rejects the whole batch, including any accompanying user rules. This holds [even on a later goal turn](../tests/goal_edit.py). Your edit and pending reviews survive. Main can [retry with the same revisions](../tests/implementation.py) if they are still current. Files already patched stay on disk.

The check follows that card’s edit history. It ignores surrounding whitespace, paired outer quotes and a final sentence period (`.` or `。`). It preserves case, internal spacing and technical punctuation such as the dot in `./.`. It cannot tell whether a paraphrase means the same thing.

To return to the earlier choice, edit D01 again or say “Restore D01 to the original window split” in chat. For a chat restoration, Main sends a full revision with `restore_quote`, quoting up to 240 consecutive characters from your latest delivered message. The adapter checks the source and requires words beyond the two choices. Main judges whether the request is explicit. A [replayed graph heading](#editing-a-previous-prompt) cannot authorize the change. The graph remembers which choice you restored without saving the quote as a standing instruction.

The adapter can verify actions on a particular version of a choice. For example, you submit “Group by person” and Main records “Use one fold per person.” The request carries `edit: "reworded"` beside that decision. The label contains no copy of the edit. An exact match, including a picked suggestion, carries `edit: "as_submitted"`. Local agreement adds `aligned: true`. These fields describe wording only. They grant no permissions.

When the editor has evidence of a selection, `edit_source` identifies a `picked_suggestion`, `edited_suggestion` or `saved_trial`. It describes what the user submitted, even if Main reworded it. The adapter never infers a selection from matching words in older history.

The text and its labels share the [same budget and page](#reading-a-long-dependency-path). An ID or pending status alone carries neither. When you edit an earlier choice, `previous_aligned`, `previous_edit` and `previous_edit_source` refer to the `previous` text in the edit event. History pages attach the evidence to `previous_decision`. Changing a title, star or link preserves the evidence. Rewriting the decision clears it, even if Main later returns to the same words.

Older maps can recover a label from a submitted edit and its matching acknowledgement in the local log. The adapter checks up to 16 earlier revisions of that choice and leaves ambiguous cases unlabeled. It never rewrites the log on read. [Tests](../tests/graph_request.py) cover reload, failed delivery, review and pagination.

## User intent

Main can associate a short, exact quotation with specific decisions or the project. For example, the user may require “Score every participant equally” while leaving the split strategy open. This requirement belongs in `user_intent` and the split choice belongs in `choices`. For ordinary messages and edits, the launcher checks both the input sent by the client and the user item Codex reports for that turn.

Suppose a validation report has the rule “For validation only, keep all labels.” If you ask what that sentence means, Main cannot save “keep all labels” as a project rule from that quotation. The same words in a separate instruction such as “On every report, keep all labels” can supply their own evidence. This check uses the message you wrote, including the verified original when you start a map from chat history. Main still judges what the instruction means.

Picking a suggestion or applying a saved trial supplies no new quotation. In a mixed edit, each quote must fit inside one continuous span entered by the user. The editor tracks the origin of characters through deletion, cutting and pasting with Ctrl+Y. Clearing the suggestion and typing a replacement works like **Other**, even when the words match the original suggestion.

For mixed edits, `decision_event.typed_ranges` shows up to eight eligible spans as zero-based `[start, end)` offsets in Unicode code points, relative to the delivered body after the `Edit Dxx` header. The adapter checks all spans locally, including any counted in `more_typed_ranges`. The map keeps the source label without the offsets. [The branch test](../tests/branch_intent.py) follows a picked suggestion and a handwritten withdrawal through separate reports.

When you first enable tracking in an existing conversation, Main gets one opportunity to recover earlier constraints it can already quote exactly. The invitation survives a restart or a rejected input. It starts when Codex delivers the first ordinary input and expires on the next delivered input, at the end of the turn or when leaving the thread. Re-enabling an empty or cleared map cannot renew it.

For example, Main can send `{"decisions":[],"intents":[{"quote":"Score every participant equally.","nodes":[1],"source":"history"}]}`. The local adapter checks up to four pages of 32 recent turns in the same thread. It uses the newest completed match, then reads the original item by ID. A quote must occur inside a single plain user message. Tool output, summaries, commands, attachments and interrupted turns cannot supply evidence. The adapter chooses the source turn and returns no history pages to Main. The lookup runs only when Main proposes an earlier quote. If the host lacks the read APIs, the check exceeds two seconds or a quote fails verification, Main can retry the batch without that quote. The [late start test](../tests/late_start.py) checks original turn IDs, branch scope, restart, compaction and clear.

A write can include decisions and quotations in one transaction. Updates and retirement require the current intent ID and revision. Read all active quotes with `decisions=[]` and `after_intent_id=0`. Each page holds up to 12 complete quotations within 4 KiB. Continue from `next_after_intent_id` until absent. The model chooses scope and must recognize when a later instruction supersedes an older one. Exact text matching alone cannot check that judgment.

The local SQLite database stores the selected quotations, scope, source turn and revision. Changes to a rule retain its previous quote, scope and source locally for [prompt edits](#editing-a-previous-prompt). After compaction, scoped intent takes precedence over the legacy recent-message fallback. Original user messages are retained in native history as provided by Codex. A projected view is a working context, with no access-control boundary.

### When the rules exceed the context budget

Imagine a validation table and a test table with different metrics. Their combined report should carry both scoring rules even after you add a long list of project requirements. The selector takes one reference per scope each round, starting with the project, then the working cards, then their prerequisites in order of distance. It keeps the host's order within each scope. A shared reference appears once. This order allocates space and gives no rule authority over another.

The renderer adds whole quotations that fit. It counts UTF-8 bytes and reserves room for the host's XML delimiter escapes. When it skips an entry, it can still include a shorter one later. The graph preview uses the same calculation without fetching extra pages.

If any active quotes are missing, `omitted_intent_count` gives their count. If a withdrawal or its wording did not fit, the request sets `more_releases`. Either case supplies an `intent_cursor`. Pass it to `record_decision` with `decisions=[]` and no other fields. Follow each page's `intent_cursor` until absent, including pages with an empty `intents` list.

The original request keeps its starting cursor across tool calls. The last field of each result, `intent_page`, echoes the cursor it answers. Starting at the request, reuse a page only when its complete tool result is visible in this turn. Follow the continuation in that result. If a page is missing after compaction, request it again. A call in the transcript alone gives no evidence of delivery. Only the initial cursor and continuations returned for that list are valid.

Each page fits whole entries in 4 KiB, including JSON escaping, cursors and space for the Code Mode wrapper. Active quotes in `intents` come first, with numeric IDs, scopes and revisions for updates. Historical changes follow in `withdrawals`. The last active quotes and the first withdrawals can share a page. The counts `intent_total` and, when present, `withdrawal_total` cover the entries to read across all pages of this cursor.

The adapter holds the remaining references in memory. Moving the graph cursor leaves them alone. A new selection delivered to the turn, a map revision, a thread change or the end of the turn expires them. An edit's continuity data can have a separate cursor for the affected branches. The [budget test](../tests/context_budget.py) uses a real CLI and a scripted provider to check a join before and after compaction, retrieve every remaining quote and reject a cursor from a previous turn.

### Rules for a rewrite in chat

In the [two-report example](validation/README.md#which-report-gets-the-rule), Main changes the split at D01 while D02 owns the validation rule. The normal selection ends at D01. To check D02, Main reads the `review_id` returned by the rewrite with `decisions=[]`, even when the preview already lists every pending choice. If any rules apply, the result includes an `intent_cursor`.

Follow that cursor alone with `decisions=[]`. Each page carries the review ID. The list covers the project, the rewritten choice, the choices still pending in that review and their current prerequisites. A confirmed choice can still contribute a rule while a pending choice depends on it. The [file list](#finding-files-on-a-long-path) has a narrower scope.

Every page of a long review points to the same starting `intent_cursor`. The first list page can include `intent_batch` when the complete first page of rules fits. Treat it like the matching tool result, including its final `intent_page` marker. Continue from the cursor inside that batch if present. Later record pages need no further reads while those answers remain visible. Starting midway or recovering from compaction works from the same starting cursor.

```json
{"intents":[
  {"id":7,"revision":2,"quote":"Give each window equal weight.","nodes":[2],"other_node_count":1}
],"intent_total":1,"review_id":42,"intent_page":"<cursor from review 42>"}
```

Only matching owners appear in `nodes`. Here one more card shares the quote. To change D02 alone, include `nodes:[2]` with the rule's ID and revision. Distinct quotations keep their own IDs even if the visible text and nodes match. Project rules use `project:true`.

Read the review again after changing a choice or quote. The cursor covers only that review in the current turn. **Continue review** in the graph can also retrieve the current rules this way. For quotations awaiting a new scope, use [the detached quote lookup](#when-a-scope-retires).

A [new or revised rule](validation/README.md#changing-a-shared-rule-during-review) advances the revision of each pending choice that uses it. The same check runs on removal, restoration and transcript rewind. Project rules reach every open review. A rule scoped to a card reaches that card and its live dependents. The adapter compares each quote's text version on each card, so editing one branch of a shared quote preserves reads on the other branch. Choices explicitly settled in the same call keep their outcomes.

### Changing one branch of a shared rule

Suppose I01 says “Report participant-macro F1.” on both validation (D01) and test (D02). A combined report (D03) depends on both. The user then writes “For validation only, report window-level F1.” Main supplies the new quote and just the affected node.

```json
{"decisions":[],"intents":[{"id":1,"revision":1,"nodes":[1],"quote":"For validation only, report window-level F1."}]}
```

| Next selection | Effective metrics | Previous replies eligible for native recall |
| --- | --- | --- |
| D01 | Window-level F1 | The prior validation analysis is out of date. |
| D02 | Participant-macro F1 | The test analysis still applies. |
| D03 | Each metric with its own scope | The test analysis still applies. The comparison needs an update. |

The new metric gets its own ID and source turn. The original keeps its ID, source and wording on D02. Its write revision advances so a stale edit cannot overwrite it. The adapter tracks the original text revision separately to keep the version of the test path stable. The tool returns both references in `saved_intents`, with the remaining scope under `retained`. If that scope already has an identical quote, the adapter reuses its reference.

For a partial withdrawal, name the affected nodes directly assigned to the rule. Omitting `nodes` withdraws the entire rule. Main can withdraw one rule and record a new one in the same transaction when the user explicitly requests both changes. The [branch test](../tests/branch_intent.py) follows a shared rule through chat, a graph edit, compaction and restart.

### Changing a rule's scope

Suppose I04 says “For validation only, report window-level F1.” Selecting the joined report lets Main see that rule. It still applies only to validation. An update to I04 can cover its current nodes or a subset. Copying the same words into a new project rule also fails while a node still owns them.

To change the metric across the project, the user can write “Drop the validation-only scoring rule. Add window-level F1 as a secondary metric on every report.” Main can send both changes in one call.

```json
{
  "decisions": [],
  "intents": [
    {"id": 4, "revision": 1, "retire": true, "release_quote": "Drop the validation-only scoring rule."},
    {"project": true, "quote": "Add window-level F1 as a secondary metric on every report."}
  ]
}
```

The next validation request includes the withdrawal and the project rule. The test request receives the project rule alongside its own scoring instruction. If either write fails, the previous scopes stay in force.

When checking for a copy or a rule quoted as its own withdrawal, the adapter ignores outer whitespace, paired quotation marks and a final period (`.` or `。`). It preserves case, internal punctuation and the original wording for storage, display and evidence. Main still interprets the user's meaning and the scope of new instructions.

### Withdrawing a requirement

Suppose an early reply reports 341 excluded windows. Later the user sets a cutoff for both validation and audit. After the user drops the validation cutoff, the list of active validation rules looks just as it did before either instruction. Reusing the first count could give the wrong answer.

To withdraw a live rule, Main must quote the user's explicit withdrawal from this turn. For example, the user appends “Drop the five-second cutoff for validation only.” to a suggestion. Main can then submit the following change.

```json
{
  "decisions": [],
  "intents": [{
    "id": 1, "revision": 1, "nodes": [1], "retire": true,
    "release_quote": "Drop the five-second cutoff for validation only."
  }]
}
```

The adapter checks that `release_quote` is a continuous passage of up to 240 characters that the user wrote and sent this turn. Picking a suggestion supplies no quotation. A missing quote, a punctuation-only edit or a copy of the old rule fails the whole write. Main can retry the decision change with the rule intact.

Suppose the rule is “Drop incomplete rows.” The user asks “What does ‘Drop incomplete rows’ mean?” Quoting just “Drop” would remove the very rule under discussion. The adapter checks whether those words also occur outside the repeated rule in the user's own text. A full instruction such as “Stop following ‘Drop incomplete rows’” can include the old rule. In a mixed edit, the adapter uses the delivered sentence to locate repetitions and only the handwritten spans to verify the withdrawal.

Main still has to judge whether the words revoke the rule and which paths the user meant. If either is unclear, Main should keep the rule in force. A [detached quote](#when-a-scope-retires) has its own review procedure.

The [validation request](../tests/release_history.py) carries a separate historical record.

```json
{
  "released_intent": {
    "id": "I01",
    "nodes": ["D01"],
    "release_quote": "Drop the five-second cutoff for validation only."
  }
}
```

The newest applicable withdrawal appears in `released_intent`. Further withdrawals follow in `earlier_releases`, newest first. The selector groups shared notices by change and lists only owners in scope. A project withdrawal uses `project: true`. Active quotations get the available space first. If the wording would have to be cut short, only the ID and scope appear when they fit. A joined request can still carry I01 in `user_intent` for D03, the audit. A withdrawal grants no permissions.

When only I01 and D01 fit, the [next page](#when-the-rules-exceed-the-context-budget) can complete that notice with the exact `release_quote`. A notice already delivered in full stays off the page. If the user withdrew different parts of I01 in separate turns, each change keeps its own wording and owners. For a review, the cursor covers the edit, pending choices, explicit merge inputs and their prerequisites. A single-page list can show withdrawals beside the records. A longer list carries them once in the shared sequence of rules. Its cursor remains valid while the review and map are unchanged in this turn.

Reinstate the exact five-second rule for D01 and the earlier withdrawal disappears there. The same wording on a different node or at project scope has its own history. Dropping the rule again replaces the previous notice for that text and owner. A different withdrawn rule on D01 still appears. The adapter uses the previous wording locally for exact comparison and leaves it out of the withdrawal record sent to Main.

Each affected path version includes the last release at each of its prerequisites, including its own card. The audit keeps its original evidence. A native rewind that removes the withdrawal restores the earlier version, subject to the surviving source turns. Older databases that lack explicit release records retain their existing version history. The adapter never guesses a withdrawal from a missing quotation.

Native summaries and user messages remain in the transcript. Native composition excludes superseded, versioned replies from the selected path and from recall after compaction. Portable mode preserves the host's chat history. Both modes include the withdrawal in the graph context.

### When a scope retires

Suppose D04 specifies a report format and depends on D02, the scoring rule. Retiring D04 can leave “Score every participant equally” without a scope. A quote attached to another live card stays there. If its last card retires, the quote leaves ordinary projections and appears in `intent_review` for that edit. The receipt survives an interrupted turn. It carries historical evidence only.

The selector walks the original dependency paths in each direction separately. It stops at the first live card on each path. This excludes siblings, links, work origins and newly added edges. Choices awaiting correction or review are ineligible until resolved. If the same card is edited again, its latest review can still resolve earlier quotes using each original dependency path.

A report can join an open review after the original edit. For a report missing from the original list, the adapter uses its inputs when the withdrawal brought it into the review. It records the range of events for that batch. Later changes to the graph cannot add new candidates. Main can use `decisions=[]`, the active `review_id` and `after_intent_id=0` to read a page and refresh the candidates.

The [candidate comparison test](../tests/compare_candidates.py) starts with 54 possible homes for “Give each participant one vote.” After a restart, the user opens the review from D55. Its new wording describes the participant score. On **Continue review**, `decision_continuity.opened_from` carries that card's ID, revision and current text if it still qualifies. This identifies the viewing position. The rule stays pending.

To compare the choices for I01, Main can call `record_decision` with the active review ID and the quote ID.

```json
{"decisions":[],"review_id":72,"candidate_page":{"intent_id":1}}
```

Each page contains up to 12 current choices within 4 KiB. Their `relation` describes the original path from the retired scope to each `prerequisite` or `dependent`. A feedback loop or several lost inputs can put a card in `both` directions.

| To read | Send with `decisions=[]` and the active `review_id` |
| --- | --- |
| More choices for this quote | Copy `next_candidate_page` into `candidate_page`. A preview with over 32 candidate IDs also supplies this continuation. |
| More quotes | Copy `next_after_intent_id` into `after_intent_id`. |

After a graph change or restart, start the comparison again with just the quote ID in `candidate_page`. When Main moves a rule, the adapter rechecks eligibility and the revisions of the targets Main inspected in this review. If another session edited one of those targets, Main must read its current wording before retrying. Changes to other branches leave the move available.

To preserve the quote on D02, Main sends `{"decisions":[],"intents":[{"id":1,"revision":1,"nodes":[2]}]}`. The host verifies the receipt against the active edit or review, checks the candidates, keeps the original source turn and increments the quote's revision. A decision and quote can change in the same transaction. Main can explicitly retire an obsolete quote or leave it unresolved for a later review. See the [end-to-end example](../tests/reconnect.py).

Main can also return to ordinary work first. A working path with eligible neighbors gets a `recoverable_count` and a `recovery_cursor`. The quote stays out of `user_intent`. In the [report example](../tests/recover_rule.py), the user confirms D03 after its metric retires. D03 can now carry the weighting rule.

1. Main calls `record_decision` with `{"decisions":[],"recovery_cursor":"…"}`. Each page contains up to 12 historical quotes in 4 KiB. A quote with more than 32 eligible neighbors continues on another page. Each entry includes `previous_quote`, its ID, revision and candidate IDs on the selected paths.
2. If the rule still applies to D03, Main sends `{"decisions":[],"restore_cursor":"…","intents":[{"id":1,"revision":1,"nodes":[3]}]}`. The cursor comes from the page listing D03. A portable work lookup also requires its current `work_cursor` on the write.
3. The adapter verifies the current work, map and page, then moves the exact quote. The next selection includes it on D03. A changed map requires a fresh read. Changes to the wording, withdrawal and moves outside the selection stay in the full review.

### Recovering a rule on separate paths

In the [two-report example](../tests/shared_recovery.py), the validation metric D02 and test metric D06 carry the same instruction. Once both retire, the last retirement opens a single review. Each metric contributes its own original prerequisites and dependents. In a full comparison, `replaces` lists the retired IDs each candidate can cover. A shared prerequisite can cover both. A hidden or unverifiable review supplies no candidates.

On the validation path, a local read returns the original quote and only the selected candidates. Placing the quote on D01 returns a new reference with `pending: true`. The outstanding reference keeps its ID, advances its revision and follows the last retirement among its remaining paths. Both references retain the original user message as evidence. If the remaining review cannot be reached, the write rolls back.

If the exact quote already covers the destination, the adapter reuses that reference and its evidence. Rewinding a placement restores the former scope and removes only references created by that placement.

### Resolving different outcomes in one review

Suppose the validation report D01 still needs participant weighting and the test report now gives per-window counts. The original metrics were D02 and D06. In the full review, Main can inspect either metric by pairing its former ID with the quote ID.

```json
{"decisions":[],"review_id":72,"candidate_page":{"intent_id":1,"former_id":6}}
```

`former.previous_decision` gives the wording before the change. The page lists only D06's eligible neighbors, even when another path has many more choices. An empty list still lets Main check the old decision. Each continuation belongs to that quote and path. A candidate's `replaces` field lists all the former nodes a move would cover.

| Intended outcome | Item in `intents` |
| --- | --- |
| Drop test, leave validation pending | `{"id":1,"revision":1,"retire":true,"nodes":[6]}` |
| Restore validation, leave test pending | `{"id":1,"revision":1,"nodes":[1]}` |
| Restore validation and drop test together | `{"id":1,"revision":1,"nodes":[1],"retire_nodes":[6]}` |

Each row starts at revision 1. A release names former nodes. A move names live candidates. Omitting `nodes` with `retire:true` releases the whole quote. The adapter rejects a move that also releases a path its destination would cover. It checks the source records, the live review, the quote revision and inspected destinations before committing the change.

If a release leaves work pending, `review_from` identifies the decision hosting the remaining review. For a combined move and release, `retained` carries that information. A local `restore_cursor` only supports placement. See the [terminal walkthrough](../tests/resolve_paths.py) and [three-path cases](../tests/intent_resolution.py).

### Trials and merges

The [trial adapter](../plugin/trials.py) saves the selected roots and decision versions when you draft an alternative. At first launch it takes the prerequisite closure of those roots in the saved map. The trial receives current project quotations and the intersection of each live quotation's scope with that closure. Each keeps its source turn and revision. Clearing the original map prevents an older proposal from importing constraints from the new map.

Each selected discussion can have answer sources outside that closure. At launch the adapter checks the saved answer against the original project's current paths and the saved decisions under current rules. It translates matching versions into the trial's narrower scope. A mismatch keeps the answer unavailable even if dropping an outside rule would make its old version match again. The proposed alternative and subsequent trial edits can invalidate answers independently.

Merge preview compares constraints on each side with the inherited IDs, revisions and scopes. It also checks which answers on the original paths would be outdated under the proposed changes. Applying the merge rechecks these results before staging files. Trial-only quotations and discussions stay in the trial.

The review receipt stores the original card IDs, including notes and discussions. The adapter resolves those paths in the original thread on delivery or retry. After review, ordinary prompts use the saved working selection. See the [trial tests](../tests/alternatives.py) and the [CLI merge scenario](../tests/trial_context.py).

Run the merge scenario again with `--rewind` to compare two histories. Both end with the same active requirements. An explicit withdrawal leaves the earlier scoring answer out of the merge. Editing the transcript to remove both the requirement and its withdrawal restores that answer. In both runs, the separate answer about participant groups remains out of date.

## Following new work

### Six turns without touching the graph

In the [interactive replay](https://1ring2rta.github.io/codex-decision-tree/#requests), the first four prompts concern a web export. The fifth asks for an independent log viewer. The request that carries this new prompt still includes all four export replies. Recording the viewer as D03 changes the very next request, before Codex answers.

| Request | Graph selection | Earlier replies in native mode | Earlier replies in portable mode |
| --- | --- | --- | --- |
| Turn 1, after recording the export | D01 and the file order rule | None yet | None yet |
| Turn 5, when the topic changes | D02, D01 and the file order rule | 1–4 | 1–4 |
| Turn 5, after recording the viewer | D03 | None | 1–4 |
| Turn 6, asking about viewer defaults | D03 | 5 | 1–5 |

Each request still includes every user prompt so far. The file order rule drops out of the selected graph context on D03. The original message containing that rule remains in the conversation.

Codex compares `additionalContext` entries by key. The adapter keeps the recording rules in one stable entry. The [first map](../tests/late_start.py), a [graph edit or review](../tests/selected_paths.py) and a [heading resubmitted from chat](../tests/branch_intent.py) each get separate guidance. Removing the invitation after the first input no longer adds a second copy of the rules to later requests.

A [native goal](../tests/goal_start.py) can start before the first chat or continue after compaction removes the chat rules. When the user starts or resumes a goal with tracking enabled, the adapter sends a short developer note through `thread/inject_items`. It applies only to automatic turns missing the usual instructions. `alwaysInThread` keeps the note across compaction and excludes spawned agents. The adapter records a local receipt after confirmation so later starts skip this step. The note contains no objective, selection or user text. If the server cannot confirm it, the original goal request still goes through.

The guidance applies only to the matching input. A graph action carries its targets, read-only choices and any eligible text ranges in its own untrusted `decision_event`. Old instructions can remain in the transcript, including duplicates saved by an earlier version. Resending a heading from chat supplies no new event.

The [test](../tests/plain_chat.py) uses a local scripted provider and a temporary project. It counts the first request of each turn and any follow-up after a decision write, excluding title generation. Three scripted writes produce nine requests instead of six in this example. Use `--quiet-map` with either graph configuration to leave every choice unrecorded. This control retains all five replies and takes six requests.

Run from the checkout on Linux with tmux and the [test dependencies](guide.md#tests). Choose the launcher command matching your installation.

```sh
python3 tests/plain_chat.py /absolute/path/to/official/bin/codex --stock
python3 tests/plain_chat.py bin/codex-decision-tree --portable
python3 tests/plain_chat.py bin/codex-decision-tree  # matching private server installed
```

### Returning to a task in the same chat

Append `--round-trip` to any command above to continue the conversation. Turn 7 asks for a way to dismiss the export preview. Turn 9 asks for search in the log viewer. The scripted agent records the relevant dependency each time. Nobody opens the graph.

| Request | Selected decisions | Earlier replies in native mode | Earlier replies in portable mode |
| --- | --- | --- | --- |
| Turn 7, before the write | D03 | 5–6 | 1–6 |
| Turn 7, after recording dismissal | D04, D02, D01 | 1–4 | 1–6 |
| Turn 9, before the write | D04, D02, D01 | 1–4, 7–8 | 1–8 |
| Turn 9, after recording search | D05, D03 | 5–6 | 1–8 |

The viewer answer on turn 5 belongs to D03. Its first request saw the preview on D02, so the native adapter keeps the version of D02 for a freshness check. Returning to D02 leaves the viewer answer out. After compaction, D03 alone can recover the answer while both versions are current. Changing the file order rule on D01 changes the inputs to D02 and also invalidates that answer.

This applies to new replies when an ordinary turn starts from one decision and the next request moves to an independent branch. Explicit dependencies, joint selections, edits and previously saved replies keep their existing attribution. The [file test](../tests/branch_input.py) also checks the reply after a restart and compaction.

### When the working position advances

`follow_work(parents, work, created)` computes the new tips from live decisions created on the current path. The host uses them to prepare the next request during ordinary work. At the end of a successful turn it checks the saved position again, then commits the new tips alongside any reply attribution. Temporary questions, edits and reviews never advance it.

The [overlap test](../tests/branch_input.py) starts at D03 after compaction. Main records D05 with D01 as a prerequisite. D03 supplied the starting point.

| When | Working position | Main input | Paths in that input |
| --- | --- | --- | --- |
| User asks for the check | D03 | D03 | `cohort.md` |
| Main records D05 | D03 | D05, D01 | `settings.py` |
| Main applies a patch | D03 | D05, D01 | `settings.py` |
| Next turn after success | D05 | D05, D01 | `overlap.py`, `settings.py` |

Native mode selects the new paths on the next model request. In portable mode a successful write with a confirmed working selection returns an updated `decision_context` when a branch opens. Earlier packets can remain in the transcript. The latest one takes precedence. A portable goal’s `work_cursor` still checks the saved position. Both modes use the usual budgets and page cursors.

For the rest of a joint request the host passes `keep_unrelated=True` so that every explicitly selected input stays available. A reply can use material seen before the branch appeared. Its history entry keeps the original sources too. After compaction, D05 alone can recover the patch path but cannot retrieve an excerpt shared with D03.

The function finds terminal groups among the new decisions by walking their explicit prerequisites. It keeps parallel tips in creation order and treats a cycle as one group. If new paths include some working decisions as prerequisites, the other parallel working decisions stay selected. If none do, the new tips replace the original working decisions. Selected notes and discussion cards remain attached. A work origin identifies where a new decision came from and adds no prerequisite of its own.

On a fresh graph, the first ordinary prompt can create a selection within the turn. Native mode supplies it on the next model request. Portable mode includes it in the write receipt. If an input changes before the next write, Main must reassess that write against the new input. The [first-turn test](../tests/input_change.py) returns a score while Main is about to report it missing.

The selection stays provisional until the turn succeeds. An interrupted turn leaves its saved decisions on the map without moving the working position. **Use full conversation** stores an explicit empty selection and prevents this initial step, including after resume.

## Graph preview

The [Context panel](../plugin/preview.py) passes the cursor and explicitly selected cards to the same `Composer.plan` used for native requests. It shows the ordered decisions that fit the host budget, including review and ID-only markers. The workspace compares a preview with the latest active branch, or the saved position between turns. `/decision`, arrow movements and **Esc** leave the working position, active turn and cached request intact. The next ordinary instruction commits the preview, even if the user recalled that instruction from input history.

The [input adapter](../plugin/inputs.py) snapshots the selection at `turn/start` or `turn/steer`. It matches the response ID, turn and a short-lived digest of each text part to the thread's completed user message. Only then can the selection change the running turn. A rejected request or an undelivered steer leaves the saved position alone. The host discards unmatched receipts at turn completion or disconnect.

When a steer changes paths, earlier decisions keep their original source cards. The next request builds a fresh context. Only decisions created on the new path can advance that selection. A later explicit **Work from here** still takes precedence for future inputs. The [terminal test](../tests/steer.py) checks both submitted steers and editable queued drafts against requests received by the provider.

The active selection reuses the last request plan while the turn, window, graph and material still match. Moving to another card plans a local preview against the same window. Reading a page stages the new excerpts. The counts change when the next request includes them.

The native adapter sets the optional protocol 1 field `assistant_turns_complete` when fewer than 4,096 assistant slots cover every eligible earlier message. **Replies** counts only indexed turns with known ownership in those slots. Repeated messages from one turn count once. Protected slots, unclassified history and the current turn stay outside the counts. The selector sends only matching omissions and still searches the index for excerpts to recall. The host checks for surviving copies before inserting those excerpts.

Older adapters, a full 4,096-slot suffix and interleaved turns can leave coverage uncertain. **Index ≈** then shows the size of the local index and estimated changes. The selector checks the full index for omissions in this case. The preview uses the last known window size or the host default and needs a known compaction epoch to plan recall. Portable mode keeps the full native history.

The canvas places each decision one column beyond its deepest dependency or recorded work origin. A feedback loop occupies a single column. Moving the cursor highlights existing routes. Zoom and hover affect only the display. The selector receives only dependency edges. Work origins, related links, pending suggestions and screen positions have no effect on selection, version matching or review.

## Adapting to a host

[Composer](../plugin/compose.py) owns the working position, turn boundaries, index cache, SQLite reads, excerpt limits and byte budget. The [bridge](../plugin/bridge.py) and [native adapter](../native/decisions.rs) own transport and message representation. They keep the existing protocol.

| Host capability | Application of the plan |
| --- | --- |
| Can supply extra context on user input | Render selected decisions and explicitly selected material as untrusted data. Keep the complete host history. |
| Can also inspect the final model request | Recheck role, identity, current turn, retention and summary status before omitting anything. Check which prior replies are already present before recall. |
| Cannot identify a safe insertion point or validate the response | Keep the host input unchanged. |

A new model or a smaller window changes the rendering budget. A goal continuation supplies another request. Compaction changes which excerpts are recoverable. None requires a command parser in the selector. Full projection still requires a compatible host adapter. The portable path cannot filter historical messages or intercept automatic continuations.

Run `python3 -IS tests/selector.py` for the isolated policy tests and `python3 tests/preview.py` for the graph and request comparisons. The native integration test `python3 tests/terminal.py bin/codex --compose` exercises the actual model input with a localhost provider.
