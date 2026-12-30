# Codex Decision Tree

*Towards an unbiased human-on-the-loop workflow*

**What did Codex decide for you?** A choice the model made on turn one can look like your requirement by turn fifty. Type `/decision` in Codex CLI to find it, change it and keep working in the same chat.

[![A replay from the 224 decisions behind Codex Decision Tree. Editing D46 affects 176 decisions. Seven matter to D62, which asks whether Codex can reuse an old answer.](docs/project-224.webp)](https://1ring2rta.github.io/codex-decision-tree/demo.mp4?v=224)

[Watch in 1080p · 17s](https://1ring2rta.github.io/codex-decision-tree/demo.mp4?v=224) · [Try a sample project in your browser](https://1ring2rta.github.io/codex-decision-tree/)

We replayed an edit on the graph we used to build this tool. Codex had decided where to put the graph. We wanted the graph to decide **what Codex reads next**. Changing D46 affected 176 decisions. When we asked at D62 whether Codex could reuse an earlier answer, only seven needed review.

Open **Context** to see what Codex will read next. [Wording labels](docs/guide.md#whose-words-are-these) show what you agreed to, which suggestions you picked and what Codex rephrased. Picking a suggestion changes the decision. Only your own words can set or [withdraw a standing instruction](docs/context-selector.md#withdrawing-a-requirement).

[Try it](#quick-start) · [Controls](docs/guide.md#controls) · [How context works](docs/context-selector.md) · [Agent handoffs](docs/handoff.md) · [Compatibility](docs/guide.md#compatibility) · [Upstream proposal](https://github.com/openai/codex/issues/70469)

## Quick start

On Linux, use the official standalone Codex CLI, Bash and Python 3.11+ with pip. The installer keeps its dependencies inside the checkout.

```sh
git clone https://github.com/1ring2rta/codex-decision-tree.git
cd codex-decision-tree
scripts/install.sh /absolute/path/to/official/bin/codex
bin/codex-decision-tree --demo map
```

1. Type `/decision D01` and choose **Enter → Zoom out** to see the sample project's 190 decisions.
2. Choose **Enter → Edit decision**. Select the first suggestion and confirm the impact.
3. Type `/decision D52`. The teal nodes show what needs checking for this report. Click **› 11 to review** or choose **Enter → Review this path**. Press **Enter** to send the list or **Esc** to return to the map.

The demo runs the official CLI with scripted local replies. It needs no API key. **Ctrl+D** exits and removes the temporary project. For a smaller [four-card tour](docs/workspace.svg), run `bin/codex-decision-tree --demo`.

## Work on your project

Run `bin/codex-decision-tree` to start a new graph. To use the launcher from another directory, add the checkout’s `bin` directory to your PATH. With `bin/codex`, type `/decisions on` when you want the graph.

| In the CLI | What happens |
| --- | --- |
| In chat, press ↑ or ↓ | Recall previous inputs in the Codex editor. |
| In chat, press PgUp or PgDn | Scroll the conversation. On a Mac keyboard, use Fn+↑ or Fn+↓. |
| Run `/decision` | Focus the graph. Click a card or use the arrows to preview it. Click **D51** in **From D51** to follow an input. |
| Run `/decision D52` | Preview D52 alone. Choose **Edit an input** to change an earlier choice. Search long lists by ID or text. |
| Run `/decision D52+D42` | Open two results together. If **Working** already shows this pair, `/decision` alone lets you **Edit a shared input**. |
| Press Enter or click **Enter Connections** | Read the decision, why it was made and its impact. [Inputs appear on the left and results on the right](docs/guide.md#connections). Click a neighbor to center it. **Esc Map** takes you back. |
| Choose **More actions → Ask once** | Ask why Codex chose this approach. The decision tool stays read-only and the answer stays with the card. |
| Press **Enter → Ask again** on an outdated answer | Check the sources, then update the answer on the same card. Your working position stays put. |
| Click **Zoom out** or choose **Enter → Zoom out** | Hover to inspect, click to select. Teal marks inputs and orange marks results. **Zoom in** restores cards. |
| Press Esc in the graph | Return to chat and keep the preview for your next input. |
| Click **↩ Working** or choose **Enter → More actions → Cancel preview** | Discard the preview and return to all current working branches. |
| Send an instruction | Work from the previewed card. The next turn follows new decisions, including parallel branches. |
| Type `/decisions off` | Hand this thread back to the official CLI. Other sessions keep their settings. |

Click **Nodes only** or **Pixel map** in the header to check [image support](docs/guide.md#terminal-images). In VS Code with tmux, choose **Allow live map** to try inline connections.

Codex records choices it makes where you left room for materially different approaches. Recording depends on the model. A turn can finish without a new card.

Click **Context** or **Preview** to see [what Main will receive](docs/guide.md#preview-the-next-turn). Select an input and press **Enter** to draft a change. On a **Review from D01** row, **Enter** previews the paths through that row. Press **Enter** again to send the review. **Esc** takes you back to the same line.

<details>
<summary>How Codex picks up the work</summary>

You can leave the graph alone. The working position follows new choices as you chat. [Compare six turns](https://1ring2rta.github.io/codex-decision-tree/#requests) to see what reaches the model when you change topics, then [switch back](docs/context-selector.md#returning-to-a-task-in-the-same-chat).

The graph and its [saved instructions](docs/context-selector.md#user-intent) stay local to the thread.

When Codex records a new branch, it can use that branch’s prerequisites [before writing the first patch](docs/validation/README.md#before-the-first-patch). If it [patches first](docs/context-selector.md#when-the-patch-comes-first), it can name the files when recording the choice. **Context** shows the inputs. **Working** moves when the turn finishes successfully.

Interrupted a turn? Press **Enter** on the starting card to [find a saved branch](docs/guide.md#find-a-saved-branch) on the right. Choose the card, return to chat and send your next instruction.

Need two reports before the export? Open them together and choose **Enter → [Edit a shared input](docs/guide.md#edit-and-review)**. Click **D52** in **Working · D52 + D42** to preview just that report. A running goal keeps both cards.

The portable launcher adds the selection to chat and returns updates through the decision tool. On a goal continuation, Main can [look up the current path](docs/context-selector.md#switching-between-portable-and-native-mode). An [optional private server](docs/guide.md#optional-native-composition) applies the selection on every model request. It can omit outdated assistant replies and [bring selected reports together](docs/context-selector.md#comparing-results-across-pages) after compaction. Both modes keep the graph and short [user quotations](docs/context-selector.md#user-intent) locally.

To open a particular branch from the shell, use [`bin/codex-decision-tree --at "$thread/D01+C02"`](docs/guide.md#open-a-card-from-the-shell). A running goal keeps its working position until you send your next ordinary message.

</details>

## Give another agent one task

Pick the work you want to hand off. The [handoff](docs/handoff.md) includes the decisions, instructions and file references that task needs. A paused branch can wait while independent work continues.

When the task comes back, [check what changed](docs/handoff.md#check-the-result-when-it-comes-back) before using the result. If an input changed, open the affected decisions together and leave unrelated work in place.

## Contributing

[Develop in the graph](CONTRIBUTING.md) and [run the tests](docs/guide.md#tests) with an isolated Codex home and a local provider. For a terminal bug, include the CLI version, terminal dimensions, launch command and keystrokes. Remove private project details from any capture.

[Apache 2.0](LICENSE) · [Notice](NOTICE)
