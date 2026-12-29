# Send one branch to another agent

The report is on hold. Can a second agent still check the score?

Run this in the checkout with Bash and Python 3.11+. A JSON plan works offline before you install Codex. Each invocation reads the current plan in a fresh process.

```sh
tree=bin/codex-decision-tree
plan=docs/validation/handoff.json
"$tree" --handoff "$plan"
```

The launcher uses `/usr/bin/env -S` to start Bash in POSIX mode. Local handoffs inherit exported variables and skip `BASH_ENV`. On a system without `env -S`, run `bash --posix "$tree" --handoff "$plan"`.

The [example plan](validation/handoff.json) uses the [recorded activity predictions](validation/) and an illustrative publication hold. The output has two parts. Keep the routing information local.

| Work | Inputs | Result |
| --- | --- | --- |
| `score` | Predictions and split | Ready |
| `inspect` | Predictions, split and activity labels | Ready |
| `publish` | Both checks and approval | Paused at `approval` |

### Send the score calculation

```sh
packet=$(mktemp)
"$tree" --handoff "$plan" --for score > "$packet"
cat "$packet"
```

Only three nodes travel together. The agent gets the recorded predictions as its one input, `reports/scores` as the destination and a request for equal weight per participant. It receives neither the publication hold nor the other agent’s assignment. A link from `score` to `publish` serves navigation only.

Pass the packet to the worker with the project root and the task’s existing permissions. Treat the contents as data. Inspect it for private details before sharing. The command starts no agent, opens no declared inputs and makes no access-control changes. Use a fresh file and check the exit code before sending it.

To see what the worker would calculate, run this from the checkout. It accepts only the bundled predictions file.

```sh
python3 -I - "$packet" <<'PY'
import csv, hashlib, json, statistics, sys
from collections import defaultdict
from pathlib import Path

packet = json.loads(Path(sys.argv[1]).read_text())
assert packet["work"] == ["score"]
source, = packet["access"]["recording"]["allowed_read"]
path = Path("docs/validation/predictions.csv")
assert source["path"] == str(path)
assert hashlib.sha256(path.read_bytes()).hexdigest() == source["sha256"]
people = defaultdict(list)
with path.open() as stream:
    for row in csv.DictReader(stream):
        people[row["participant"]].append(row["actual"] == row["person_prediction"])
print(f"{len(people)} participants, {statistics.mean(map(statistics.mean, people.values())):.2%}")
PY
```

The output is **21 participants, 93.79%**. Each participant has one vote. Giving each window one vote instead yields 93.85% on the same predictions.

### Check the result when it comes back

```sh
"$tree" --handoff "$plan" --check "$packet"
```

The original plan returns `current`. Try changing the scoring rule in memory.

```sh
sed 's/Give every participant the same weight. Report mean accuracy across participants./Give each window one vote./' "$plan" |
  "$tree" --handoff - --check "$packet"
```

This returns `changed`, identifies `score` and exits with status 1. Edits to `inspect` and a new navigation link leave this score current. A new hold on `split` blocks the score. A removed assignment is `unavailable`. By default the check compares declarations only.

### Bring the score back

Check the selected file against its recorded digest. Once you have reviewed the calculation, pass one line of your own choosing to `--attach`.

```sh
"$tree" --handoff "$plan" --check "$packet" --verify-inputs
accepted=$(mktemp)
printf '%s\n' 'Mean accuracy across 21 held-out participants was 93.79%.' |
  "$tree" --handoff "$plan" --attach "$packet" --verify-inputs > "$accepted"
"$tree" --handoff "$accepted" --for score
"$tree" --handoff "$accepted" --for inspect
```

Only `score` contains `agent_results`. A standalone plan stays intact. The updated plan on stdout includes private branches, so keep it local and use `--for` to export individual assignments. Always check the exit status before using redirected output.

Try adding a task to explain the score. Its packet carries the number without granting the scoring agent's output directory. Publication stays on hold.

```sh
python3 -I - "$accepted" <<'PY' | "$tree" --handoff - --for explain
import json, pathlib, sys
plan = json.loads(pathlib.Path(sys.argv[1]).read_text())
plan["nodes"]["explain"] = {"text": "Explain the mean.", "depends_on": ["score"]}
plan["work"].append("explain")
print(json.dumps(plan))
PY
```

