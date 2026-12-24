# Codex Decisions

Review and correct consequential choices while Codex is working. Decisions adds an opt-in right sidebar to the official Codex CLI on Linux. It runs locally, without patching or rebuilding Codex.

[Upstream feature proposal](https://github.com/openai/codex/issues/70469) · [Install](#install) · [Controls](#controls) · [Compatibility](#compatibility) · [Tests](#tests)

Suppose you ask for an export button. Codex decides to use CSV, which would flatten nested records. You can see that choice while there is still time to change it.

```text
  Conversation                          │ Decisions   ON
                                        │ Pending · 1
  › Add an export button.               │   ▾ Export
                                        │     ▾ Format
                                        │ ›     D01 Use CSV only
                                        │ Planned
                                        │ Reason  Easy to open in spreadsheets
                                        │ Impact  Nested fields may be lost
                                        │
  › Draft of my next message…           │ Enter open/edit · Space accept
                                        │ ← Chat · Esc hide
```

Press **Enter** on D01. The first line quotes the decision. Type your suggestion on the second line.

```text
> D01 Use CSV only
[Suggestion] Also export JSON
```

Press **Enter** again to send a separate user message to the main agent. The message includes the decision ID and revision. Your chat draft stays in place. **Space** accepts a decision locally without sending a message or authorizing any action.

## Install

Use Linux, an official standalone Codex executable, Bash, Python 3.11 or later with pip, and a UTF-8 terminal. Pass the executable path you normally use for updates. A stable symlink to the managed package works well.

```sh
git clone https://github.com/1ring2rta/codex-decisions.git
cd codex-decisions
scripts/install.sh /absolute/path/to/official/bin/codex
bin/codex
```

The installer creates a link and installs the pinned Python dependency under `dist/`. It leaves the upstream package, shell profile and Codex configuration files alone. To use the regular `codex` command in this shell, run `export PATH="$PWD/bin:$PATH"` from the checkout. To use a different executable for one invocation, set `CODEX_DECISIONS_CLI` to its absolute path.

- **Bypass once** with `CODEX_STOCK_ONLY=1 bin/codex`.
- **Disable the module** with `touch dist/disabled`. Remove that flag to re-enable it.
- **Uninstall** by removing the checkout's `bin` directory from your PATH and deleting the checkout. Existing decision history remains in your Codex home.

## Controls

Type commands into an empty chat composer. Tracking starts off for a new thread.

| Input | Result |
| --- | --- |
| `/decisions on` | Enable tracking for this thread and show the sidebar. The next turn carries the recording instructions. |
| `/decisions` | Open and focus the sidebar. While tracking is off, history is read-only. |
| `/decisions off` | Stop recording and hide the sidebar. Keep the saved entries. |
| **→** at the end of a draft · **←** in the sidebar | Switch focus between chat and the sidebar. |
| **↑ / ↓** · **Home / End** | Move through the visible tree. |
| **Enter** on a group | Expand or collapse it. Nested groups start collapsed. |
| **Enter** on a decision | Edit a suggestion. Press **Enter** to send or **Esc** to cancel. |
| **Space** on a pending decision | Accept it and move it to **Accepted**. |
| **Enter** on **Accepted**, then **Enter** on an entry | Restore that entry to the pending list. |
| **Page Up / Page Down** | Scroll through longer details. |
| **Esc** in the sidebar | Hide the sidebar while tracking continues. |

At 100 columns or wider the panel stays alongside the conversation. In a narrower terminal **→** opens it over the right edge and **←** returns the space to chat.

## How it works

- The launcher runs the stock TUI and a private local [Codex App Server](https://developers.openai.com/codex/app-server/). The adapter forwards their traffic over a Unix socket and reserves terminal space with a pseudoterminal. Only use this module if you trust it with the contents of your session.
- The main agent gets a small instruction through `additionalContext` and calls a local MCP tool named `record_decision`. It chooses the groups and supplies a choice, reason, impact and stage. The module never runs a monitoring agent or parses assistant prose. Recording depends on the model following the instructions.
- The tool checks the thread ID supplied by Codex. The MCP adapter stays registered for the lifetime of the local server. Calls for a different thread or a disabled board are rejected. Use `CODEX_STOCK_ONLY=1` to skip the entire adapter.
- Corrections use `turn/steer` with the active turn ID or `turn/start` when idle. An entry shows **Awaiting Main** until the agent updates that revision. Acceptance is a local organizational action.
- Each board uses `$CODEX_HOME/decisions/<thread-id>/board.sqlite3`, defaulting to `~/.codex/decisions/`. This is local plaintext data. The original [Rust patch](https://github.com/1ring2rta/codex-decisions/tree/ce6d047) used the same append-only event format. There is no migration step.

## Compatibility

The same module has been exercised against the unmodified Linux x86-64 builds of **0.179.0** and **0.180.0**. It follows the configured executable across upgrades. Future changes to the experimental App Server context fields, MCP thread metadata, terminal escapes or keyboard handling may require adapter changes. This is an independent launcher, outside the built-in Codex plugin catalog.

Use a local interactive session. Piped commands, `exec`, `agents`, explicit remote or cloud sessions, `--worktree`, `--add-dir`, and administrative commands go directly to the official CLI. For an incompatible CLI, bypass the adapter and report the CLI version, terminal type and reproduction steps. After forcibly closing the terminal, allow the previous local server to exit before reopening the same thread.

## Tests

Run from an installed checkout. The terminal tests use isolated temporary homes, an isolated tmux server and a scripted localhost Responses provider. They exercise the real TUI, including mid-turn steering. They do not assess a live model's judgment.

```sh
python3 tests/core.py
python3 tests/launcher.py
python3 tests/terminal.py bin/codex
python3 tests/terminal.py bin/codex --enable code_mode_only
python3 tests/perf.py /absolute/path/to/official/bin/codex bin/codex
```

The performance probe compares stock, tracking off and tracking on at 148 × 38. It measures time to first model label, one second of idle process-tree CPU and output, proportional memory, and echoed input for 32 keystrokes. The sidebar caches rendered rows, limits ordinary line clears to the chat area, and sleeps between events. The additional display process defaults to at most four Tokio workers and respects an existing `TOKIO_WORKER_THREADS`. The backend inherits the original environment.

## License

Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
