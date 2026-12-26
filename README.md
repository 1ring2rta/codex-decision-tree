# Codex Decision Tree

Explore a project through the choices Codex made on your behalf. The full-screen map lets you follow a dependency, compare ideas and continue from a specific decision. A compact sidebar keeps pending choices within reach in the official Codex CLI on Linux. It runs locally. The portable launcher uses the official CLI. An optional private App Server lets the map shape each model request, including automatic goal continuations.

[Quick start](#quick-start) · [Upstream feature proposal](https://github.com/openai/codex/issues/70469) · [Install](#install) · [Decision graph](#decision-graph) · [Controls](#controls) · [Compatibility](#compatibility) · [Tests](#tests)

## We held out the wrong thing

I got **98.48%** validation accuracy with logistic regression. Then I noticed the first entry in the decision sidebar.

> D01 · Split by window

I’d asked Codex to train an activity classifier on [UCI HAR](https://doi.org/10.24432/C54S4K). I’d left out who would be carrying the phone.

![Codex CLI with the decision sidebar open. D01 splits recordings by window, so the same user can appear in training and validation.](docs/validation/assets/sidebar.png)

Each row covers 2.56 seconds of motion. With a random split, part of my walk could teach the model how to recognize the rest of my walk. I wanted to know how well it would work for someone who’d just installed the app.

We built **Codex Decision Tree** so I could go back to that choice. I opened `/decisions`, selected D01 and chose **Edit decision**.

> Split by person. Hold out three people per fold.

Codex dropped the window shuffle. The 561 features and the scoring rule stayed the same.

![The revised graph shows the split by person, the original accuracy metric and the original features. The shuffle has been retired.](docs/validation/assets/after.png)

I retrained the model. Across the same 7,352 windows, accuracy fell to **93.85%**.

Participant 14 had 59 windows labeled “walking.” The first model got 57 right. Once I held that person out, the classifier called **all 59** “upstairs.”

![Participant 14. Correct walking predictions fell from 57 out of 59 to zero.](docs/validation/assets/walks.png)

I checked the other 20 participants. Between them they had 1,167 walking windows.

The model didn’t call a single one “upstairs.”

*[UCI HAR](https://doi.org/10.24432/C54S4K) by Reyes-Ortiz et al. ([CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)). Terminal replay with scripted replies. Scores from the [training run](docs/validation/).*

[Download the interactive article](https://raw.githubusercontent.com/1ring2rta/codex-decision-tree/main/docs/validation/article.html) · [PDF](docs/validation/article.pdf) · [Reproduce the results](docs/validation/)

## Quick start

Start with `/decisions`. Choose **Turn on tracking** in an empty map, then describe your project in chat. Reopen the map with `/decisions`. Move with the **arrow keys**, press **Enter** for actions and **Esc** to go back.

The main agent records a decision only when you left a choice open and another reasonable approach would materially change the direction of the project or what you receive. For example, a request for a notebook app could lead to a private offline notebook or a shared workspace. If you requested an offline notebook, that constraint is already settled. Clarification questions, routine implementation details, progress and results stay in chat. A task can finish with no decisions to review.

```text
  D01   Actions
  Keep notebooks on this device.
  ─────────────────────────────────────────────
  › 1. Work from here
    2. Edit decision
    3. Accept locally
    4. View details
    5. Ask once
    6. More actions ›
    7. Explore project ›
  ─────────────────────────────────────────────
  Chat and /goal will use D01. Return to the Codex prompt.
```

- **Work from here** returns to the native composer. Keep typing as usual. The working position follows new decisions automatically. Browsing leaves it alone.
- **Ask once** saves a question and reply under the card without changing the working position.
- **Edit decision** lets you change course. If Main already identified concrete alternatives, choose a draft or **Other** to write your own. Otherwise the editor opens directly.
- **More actions → Explore alternatives** compares drafts locally. Open a trial when you want a separate Codex session and Git worktree.
- **Accept locally** moves the decision to **Processed** without sending a message or authorizing work.

```text
  > D01 Keep notebooks on this device.
  › 1. Sync private notebooks across devices.
    2. Share notebooks with a team in real time.
    3. Other (type your own)

  ↑↓ Choose   Enter preview   Esc cancel
```

Choosing an option fills the editor. Revise the draft and press **Enter**. A key decision or one with dependents opens an impact preview. Other edits go straight to Main. Once submitted, the correction replaces the choice under the same ID in **Processed**. Its previous reason, impact and suggested replacements disappear. The original stays in local history.

## Install

Use Linux, an official standalone Codex executable, Bash, Python 3.11 or later with pip, and a UTF-8 terminal. Pass the executable path you normally use for updates. A stable symlink to the managed package works well.

```sh
git clone https://github.com/1ring2rta/codex-decision-tree.git
cd codex-decision-tree
scripts/install.sh /absolute/path/to/official/bin/codex
bin/codex
```

Use `bin/codex-decision-tree` to open the adapter explicitly, including for previously disabled threads. The previous `bin/codex-decisions` command remains available as an alias. The installer creates a link and installs the pinned Python dependency under `dist/`. It leaves the upstream package, shell profile and Codex configuration files alone. To use the regular `codex` command in this shell, run `export PATH="$PWD/bin:$PATH"` from the checkout. To use a different executable for one invocation, set `CODEX_DECISIONS_CLI` to its absolute path.

- **Bypass once** with `CODEX_STOCK_ONLY=1 bin/codex`.
- **Disable the module** with `touch dist/disabled`. Remove that flag to re-enable it.
- **Uninstall** by removing the checkout's `bin` directory from your PATH and deleting the checkout. Existing decision history remains in your Codex home.

### Optional native composition

Install the launcher first. For the verified Linux x86-64 Codex 0.179.0 standalone package, use a Rustup toolchain matching the upstream release (1.99.1), a C/C++ build toolchain, pkg-config, OpenSSL development headers, CMake, Git, curl and binutils. Allow space for a local Rust build.

```sh
scripts/build-composer.sh
python3 tests/terminal.py bin/codex --compose
```

This builds a private server under `dist/composer/` and reuses the installed official helpers. The official executable still runs the TUI and all stock handoffs. The build verifies the release archive and the prebuilt V8 files. The source adapter looks for a single normalized model-input site. It stops on ambiguous or missing matches. A different release can be tried with `scripts/build-composer.sh VERSION ARCHIVE_SHA256` and its matching official installation. Compilation and the model-input tests are both needed to establish compatibility.

## Decision graph

Use `/decisions on` to enable tracking for this thread. If there is no graph yet, the main agent gets a one-time instruction on its next turn to organize earlier choices from the available conversation. It can add links and key marks to existing IDs. It should only recover decisions it actually made and leave uncertain gaps empty. No extra model call runs when you enable tracking.

The heavier outline follows your selection. **★** marks a decision that steers the project or constrains many later choices. Cards share screen space for their text. Key cards show the impact when there is room. Select **View details** for the full choice, reasoning and consequences.

The selected decision is the reference point. Its prerequisites and work origins sit to the left. Decisions that depend on it or grew out of it sit to the right. Immediate neighbors are one column away. Indirect neighbors use the shortest path in each direction. A feedback loop counts as one unit, and all its cards share a column. Related links leave distances unchanged.

When two paths reach the same card, the shorter path sets its distance. An arrow on the longer path can point vertically or back toward the cursor. Follow the arrowheads to read the direction of each connection. Other branches keep their own dependency order. **Enter → Explore project → Next frontier** visits branch ends wherever they appear.

Wide maps open at the right edge with no fixed column limit. Scrolling moves the entire map through consecutive columns. The heading `2–4 / 5` means columns 2 through 4 of 5 are visible. The right edge of the screen may show an intermediate step when you scroll back.

Use **← →** to move through cards. In terminals that forward mouse events you can drag the thumb below the map, click the track, or scroll horizontally. A regular wheel also works over the track. The preview follows the visible selection while the saved working position stays unchanged. Opening a specific card from the sidebar keeps it in view. Mouse reporting is scoped to the scrollable map.

```text
  ╭★ D01 Runtime ─── ✓╮     ╭★ D02 Framework ─ ✓╮      ┏◇ D03 Server ━━━━━ ○┓
  │ Use Python.       │━━━━▶│ Use FastAPI.      │━━━━━▶┃ Use Uvicorn.       ┃
  ╰───────────────────╯     ╰─ From D01 ────────╯╌╮    ┗━ From D02 ━━━━━━━━━┛
                                                  ╎    ╭◇ D04 Docs ─────── ○╮
                                                  ╰╌╌╌▷│ Publish examples.  │
                                                       ╰─ Derived from D02 ─╯
```

| Connection | Meaning | Effect on Main |
| --- | --- | --- |
| **━▶ Dependency** | A prerequisite points to the choice it affects. | Includes the prerequisite in context and propagates review downstream. |
| **╌▷ Derived from** | A work card led to a new decision. | Extends the path on the map. The source alone adds no context or review. |
| **┄┄ Related** | A navigation link connects choices worth comparing. | Leaves the path, context and review unchanged. |

**Derived from** saves the explicit work cards at the start of the turn, including combined cards and one-time questions. Moving the cursor, changing the next working position, editing a decision or saving a duplicate leaves its origin intact. Full conversation mode has no implicit origin. Notes and discussions share their owner's column. Older entries without recorded origins remain unconnected unless their sources are known. The **Led to** row shows the reverse direction. Use **Explore project → Follow link** to visit a connection.

### Review a suggested link

When Main notices that two decisions share a specific rule or tradeoff, it can propose a missing link with a short reason. A **Suggested link** prompt appears in the sidebar and above the map. Open **Enter → Review link** to compare both cards. Choose **Add link** or **Dismiss suggestion** and confirm with **Enter**. **Esc** leaves it pending.

Suggestions use the existing decision tool. There is no background model or automatic text matching. Main may miss a connection. Each decision can have one pending suggestion. A dismissal applies to both directions while the decisions stay the same. Editing a choice or its prerequisites invalidates old suggestions. Accepting a suggestion adds a local navigation link and sends no message.

### Preview the next turn

Move the cursor to see **Context** on the right or below the graph on smaller screens. **●** marks selected decisions and **↳** marks their prerequisites. **Feeds** lists direct dependents. **Derived from**, **Led to** and **Related** explain the other connections. Only prerequisites automatically enter the selection.

**Working** identifies the saved position. **Preview** shows what choosing **Work from here** would send, including cards selected to combine. **+** and **−** show which decision IDs would enter or leave the current selection. Browsing makes no model call and leaves the working position unchanged.

The panel flags decisions awaiting review, IDs sent without text and material that exceeds the budget. **Indexed replies** estimates how many attributed replies may be kept, omitted or recalled. The native adapter checks the actual request before applying the plan. **Chat only** keeps the full history.

Use **Explore project → Read all** to scroll through every choice, note and saved reply together. Return with **Esc** to keep your selection. The same menu offers compact cards, a timeline and navigation to open or key decisions.

### Work from any card

Select D03 and press **Enter → Work from here**. The sidebar shows **Working · D03**. Type your next instruction in the regular Codex composer. To bring D04 into the same request, select D04, choose **More actions → Select to combine**, move back to D03 and choose **Work from 2 cards**. Up to seven extra cards can join the current card.

The working position follows new decisions at the end of a successful turn. If D03 leads to parallel decisions D05 and D06, the sidebar changes to **Working · D05 + D06**. A new D07 that depends on both advances the selection to **D07**. If D07 depends only on D05, D06 stays selected alongside D07. The next request uses the updated position, including after resume.

An interrupted turn, **Ask once**, an edit or a review leaves your working position alone. An explicit selection made during a turn wins. Choose **Use full conversation** to leave the selection empty. If a turn would require more than eight cards, the sidebar reports it and keeps your previous selection.

For example, selecting D03 in the diagram includes D02 and D01. Selecting D04 alone leaves out D02. Combining D03 and D04 includes both choices and one copy of each prerequisite of D03. The preview in the actions menu shows the context IDs. Cycles terminate. Only solid dependency edges add prerequisites. Dotted references remain available for navigation.

**More actions → Add a note** saves an alternative, reference or file path locally. A path does not open a file. Select a note or discussion to include its parent decision and up to four cards on that path. Each path is capped at 2,600 characters. **Ask once** opens a separate editor for a single question. Notes and discussion replies use C IDs and stay separate from D decisions.

### What Main sees

The [context selector](docs/context-selector.md) runs independently of Codex. It works with IDs, prerequisite edges and version tags. Both the native and portable adapters use the same selection policy.

All cards share one Codex thread, goal and working directory. With a compatible private server, the module builds a temporary view of the normalized input just before each model request. It leaves the saved transcript intact. The map is a working aid and provides no isolation between branches.

| Action | Effect |
| --- | --- |
| Browse, select for later or open the menu | Local only. No model call. |
| Work from here | Set the starting cards and follow their new branches. The current turn keeps its starting selection. |
| Type in chat | The original user message stays intact. A separate untrusted data item carries current decisions, revisions and prerequisites. |
| Edit decision | The correction replaces the previous choice. The edit event carries the earlier revision and review IDs. Decisions awaiting review contribute their ID and status only. |
| Use full conversation | Stop projecting the input. Codex uses its current native history, including any native compaction. |
| Native thread goal | Automatic continuations use the selected position. The launcher leaves the objective, budget, status and command parsing to Codex. |
| Manual or automatic compaction | The next request rebuilds the selection and can recover up to three short relevant reply excerpts absent from the new window. |
| Resume, fork or new thread | Restore this thread's selection, copy its map to an independent fork, or start empty, respectively. |
| Change model | Recompute the context budget using the active model window. Internal and review agents skip the adapter. |

The private server sends only a protocol number, thread ID, turn ID, window size and window counter to the local projection socket. It keeps all user messages, instructions, tool calls and results, pinned items, native summaries and unclassified history. It can omit ordinary assistant messages owned by other decisions or superseded choices among the last 4,096 indexed turns. Earlier turns without an association stay visible. Tools and summaries can still mention other branches. Switching back restores the native view. Large graphs prioritize selected cards, then nearby prerequisites. The data budget scales from 1 to 16 KiB. Omitted entries are marked so Main can read details through the existing tool.

**Chat only** appears when a matching private server is unavailable. In this mode the same graph supplies a bounded selection through App Server additional context on ordinary chat requests. Native history stays intact and automatic goal continuations do not receive a fresh projection. The temporary data can remain in the native transcript in this mode.

### Edit and review

Editing D01 in the example highlights D02 and D03 for review. **Review impact** shows the previous and proposed choices, direct and indirect dependents, and cards outside this review. The adapter follows only explicit dependencies, counts each downstream choice once and skips the starting node even in a loop. Pending corrections keep their own review. **Esc** returns to the draft. **Enter → Apply & continue** checks the revisions again and sends the edit to Main.

Main receives the previous choice and review IDs, checks the affected implementation and tests within the requested scope, and can keep, revise or retire each flagged decision. **Review changes** on the edited card shows the current result against the previous version, including after resume. **Continue review** sends only unresolved choices. Updates require Main to call the tool. Check chat for implementation results and blockers. A completed decision review alone says nothing about test results.

A question leaves the original decision and its review state intact. Retired entries remain restorable under **Groups → Processed**. Unresolved reviews show **?**. A rejected edit submission restores the original choice and flags unless newer edits supersede them. No project files are automatically rolled back.

### Try an alternative

1. Choose a decision, then **Enter → More actions → Explore alternatives → New alternative**. Save a choice such as SQLite. Repeat for PostgreSQL. To try a different combination, use **Select to combine** on other decisions or notes before saving. Saving captures the map at that revision, the selected cards and their selected note or discussion paths. This step requires neither Git nor a model call.
2. Choose **Open trial**. In tmux, press **Enter** to open a new window from the current repository. Outside tmux, or if your chat is above several repositories, run the displayed `codex-decision-tree --trial THREAD/NUMBER` command from the intended Git checkout with the same `CODEX_HOME`.
3. Type your instruction at the regular Codex prompt. Each trial starts from the repository's **committed HEAD at first launch** in a detached worktree. It gets a separate thread, an independent decision map with the proposed choice, and the saved working selection. The original chat, native goal, reply index and uncommitted files stay behind. **Resume trial** returns to the same worktree. Worktrees share Git history, Codex settings and credentials. Use them only with repositories and tools you trust.

Return to the original decision to compare the routes.

| Action | Result |
| --- | --- |
| **Use decision only** | Preview and submit the saved proposal as an edit. No trial files are copied. |
| **Preview merge** | Inspect the target, commits, file statistics and decision changes before pressing **Enter**. **Esc** leaves both checkouts unchanged. |
| **Archive alternative** | Set a trial aside. **Restore alternative** reopens it. Both actions preserve the worktree and history. |

To merge, commit the intended changes in the trial and exit its session first. Both checkouts must be clean. The adapter rechecks both tips, the decision revisions and patch applicability. An overlapping change can block the merge. A successful merge stages the committed difference in the original checkout, imports changed decisions, remaps new IDs and requests review by Main. Trial discussions remain separate. Inspect `git diff --cached` before committing. If review delivery fails, the staged files and decision update stay available. Use **Review changes** to continue.

Trial worktrees live under `$CODEX_HOME/decisions/THREAD/trials/NUMBER/worktree`. Keep that directory outside the target Git repository. Merging and archiving never delete files from the trial. To keep its detached commits independently, create a Git branch there before removing a worktree.

## Controls

Enter commands in an empty chat composer. New threads start with the command available and tracking dormant. Type `/` to see `/decisions` below the built-in matches. Press **↑** from the first match and **Enter** to open the graph. You can also type `/dec` and press **Enter** to open it or **Tab** to complete the command.

| Command | Result |
| --- | --- |
| `/decisions on` | Enable tracking for the current thread and show the compact sidebar. |
| `/decisions` | Open the full-screen project graph. Tracking can stay off while you browse. |
| `/decisions off` | Return this conversation to the official CLI. Other conversations keep their own settings. |
| `/decisions clear` | Ask to clear all decisions in this thread, including processed entries. Select **Clear this chat’s map** and press **Enter** to confirm. **Esc** cancels. |
| `/decisions undo` | Restore the last clear before a new decision is added. |

Clearing hides the current decisions and their attached components and preserves the tracking setting. It leaves chat and other threads alone. Old events remain in the local SQLite log and new IDs continue increasing. Clearing does not request reconstruction. Explicitly enable tracking again if you want the main agent to organize prior choices.

### Return to stock Codex

Only an explicit `/decisions off` marks a thread for native operation. The adapter stops tracking immediately and waits for the current turn and any unsent draft before handing over the terminal. The official CLI resumes the same saved ID with `--no-daemon` so a shared server does not keep the conversation open after disconnect. If no conversation has been saved, it opens an empty native composer. This transition can take a few seconds. Keep in mind that transient UI state and in-memory processes may not survive a resume.

After handoff the adapter exits. The stock process owns input, rendering, the slash menu and its tools. Earlier conversation history and local decisions are preserved. `codex resume <id>` bypasses the adapter altogether for a marked ID and forwards your original options. For a name, picker or `--last`, the launcher needs the resolved ID first.

To opt back in, exit the stock session, run `codex-decision-tree resume <id>` and enter `/decisions on`. The explicit launcher can also open the picker with `codex-decision-tree resume`. If another app holds the thread, close it there first. Use **Esc** in the map when you want to keep tracking and return to chat.

### Full-screen graph

Use the arrows to navigate cards, **Enter** to open a numbered list or choose an item, and **Esc** to return. A number opens the matching item directly. For sensitive changes such as acceptance or a key override, the number highlights the item and **Enter** confirms. **More actions** lets you set the key mark manually or return control to Main. A manual mark takes precedence across revisions and resume.

Inside the graph, **Ctrl+T** opens or closes the project transcript. **↑ / ↓** scroll, **Page Up / Page Down** move a page and **Home / End** jump to either end. **?** shows help. Inside the timeline, **↑ / ↓** follow time and **← / →** move between key decisions.

The adapter follows the [Codex 0.179.0 default bindings](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/tui/src/keymap.rs) for the controls it implements, including [numbered lists](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/tui/src/bottom_pane/list_selection_view.rs). It does not load custom Codex keymaps. Chat retains its own shortcuts, including F6 and workspace leader chords. The adapter's editor accepts one line. Standard editing motions include Ctrl+A/E, Ctrl+B/F, Ctrl+W, Ctrl+U/K and Ctrl+Y.

### Compact sidebar

Press **→** in an **empty** composer to focus the sidebar. In a draft, Right stays with the composer. **↑ / ↓** navigate. **Enter** expands groups, edits a pending decision in the bottom editor, or restores an entry in the Processed list. **Space** accepts a pending decision locally. **Esc** hides the sidebar.

Move above the first row or press **Home** to reach sidebar options. Use **← / →** and **Enter** to open the map, switch between groups and branches or adjust the branch view width. Within a branch, **← / →** collapse and expand. At widths under 100 columns, the focused sidebar overlays the right edge of chat.

## How it works

- The launcher runs the stock TUI and starts a private local [Codex App Server](https://developers.openai.com/codex/app-server/) for each connection. The startup session picker and the selected chat each initialize their own server. The adapter forwards their traffic over a Unix socket and reserves terminal space with a pseudoterminal. Only use this module if you trust it with the contents of your session.
- The launcher draws one selectable row at the bottom of the slash menu. The built-in commands keep their default selection. The extra row is available only when the adapter is running. The full command works independently of menu rendering.
- The main agent gets a small instruction through `additionalContext` and calls a local MCP tool named `record_decision`. It can choose nested groups. It decides whether there are other reasonable approaches without having to list them. The module uses no monitoring agent or semantic parser. Recording depends on the model following the instructions.
- The tool checks the thread ID supplied by Codex. The MCP adapter stays registered for the lifetime of the private server, which exits during a native handoff. Calls for a different thread or a disabled board are rejected. Use `CODEX_STOCK_ONLY=1` to skip the entire adapter.
- Corrections use `turn/steer` with the active turn ID or `turn/start` when idle. The user message carries the action and ID on one line and the user's text on the next. A separate untrusted `decision_event` entry carries the earlier state. The agent updates the same ID with the latest revision and the corrected choice. If submission fails, the original entry returns to **Pending** unless a newer edit has superseded it.
- Each board uses `$CODEX_HOME/decisions/<thread-id>/board.sqlite3`, defaulting to `~/.codex/decisions/`. This is local plaintext data, including attached notes and the first 16,000 characters of replies to map questions. The private projection index also stores decision fingerprints and up to 400 characters of the final reply on associated turns. Attachments use a separate table created on first use. The decision tool reads only decisions. The original [Rust patch](https://github.com/1ring2rta/codex-decision-tree/tree/ce6d047) used the same append-only event format. There is no migration step.

## Compatibility

The project graph, slash menu, sidebar editor and startup resume picker have been tested with the official Linux x86-64 CLI **0.179.0** and **0.180.0** in both regular mode and Code Mode. The 0.180.0 tests used portable mode. The launcher follows the configured executable across upgrades. It checks both executable identities, the standalone manifest and the local protocol version before using a private server. A mismatch automatically selects the portable mode. Native thread goal syntax follows the current Codex model catalog. Catalogs offering Persistent mode may interpret `/goal <text>` as a literal user message. Future changes to the experimental App Server context fields, MCP thread metadata, terminal escapes or keyboard handling may require adapter changes. This is an independent launcher, outside the built-in Codex plugin catalog.

Use a local interactive session. Piped commands, `exec`, `agents`, explicit remote or cloud sessions, `--worktree`, `--add-dir`, and administrative commands go directly to the official CLI. For an incompatible CLI, bypass the adapter and report the CLI version, terminal type and reproduction steps. After forcibly closing the terminal, allow the previous local server to exit before reopening the same thread.

## Tests

Run from an installed checkout. The terminal tests use isolated temporary homes, an isolated tmux server and a scripted localhost Responses provider. They exercise the real TUI, including mid-turn steering. They do not assess a live model's judgment.

```sh
python3 -IS tests/selector.py
python3 tests/core.py
python3 tests/alternatives.py
python3 tests/compose.py
python3 tests/preview.py
python3 tests/launcher.py
python3 tests/terminal.py bin/codex
python3 tests/terminal.py bin/codex --test-resume
python3 tests/terminal.py bin/codex --test-trial
python3 tests/terminal.py bin/codex --enable code_mode_only
python3 tests/terminal.py bin/codex --portable
python3 tests/perf.py /absolute/path/to/official/bin/codex bin/codex
```

Run the portable test with an official executable that has no matching private server. If you built the optional server, use `CODEX_DECISIONS_CLI` to select a different official installation for that test.

The performance probe compares stock, tracking off and tracking on at 148 × 38. It measures time to first model label, one second of idle process-tree CPU and output, proportional memory, and echoed input for 32 keystrokes. The sidebar caches rendered rows, limits ordinary line clears to the chat area, and sleeps between events. The additional display process defaults to at most four Tokio workers and respects an existing `TOKIO_WORKER_THREADS`. The private backend also receives the path to its local composition socket.

## License

Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