Change the split or the weighting in the updated plan and the old score disappears from the selection. The saved summary remains in the local plan. A standalone assignment carries `result_status: "inputs_changed"` and an opaque `result_version`. This lets the check distinguish two superseded answers even if the scoring rule returns to an earlier setting. Results never create decision cards, change user constraints, approve a release or start an agent.

### Recheck an accepted result

Keep the exact packet you sent, including its line endings. A worker has already returned the score, so the original task now has a result. `--check` sees a changed assignment. To find out whether the underlying predictions still match, run this from the project root.

```sh
"$tree" --handoff "$accepted" --recheck "$packet"
```

This reads only the inputs selected by the current plan. The example returns `current`. Replace the predictions and it returns `mismatch` with the path that changed. In both cases the graph stays intact.

If the graph already invalidated the result, the check stops before opening files. For the original packet, `unavailable` with reason `inputs_changed` can include the [changed inputs](#open-the-changed-inputs). The comparison excludes the report's own acceptance. A withdrawn report returns reason `withdrawn`. If another assignment has replaced it, the reason is `different_assignment`. Neither case discloses the replacement. If the assignment changes during a file check, `changed_during_check` discards the comparison.

Add `--withdraw-changed` to withdraw that version on a confirmed mismatch. For a saved thread, use the local JSON plan containing the thread ID and the file declarations. The short `THREAD/D02` address carries no file permissions.

If you pin the whole ZIP, replacing it matters even when the selected rows stay the same. To isolate a table, pin its member digest alone. A missing file, an unreadable archive or a missing selected member leaves the result in place. An incomplete check takes precedence over a mismatch on another input.

| Receipt | Effect |
| --- | --- |
| `current` | All selected inputs match. |
| `mismatch` | A pinned file or selected ZIP member changed. The read-only check leaves the result in place. |
| `withdrawn` | A confirmed mismatch triggered withdrawal. A saved thread lists up to eight newly opened review IDs in `opened_reviews`. |
| `unverified` | The scope is empty, a digest is missing, or a read was incomplete, ambiguous or unstable. Keep the result and investigate. |
| `changed`, `blocked` or `unavailable` | The receipt, permissions, work or active result no longer matches. Check the current assignment first. |

Only `current` and `withdrawn` exit 0. Other receipts exit 1. Invalid requests and reads that cannot get a consistent selection exit 2. If a standalone result is withdrawn, the receipt includes the updated project under `plan`. Keep this local and use that object for later commands. The input JSON file stays intact.

For a [saved chart](#when-a-saved-choice-uses-a-result), a withdrawal applies to the original score and the choices that cite it. A worker who finishes during a check can still submit a replacement. The old receipt cannot withdraw that newer version. [Follow the terminal test](../tests/recheck_result.py) through a missing file, a changed score and repair.

### Check a report and its source

D02 computes a mean from `metric.csv`. D03 receives that result and reads a separate `target.txt` to interpret it. Suppose someone replaces the CSV after both answers come back.

| Original packet given to `--recheck` | File checked | Receipt |
| --- | --- | --- |
| D03 | `target.txt` | `current` with D02 and its original packet digest in `supplied_results` |
| D02 | `metric.csv` | `mismatch` |

Each entry in `supplied_results` contains just `node` and `packet_sha256`. The summary must have been in the outgoing assignment and still match when the check runs. The list excludes the worker's own earlier result. It can also appear if the assignment has no selected files and the check returns `unverified`.

Use the digest to find the exact original packet for a separate check. The list records what the worker received. It makes no claim about which results the worker used. Each check reads only its own selected files and named archive members. The [two-worker test](../tests/indirect_result.py) follows this chart through compaction, resume, withdrawal and a return to ordinary chat.

### Withdraw the score

Suppose a second worker still has the original assignment. Withdraw the score and check that first assignment again.

```sh
current=$(mktemp)
withdrawn=$(mktemp)
"$tree" --handoff "$accepted" --for score > "$current"
"$tree" --handoff "$accepted" --detach "$current" > "$withdrawn"
"$tree" --handoff "$withdrawn" --check "$packet"
```

The check returns `changed` and exits with status 1. A late answer based on that packet cannot put the old number back. The labels task still has the same inputs. Use the latest plan for subsequent commands. Each standalone file is a snapshot, so checking against an earlier file answers a question about that earlier state.

```sh
fresh=$(mktemp)
"$tree" --handoff "$withdrawn" --for score > "$fresh"
"$tree" --handoff "$withdrawn" --check "$fresh"
```

The new assignment is `current`. It carries `result_status: "withdrawn"` without the old score. Pass this packet to the next worker. After review, use `--attach "$fresh"` with the withdrawn plan.

### While a worker is running

Suppose you start `--attach` and wait for a worker to send a line on stdin. If you pause scoring in the plan file before the line arrives, the command refuses the result. If you pause only the independent labels task, the score can still come back. The returned standalone plan keeps that pause.

With a regular plan file, the command checks the assignment after receiving the packet and summary, then again after any file checks. An edit during a saved-thread write rolls back the result and its pending reviews together. The command retries against the updated plan. If edits continue, run `--check` again. The command cannot lock an external plan against changes after its last comparison.

A plan read from stdin or a pipe is a single snapshot. For `--recheck`, pass a regular plan file or `-` for stdin. Use stdin for only one of the plan, packet and summary.

### Check the actual files

Run `--verify-inputs` only with a trusted current plan, from the corresponding project root. It works with `--check` and `--attach`. The command first requires a current assignment, then opens the distinct `allowed_read` files on that path. It ignores citations, old patch locations, output directories and paths supplied only by the returning packet.

* Pin each regular file with `sha256`. For a ZIP, supply the archive digest, an individual digest for every selected member, or both. A whole-file check streams all archive bytes. The member check decompresses only the exact names listed. With member digests alone, unrelated members can change.
* `checked_by` shows which digest covered each member. The check supports stored and deflated ZIP entries. Encrypted entries, duplicate names for a selected member, symlinks, changed contents, missing digests and empty read scopes cannot pass.
* Once the last input has been read, the command checks each file's identity again without hashing its contents twice. If a file was replaced while another was being read, the check returns `unverified`. Retry with the current files.
* Verification describes the bytes observed during the check. It cannot freeze files or establish that the worker used them correctly. Inspect the answer before accepting it. Ordinary model requests never re-open these inputs.

### Use a saved thread

Run from the project directory so historical file hints match the working directory. Substitute your thread UUID and card IDs.

```sh
"$tree" --handoff "$thread/D04+C02"
"$tree" --handoff "$thread/D04+C02" --for C02 > "$packet"
"$tree" --handoff "$thread/D04+C02" --check "$packet"
```

The graph must be enabled under the current `CODEX_HOME`. The command reads the thread’s local board, leaves the working position alone and exits without launching Codex. It follows the same decision and quotation selector used by Main. A pending edit or review holds dependent paths. A note brings its ancestors. A discussion with sources outside the selection gets a status in place of its contents. Joint patch hints require all their sources.

Saved decisions can include [wording labels](context-selector.md#decision-wording). Accepting wording locally leaves an existing assignment valid. A worker can still return its original packet after a launcher upgrade adds labels. Changes to the decision text or its applicable instructions still require a fresh check.

Suppose someone [moves the reference ahead of the metric](../tests/return_order.py) while a worker draws a chart. Main and new workers see the reference first. The original assignment still passes `--check`. The check rebuilds it from the live graph in the order the worker saw. Removing the reference, changing a score or moving the output directory still requires a fresh check. Standalone JSON plans keep their declared order.

To save a result for Main, send a **decision** assignment. A note or discussion can contain narrower material, so a `C` assignment cannot publish a result to its parent. Use the following example only on a thread where D04 actually represents the calculation.

```sh
sent=$(mktemp)
"$tree" --handoff "$thread/D04" --for D04 > "$sent"
# After the work, put the reviewed line in a local file.
"$tree" --handoff "$thread/D04" --attach "$sent" --result reviewed.txt
```

`--attach` rechecks the assignment under the board write lock and stores one UTF-8 line of up to 600 characters. The exact packet's SHA-256 travels with the text. Main sees it in **Context** on that decision and on dependent paths in this working directory. A return to a disabled thread fails. A change to the original task or a competing result requires a fresh assignment.

If the same evidence yields the same answer again, the saved thread returns `retained_packet_sha256`. Keep the original packet for future checks. Accepting an identical score from a different input gives it a new version.

To replace the line, take a new packet and use `--attach` again. To withdraw it, use a current packet with `--detach`. Both operations retain local history. An old packet predating the attachment will now report `changed`.

```sh
current=$(mktemp)
"$tree" --handoff "$thread/D04" --for D04 > "$current"
"$tree" --handoff "$thread/D04" --detach "$current"
```

Changing a prerequisite, user rule or earlier result can make a later summary inapplicable. The [request selector](context-selector.md#returned-results) also updates which earlier replies a native request can use. The portable mode keeps the official conversation history.

If you withdraw a score while Main is preparing a decision that depends on it, the [write check](context-selector.md#if-an-input-changes-while-main-is-working) rejects the whole batch. Main can reconsider it with the updated inputs. The label audit can keep moving on its own branch.

### Which report to update first

Open [the five-decision example](validation/route.html) from a local checkout. Pick any outdated report to compare different orders. Under **Try the CLI**, save `plan.json` to the project root and copy the commands. The example uses invented reports. It runs offline with Bash and Python 3.11+.

In the example, D02 measures accuracy, D03 compares it with a baseline and D04 draws the chart. Changing the validation split makes all three reports stale. D05 checks label spelling and can continue independently.

To do the same on a saved thread, keep the chart and label audit selected. Inspect the plan and look for `"refresh_first": ["D02"]`. Use the IDs in **your** plan.

```sh
plan="$thread/D04+D05"
"$tree" --handoff "$plan"
score=$(mktemp)
"$tree" --handoff "$plan" --refresh D02 > "$score"
```

Send only `"$score"`. The worker gets the inputs for D02 and its own declared output directories. After reviewing the calculation, save one line in `reviewed.txt` and use the same plan and report ID to take it back.

```sh
"$tree" --handoff "$plan" --refresh D02 --check "$score"
"$tree" --handoff "$plan" --refresh D02 --attach "$score" --result reviewed.txt
"$tree" --handoff "$plan"
```

The plan now offers D03. After that return, check again for D04. Independent reports can appear together. A feedback loop offers one starting point at a time. Listing the plan starts no workers and reads no assignment files.

- `--for` still requires a listed endpoint. `--refresh` accepts one ID from the current `refresh_first` list. Both produce a single worker packet. Keep the original bytes for [a later file check](#recheck-an-accepted-result) with `--refresh D02 --recheck "$score"`.
- A saved decision awaiting review can point back to a stale report it cited. Updating that report leaves the review open. The new evidence requires an explicit decision. Pauses, waits and withdrawals stay in effect.
- If the path disappears or the report loses its place in the list, issue a fresh assignment from the current plan. Add `--verify-inputs` to `--check` or `--attach` to check declared files as well.
- For a standalone plan, use its filename in place of `"$thread/D04+D05"`. Save each successful `--attach` output to a **different** file and use that file for the next step. This preserves the original work list, holds and unrelated results.

### Open the changed inputs

In [this example](../tests/return_changes.py), D05 is a chart and D06 is a label audit. After Main accepts the chart, the target on D03 changes from 90% to 94%. Continue at D05. **Context** shows **Result D05 · changed at D03** and Main gets the new target. D04 and D05 also have new path versions because they depend on D03.

You can do this without the original packet. Keep the packet if you want to compare the assignment or check files later. With the exact packet, `--recheck` points back to D03.

Now issue a new assignment and change a rounding rule on D02 and D04. The score on D02 needs to be calculated again. In a terminal, the check prints a shortcut below the JSON. Here `$thread` stands for the saved thread ID.

```text
D05 · User rules D02, D04 · Reports D02 · Preview current inputs
  bin/codex-decision-tree --at $thread/D02+D04
```

Opening the address previews both cards. D05 and D06 remain the working points until you send an ordinary message. The audit can continue independently.

For scripts, look for `preview_at` in the JSON when `--check` or `--recheck` exits with status 1. Each entry in `changes` names a field. Where possible, `owners` lists the cards in the current selection. On reports, `added` and `unavailable` distinguish arrivals and losses from replacements. `path_versions` comes last. IDs outside the selection contribute only to a count.

The preview opens the assigned card if a rule applies to the whole project, more than eight inputs changed or the check cannot identify a source. Standalone plans and mismatched threads or workspaces have no preview address. A preview never accepts a result.

### When a saved choice uses a result

Suppose D02 holds the measured score and D03 interprets it. Main receives the score in `agent_results` and saves two choices for the report. This is the tool call Main makes. You can stay in chat.

```json
{
  "decisions": [
    {
      "decision": "Center the chart at 93.79%.",
      "reason": "Show small differences around the measured average.",
      "impact": "The axis depends on this measurement.",
      "depends_on": [3],
      "uses_results": [2]
    },
    {
      "decision": "Use vector graphics for charts",
      "reason": "Readers will enlarge the figures.",
      "impact": "Labels stay sharp at print size.",
      "depends_on": [3]
    }
  ]
}
```

| After you withdraw the score | Next request |
| --- | --- |
| D05 · Chart axis | Pending review. Main can inspect the earlier wording with `review_cursor`. |
| D06 · Vector format | Still current at its original revision. |
| A caption that depends on D05 | Pending in the same review. |
| An audit linked to D05 | Unchanged. |

Open **Review changes** on D05 and choose **Continue review**. Main can revise the axis under D05, keep it if it stands independently, or retire it. A fresh score alone never settles the review. If Main relies on a replacement measurement, it cites that version in a full decision update.

Resume the same thread in another working directory and the axis reads **Unavailable here** in Context. The other directory can have its own D02 score. D06 still applies. Return to the original directory and the axis comes back at the same revision if its score is still valid. Changing directories alone never opens a review.

For a saved thread, `blocked[].by` lists the decisions that need a report from elsewhere and any joins you can repair here. A hundred later cards that inherit the same hold add no copies of that reason. Explicit pauses, waits for evidence and separate pending reviews still appear. [Follow one long path](../tests/workspace_blockers.py) and check that the independent worker gets the same packet as when selected alone.

This works in saved threads in both modes. It depends on Main citing the results it actually used. Choices without citations, including those written by older clients, keep their existing behavior. The graph never infers a citation from matching numbers. These checks govern graph selection. Historic tool messages and the portable chat history remain in the thread. [Follow the terminal test](../tests/cited_result.py) across directories, withdrawal, compaction, restart and repair.

For additional holds or access details use a JSON file with `thread`, `work` and the optional fields below. Replace `nodes` with `thread` when using a saved graph.

### Plan fields

| Field | Meaning |
| --- | --- |
| `work` | One to eight distinct endpoints. Only listed endpoints qualify for `--for`. |
| `nodes` | Each entry has `text`, optional `kind`, `depends_on`, `links`, `source` and `files`. Only `depends_on` carries context. Cycles stay together. |
| `workspace` | Optional stable project ID. Resolve relative paths at the corresponding project root. A saved thread defaults to a local working-directory digest. |
| `holds` | Map node IDs to a `status` of `paused`, `waiting` or `needs_review`, with `reason` and `source`. Refresh the plan when external conditions change. |
| `access` | Map a selected node to `citation_only`, `allowed_read` and/or `write_under`. All are optional lists. Output directories travel only with explicitly assigned endpoints. |
| `results` | Generated by `--attach` in a standalone plan. Each entry records the reviewed summary, packet digest and the inputs used for selection. Keep the original packet for provenance. |
| `withdrawn_results` | Generated by `--detach` in a standalone plan. Each entry identifies the packet used to withdraw that node's result. Only dependent paths receive the entry. A new attachment replaces it. |

Use `source`, `files`, `past_patches` and `citation_only` for location hints. Only `allowed_read` describes intended inputs. A file entry needs `path`. It can carry a lowercase SHA-256 digest and named `fields` with short column descriptions. For a container, restrict reading to exact members.

```json
{
  "path": "data/folds.zip",
  "allowed_read_members": ["tables/validation.csv"],
  "fields": {"accuracy": "Percent correct in one fold"}
}
```

An archive digest covers the entire file. Only the listed members may be opened under this declaration. An optional `member_sha256` map can pin individual listed members. A citation mentioning the same archive adds no members. Conflicting declarations for a single path fail together. Export one endpoint at a time to keep separate assignments separate.

The full report can include private hold details and several ready branches. `--for` prints only the requested ready packet. A hold, unknown endpoint or invalid input produces no packet and exits 2. `--check` returns 0 for a matching selection, 1 for a change, hold, removed assignment or unverified input, and 2 for an invalid request. A refused attachment or withdrawal exits 2 with no result. An interrupted read or a disabled graph needs a fresh check.
