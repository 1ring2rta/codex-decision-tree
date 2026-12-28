# Codex Decision Tree

**Change an early decision in Codex CLI. Keep working in the same chat.**

Codex fills in details you leave open. Type `/decision` to see those choices, change one and find the work that depends on it.

[![12-second CLI demo. Change the first of 190 decisions. Of the 109 affected, review the 11 behind one report and continue in the same chat.](docs/validation/assets/one-edit.webp)](#quick-start)

In this demo, 109 decisions depend on the first one. Only 11 affect the report you need today. Choose **Review this path** and leave the other 98 for later.

[Try it](#quick-start) · [Controls](docs/guide.md#controls) · [How context works](docs/context-selector.md) · [Agent handoffs](docs/handoff.md) · [Compatibility](docs/guide.md#compatibility) · [Upstream proposal](https://github.com/openai/codex/issues/70469)

## Quick start

On Linux, use the official standalone Codex CLI, Bash and Python 3.11+ with pip. The installer keeps its dependencies inside the checkout.

```sh
git clone https://github.com/1ring2rta/codex-decision-tree.git
cd codex-decision-tree
scripts/install.sh /absolute/path/to/official/bin/codex
bin/codex-decision-tree --demo map
```

1. Type `/decision D01` and choose **Enter → Zoom out** to see all 190 decisions.
2. Choose **Enter → Edit decision**. Select the first suggestion and confirm the impact.
3. Type `/decision D52`. The teal path shows what needs checking for this report. Choose **Enter → Review this path** to see the list before confirming.

The demo runs the official CLI with scripted local replies. It needs no API key. **Ctrl+D** exits and removes the temporary project. For a smaller [four-card tour](docs/workspace.svg), run `bin/codex-decision-tree --demo`.

## Work on your project

Run `bin/codex-decision-tree` to start a new graph. To use the launcher from another directory, add the checkout’s `bin` directory to your PATH. With `bin/codex`, type `/decisions on` when you want the graph.

| In the CLI | What happens |
| --- | --- |
| In chat, press ↑ or ↓ | Recall previous inputs in the Codex editor. |
| In chat, press PgUp or PgDn | Scroll the conversation. On a Mac keyboard, use Fn+↑ or Fn+↓. |
| Run `/decision` | Focus the upper graph. Use ← → to follow a path and ↑ ↓ to switch branches. |
| Run `/decision D52` | Preview D52 in the current graph. A running goal keeps its working position. |
| Choose **Enter → Zoom out** | Trace inputs in teal and downstream decisions in orange. Hover to inspect, click to select. **Zoom in** restores cards. |
| In the graph, press Enter | Edit a choice, ask a question or combine cards. |
| Press Esc in the graph | Return to the Codex prompt. The preview stays visible above it. |
| Send an instruction | Work from the previewed card. The next turn follows new decisions, including parallel branches. |
| Type `/decisions off` | Hand this thread back to the official CLI. Other sessions keep their settings. |

The [overview](docs/guide.md#terminal-images) uses curves in terminals with inline images. The text map has the same controls.

Codex records choices it makes where you left room for materially different approaches. Recording depends on the model. A turn can finish without a new card.

Your next prompt uses the selected decisions, their prerequisites and the instructions that still apply. Open **Context** to inspect them. The graph and its [saved instructions](docs/context-selector.md#user-intent) stay local to the thread.

<details>
<summary>How Codex picks up the work</summary>

When Codex records a new branch, it can use that branch’s prerequisites [before writing the first patch](docs/validation/README.md#before-the-first-patch). **Context** shows those inputs. **Working** moves when the turn finishes successfully.

Interrupted a turn? Return to the starting card and choose **Enter → [Branches from here](docs/guide.md#find-a-saved-branch)**. Pick a saved choice, press **Esc** and send your next instruction.

Need the report before the export? Select the report and choose **Enter → [Review this path](docs/guide.md#edit-and-review)**. Check its inputs now and leave the export for later. If you've already confirmed the report, Main keeps it in view as a read-only reference. [Save the 24-second replay](https://raw.githubusercontent.com/1ring2rta/codex-decision-tree/main/docs/validation/review.html) and open it locally to inspect the actual tool results.

The portable launcher adds the selection to chat and returns updates through the decision tool. On a goal continuation, Main can [look up the current path](docs/context-selector.md#switching-between-portable-and-native-mode). An [optional private server](docs/guide.md#optional-native-composition) applies the selection on every model request. It can omit outdated assistant replies and [bring selected reports together](docs/context-selector.md#comparing-results-across-pages) after compaction. Both modes keep the graph and short [user quotations](docs/context-selector.md#user-intent) locally.

You told Codex to give each participant equal weight in one report. Weeks later, you change the split. [Which report gets that rule?](docs/validation/README.md#which-report-gets-the-rule) The [context selector](docs/context-selector.md#reconstruct-a-request) follows the decisions behind each report.

Two choices can point to the [same file](docs/validation/README.md#two-cards-one-file). You can also [go back to D01 from D52](docs/validation/README.md#back-to-d01-from-d52), change the split and reuse the scoring program. The label a teammate edited survives.

To open a particular branch from the shell, use [`bin/codex-decision-tree --at "$thread/D01+C02"`](docs/guide.md#open-a-card-from-the-shell). A running goal keeps its working position until you send your next ordinary message.

</details>

## Give another agent one task

Pick the work you want to hand off. The [handoff](docs/handoff.md) includes the decisions, instructions and file references that task needs. A paused branch can wait while independent work continues.

<details>
<summary>Try an offline handoff</summary>

Run this from the checkout, even before installing Codex.

```sh
bin/codex-decision-tree --handoff docs/validation/handoff.json --for score
```

The worker gets the split, the scoring rule and the path to one input file. [Check the calculation and bring the result back](docs/handoff.md#bring-the-score-back). The score reaches the report. The label audit stays separate.

If the plan changes while the worker runs, `--check` identifies the affected inputs. In a saved thread, [open those cards together](docs/handoff.md#open-the-changed-inputs) with `--at`.

Changed the split after the chart was drawn? [Update the score first](docs/handoff.md#which-report-to-update-first). The plan shows which reports are ready to redo. Send one with `--refresh ID` and keep your place on the chart.

**[Which report goes first?](https://raw.githubusercontent.com/1ring2rta/codex-decision-tree/main/docs/validation/route.html)** Save the HTML and open it locally, or open `docs/validation/route.html` from a checkout. Try to finish in three updates, watch both orders in 21 seconds or run the same example in your terminal.

Suppose Codex centers a plot at **93.79%** and chooses a vector format in the same turn. Then someone replaces the predictions file. [Recheck the accepted score](docs/handoff.md#recheck-an-accepted-result) with the original assignment. If you withdraw it, [only the axis comes back for review](docs/handoff.md#when-a-saved-choice-uses-a-result). The vector format still stands.

What if a second worker interpreted the score? When you return to the chart, Codex gives the cited interpretation and its source priority over other reports. [Check the two assignments separately](docs/handoff.md#check-a-report-and-its-source). A matching report template tells you nothing about the current predictions.

[Watch the report change in 16 seconds](https://github.com/1ring2rta/codex-decision-tree/releases/download/v0.2.0/report.mp4) · [Portrait](https://github.com/1ring2rta/codex-decision-tree/releases/download/v0.2.0/report-vertical.mp4) · [Interactive replay](https://github.com/1ring2rta/codex-decision-tree/releases/download/v0.2.0/report.html) · [Repeat the test](docs/validation/README.md#same-rule-new-evidence)

</details>

## Technical example

<details>
<summary>How one decision changed an activity recognition test</summary>

[![18-second CLI replay. Changing who appears in training changes the predictions for the same 59 samples of one person walking.](docs/validation/assets/validation.webp)](docs/validation/README.md#one-edit-across-190-decisions)

[Save the interactive map](https://raw.githubusercontent.com/1ring2rta/codex-decision-tree/main/docs/validation/map.html) and open it locally. Pause at 9 seconds and choose **Explore map** to inspect the 11 decisions behind the score. [See the full terminal view](docs/validation/assets/zoom.webp) or [reproduce the results](docs/validation/README.md#what-changed).

### We held out the wrong thing

I got **98.48%** validation accuracy with logistic regression. Then I noticed the first entry in the decision sidebar.

> D01 · Split by window

I’d asked Codex to train an activity classifier on [UCI HAR](https://doi.org/10.24432/C54S4K). I’d left out who would be carrying the phone.

![Codex CLI with the decision sidebar open. D01 splits recordings by window, so the same user can appear in training and validation.](docs/validation/assets/sidebar.png)

Each row covers 2.56 seconds of motion. With a random split, part of my walk could teach the model how to recognize the rest of my walk. I wanted to know how well it would work for someone who’d just installed the app.

We built **Codex Decision Tree** so I could go back to that choice. I opened `/decision`, selected D01 and chose **Edit decision**.

> Split by person. Hold out three people per fold.

Codex dropped the window shuffle. The 561 features and the scoring rule stayed the same.

![The revised graph shows the split by person, the original accuracy metric and the original features. The shuffle has been retired.](docs/validation/assets/after.png)

I retrained the model. Across the same 7,352 windows, accuracy fell to **93.85%**.

For one person, the test included 59 windows of walking. With other recordings from that person in training, the classifier got 57 right. Once I excluded that person from training, it called **all 59** “upstairs.” The data identifies this person as participant 14.

![Participant 14. Correct walking predictions fell from 57 out of 59 to zero.](docs/validation/assets/walks.png)

I checked the other 20 participants. Between them they had 1,167 walking windows.

The model didn’t call a single one “upstairs.”

*[UCI HAR](https://doi.org/10.24432/C54S4K) by Reyes-Ortiz et al. ([CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)). Terminal replay with scripted replies. Scores from the [training run](docs/validation/).*

[Download the interactive article](https://raw.githubusercontent.com/1ring2rta/codex-decision-tree/main/docs/validation/article.html) · [PDF](docs/validation/article.pdf) · [Reproduce the results](docs/validation/)

</details>

<details>
<summary>Earlier demos</summary>

**Back to D01 from D52** · [Terminal replay](https://github.com/1ring2rta/codex-decision-tree/releases/download/v0.1.0/codex-decision-tree.mp4) · [Portrait](https://github.com/1ring2rta/codex-decision-tree/releases/download/v0.1.0/codex-decision-tree-vertical.mp4) · [Run the test](docs/validation/README.md#back-to-d01-from-d52)

**Can we keep the chart?** · [18-second animation](https://github.com/1ring2rta/codex-decision-tree/releases/download/v0.3.0/chart.mp4) · [Portrait](https://github.com/1ring2rta/codex-decision-tree/releases/download/v0.3.0/chart-vertical.mp4) · [Interactive replay](https://github.com/1ring2rta/codex-decision-tree/releases/download/v0.3.0/chart.html) · [Run the test](tests/return_order.py)

</details>

## Contributing

[Develop in the graph](CONTRIBUTING.md) and [run the tests](docs/guide.md#tests) with an isolated Codex home and a local provider. For a terminal bug, include the CLI version, terminal dimensions, launch command and keystrokes. Remove private project details from any capture.

[Apache 2.0](LICENSE) · [Notice](NOTICE)
