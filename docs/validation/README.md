# Reproduce the validation example

[Read the post](story.md) · [PDF](article.pdf) · [Download the interactive article](https://raw.githubusercontent.com/1ring2rta/codex-decision-tree/main/docs/validation/article.html)

From this directory, use Python 3.12 on CPU.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
curl -fL 'https://archive.ics.uci.edu/ml/machine-learning-databases/00240/UCI%20HAR%20Dataset.zip' -o har.zip
.venv/bin/python train.py har.zip --out rerun.csv
```

The script checks the archive SHA-256 and reads only the published training partition. The archive digest is `2045e435c955214b38145fb5fa00776c72814f01b203fec405152dac7d5bfeb0`.

## What changed

Both runs use the same 7,352 sensor windows from 21 participants, 561 supplied features and seven validation folds. A fresh standardizer and logistic regression model are fitted on the training rows of each fold. Accuracy pools one out-of-fold prediction per window.

For the person split, each fold holds out three people. For the window split, we permute those fold IDs within each activity. This preserves the number of examples per class in each fold while allowing the same participant and overlapping windows on both sides. The official test partition stays untouched.

| Validation unit | Correct windows | Accuracy | Participant 14, walking |
| --- | ---: | ---: | ---: |
| Window | 7,240 / 7,352 | 98.48% | 57 / 59 |
| Person | 6,900 / 7,352 | 93.85% | 0 / 59 |

[Predictions](predictions.csv) use the original one-based row order and activity codes. Codes 1 through 6 mean walking, going upstairs, going downstairs, sitting, standing and lying down. For participant 14, filter for `participant=14` and `actual=1`. Every `person_prediction` in that subset is 2. The interactive article reads the walking predictions for all 21 people from this run.

The article's terminal screens show a local replay with Codex CLI 0.179.0, scripted model responses and monochrome rendering. The classifier was trained separately by [train.py](train.py).

## One edit across 190 decisions

After [installation](../guide.md#install), run this from the repository root.

```sh
bin/codex-decision-tree --demo map
```

1. Type `/decision D01`. Choose **Enter → Zoom out**. Use the arrows or click to select a node. Hover to read it without changing your selection. **Esc** returns to the prompt.
2. On D01, choose **Enter → Edit decision → Split by person**. Preview the impact and confirm. The graph traces 109 decisions back to D01. The other 80 stay unchanged, including D02, which just links to D01.
3. Type `/decision D52` and choose **Enter → Review this path**. Check the list and confirm. The script verifies and keeps 11 scoring decisions. The other 98 stay open for later.
4. Press **Ctrl+D** to leave the temporary project. For the four-card introduction, run `bin/codex-decision-tree --demo`.

For the same result in one request, start a fresh demo and open `/decision D52`. Choose **Enter → Edit an input**, type `D01` and press **Enter**. Choose **Split by person**. Press **Enter** to see the 11 scoring decisions and the count of 98 deferred checks. Press **Enter** again to apply. The [terminal test](../../tests/demo.py) exercises both routes.

[![CLI replay. The cursor moves across the same map. D52 picks up a review from D01.](assets/zoom.webp)](assets/overview.png)

These frames come from the upper pane of Codex CLI 0.180.0 running in xterm.js with its image addon enabled. The replay skips the menus and pauses on selected cards. The [CLI test](../../tests/demo.py) checks the [sample decisions](map.json), dependencies, navigation links and review list against the animation. A local script supplies model replies. The adapter performs the edits, selects the review path and records the outcomes. See [terminal images](../guide.md#terminal-images) for VS Code and tmux.

The [12-second introduction](assets/one-edit.webp) follows the edit back to the same chat. The last line is a draft. The [18-second technical replay](assets/validation.webp) shows what the edit changed for one person walking. Each dot is a correct prediction and each cross is a mistake. The first run trained on other samples from that person. The second excluded them from training and mistook every one of their 59 walking samples for climbing stairs.

Open [map.html](map.html) locally for the technical replay with sound. Pause at 9 seconds and choose **Explore map** to follow the same 11 decisions. Enter from the last frame to see the 98 still waiting. Change D01 to compare the two saved runs. The positions, connections and review lists come from the CLI graph. The clips use close-ups and time cuts from the scripted session. The predictions come from [predictions.csv](predictions.csv). Sound generated the original instrumental track.

## Which activity had the lowest recall?

The [report test](../../tests/validation_report.py) follows one conversation through two restarts. D01 sets the split. Six cards measure recall, one per activity. D08 compares them. The test edits D01 in the graph and keeps all seven later cards and the instruction to count every held-out window once.

| Split | Lowest recall | Correct / actual | Recall |
| --- | --- | ---: | ---: |
| Window | Sitting | 1,233 / 1,286 | 95.88% |
| Person | Going downstairs | 901 / 986 | 91.38% |

In each run the first request after compaction contains just two class results. A [scoped read](../context-selector.md#comparing-four-branches) brings in the four missing results, including the lowest one. The test derives the ranking from the model input and checks it against the CSV.

### Where did the downstairs errors come from?

In the person split, participant 14 accounts for 38 of the 85 downstairs errors. All 38 were classified as upstairs. To check the count in `predictions.csv`, filter for `actual=3` and `participant=14`. Of the 45 matching rows, seven have `person_prediction=3` and 38 have `person_prediction=2`.

The [long reply test](../../tests/long_reply.py) puts a table of participants before each class total. After a restart the six excerpts still carry the totals. The test [opens the original D04 reply](../context-selector.md#reading-a-long-answer) to check the row for participant 14, then switches to the walking branch and checks that the row is gone.

In a [second test](../../tests/compare_replies.py) each person has a separate card. After compaction and restart the scripted model keeps the two largest counts it can see and [compares them with the next page](../context-selector.md#comparing-results-across-pages). Its final input contains both reports. Participant 14 had 38 errors in 45 windows and participant 25 had 31 in 58. Together they account for 69 of the 85 errors. Asking for those two cards directly brings back the same answers in one read.

With [native composition](../guide.md#optional-native-composition) installed, run `python3 tests/validation_report.py bin/codex` from the repository root. The local provider uses the saved predictions. It needs no API key or training run.

### How many windows looked like going upstairs?

The [two-report test](../../tests/compare_originals.py) follows participant 14. D02 checks walking and D04 checks going downstairs. D03 counts the original windows independently of the validation split. D05 brings the three cards together with the user's instruction to count each held-out window once.

| Validation unit | Walking labeled upstairs | Downstairs labeled upstairs | Combined |
| --- | ---: | ---: | ---: |
| Window | 2 / 59 | 1 / 45 | 3 / 104 |
| Person | 59 / 59 | 38 / 45 | 97 / 104 |

Run `python3 tests/compare_originals.py bin/codex --large` with native composition. The scripted provider adds a row for every window. After compaction and a restart, it asks for [matching lines from both tables](../context-selector.md#reading-rows-from-several-reports) in one request. Editing D01 invalidates both reports. The test checks that the original D03 reply and the user's instruction survive. It builds fresh tables from the person predictions and repeats the comparison after another restart. Omit `--large` to read both complete participant summaries.

To verify the counts, filter `predictions.csv` for participant 14 and actual activity 1 or 3. Count predictions of 2 in each split, grouping by actual activity.

## Where did the code go?

Run the [file test](../../tests/implementation.py) in an installed checkout with tmux.

```sh
python3 tests/implementation.py bin/codex --portable
```

The real CLI writes settings, a scoring program and a cohort note in a randomly named temporary directory. The scripted local provider never sees a path in a user prompt. After `/compact` and a restart, the test changes the report label and adds a line to the note outside Codex. The user edits the split on D01.

The provider takes the settings path from D01 and the program path from the review of D02. It reads both files, changes one line and executes the program on the saved predictions. The count changes from 7,240 to 6,900 correct out of 7,352. The test checks the new label, the untouched note and the unchanged program. A second restart checks that the scoring and cohort cards still have their own file lists.

Add `--long` for 32 intervening turns on the cohort branch and another compaction. With [native composition](../guide.md#optional-native-composition) installed, omit `--portable` to check the full request after compaction. The test exercises request construction and real file tools with a scripted edit. It needs no API key.

## Two cards, one file

Run `python3 tests/shared_file.py bin/codex --portable` to exercise a mid-turn switch. Add `--separate` to make the same changes in two turns.

D01 writes the validation split. While Codex is still working, the test opens `/decision`, moves to D03, presses **Esc** and asks for the participant count. Both edits land in `settings.py`. The input preview on D04 shows `Shared  D03 · D01  settings.py`.

After compaction and a restart, the test changes the report label outside Codex. Editing D01 now changes the split and reruns the scorer. The new label and the participant count both survive. After a second restart, D03 still finds the file on its own. The [captured input format](../context-selector.md#two-independent-edits-and-a-joint-edit) distinguishes this sequence from one patch made jointly.

## Before the first patch

Start from the cohort description. Ask “Check for participant overlap.” The split was set earlier on a different branch, and the thread has already been compacted.

```sh
python3 tests/branch_input.py bin/codex --portable
python3 tests/branch_input.py bin/codex --portable --by-person
```

The [scripted provider](../../tests/branch_input.py) records a check that depends on the split. The very next request gives it the split choice, the user’s counting rule and the path to `settings.py`. The CLI reads the file, writes the same check in both runs and executes it on the 7,352 saved predictions.

| D01 split | Participants present in more than one fold |
| --- | ---: |
| Window | 21 of 21 |
| Person | 0 of 21 |

The test pauses before reading the settings to check what the terminal shows. It also checks the saved position after the patch and opens the thread again after completion. Omit `--portable` with [native composition](../guide.md#optional-native-composition) installed.

## Back to D01 from D52

The project has grown to 52 choices. D01 sets the validation split. D52 owns the scoring program. A teammate has changed the label in the settings file since the last run.

```sh
python3 tests/patch_review.py bin/codex --portable
```

The [terminal test](../../tests/patch_review.py) compacts the thread, restarts Codex and edits D01. The first review shows 32 of the 50 affected choices. A separate [file lookup](../context-selector.md#finding-files-on-a-long-path) locates the scorer on D52. The scripted provider reads all 50 choices, keeps them and changes the split in the current settings file. The real CLI runs the unchanged scorer on the recorded predictions.

The count falls from 7,240 to 6,900 correct out of 7,352. The new label survives. The next instruction starts at D52 with access to both files. The first request carries the new wording of the starred split at D01 alongside D51 and D52. D03's independent cohort note stays out of the review.

Add `--chat` to move to D01, press Esc and request the same change in the conversation. This run also restores 24 participants previously excluded from the validation report. The five pages of pending choices share one [rule cursor](../context-selector.md#rules-for-a-rewrite-in-chat). The provider checks D02's counting rule and all 24 withdrawals before editing the file. The next ordinary request at D01 has only the settings file and no scoring rule. Selecting D52 again brings back both files.

Run `python3 tests/patch_pages.py bin/codex --portable` to follow the same path with an unstarred D01. The split and its file arrive together on a later page. Add `--files-only` to try a single choice with 25 files. Both cases read a value added while Codex was closed.

## Which report gets the rule?

Start with a validation report at D02 and an independent benchmark at D03. Both give every window equal weight. Run `/decision`, select one report and press **Esc**. Say “Give each participant equal weight.”

After compaction and a restart, select the split at D01. Ask “Hold out people in D01. Calculate validation accuracy.” D02 depends on D01. D03 uses its own split.

```sh
python3 tests/review_rules.py bin/codex --portable
python3 tests/review_rules.py bin/codex --portable --benchmark
```

| Card selected for the earlier instruction | D02 calculation on the same predictions | Validation accuracy |
| --- | --- | --- |
| D02 · Validation | Average the 21 participant accuracies | 93.7930% |
| D03 · Benchmark | Divide 6,900 correct predictions by 7,352 windows | 93.8520% |

The [test](../../tests/review_rules.py) sends identical messages in both runs. The scripted provider chooses how to group predictions using only [the rule returned by the review](../context-selector.md#rules-for-a-rewrite-in-chat). Codex writes and runs the scorer. The test then checks both reports and the original working selection. This measures which evidence reaches the provider and what the code computes. Model judgment is outside this test.

## How much detail goes in the report?

The report at D04 combines the score at D02 and a format choice at D05. D05 follows a threshold set at D03. The user asks to hold out people instead of windows. Only D02 and D04 need review.

Both runs start with the same short report. After compaction and a restart, the new score is 6,900 out of 7,352 (93.85%). The only difference between runs is D03.

| Minimum accuracy for a short report | File written after the edit |
| --- | --- |
| 90% | The overall score |
| 95% | The overall score and six activity scores, including 901/986 for walking downstairs |

```sh
python3 tests/review_inputs.py bin/codex --portable
python3 tests/review_inputs.py bin/codex --portable --strict
python3 tests/review_inputs.py bin/codex --portable --graph --long
python3 tests/review_inputs.py bin/codex --portable --reopen --long --strict
```

The [scripted provider](../../tests/review_inputs.py) reads the threshold from [the review](../context-selector.md#inputs-from-another-branch). The long cases put it on the second page. Codex writes and runs the program against the saved predictions. The test checks the file, the resulting D04 decision, D03's original revision and the next ordinary request at D01.

## What if the threshold came from a worker?

In this [CLI replay](../../tests/review_reports.py), D04 cites a reference model's score at D03. We use two hypothetical reference scores, 90% and 95%. The test attaches the answer through `--handoff`, removes the input file and restarts Codex after `/compact`. D01 is the working card.

The same edit asks for a breakdown by activity if the validation score trails the reference. The scripted provider uses the summary returned by the review to write the scoring program. The CLI runs it against the recorded predictions. At 93.85%, the first run writes a single line and the second writes seven. Both leave D01 selected.

```sh
python3 tests/review_reports.py bin/codex --portable
python3 tests/review_reports.py bin/codex --portable --strict
python3 tests/review_reports.py bin/codex --portable --graph --long --strict
python3 tests/review_reports.py bin/codex --portable --interrupt-read --strict
```

With `--interrupt-read`, the CLI compacts the thread again just as the report arrives. The summary contains no score, review number or cursor. The provider checks that the page disappeared, finds the [open review](../context-selector.md#what-survives-a-review), reads the original answer and verifies its assignment digest. An older D04 message can remain in portable history. Only the result read from the review supplies the reference value to the program.

## Same score, different people

The reference model scored 90% twice. Can we still use the first comparison?

In this [CLI replay](../../tests/review_versions.py), the report at D04 cites D03. While the report is under review, the methods appendix at D05 records the latest D03 result. Both runs use the same hypothetical reference score and the same 7,352 recorded predictions. The second run changes the participant IDs in the reference assignment.

| Reference cohort | D04 after review | D05 |
| --- | --- | --- |
| Original | `6900/7352` and the 90% comparison | Cites the original report |
| Different | `6900/7352` alone | Cites the new report |

The scripted provider checks the citation on D04 before writing the file. In both runs the CLI reopens the review at D01, compacts the conversation while reading the report, and finishes at D01.

```sh
python3 tests/review_versions.py bin/codex --portable --interrupt-read
python3 tests/review_versions.py bin/codex --portable --interrupt-read --replace
```

## Does the new reference fit?

The model scored 93.85% on people it had never seen. A new reference model reports 95%. Should the report show where our model fell behind?

The [scripted CLI replay](../../tests/replacement_result.py) asks for a breakdown only if the comparison uses held-out people. Both runs use the same 7,352 recorded predictions and a hypothetical 95% reference score. Only the evaluation group in the new worker summary changes.

| Who was in the reference evaluation? | Report after review | D04 |
| --- | --- | --- |
| People seen in training | Overall score only | Keeps the short report and drops the old citation |
| People held out of training | Overall score and six activity scores | Cites the new D03 report |

No other decision cites the replacement. After compaction, the provider recovers the open review and requests the current D03 result specifically for D04. It checks the evaluation group in that response. The CLI writes `report.txt` and stays on D01.

```sh
python3 tests/replacement_result.py bin/codex --portable --graph --interrupt-read
python3 tests/replacement_result.py bin/codex --portable --graph --interrupt-read --match
```

## Same rule, new evidence

You have approved a short table. A new evaluation arrives. The rule on D04 still says “Show all six activities if the classifier trails the reference.” Does the table still fit?

[Download the interactive replay](https://github.com/1ring2rta/codex-decision-tree/releases/download/v0.2.0/report.html) and open it in a browser. Switch reference scores, open the review and inspect the saved file. The page works offline.

The [terminal replay](../../tests/report_change.py) uses the same 6,900 correct predictions out of 7,352 each time. Both reference scores are hypothetical. The second assignment uses a different input file in both runs.

| New reference | What happens after D04 adopts it | Saved report |
| --- | --- | --- |
| 90%, unchanged | Recheck the table and keep its layout | Overall score only |
| 95% | Recheck the table and expand it | Overall score and six activity scores |

The CLI rejects an old approval for a caption still under review. It keeps the caption with its original edit. After compaction and a restart, open **Review changes** on D04. **Replaced report   D03** identifies the new evidence. The scripted provider reads the result from this review, generates the report and leaves **Working** at D01.

```sh
python3 tests/report_change.py bin/codex --portable --graph --same-score
python3 tests/report_change.py bin/codex --portable --graph
```

## What if the report was already approved?

Two edits overlap. D01 changes the split and D03 switches the report to Markdown. Main keeps the short report at D04 while D02 still says “Use the report policy for this validation split.” D02 then switches from policy D05 to D06. Its wording stays the same.

After a restart, confirm D02. On D04, open **Review from D02**. The page shows which policy changed. Until the report is checked again, its old wording stays out of the active choices. **Continue review** rebuilds the file using D06. The working card remains D04.

```sh
python3 tests/review_reconnect.py bin/codex --portable
python3 tests/review_reconnect.py bin/codex --portable --local --strict --enable code_mode_only
```

The [test](../../tests/review_reconnect.py) resumes the same thread twice. The first run moves to 90% and keeps the summary. The second confirms D02 locally, moves to 95% and adds the six activity scores. Both read the threshold from the current selection and evaluate the same predictions.

To switch policies **after** both approvals, run the same replay with `--settled`. Main first adds a navigation link to D06. The report stays approved. Making D06 a prerequisite then reopens D04. The replay checks the exact lines in the file after a second restart.

```sh
python3 tests/review_reconnect.py bin/codex --portable --settled --strict
python3 tests/review_reconnect.py bin/codex --portable --settled --enable code_mode_only
```

## What if Main has already read the report?

This time Main reads D04 under **Review from D03** and leaves it open. D02 then switches to a new threshold. An approval based on the earlier read would let a one-line report through even at 95%.

The [test](../../tests/review_stale.py) sends that delayed approval. It checks that the write fails, reads the current rule from the same review and rebuilds the report. With 6,900 of 7,352 predictions correct, the 90% rule keeps the summary and the 95% rule adds six activity scores.

```sh
python3 tests/review_stale.py bin/codex --portable --strict
python3 tests/review_stale.py bin/codex --portable --graph
python3 tests/review_stale.py bin/codex --portable --edit --strict
```

The first run changes the policy in chat. The next two resume the thread and use **Accept locally** or **Edit decision** on D02. The edit preview lists D04 under **Other open reviews**. All three finish on D04.

## Changing a shared rule during review

The validation and benchmark reports share a 90% threshold. While Main is reviewing the validation report's format, you raise the threshold for one report to 95%. The score stays at 93.85%.

| Where you apply 95% | Earlier validation approval | Validation file |
| --- | --- | --- |
| Validation only | Rejected. Main reads the new rule. | Summary and six activity scores |
| Benchmark only | Accepted. Validation still uses 90%. | Summary alone |

```sh
python3 tests/review_constraint.py bin/codex --portable --graph
python3 tests/review_constraint.py bin/codex --portable --graph --other
```

The [test](../../tests/review_constraint.py) opens the format review, restarts Codex, changes the rule in chat and resumes again. **Review from D03 → Continue review** returns to that report. The test checks the file, then visits the benchmark to verify its rule separately. Omit `--graph` to make the change in one chat turn.

### Review validation while working on the benchmark

```sh
python3 tests/review_constraint.py bin/codex --portable --away
python3 tests/review_constraint.py bin/codex --portable --away --other
```

These runs leave **Working** on the benchmark and open the validation review from D04. The scripted model reads the threshold from the first review request and writes the file. With 95% on validation it includes all six activity scores. With 95% on the benchmark it writes only the summary. After a restart, the next ordinary message uses the benchmark and its own threshold.

## Drop a cutoff on one branch

The [withdrawal test](../../tests/release_history.py) scripts an early answer that says 341 windows were excluded. The user then sets a five-second minimum for validation and a separate feature audit. Later they say “Drop the five-second cutoff for validation only.”

The local provider deliberately repeats the old cutoff in two summaries. The test checks the requests that reach the provider, including the first one after `Ctrl+D` and `resume`.

| Selection | Active cutoff | Withdrawal shown to Main |
| --- | --- | --- |
| Validation, before restart | None | I01 on D01 with the user's exact words |
| Validation, after restart | None | The same withdrawal |
| Feature audit | Five seconds on D03 | None |

Run the portable test from the repository root. With [native composition](../guide.md#optional-native-composition), omit `--portable` to verify that the early count also stays out of recalled replies. The count is a test fixture. These checks inspect the input to a scripted model.

```sh
python3 tests/release_history.py bin/codex --portable
```

### When the correction falls off the first page

“Include participant 14 in validation again. Keep the audit unchanged.”

The [paged withdrawal test](../../tests/withdrawal_pages.py) adds eight later withdrawals and twenty more rules. After `/compact` and `resume`, the summary still says both reports exclude participant 14. The first graph request has no room for the correction. A scripted provider follows `intent_cursor` until it finds the exact sentence on the validation path, reads the current scorer and asks the CLI to remove the exclusion.

| Check | Before the edit | After the edit |
| --- | ---: | ---: |
| Validation windows | 7,029 | 7,352 |
| Correct predictions | 6,922 | 7,240 |
| Audit excludes participant 14 | Yes | Yes |

With this fixture, the remaining rules and withdrawals fit in one native page or two portable pages. The test checks each result against its requested cursor and verifies that the full sequence remains visible when the CLI reads, patches and runs the scorer. The provider scripts the tool calls. A local edit survives and the audit file keeps its contents and modification time.

The second command triggers automatic compaction just after the first tool call. The summary keeps the stale instruction and loses the page. The provider follows the starting cursor again and checks that the CLI returns exactly the missing text before proceeding.

```sh
python3 tests/withdrawal_pages.py bin/codex --portable
python3 tests/withdrawal_pages.py bin/codex --portable --interrupt-read
```

## Data credit

J. Reyes-Ortiz, D. Anguita, A. Ghio, L. Oneto and X. Parra (2013). [Human Activity Recognition Using Smartphones](https://doi.org/10.24432/C54S4K). UCI Machine Learning Repository. The labels, participant IDs and derived figures are shared under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). We added fold assignments and model predictions.

## Earlier demos

**Back to D01 from D52** · [Terminal replay](https://github.com/1ring2rta/codex-decision-tree/releases/download/v0.1.0/codex-decision-tree.mp4) · [Portrait](https://github.com/1ring2rta/codex-decision-tree/releases/download/v0.1.0/codex-decision-tree-vertical.mp4) · [Run the test](README.md#back-to-d01-from-d52)

**Same rule, new evidence** · [Watch the report change in 16 seconds](https://github.com/1ring2rta/codex-decision-tree/releases/download/v0.2.0/report.mp4) · [Portrait](https://github.com/1ring2rta/codex-decision-tree/releases/download/v0.2.0/report-vertical.mp4) · [Interactive replay](https://github.com/1ring2rta/codex-decision-tree/releases/download/v0.2.0/report.html) · [Repeat the test](README.md#same-rule-new-evidence)

**Can we keep the chart?** · [18-second animation](https://github.com/1ring2rta/codex-decision-tree/releases/download/v0.3.0/chart.mp4) · [Portrait](https://github.com/1ring2rta/codex-decision-tree/releases/download/v0.3.0/chart-vertical.mp4) · [Interactive replay](https://github.com/1ring2rta/codex-decision-tree/releases/download/v0.3.0/chart.html) · [Run the test](../../tests/return_order.py)
