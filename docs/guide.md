# Codex Decision Tree guide

[Home](../README.md) · [Install](#install) · [Decision graph](#decision-graph) · [Controls](#controls) · [Compatibility](#compatibility) · [Tests](#tests)

## Quick start

Start a new project with `bin/codex-decision-tree` or enter `/decisions on` in the regular adapter. Describe the project in the Codex prompt below the graph. Use **↑ / ↓** to recall inputs and **PgUp / PgDn** to scroll the conversation.

Run `/decision` to focus the graph. Click a card or use the arrows to preview it. Press **Enter** to read the decision, its reasoning and its impact alongside [neighbors](#connections) and actions. Press **Esc** or click **Esc Chat** on the map to keep the preview for your next instruction. A Codex approval or question takes priority until you answer.

Click **Zoom out** at the bottom right to see the map. Read the selected decision on the right. **Zoom in** restores the cards. Both actions are in the **Enter** menu on narrow screens. To jump to a card, type `/decision D52` in chat.

The main agent records a decision only when you left a choice open and another reasonable approach would materially change the direction of the project or what you receive. For example, a request for a notebook app could lead to a private offline notebook or a shared workspace. If you requested an offline notebook, that constraint is already settled. Clarification questions, routine implementation details, progress and results stay in chat. A task can finish with no decisions to review.

```text
  D01   Actions
  Keep notebooks on this device.
  ─────────────────────────────────────────────
  › 1. Work from here
    2. Edit decision
    3. Accept locally
    4. Zoom out
    5. More actions ›
    6. Explore project ›
  ─────────────────────────────────────────────
  Chat and /goal follow D01.
```

Click a row or type its number. When the footer says **Enter Confirm**, press Enter to apply the change. Click a submenu heading or **Esc Back** to go back.

- **Work from here** sets the working position before you type, including for a native goal when supported. The working position follows new decisions automatically. Browsing leaves it alone.
- **More actions → Ask once** asks Main about the selected cards. The decision tool stays read-only and your working position stays put.
- **Edit decision** lets you change course. If Main already identified concrete alternatives, choose a draft or **Other** to write your own. Otherwise the editor opens directly.
- **Edit an input** changes an earlier choice from a result. In a long list, type an ID or a few words to find it.
- **More actions → Explore alternatives** compares drafts locally. Open a trial when you want a separate Codex session and Git worktree.
- **Accept locally** moves the decision to **Processed** without sending a message or authorizing work.

```text
  > D01 Keep notebooks on this device.
  › 1. Sync private notebooks across devices.
    2. Share notebooks with a team in real time.
    3. Other (type your own)

  ↑↓ Choose   Enter preview   Esc cancel
```

The editor shows the decision you’re changing above the chat. On smaller screens it gets its own page. Click a suggestion or type under the original choice. Press **Enter** to preview the impact of a key decision or one with dependents. **Esc** returns to your draft. Other edits go straight to Main.

Once submitted, the correction replaces the choice under the same ID in **Processed**. Its previous reason, impact and suggested replacements disappear. The original stays in local history.

### Whose words are these?

Open **Context** or **View details** and look beside the decision text.

| Label | What happened |
| --- | --- |
| **You agreed** | You accepted this wording locally. |
| **You picked** | Main kept the suggestion you selected. |
| **Edited suggestion** | You changed a suggestion and Main kept your version. |
| **Saved alternative** | Main kept the choice you brought back from a trial. |
| **Edit as sent** | Main kept your submitted text. Older edits may lack a record of how you entered it. |
| **Main reworded** | Main rewrote your edit. Check whether it still says what you meant. |
| **Edit pending** | Main has yet to apply the edit. |

If Main copies an old choice back onto the same card, the graph [rejects the batch](context-selector.md#decision-wording) and lets Main retry. This still works when `/goal` continues after the review. To go back, pick the original option in a new edit or ask directly in chat, for example “Restore D01 to local storage.”

Suppose you pick “Group by person” and add “Keep all labels.” Both sentences change the decision. Only “Keep all labels.” is eligible for [User intent](context-selector.md#user-intent). To write the whole edit yourself, choose **Other** or clear the suggested text and type your replacement.

If you [recall that edit in chat](context-selector.md#editing-a-previous-prompt) and resend it with the `Edit D01` heading, Main still gets your message. Chat has lost the distinction between picked and typed words. To add or drop a lasting rule, send it separately or type it in the graph editor.

Each label covers one version of the text. A later rewrite clears the earlier label. An unlabeled choice has no verified attribution here. **Processed** tracks what you’ve handled. The star marks importance.

### Find a saved branch

After an interruption, **Working** still shows the starting card. Press **Enter** there. The right side includes decisions that came from this card under **Derived**. If a result also depends on this card, it appears once under **Downstream**. Earlier turns can share the same starting point.

For a joint starting point, **Preview branch D06** opens the only match directly. If several branches match, **Branches from D01 + D02** lists them. Matching includes the whole selection, even notes. **Explore project → Return from branch** restores the previous selection.

### Open a card from the shell

Set `thread` to the UUID in the resume command for an existing thread. These commands open one card or a combination of cards.

```sh
bin/codex-decision-tree --at "$thread/D07"
bin/codex-decision-tree --at "$thread/D01+D03+C02"
bin/codex-decision-tree --at "$thread/D07" -a on-request -s read-only
```

The upper graph shows **Next input**. Each address can have up to eight distinct decisions or material cards. If a card is unavailable the whole preview is skipped. Opening an address sends no prompt. A native goal continues from **Working**, even if the preview and working card happen to match. Your next ordinary message uses the preview once. A thread with `/decisions off` resumes directly in the official CLI.

After the address, you can supply `-c KEY=VALUE`, `-a POLICY` and `-s SANDBOX` as separate arguments. Their long forms are `--config`, `--ask-for-approval` and `--sandbox`. You can repeat `-c`. Approval accepts `on-request` or `never`. Sandbox accepts `read-only`, `workspace-write` or `danger-full-access`. Use a single address and leave the prompt for the composer.

Use [`--handoff`](handoff.md) to inspect or share one path without opening a terminal session. Both entry points accept the same thread and card addresses.

When a returned assignment no longer matches, pass its [`preview_at` address](handoff.md#open-the-changed-inputs) to `--at` to see which inputs changed.

## Install

Use Linux, an official standalone Codex executable, Bash, Python 3.11 or later with pip, and a UTF-8 terminal. Pass the executable path you normally use for updates. A stable symlink to the managed package works well.

```sh
git clone https://github.com/1ring2rta/codex-decision-tree.git
cd codex-decision-tree
scripts/install.sh /absolute/path/to/official/bin/codex
bin/codex-decision-tree
```

Use `bin/codex-decision-tree` to launch directly into a new graph. With `bin/codex`, new sessions start with the command available and tracking dormant. Both restore enabled graphs on resume. The dedicated launcher also lets you reopen a disabled thread and choose `/decisions on` again. Set `CODEX_DECISIONS_VIEW=sidebar` to use the classic sidebar and full-screen map. The previous `bin/codex-decisions` command remains available as an alias. The installer creates a link and installs the pinned Python dependency under `dist/`. It leaves the upstream package, shell profile and Codex configuration files alone. To use the regular `codex` command in this shell, run `export PATH="$PWD/bin:$PATH"` from the checkout. To use a different executable for one invocation, set `CODEX_DECISIONS_CLI` to its absolute path.

- **Bypass once** with `CODEX_STOCK_ONLY=1 bin/codex`.
- **Start with older coreutils** using `bash --posix bin/codex-decision-tree` if `/usr/bin/env` lacks `-S`.
- **Disable the module** with `touch dist/disabled`. Remove that flag to re-enable it.
- **Uninstall** by removing the checkout's `bin` directory from your PATH and deleting the checkout. Existing decision history remains in your Codex home.

When you run `bin/codex resume THREAD_ID` or open a preview with `--at`, Codex checks the workspace before opening the thread. If that check times out, an enabled graph shows the next attempt number. The adapter repeats only the initial `account/read` on the same connection with token refresh off. After four attempts in total, you see the Codex error. Any other error goes straight to Codex. The adapter never resends a thread open, prompt or goal command. Pickers, extra launch arguments and disabled graphs keep their usual startup behavior.

### Optional native composition

Install the launcher first. Run `scripts/build-composer.sh --check` to see the selected Codex installation and whether native composition is available. This check runs locally.

The build supports the official Linux x86-64 standalone packages for Codex 0.179.0 and 0.180.0. Both use Rustup with the upstream toolchain (1.99.1), a C/C++ build toolchain, pkg-config, OpenSSL development headers, CMake, Git, curl and binutils. Allow space for a local Rust build.

```sh
scripts/build-composer.sh
scripts/build-composer.sh --check
python3 tests/terminal.py bin/codex --compose
```

The build selects the installed release, verifies the pinned source archive and prebuilt V8 files, and stores a private server under `dist/composer/hosts/`. The official executable runs the TUI and all stock handoffs. If the installation changes during compilation, the installer stops before publishing the build.

The private server uses Cargo optimization level 1 to reduce idle CPU use. For a quicker development build, run `CARGO_PROFILE_DEV_OPT_LEVEL=0 scripts/build-composer.sh`.

### After a Codex upgrade

Resume your thread as usual. A new installation starts in **Chat only** until you run `scripts/build-composer.sh` for it. Restart the CLI to use the new build. Switching back to an unchanged installation reuses its server. Sessions already running keep their current process.

To prepare another installation without changing the default, pass the same path to the build and the launcher.

```sh
CODEX_DECISIONS_CLI=/path/to/other/bin/codex scripts/build-composer.sh
CODEX_DECISIONS_CLI=/path/to/other/bin/codex bin/codex resume THREAD_ID
```

The [source adapter](../scripts/prepare.py) requires one normalized model-input site. It stops on ambiguous or missing matches. To try an unlisted release, select its official installation and run `scripts/build-composer.sh VERSION ARCHIVE_SHA256` with the checksum of its source archive. Check the actual [model requests](#tests) before relying on the new build.

## Decision graph

Use `/decisions on` to enable tracking for this thread. When the graph is empty, the next ordinary message asks Main to organize earlier choices from the available conversation. It can add links and key marks to existing IDs. It should only recover decisions it actually made and leave uncertain gaps empty. Enabling tracking makes no extra model call. A later tool call to save a decision can add a request [in the same turn](context-selector.md#six-turns-without-touching-the-graph).

You can start midway through a project. For example, you might have asked for equal weight per participant long before enabling the graph. During the first setup, Main can attach that exact instruction to the scoring decision. The adapter checks it against a completed user message in this thread and stores the quote with its original turn. See [how verification works](context-selector.md#user-intent). Clearing the map and turning tracking on again leaves the old quotes out. Use `/decisions undo` to restore a cleared map.

The highlighted heading follows your selection. **★** marks a decision that steers the project or constrains many later choices. On a long path, cards can expand into open space above or below them in the same column. Key cards show the impact when there is room. Select **Explore project → View details** for the full choice, reasoning and consequences.

If an early choice keeps getting left out of a long request, open its actions and choose **More actions → Mark as key**. Return to the branch you want to work on and check **Context**. A star gives the choice priority when the branch depends on it. **Remove key mark** clears the star. **Let Main mark key decisions** restores automatic marking.

### Zoom and navigation

With the graph focused, choose **Enter → Zoom out**. Diamonds mark key decisions. Circles mark ordinary decisions. Select a node to see direct inputs in teal and downstream decisions in orange. On a **Pixel map**, dashed blue lines show where work started. Read the choice and the matching card numbers on the right. **Enter → Zoom in** returns to the cards. Each view remembers its scroll position.

**Nodes only** keeps the positions, colors and inspector when the terminal cannot confirm image support. Cards and **Nodes only** omit connecting lines. Click **Nodes only** or **Pixel map** in the header, or choose **Enter → Explore project → [Pixel map](#terminal-images)** to check support.

![Codex CLI showing the 190 decisions in the validation example. D52 is selected and the panel on the right shows why it needs review.](validation/assets/overview.png)

Select a pending card to see what **Review this path** would check. If one edit started the review, the map traces its path in teal. On D52 in the [demo](validation/README.md#one-edit-across-190-decisions), click **› 11 to review** to preview those 11 choices. The other 98 stay open. The same count appears below the cards when space allows. **Enter** sends the list. **Esc** returns to the same view. If several edits apply, choose one from the review menu.

On dense pixel maps, a long connection can disappear into the background when you can already follow the same route through other decisions. A solid line can only be omitted if another path of solid lines connects its endpoints. Select or hover over either endpoint to see every direct connection. The nodes stay in place.

Use the arrows or click a node to select it for your next prompt. In terminals that forward pointer motion, hover to inspect a different card. Move away to return to the selection. Hovering and zooming leave **Next input** and **Working** alone.

The map keeps its layout as you move. If a target is off screen, the view scrolls just far enough to show it. Inputs and work origins sit to the left of their results. A join goes one column beyond its deepest input, so a connection can span several columns. A loop shares one column. Related links appear in the inspector and leave the layout unchanged.

**Enter → Explore project → Next frontier** visits branch ends wherever they appear. If the only open decision, key decision and frontier all lead to D02, the menu shows one jump to D02. Its hint reads **Open · Key · Frontier**.

Wide maps without a saved working position open at the right edge with no fixed column limit. Scrolling moves the entire map through consecutive columns. The heading `2–4 / 5` means columns 2 through 4 of 5 are visible. The right edge of the screen may show an intermediate step when you scroll back.

Use **← →** to follow a path and **↑ ↓** to switch branches. At a shortcut, the arrows favor the intervening steps. You can drag the thumb below the map, click the track or scroll horizontally. A regular wheel also works over the track. The preview follows the visible selection while the saved working position stays unchanged.

### Connections

Press **Enter** on a card or a symbol. The space above the numbered actions shows **Decision**, **Why** and **Impact**. Previewing a neighbor updates that text in place. The actions still apply to the center card. On a narrow screen, move left or right to open one side at a time.

When a card has no neighbors, the text and actions can sit side by side. In a short pane with room for just three lines above the actions, each field gets one line and the action hint moves to the footer. An ellipsis marks a cut. For longer text or the full list of inputs to Main, choose **Explore project → View details**. With one card, choose **View details** directly.

| On the left | On the right | What the connection means |
| --- | --- | --- |
| Inputs | Downstream | A result needs this input. Main includes it in context. An edit can trigger review downstream. |
| Derived from | Derived | Work started here. The origin extends the map without adding a prerequisite. |
| Attached to | Attached | A note or discussion belongs to this card. |
| | Related | A link for browsing in either direction. It leaves context and review unchanged. |

A direct input takes precedence over a work origin on the same side. **Related** shows additional destinations. **View details** preserves the full list of sources.

Use **← / →** to move between a side and the actions. Press the same outward arrow again to skip to the next group. Use **↑ / ↓** or hover to preview. Press **Enter** on a neighbor or click it to make it the center. The next set of connections opens immediately.

**Esc** returns to the map at the last card you opened. Another **Esc** returns to chat. Both views keep the working position and any cards you selected to combine. **Explore project → Return from link** takes you back one hop.

### Related decisions

When two choices share a rule or tradeoff, Main can link them in one step. Open either card and find **Related** on the right.

To remove an unwanted connection, open either card and choose **More actions → Remove link to Dxx**. This stays local. Main can suggest the same connection again if either decision or its prerequisites change. The adapter respects earlier dismissals.

### Preview the next turn

Move the cursor to see **Context** on the right or below the graph on smaller screens. **●** marks selected decisions and **↳** marks their prerequisites. **Feeds** lists direct dependents. **Derived from**, **Led to** and **Related** explain the other connections. Only prerequisites automatically enter the selection.

**Working** identifies the saved position. **Preview** shows what your next instruction would use, including any cards selected to combine. Browsing leaves the working position unchanged and makes no model call.

**+** and **−** compare the full paths, including decisions on later pages. Moving back one step on a chain removes one decision, even if an older decision now fits in the first request. A compact preview such as `D51   35/48   − D52` means 35 of 48 decision texts fit and only D52 leaves the path.

On a long path, the side panel highlights up to six choices. Selected decisions come first, followed by prerequisites awaiting review or unavailable here, then choices the preview adds. **+35 more** means 35 other entries fit in the request. **On request** means Main can look up additional material separately.

Click **Context** or **Preview** to see inputs in request order. Click a row or use **↑ / ↓**. Longer choices open below the list or scroll in place. Browsing leaves later pages unloaded and preserves your next input.

- **Enter Edit D01** opens a draft. Confirm its impact to apply the change.
- **Enter Review D01** previews the pending checks from that edit. Short reviews stay above chat. Press **Enter** again to send the review to Main.
- **Esc** returns to the same row. **ID only** and unavailable entries show just their status.

The footer lists the selected results that use the highlighted input, in selection order. For example, with D52 and D42 selected, a review on D51 covers only D52. Their shared input D41 brings both reports into the review. Other branches stay pending. To see every branch, open **Review from D01** in the card menu.

To start at the card, choose **Enter → Explore project → View details**. With one card, choose **Enter → View details**. Wide terminals show the card and inputs side by side. On narrow screens, scroll up from the inputs to read the card. **Esc** returns to the same position and selection.

**Rules 5/31** means five of the 31 applicable user rules fit directly in the request. Main can [read the rest in pages](context-selector.md#when-the-rules-exceed-the-context-budget). On a wider screen, **shown** counts the quotes visible in the panel. Open **Context** or **Preview** to read the five quotes. Each **User rule** names its scope. Browsing the list leaves the work selection and next input unchanged.

**Withdrawn  I01 · D01** means you dropped rule I01 on D01. If an audit still uses I01, select both paths to see the active rule for the audit and the words you used to drop it on D01. Picking an edit suggestion alone cannot withdraw a rule. Main needs [your own words from this turn](context-selector.md#withdrawing-a-requirement).

**No wording in this request** means only the withdrawal ID and scope were included. Older records can lack a quote. **Details on request** means Main can read more wording or older withdrawals. Opening the list loads no additional pages. [See what reaches Main after a restart](validation/README.md#drop-a-cutoff-on-one-branch).

**Main input** counts the decision texts that fit. **ID only · budget** means only the ID and revision fit. **Decisions on request** counts the remaining texts, including choices awaiting review. Main can [read the rest of the selected path](context-selector.md#reading-a-long-dependency-path) and inspect older choices separately.

**Review from D01** points to the edit currently responsible for a choice on hold. In chat, Main can [inspect the pending choices](context-selector.md#inspecting-pending-choices) on your selected paths. The old wording stays separate from the choices in force.

**Replaced report   D03** means the same rule now uses a different result. Open **Review changes** on that rule to see which conclusions need another look. [Try it with a validation report.](validation/README.md#same-rule-new-evidence) If you resumed the thread from a second checkout, return to the original directory to edit choices that use its reports. Other branches remain available.

If a new dependency would put two directories’ reports on the same path, Codex tells you which choice would become unavailable. Keep the reports on separate paths. Use a **Related** link to move between them. For an older graph with a choice unavailable in both directories, ask Main to [show the proposed split](context-selector.md#results-cited-by-a-decision) before applying it.

**Replies  1 in · 9 out · 2 recalled** means the selection keeps one attributed reply from the last known request window, leaves nine out and brings back two excerpts. A turn counts once, even when several cards share it. **Recall from** lists their sources when space permits. **2 more replies on request** means Main can [look up two more excerpts](context-selector.md#comparing-four-branches).

**Index ≈** shows the local index size and estimated changes when the host supplies only part of the window or its size is unknown. The index can include replies that already left the window. **Chat only** keeps the full conversation.

**Patched** shows a file Codex previously edited on the selected path. **+2** means two other names fit in this request. **Files on request** means Main can [look up the locations](context-selector.md#finding-files-on-a-long-path) even when none fit. Ask “Check the implementation of D01” from a card that depends on D01. No extra keystrokes are needed.

You can also say “Change D01 to hold out people and check the scoring code.” When Main revises D01 in chat, it can look up files for the change and the choices still awaiting that review. A file from a later branch can appear in the review while your work stays on D01.

A confirmed Codex patch that deletes, renames or replaces a file clears the old hint, even in **Use full conversation**. Shell commands and outside edits can still leave a stale hint. The graph never rolls back your working directory.

Use **Explore project → Read all** to scroll through every choice, note and saved reply together. Return with **Esc** to keep your selection. The same menu offers a timeline and jumps to open or key decisions.

### Work from any card

Run `/decision`, click D03 or move to it with the arrows, then press **Esc**. **Next input · D03** shows where the next instruction will start. **Working · D03** appears when Codex takes up that instruction.

When **Working · D03 + D04** is visible, click **D04** in the heading to preview just that path, even if the card is off screen. This works like `/decision D04`. Click **D03** to compare. Automatic goal continuations still use both cards.

To trace a result, click **D02** in **From D02** on the card. You can also click a connection in the zoomed view or the ID at the start of a **Context** row. Only complete IDs in graph labels open cards. IDs in prose, quotes and filenames stay plain text.

Click **‹ Back** to restore your previous preview, including any cards you combined. On a narrow screen use **Enter → Explore project → Return from branch**.

To cancel a preview, click **↩ Working** at the top right or choose **Enter → More actions → Cancel preview**. Both return to chat and clear any cards you temporarily selected. If a turn finished while you were exploring, your next input follows the latest working branches. This also works with **Full conversation**. If you already pressed **Esc**, use `/decision` to focus the graph again.

Type `/decision D03+D04` to preview two cards together. To pick them on the map, open D04, choose **More actions → Select to combine** and move to D03. Choose **Work from 2 cards** to set the position immediately. One selection can include up to eight cards.

If the work on D05 started at D03, **Enter → More actions → Preview with D03** can bring back a file last edited there. Highlight the row to see how many decisions and file hints it adds. This shortcut appears when the cards share a starting set, that set has an edit missing from the current paths, and the whole selection fits. A pending edit, review or unavailable input keeps the shortcut hidden.

Choose the row to preview the combined inputs. **↩ Working** cancels the preview. **Esc** keeps it for your next instruction. When Codex takes that instruction, the combined cards become **Working**.

While Codex is working, **Enter** sends a follow-up with the current preview. If a tool is still running, it finishes on the original path. You can browse another card in the meantime. **Tab** leaves the follow-up in Codex's editable queue. It uses the preview shown when Codex sends it.

**Working** shows where you can resume. **Context** can move ahead during a turn. Suppose you start on the cohort description at D03. Main records an overlap check at D05 that needs the validation split at D01. The next request can already use D05, D01 and the path to the split settings. Interrupt here and the saved position stays at D03. [Try it on the validation data](validation/README.md#before-the-first-patch).

You can leave the graph alone from your first message. As soon as Main records a choice, the next request can use it and the rules along its path. **This turn** shows that first selection until the turn succeeds. [Compare the requests](context-selector.md#six-turns-without-touching-the-graph) before and after a change of topic.

The working position moves when the turn succeeds. If D03 leads to parallel decisions D05 and D06, the heading changes to **Working · D05 + D06**. A new D07 that depends on both advances the selection to **D07**. If D07 depends only on D05, D06 stays selected alongside D07. The next request uses the updated position, including after resume.

**Graph context incomplete · Reply kept in chat** means a request missed the selected inputs. You can still read the answer in Codex. The graph leaves it out of the card's history and keeps earlier saved decisions. Check **Context** before asking Codex to [reconsider the answer](context-selector.md#if-the-graph-disconnects).

An interrupted turn, **Ask once**, an edit or a review cannot advance you to a new card. If a review retires a working card, you stay on the remaining ones. If all retire, the graph returns to their nearest live prerequisites, even when a restart splits the review across turns. An explicit selection made during a turn wins. Choose **More actions → Use full conversation** to leave the selection empty.

Separate reviews can [join later](context-selector.md#when-reviews-join). If a change to the split also retires a metric under review, a sampling rule from the metric’s branch can reappear in the next request. Choosing your working cards again ends that link.

Ordinary turns can grow the selection to eight cards. If retiring a join restores more than eight branches, you can still advance those branches or combine them. The adapter reports any attempt to grow an oversized selection and keeps the previous position.

In the [four-card demo](workspace.svg), D03 depends on D01. D04 started from D01 and has no prerequisites. Selecting D04 alone leaves D01 out. Combining D03 and D04 includes both choices and one copy of D01.

**More actions → Add a note** saves text locally. A file path stays plain text. **More actions → Ask once** saves one question and its reply without moving your work. Notes and discussions have C IDs. Decisions have D IDs.

Suppose you see a threshold of 0.7. Ask “Why 0.7?” and Main can read the reason and impact Codex recorded for that card, even after compaction. The decision tool limits reads to the question's selection and rejects changes to decisions, reviews and saved instructions. Codex keeps its usual chat history and file permissions. If you send a new instruction mid-answer, the question stays unfinished once Main receives that instruction.

Select a C card to include its decision and the notes or questions leading to it. A shared note appears once. **Material 2 in · 5 on request** means Main gets two complete cards and can [read the other five](context-selector.md#notes-and-discussions) in pages. Selecting the decision alone leaves those cards out of the selection.

Press **Enter** on a discussion to read the question and answer together. An answer can go stale even when the threshold stays at 0.7. For instance, the review team may change its capacity and Codex may update the reason for the threshold. **Outdated · D02 context changed** identifies a source whose inputs changed. The card returns to the question. Open **Explore project → View details** to read the **Earlier answer**. Main gets the question and its status in the selection.

**Unverified** on a new question means the graph could not match the question and its inputs. For example, Codex may have answered “Why 0.7?” while the graph was disconnected. The next selection carries the question and its status. If the prompt matched, you can still read the reply in **Explore project → View details**. Use **Ask once** on the original cards to get a fresh answer.

Interrupted, failed and rolled-back turns also show their status. You can read any saved text in **View details** or **Read all**. Older discussions without source records still show their answers with an **Unverified** label.

In a narrow pane, **Outdated · D02** identifies the changed source. **Attached to** lists the cards you asked from, which can include an earlier discussion. Click a card ID to visit it without changing the working position.

### Ask the same question after an edit

Suppose C02 asked how to name a row in a report. You changed the validation split in D02 from one recording per fold to one participant per fold.

1. Open `/decision C02` and choose **Enter → Ask again**.
2. Check **From** for the original cards and **Also use** for any extra sources, such as D02. **Changed** lists the sources whose context changed. Short confirmations fit above chat. Longer ones open a scrollable page. Press **Esc** to leave without sending.
3. Press **Enter** to ask the original question with current inputs. The answer updates C02. Open **Explore project → View details** to compare it with the earlier answer.

The working position stays put. Follow-ups keep their own status. For a different question, use **More actions → Ask once**. That creates a new card.

**Reply in chat only** means the original answer stayed on the card. Reopen the discussion to check its current inputs before trying again.

**Ask again** appears on a single outdated discussion when the graph can [verify the sources](context-selector.md#notes-and-discussions) and fit the selection. If a source needs review, check that decision first.

In native mode, a reply to a prompt on one note stays with its path. A second note under the same decision can explore a different idea. If a follow-up received an answer from a joint discussion, the graph [checks the other sources too](context-selector.md#notes-and-discussions). Older replies keep their recorded scope. Portable mode keeps the existing chat history, which can include earlier answers.

### What Main sees

The [context selector](context-selector.md) runs independently of Codex. It works with IDs, prerequisite edges and version tags. Both the native and portable adapters use the same selection policy.

All cards share one Codex thread, goal and working directory. With a compatible private server, the module builds a temporary view of the normalized input just before each model request. It leaves the saved transcript intact. The map is a working aid and provides no isolation between branches.

| Action | Effect |
| --- | --- |
| Browse, select for later or open the menu | Local only. No model call. |
| Work from here | Choose the starting cards for future inputs. A running tool keeps its original selection. |
| Type in chat | The original user message stays intact. A separate untrusted data item carries current decisions, revisions and prerequisites. |
| Edit decision | The correction replaces the previous choice. A pending card shows its status and the ID of the edit when both cards are in scope. |
| More actions → Use full conversation | Stop projecting the input. Codex uses its current native history, including any native compaction. |
| Native thread goal | Automatic continuations and `/goal resume` use the saved **Working** cards. A **Next input** preview waits for your next ordinary message. Codex owns the objective, budget, status and command parsing. |
| Manual or automatic compaction | The next native request rebuilds the selection. Up to three short excerpts return automatically. Main can [compare specific cards or carry results across pages](context-selector.md#comparing-results-across-pages). |
| `/side` | Codex can carry earlier history into the side conversation. The decision tool and pending selection stay with the main chat. Close the side conversation to use graph commands again. |
| Resume, [fork](context-selector.md#forking-a-conversation) or new thread | Restore this thread's selection, copy its map to an independent fork, or start empty, respectively. |
| [Edit a previous prompt](context-selector.md#editing-a-previous-prompt) | The native rewind withdraws affected replies and restores earlier rules when their sources survive. Files and saved decisions stay in place. |
| Change model | Recompute the context budget using the active model window. Internal and review agents skip the adapter. |

The private server sends the protocol number, thread and turn IDs, window size and counter, recent assistant turn IDs and checksums of earlier graph selections and review data to the local projection socket. It keeps all user messages, instructions, tool calls and results, pinned items, native summaries and unclassified history. Among the last 4,096 indexed turns, it can omit ordinary assistant messages owned by other cards or superseded choices. Earlier turns without an association stay visible. Tools and summaries can still mention other branches. Switching back restores the native view.

When you compare results, Main can [associate a reply with its source cards](context-selector.md#whose-score-was-083). An older native server receives inline card labels on recovered excerpts. Rebuild it with `scripts/build-composer.sh` and restart to include sources for replies still visible in chat. **Chat only** leaves those associations to the original conversation.

Large graphs prioritize selected cards, then nearby prerequisites. The data budget scales from 1 to 16 KiB. Omitted entries are marked so Main can read details through the existing tool.

**Chat only** appears when a matching private server is unavailable. In this mode the same graph supplies a bounded selection through App Server additional context on ordinary chat requests. Native history stays intact and automatic goal continuations do not receive a fresh projection. The temporary data can remain in the native transcript in this mode.

You can start a native `/goal` on an empty map. The first decisions are available to later requests in the same turn. **Working** moves when the turn finishes successfully. The invitation to organize earlier chat waits for your next ordinary message.

In **Chat only**, Main can [look up the current working cards](context-selector.md#switching-between-portable-and-native-mode) through the decision tool, even on an empty map. When Main returns that lookup’s cursor with a new decision, the graph can follow it at the end of the turn. Without that lookup and cursor, an automatic continuation can record explicit dependencies and the working position stays put. Either way, **Next input** waits for your next message.

After you [return to native mode](context-selector.md#switching-between-portable-and-native-mode), a fresh selection replaces earlier graph data that the adapter can identify. Replies to confirmed portable inputs follow the cards you used at the time. Older entries with no delivery record stay visible. Rebuild the private server to enable this behavior on an existing installation.

### Edit and review

Select a result and press **Enter**. If only one prerequisite can change, **Edit input D01** opens the draft. With two to nine choices, **Edit an input** puts key decisions first. Press the number beside a choice to open it.

Longer lists start with direct inputs, followed by key decisions and then the remaining inputs in order of distance. Type `D01`, `01` or words from the title or decision. Click a match or press **Enter**. In a shared list, a direct input must feed every selected result directly.

Write the change and press **Enter** to preview the path. On a long list, use **↑↓** to read each decision below the list. Longer text scrolls in place. **Esc** returns to your draft. **Enter** sends the edit and the entire previewed path, wherever the cursor is.

The change applies to the shared decision. All affected branches are flagged, including those outside the preview. For this turn, Main can resolve only the correction and the listed checks. If another edit already owns the result, it stays read-only. Your saved working position stays put. To check every affected branch together, choose **Edit decision** directly on the earlier card.

If **Working** shows D52 + D42 and you have no preview, type `/decision` and press **Enter**. **Edit a shared input** lists choices behind both reports. With one editable choice, **Edit shared input D01** opens it directly. Each shared check counts once. **Edit an input for D52** limits the review to that report.

To choose a different pair, type `/decision D52+D42` or use **More actions → Select to combine** on one report and move to the other. Previewing a single card brings back its individual actions.

Already made the change? Click the review count or choose **Review selected paths**. The count covers the whole selection, with shared inputs counted once. If several edits affect all the results, choose one. A result you already checked stays visible as a reference. To check just D52, look for **Review D52 only** under **More actions** or open `/decision D52`. The other branches stay open. You can select up to eight cards. Shared actions require a common input or review.

In a fresh `bin/codex-decision-tree --demo map` session, run `/decision D52+D42` and choose **Edit a shared input**. Type `validation split`, press **Enter** and choose **Split by person**. Press **Enter** to preview 12 checks and again to apply. The two reports share D41. The demo leaves 97 other decisions pending.

In the [four-card demo](workspace.svg), editing D01 highlights D02 and D03 for review. **Review impact** shows the previous and proposed choices, direct and indirect dependents, and cards outside this review. The adapter follows only explicit dependencies, counts each downstream choice once and skips the starting node even in a loop. Pending corrections keep their own review. **Esc** returns to the draft. **Enter → Apply & continue** checks the revisions again and sends the edit to Main.

Main receives the previous choice and review IDs, checks the affected implementation and tests within the requested scope, and can keep, revise or retire each flagged decision. **Review changes** on the edited card shows the current result against the previous version, including after resume. Select **Continue review** for unresolved choices or user constraints. Check chat for implementation results and blockers.

You can also change direction in chat. Suppose you write “Keep each participant in a single fold.” When Main revises the existing split decision, the graph flags the shuffle and validation steps for review. The feature branch stays available. Main can resolve the list in that turn. If you stop midway, open the split card and choose **Review changes → Continue review**. Changing a title, key mark or navigation link leaves downstream choices alone.

Suppose you asked for equal weight per participant in one report and equal weight per window in another. Even with the split selected, Main can look up [the rule for the affected report](validation/README.md#which-report-gets-the-rule) while it checks the change. That lookup leaves your working position alone.

A report can also depend on a choice made on another branch. If Main chose to [show a breakdown below 95% accuracy](validation/README.md#how-much-detail-goes-in-the-report), it can retrieve that choice while reviewing the new score. You can stay on the split card. The reporting policy remains in place.

**Lost citation   D03** under a decision means its original evidence no longer applies. A new D03 report can show [the same score for a different group of people](validation/README.md#same-score-different-people). Keeping the decision preserves its wording and any other valid citations. To check a result that belongs to another working directory, reopen the thread there.

**Result D05 · changed at D03** in Context means an input on D03 changed after Main accepted the report on D05. Stay on D05 and ask Main to update the chart. To check the underlying files, use [the original assignment](handoff.md#recheck-an-accepted-result).

If the mean and the chart both need updating, **Refresh first  D02** points to the mean. Once you accept the new mean, check the chart again. Independent reports can appear together. [See how the order changes](handoff.md#which-report-to-update-first).

If Context shows **Blocked by D06**, use **Enter → Go to D06** to see where the path stopped. A second cause has its own entry. For three or more, open **Other blockers** to see the remaining paths. **Explore project → Return from branch** restores your preview, including any other cards you selected. A card that cites a report from another directory becomes available again there if the report still applies.

An older map can show **Mixed workspaces** where two reports from different directories meet. On that card, choose **Enter → Repair dependencies**. Check which inputs stay, which cited sources need a direct connection and which edges will be removed. **Esc** cancels. **Enter** updates the shared map and flags affected decisions for review. The wording, citations and files stay intact. [See an example](context-selector.md#repairing-an-older-map).

Choose **Continue review** to let Main [check a replacement](validation/README.md#does-the-new-reference-fit) for that decision. You can stay on your working card. Main can keep the wording without adopting the new evidence or revise the decision and cite the new report.

What if you already approved the short report when the threshold moves from 90% to 95%? The report comes back for review even if the instruction “Use the policy for this split” stays word for word the same. Open **Review from D02** on the report to see **Inputs changed** and the two policies. [Try both thresholds](validation/README.md#what-if-the-report-was-already-approved). **Accept locally** shows how many choices need another look and sends nothing to Main.

If the report is [already under review](validation/README.md#what-if-main-has-already-read-the-report) for a format change, it stays there. **Other open reviews** in the edit preview tells you where to find it. A delayed approval based on the old threshold will fail. Main can read your new instruction and finish the same review. A [change limited to the benchmark](validation/README.md#changing-a-shared-rule-during-review) leaves the validation report alone.

To see every branch affected by D01, open the report and choose **Review from D01**. When the map offers a review count for your selection, the full review is under **More actions**. With several edits, pick one under **Review all branches** or **Review changes on this path**. The full list includes the original change and user constraints left without a scope. **Esc** returns to the report. **Enter** asks Main to continue the full review.

To finish just the report, choose **Enter → Review this path** on its pending card. The preview shows which decisions Main can resolve and how many will wait. **Enter** sends that list. **Esc** cancels. Your saved working position stays put.

For example, changing a validation split affects both a confidence interval and a prediction export. [Reviewing the interval](../tests/focused_review.py) checks four choices, including the bootstrap method. The export stays open under the original edit. If Main changes a shared input, every dependent still gets a fresh check. The path option appears when a separate branch can wait. Use the full review for merged trials and user constraints that need a new home.

If you [changed both the split and the reference cohort](../tests/confirmed_report.py), **Review this path** lets you pick either edit. Suppose the report is **Pending under D01** for the split. Choose the cohort change D03 to check its inputs first. The preview marks the report **Read-only**. It stays pending under D01 until you review the split.

You can also open **Review this path** on a confirmed report. Main sees the report and its rules and can resolve just the listed inputs from the chosen edit. Changing an input can put the report up for a fresh review.

You can also confirm the report first and finish checking its inputs later in the same turn. If the report drops the legend, [the remaining review](../tests/review_refresh.py) drops the legend rule and keeps the axis labels. Main can recover that shorter list after Codex compacts the conversation. Your saved work stays where you left it.

Open [the replay](validation/review.html) from a checkout. Step through the example with **Next** or watch it in 24 seconds. Expand **Inspect the request and tool results** to see how the adapter handles a call that tries to approve the export too.

You can [review the validation report while working on the benchmark](validation/README.md#review-validation-while-working-on-the-benchmark). Main receives the validation rules for that review. Your next ordinary message picks up the benchmark and its own rules.

Suppose D03 reports confidence intervals for a metric at D02. You change the split at D01 and retire D02 while the report still needs review. On D03, choose **Review from D01**. The line **D03 pending · via D02** explains how it got there. Main can keep the report and connect it to the new split in one change. Until then, D01 stays outside the report’s context unless another dependency or your selection includes it.

What if you had already approved the report? **Accept locally** records your approval for the inputs you saw. If the metric disappears later, the graph asks Main to check the report and any plots that still depend on it. Your approval stays visible in the review. A plot you already moved to a different metric keeps its place.

The [temporary review data](context-selector.md#what-survives-a-review) stays available throughout that turn. In native mode the next selection leaves out verified old review packets. Your edit stays in the conversation.

If the last decision carrying a user constraint is retired, its exact quote stays in **Review changes**. Main can attach it to a surviving neighbor on the original dependency path, retire it if obsolete, or leave it for later. **View details** shows the active quotes that apply to a card. A related link or shared origin alone cannot carry a quote to another branch.

If the card holding that review also retires, **Review constraints** points to the surviving edit. You can open it from an eligible neighbor even after accepting that decision locally.

Suppose a report survives a change of metric. **1 rule to review** means a previous requirement could still apply. From the report, choose **Enter → Review from D01** to check the original words. **Eligible** lists possible homes for the rule, with the report first if it qualifies. **Esc** returns to the report without sending anything.

**Continue review** tells Main where you opened the review and lets it compare the current choices across branches. Accepting the report alone leaves the rule pending. If you continue in chat, Main can [read the quote and restore it](context-selector.md#when-a-scope-retires) within the current selection.

If validation and test used the same weighting rule and both metrics retire, open one review from either report. Each row pairs the old decision with possible places to keep the rule. For example, `Use a window metric   D02 → D01 D03` gives D02 two candidates. The arrow shows options for review.

Main can keep the rule on validation, drop it for test and leave any other reports pending. It can do this in one change, even if the review moves to another card. If you only restore validation, the test question stays open after a restart.

When validation and test reports share a scoring rule, you can type “For validation only, report window-level F1.” Main can [change just the validation rule](context-selector.md#changing-one-branch-of-a-shared-rule). Selecting the combined report brings both rules back with their respective node IDs. **User rules** in the Context panel shows the scopes and a preview of the quotes when there is room. A compact label such as **I01→D02** associates rule I01 with D02. **All** applies across the project.

To [change the scope](context-selector.md#changing-a-rules-scope), say what to drop and where the new rule applies. For example, “Drop the validation-only scoring rule. Add window-level F1 as a secondary metric on every report.”

When you change an early choice, Main also receives a small snapshot of work worth preserving. It includes available working choices, other prerequisites and a selection of later key or accepted decisions. Main gets the old values of affected decisions for comparison. It can reconnect a valid choice to a different prerequisite under the same ID. For large reviews, it can request remaining entries by review ID. The original impact preview determines which choices need review.

On maps that have never stored a scoped user quotation, the adapter can include up to three recent complete user messages, within 1.5 KiB total, when Codex supplies them. These quotations are historical context. A missing message cannot be recovered from the graph. The adapter keeps these fallback messages in memory only. When Main explicitly records a durable constraint, it stores a short, verified excerpt in the local database. See [user intent](context-selector.md#user-intent) for scope and retention. The portable host can retain additional context in its own transcript.

A question leaves the original decision and its review state intact. Retired entries remain restorable under **Groups → Processed**. Unresolved reviews show **?**. A rejected edit submission restores the original choice and flags unless newer edits supersede them. No project files are automatically rolled back.

### Try an alternative

1. Choose a decision, then **Enter → More actions → Explore alternatives → New alternative**. Save a choice such as SQLite. Repeat for PostgreSQL. To try a different combination, use **Select to combine** on other decisions or notes before saving. Saving captures the map at that revision, the selected cards and their selected note or discussion paths. This step requires neither Git nor a model call.
2. Choose **Open trial**. In tmux, press **Enter** to open a new window from the current repository. Outside tmux, or if your chat is above several repositories, run the displayed `codex-decision-tree --trial THREAD/NUMBER` command from the intended Git checkout with the same `CODEX_HOME`.
3. Type your instruction at the regular Codex prompt. Each trial starts from the repository's **committed HEAD at first launch** in a detached worktree. It gets a separate thread, an independent decision map with the proposed choice, and the saved working selection. The original chat, native goal, reply index and uncommitted files stay behind. **Resume trial** returns to the same worktree. Worktrees share Git history, Codex settings and credentials. Use them only with repositories and tools you trust.

At first launch, the trial inherits current project-wide constraints and quotations attached to the selected decisions and their prerequisites. A selected note or discussion contributes its owner. A quotation covering several branches keeps only its applicable scope. Later changes stay in the thread where you make them. Resuming a trial keeps its own constraints.

Suppose you select a discussion comparing two scoring methods. The adapter checks both methods before reusing the answer. If the second method is outside your selection, its private instructions stay in the original thread. If either method has changed, Main gets the question with an outdated marker. You can still read the answer locally.

Return to the original decision to compare the routes.

| Action | Result |
| --- | --- |
| **Use decision only** | Preview and submit the saved proposal as an edit. No trial files are copied. |
| **Preview merge** | Check the selected cards, outdated replies, proposed file and decision changes, and differences in user constraints. **Enter** applies the merge. **Esc** leaves both checkouts unchanged. |
| **Archive alternative** | Set a trial aside. **Restore alternative** reopens it. Both actions preserve the worktree and history. |

To merge, commit the intended changes in the trial and exit its session first. Both checkouts must be clean. The adapter rechecks both tips, decision revisions, relevant constraints, selected material and patch applicability. If an answer changes or becomes outdated while the preview is open, reopen the preview.

A successful merge stages the committed difference in the original checkout, imports changed decisions, remaps new IDs and requests review by Main. The review uses the original cards you selected when saving the alternative, checked against the project's current constraints. Your next ordinary prompt returns to your working selection.

Discussions and quotations created in the trial stay there. Check the staged files with `git diff --cached` for any effects of a trial-only instruction. If review delivery fails, the staged files and decision update stay available. Use **Review changes** to continue.

Trial worktrees live under `$CODEX_HOME/decisions/THREAD/trials/NUMBER/worktree`. Keep that directory outside the target Git repository. Merging and archiving never delete files from the trial. To keep its detached commits independently, create a Git branch there before removing a worktree.

## Controls

Enter commands in an empty chat composer. The ordinary `bin/codex` launcher leaves tracking dormant in new threads. Type `/` to see the graph command below the built-in matches. Press **↑** from the first match and **Enter** to open the graph. You can also type `/dec` and press **Enter** to open it or **Tab** to complete the command.

| Command | Result |
| --- | --- |
| `/decisions on` | Enable tracking and show the graph above the native composer. |
| `/decision` | Focus the graph and keep chat visible. **Esc** returns focus to chat. |
| `/decision D52` | Jump to a decision in the enabled upper graph. Use `/decision C01` for a note or discussion. A missing ID leaves the preview intact. |
| `/decision D52+D42` | Preview both cards with D52 under the cursor. Use up to eight distinct card IDs joined by `+`. An unavailable card leaves the whole preview intact. |
| `/decisions` | Alias for `/decision`. With tracking dormant, either command opens the read-only map. |
| `/decisions off` | Return this conversation to the official CLI. Other conversations keep their own settings. |
| `/decisions clear` | Clear decisions, requirements and withdrawal notices in this thread, even before the first card. Select **Clear this chat’s map** and press **Enter** to confirm. **Esc** cancels. |
| `/decisions undo` | Restore the map before adding any new decisions, project requirements or withdrawals. The working selection stays empty. |

Clearing hides the current decisions and their attached components and preserves the tracking setting. It leaves chat and other threads alone. Old events remain in the local SQLite log and new IDs continue increasing. Clearing does not request reconstruction. Explicitly enable tracking again if you want the main agent to organize prior choices.

### Return to stock Codex

Only an explicit `/decisions off` marks a thread for native operation. The adapter stops tracking immediately and waits for the current turn and any unsent draft before handing over the terminal. The official CLI resumes the same saved ID with `--no-daemon` so a shared server does not keep the conversation open after disconnect. If no conversation has been saved, it opens an empty native composer. This transition can take a few seconds. Keep in mind that transient UI state and in-memory processes may not survive a resume.

After handoff the adapter exits. The stock process owns input, rendering, the slash menu and its tools. Earlier conversation history and local decisions are preserved. `codex resume <id>` bypasses the adapter altogether for a marked ID and forwards your original options. For a name, picker or `--last`, the launcher needs the resolved ID first.

Codex can replay earlier developer messages and portable context as part of the saved transcript. The tracking rules apply only while the decision tool is available. Stock requests get no new graph data or tools. A `/new` inside the official process stays in that process. When you open the new thread through the launcher, it has its own `/decisions` entry.

To opt back in, exit the stock session, run `codex-decision-tree resume <id>` and enter `/decisions on`. The explicit launcher can also open the picker with `codex-decision-tree resume`. If another app holds the thread, close it there first. Use **Esc** in the map when you want to keep tracking and return to chat.

If you edited an earlier prompt in stock Codex, the graph [checks which turns remain](context-selector.md#returning-from-stock-codex) when you return. Decisions and notes stay in place. Confirmed rewinds also apply to quoted instructions and replies, including after `/compact`. If Codex cannot verify the history, the graph opens read-only. Resume again to retry.

### Project graph

An empty map usually takes three rows. A single decision takes ten when space permits. Its **Actions** menu opens above chat. Adding a second card, note or discussion brings in **Explore project**, zoom and multi-selection. **Enter Connections** shows neighbors alongside the menu. The split stays steady as you move the cursor or switch focus.

The header counts decisions and flags choices that need review or are unavailable. On a narrow screen, a long path shows the selected cards and how many decision texts fit. Press **Enter** for direct connections.

With the graph above chat, **↑ / ↓** recall inputs in the Codex editor. **PgUp / PgDn** scroll the conversation. On a Mac keyboard, use **Fn+↑ / Fn+↓**. When Codex shows **Back to bottom**, press **Esc** to return to the latest reply. With `--no-alt-screen`, use **Ctrl+T** to open the Codex transcript, then page through it. Press **Ctrl+T** again to close it.

Chat keeps its native keys even on an empty prompt. Run `/decision` to move focus to the graph. The text cursor disappears and the graph shows **Esc Chat**. Use **↑ ↓ ← →** to move, **Home / End** to jump to the earliest or latest decision and **Enter** to open [connections](#connections) and actions. **Ctrl+T** opens or closes the list of decisions, notes and replies. **?** shows help. In the timeline, **↑ / ↓** follow time and **← / →** move between key decisions.

In a menu, use **↑ / ↓** to highlight an item, **Enter** to choose it and **Esc** to return. A number opens the matching item directly. For acceptance or a key override, the number highlights the item and **Enter** confirms. Under **More actions**, set the key mark manually or return control to Main. A manual mark takes precedence across revisions and resume.

The adapter follows the [Codex 0.179.0 default bindings](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/tui/src/keymap.rs) for the controls it implements, including [numbered lists](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/tui/src/bottom_pane/list_selection_view.rs). It does not load custom Codex keymaps. Chat retains its own shortcuts, including F6 and workspace leader chords. The adapter's editor accepts one line. Standard editing motions include Ctrl+A/E, Ctrl+B/F, Ctrl+W, Ctrl+U/K and Ctrl+Y.

### Compact sidebar

In `CODEX_DECISIONS_VIEW=sidebar` mode, press **→** in an **empty** composer to focus the sidebar. In a draft, Right stays with the composer. **↑ / ↓** navigate. **Enter** expands groups, edits a pending decision in the bottom editor, or restores an entry in the Processed list. **Space** accepts a pending decision locally. **Esc** hides the sidebar.

Move above the first row or press **Home** to reach sidebar options. Use **← / →** and **Enter** to open the map, switch between groups and branches or adjust the branch view width. Within a branch, **← / →** collapse and expand. At widths under 100 columns, the focused sidebar overlays the right edge of chat.

## How it works

- The launcher runs the stock TUI and starts a private local [Codex App Server](https://developers.openai.com/codex/app-server/) for each connection. Once the TUI enters interactive mode, the first server can start during terminal setup. It receives no requests until the TUI connects and exits with the TUI if unused. The picker and the selected chat each get a separate server. The adapter uses a Unix socket and a pseudoterminal. Only use this module if you trust it with the contents of your session.
- The launcher draws one selectable row at the bottom of the slash menu. The built-in commands keep their default selection. The extra row is available only when the adapter is running. The full command works independently of menu rendering.
- The main agent gets recording rules through `additionalContext` and calls a local MCP tool named `record_decision`. It can choose nested groups. It decides whether there are other reasonable approaches without having to list them. The module uses no monitoring agent or semantic parser. Recording depends on the model following the instructions.
- The launcher registers the MCP tool when it opens a main conversation. That lets you turn tracking on mid-chat. It skips temporary title requests, side conversations and background TUI tasks. The tool checks the thread ID supplied by Codex and rejects calls for other threads or disabled boards. The private server exits at handoff. Use `CODEX_STOCK_ONLY=1` to skip the entire adapter.
- At open, the launcher checks the effective MCP settings for the conversation's directory. An existing `codex_decisions` entry keeps its settings, including `enabled = false`. If the name is reserved, the check fails or the tool fails to start, the graph is read-only. You can still browse with `/decision` and return to chat with **Esc**. The launcher sends no new graph context. Resolve the conflict and resume the thread to recover the saved tracking setting. Use `/decisions off` to switch to stock Codex.
- Corrections use `turn/steer` with the active turn ID or `turn/start` when idle. The user message carries the action and ID on one line and the user's text on the next. A separate untrusted `decision_event` entry carries the earlier state. The agent updates the same ID with the latest revision and the corrected choice. If submission fails, the original entry returns to **Pending** unless a newer edit has superseded it.
- Each board uses `$CODEX_HOME/decisions/<thread-id>/board.sqlite3`, defaulting to `~/.codex/decisions/`. This local plaintext database stores scoped [user quotations](context-selector.md#user-intent), notes and the first 16,000 characters of replies to map questions. Portable selections and temporary action data leave checksums tied to their delivery turns.
- Both modes store dependency versions and up to 400 characters of each associated final reply. Long replies keep the opening and conclusion, an item ID when available and a checksum. In native mode Main can [expand a current excerpt](context-selector.md#reading-a-long-answer) from the same Codex transcript. The adapter adds optional columns as needed. It leaves entries from the [original Rust patch](https://github.com/1ring2rta/codex-decision-tree/tree/ce6d047) in place.

- Both modes store relative paths from completed Codex patches in the same database. The path index contains no file contents or diffs. It skips paths outside the working directory, hidden configuration such as `.env` and `.git`, and unknown or oversized change events. A filename itself may disclose project details. The ordinary Codex transcript can contain the full tool exchange.

## Compatibility

The project graph supports portable and native composition with the official Linux x86-64 CLI **0.179.0** and **0.180.0**. The launcher follows the selected executable across upgrades. It checks the executable identities, standalone manifest, linked helpers and local protocol version before using a private server. A mismatch selects portable mode. Older single-server installations under `dist/composer/` still work with their original executable.

The launcher connects the TUI to a local server through `--remote`, even before you enable tracking. On both tested versions this connection leaves out the `codex_tui` tools for managing threads and worktrees. The official CLI showed the same behavior over a local socket without the graph. Use `/decisions off` to return to the stock tool set for this thread. Earlier messages stay in its history.

Native thread goal syntax follows the current Codex model catalog. Catalogs offering Persistent mode may interpret `/goal <text>` as a literal user message. Changes to experimental App Server context fields, MCP thread metadata, terminal escapes or keyboard handling may require adapter changes. This is an independent launcher, outside the built-in Codex plugin catalog.

Use a local interactive session. Piped commands, `exec`, `agents`, explicit remote or cloud sessions, `--worktree`, `--add-dir`, and administrative commands go directly to the official CLI. For an incompatible CLI, bypass the adapter and report the CLI version, terminal type and reproduction steps. After forcibly closing the terminal, allow the previous local server to exit before reopening the same thread.

### Terminal images

Open `/decision` and choose **Enter → Zoom out**. Look for **Pixel map** at the top. The graph follows the arrows and pointer in the terminal. The inspector and chat use the terminal font. On a large map through tmux, rapid movements update the markers first. The highlighted paths return as soon as you pause. A stationary map sends no frames.

**VS Code with tmux**. Turn on [terminal.integrated.enableImages](https://code.visualstudio.com/docs/terminal/advanced#_image-support). Attach from one VS Code terminal, with a single pane and the status line at the bottom or off. If the header says **Nodes only**, choose **Enter → Explore project → Pixel map → Allow live map**. If VS Code does not respond, detach and reattach from a new terminal, then choose **Try live map**.

This option temporarily enables [tmux passthrough](https://man.openbsd.org/tmux.1#allow-passthrough) for the focused map. Any program in the pane can use passthrough during that time. The adapter checks for a reply from the attached terminal before sending images. Opening a menu, pressing **Esc** to return to chat, a failed check or a normal exit restores the previous pane setting. **Enter → Explore project → Pixel map → Nodes only** turns off the option. To opt in for a single launch, use `CODEX_DECISIONS_TMUX_IMAGES=1 bin/codex-decision-tree`.

While a confirmed live map is open, a temporary tmux control command listens for window switches and copy mode. On return the adapter checks the client and restores the image. It leaves key bindings, hooks and global focus settings alone. If tmux sends no notification, as can happen when switching sessions, move the cursor to refresh the map.

The Linux host running the CLI needs the optional Cairo runtime (`libcairo.so.2`, packaged as `libcairo2` on Debian and Ubuntu). **Enter → Explore project → Pixel map** shows the active protocol or explains why only the nodes are visible.

| Connection | How the overview is drawn |
| --- | --- |
| VS Code integrated terminal | Turn on [terminal.integrated.enableImages](https://code.visualstudio.com/docs/terminal/advanced#_image-support) in Settings and open a new terminal. Once the image addon reports support, the map uses cell-sized PNGs, including on a remote PTY with no pixel measurements. |
| Kitty or Ghostty | The [Kitty graphics protocol](https://sw.kovidgoyal.net/kitty/graphics-protocol/) places a separate selection layer over the fixed map. |
| iTerm2 or WezTerm | The adapter sends [inline PNGs](https://iterm2.com/documentation-images.html) in bands so an arrow key can update only the bands that changed. |
| A terminal advertising SIXEL | The map uses SIXEL when the host also supplies cell dimensions. |
| tmux | Native SIXEL needs one compatible client and whole-cell pixel dimensions. It leaves passthrough unchanged. The VS Code option above also works when tmux reports a cell size of 0×0 or fractional pixel widths. |
| Other terminals, missing Cairo or oversized images | **Nodes only** keeps the same navigation, colors and inspector. **◉** marks your selection. **○** marks a note or discussion. |

To compare the two views in VS Code, try `bin/codex-decision-tree --demo map` outside tmux. Then run `CODEX_DECISIONS_GRAPHICS=text bin/codex-decision-tree --demo map` to force text for that run. In each demo, open `/decision D52` and choose **Enter → Zoom out**. Both demos use temporary projects.

### Resume with explicit permissions

To review a project in read-only mode, run `bin/codex resume --last -s read-only -a on-request`. Check **Configuration** in `/status`. A thread ID and the startup picker work too. Omitting either flag keeps the thread's saved value for that setting.

On the two local releases above, the official TUI rejects these options when connected over a socket. The adapter passes `-s` (`--sandbox`) and `-a` (`--ask-for-approval`) to the local App Server in the initial open request. It checks the returned thread, sandbox mode and approval setting before showing the result. A later `/resume` loads the other thread's own settings. A change made through `/permissions` takes precedence over the original flags at handoff.

The adapter leaves presets, profiles, conflicting options and unrecognized releases to the CLI's own argument handling. If the CLI rejects a combination over the local socket, use `CODEX_STOCK_ONLY=1 bin/codex resume <id>` with your required options for one stock launch. The saved graph setting stays intact.

## Tests

Run from an installed checkout. The terminal tests use isolated temporary homes, an isolated tmux server and a scripted localhost Responses provider. They exercise the real TUI, including mid-turn steering. They do not assess a live model's judgment.

Check the installed adapter with `scripts/build-composer.sh --check`. For the two-directory review, run `python3 tests/workspace_review.py bin/codex --compose` with **Native composition**. Append `--portable` for **Chat only**. The `--compose` flag loads a test model catalog. The test checks the adapter by inspecting the request after a decision write.

```sh
python3 -IS tests/selector.py
python3 -IS tests/handoff_test.py
python3 -IS tests/handoff_changes_test.py
python3 -IS tests/plan_file_test.py
python3 -IS tests/result_test.py
python3 -IS tests/result_sources_test.py
python3 -IS tests/refresh_test.py
python3 -IS tests/verify_inputs_test.py
python3 tests/core.py
python3 tests/alternatives.py
python3 tests/compose.py
python3 tests/preview.py
python3 tests/launcher.py
python3 -IS tests/host_install.py
python3 tests/workspace_input.py
python3 tests/workspace_layout.py
python3 tests/graphics_test.py
python3 tests/continuity.py
python3 tests/intent.py
python3 tests/history.py
python3 tests/intent_review.py
python3 tests/shared_intent.py
python3 tests/intent_resolution.py
python3 tests/record_pages_test.py
python3 -IS tests/review_result_test.py
python3 tests/graph_request.py
python3 -IS tests/recall.py
python3 -IS tests/reply_detail_test.py
python3 tests/material.py
python3 tests/harness.py bin/codex
python3 tests/late_start.py bin/codex
python3 tests/late_start.py bin/codex --enable code_mode_only
python3 tests/branch_intent.py bin/codex
python3 tests/release_history.py bin/codex
python3 tests/address.py bin/codex --compose
python3 tests/return_result.py bin/codex --compose
python3 tests/context_budget.py bin/codex
python3 tests/decision_budget.py bin/codex
python3 tests/material_budget.py bin/codex
python3 tests/demo.py
python3 tests/workspace.py bin/codex
python3 tests/steer.py bin/codex
python3 tests/continuity.py bin/codex --compose
python3 tests/goal_resume.py bin/codex --compose
python3 tests/goal_start.py bin/codex-decision-tree --compose
python3 tests/goal_start.py bin/codex --compose --enable code_mode_only
python3 tests/goal_start.py bin/codex-decision-tree --compose --warm
python3 tests/goal_edit.py bin/codex --compose
python3 tests/goal_review.py bin/codex --compose
python3 tests/long_project.py bin/codex
python3 tests/branch_recall.py bin/codex
python3 tests/reply_sources.py bin/codex
python3 tests/reply_sources.py bin/codex --reverse --diversion
python3 tests/joined_scores.py bin/codex
python3 tests/long_reply.py bin/codex
python3 tests/compare_replies.py bin/codex
python3 tests/compare_originals.py bin/codex
python3 tests/compare_originals.py bin/codex --large
python3 tests/validation_report.py bin/codex
python3 -IS tests/patch_path_test.py
python3 -IS tests/patch_page_test.py
python3 tests/implementation.py bin/codex
python3 tests/implementation.py bin/codex --long --portable
python3 tests/patch_ownership.py bin/codex --compose
python3 tests/inline_file.py bin/codex --compose
python3 tests/shared_file.py bin/codex
python3 tests/shared_file.py bin/codex --separate --portable
python3 tests/derived_file.py bin/codex --portable
python3 tests/branch_input.py bin/codex --portable
python3 tests/branch_input.py bin/codex --portable --by-person --enable code_mode_only
python3 tests/patch_pages.py bin/codex --portable
python3 tests/patch_pages.py bin/codex --portable --files-only --enable code_mode_only
python3 tests/patch_review.py bin/codex --portable
python3 tests/patch_review.py bin/codex --portable --chat --enable code_mode_only
python3 tests/reused_file.py bin/codex --portable
python3 tests/chat_review.py bin/codex
python3 tests/return_order.py bin/codex --compose --portable
python3 tests/return_changes.py bin/codex --compose --portable
python3 tests/evidence_order.py bin/codex --compose --portable
python3 tests/review_reports.py bin/codex --portable --interrupt-read --strict
python3 tests/review_reports.py bin/codex --portable --graph --long
python3 tests/replacement_result.py bin/codex --portable --graph --match --interrupt-read
python3 tests/review_path.py bin/codex
python3 tests/focused_review.py bin/codex --compose --portable
python3 tests/confirmed_report.py bin/codex --compose --portable
python3 tests/review_refresh.py bin/codex --compose --portable
python3 tests/constraint_route.py bin/codex
python3 tests/recover_rule.py bin/codex
python3 tests/shared_recovery.py bin/codex
python3 tests/resolve_paths.py bin/codex
python3 tests/resolve_paths.py bin/codex --combined
python3 tests/compare_candidates.py bin/codex
python3 tests/review_budget.py bin/codex
python3 tests/review_handoff.py bin/codex
python3 tests/reconnect.py bin/codex
python3 tests/rewind.py bin/codex
python3 tests/offline_rewind.py bin/codex
python3 tests/offline_rewind.py bin/codex --read-only
python3 tests/partial_fork.py bin/codex
python3 tests/side_chat.py bin/codex
python3 tests/stock_handoff.py bin/codex
python3 tests/server_config.py bin/codex
python3 -IS tests/resume_flags_test.py
python3 tests/resume_settings.py bin/codex
python3 tests/resume_navigation.py bin/codex
python3 tests/resume_navigation.py bin/codex --change
python3 tests/resume_navigation.py bin/codex --empty
python3 tests/resume_patch.py bin/codex
python3 tests/resume_patch.py bin/codex --enable code_mode_only
python3 tests/terminal.py bin/codex
python3 tests/terminal.py bin/codex --test-resume
python3 tests/terminal.py bin/codex --test-trial
python3 tests/trial_context.py bin/codex
python3 tests/trial_context.py bin/codex --rewind
python3 tests/terminal.py bin/codex --test-trial-sidebar
python3 tests/terminal.py bin/codex --enable code_mode_only
python3 tests/terminal.py bin/codex --portable
python3 tests/perf.py /absolute/path/to/official/bin/codex bin/codex
```

The test matrix is a template. To run it in GitHub Actions, copy `.github/tests.yml` to `.github/workflows/tests.yml` in your repository.

For a portable installation, use the terminal commands in the [test matrix](../.github/tests.yml). For example, `python3 tests/compare_replies.py bin/codex --portable` checks that this adapter declines a native history read. The full comparison and `validation_report.py` need native composition. Keep `--compose` on the goal commands to load their test catalog. In the continuity command, replace `--compose` with `--portable`. Run portable tests with an official executable that has no matching private server. If you built the optional server, use `CODEX_DECISIONS_CLI` to select a different official installation for that test.

With a matching private server and a second official CLI that runs in portable mode, run `python3 tests/host_switch.py bin/codex /path/to/second/bin/codex`. The test checks which messages reach the provider after each switch.

To verify an upgrade, build both private servers and pass the second official executable to the resume tests.

```sh
other=/path/to/second/bin/codex
python3 tests/goal_resume.py bin/codex --compose --resume-with "$other"
python3 tests/goal_review.py bin/codex --compose --resume-with "$other"
python3 tests/continuity.py bin/codex --compose --resume-with "$other"
python3 tests/reconnect.py bin/codex --resume-with "$other"
python3 tests/shared_recovery.py bin/codex --resume-with "$other"
python3 tests/compare_replies.py bin/codex --resume-with "$other"
python3 tests/compare_originals.py bin/codex --large --resume-with "$other"
python3 tests/resolve_paths.py bin/codex --resume-with "$other"
python3 tests/rewind.py bin/codex --resume-with "$other"
```

These tests inspect model requests for the goal, user rules, review scope, recovered working cards and [rewound prompts](context-selector.md#editing-a-previous-prompt). To start in portable mode, replace `--compose` with `--portable` for continuity and add `--portable` for goal review, reconnect and rewind.

The performance probe compares stock Codex, the dormant adapter and active tracking at 148 × 38. It measures time to first model label, one second of idle process-tree CPU and output, proportional memory, and echoed input for 32 keystrokes. The dormant adapter still handles slash commands. After `/decisions off`, stock Codex handles the session.

The graph repaints changed rows and checks the tracking flag once per frame. The extra display process defaults to at most four Tokio workers and, on builds using prefixed jemalloc, two arenas. Existing `TOKIO_WORKER_THREADS` and `_RJEM_MALLOC_CONF` values take precedence. These defaults apply only to the display process.
