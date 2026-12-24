# Codex Decisions

[中文说明](README.zh-CN.md) · [Upstream feature request](https://github.com/openai/codex/issues/70469) · [How it works](#how-it-works) · [Build](#build) · [Tests](#tests)

A terminal sidebar that lets you inspect and correct choices Codex makes on your behalf while a task is running. This is an independent **source patch for Codex CLI 0.179.0**. The current sidebar labels are in Chinese.

Suppose you ask Codex to add an export button. It chooses CSV and starts flattening nested fields. You would prefer JSON. With tracking enabled, Codex can put that choice in a side panel before writing the exporter.

```text
  Conversation                    │ Decisions
                                  │ 待对齐 · 1  ON
  › Add an export button.         │   ▾ 导出                       1
                                  │     ▾ 格式                     1
  › Draft of my next message…     │ ›     D01 只保留 CSV        拟定
                                  │   依据  方便表格读取
                                  │   影响  会丢失嵌套字段
                                  │
                                  │ Enter 纠正 · Space 对齐 · ← 返回
```

Select the entry and press **Space** to accept it silently, or **Enter** to edit. A second Enter sends your correction to the main conversation as its own user message. The draft in the chat composer stays intact.

## Use

After [building](#build), run `bin/codex-decisions` or `bin/codex-decisions resume`. Use a local, full-screen workspace. The native layout needs at least 100 available columns to show both panes at once.

| Input | Effect |
| --- | --- |
| `/decisions on` | Enable tracking for this thread and show the sidebar. |
| `/decisions` | Focus the sidebar. With tracking off, inspect saved entries in read-only mode. |
| `/decisions off` | Stop recording and close the tab. Retain history. |
| **→** at the end of a draft, **←** in the sidebar | Move focus between the composer and the sidebar. Editing, popups and Vim bindings keep their normal behavior. |
| **↑ / ↓**, **Enter** on a group | Navigate and expand or collapse a group. New groups start collapsed. |
| **Enter** on an entry | Edit a correction. Type to replace the selected text. Enter sends, Esc cancels. |
| **Space** on an entry | Move it to the accepted list locally. Enter on an accepted entry restores it. |
| **PgUp / PgDn** | Read long details. |
| **Esc** while browsing | Hide the sidebar without stopping tracking. |

New threads start with tracking off. Resuming a tracked thread restores the sidebar. A correction can steer ongoing work or enter the normal input queue. It cannot undo an action that already ran. Accepting an entry sends no message and grants no permissions.

## How it works

* The [main agent tool](src/tool.rs) asks the model to log consequential choices left open by the prompt. The model picks its own group paths and can batch related choices. Tool instructions and calls use context. There is no separate monitoring agent.
* The [panel](src/panel.rs) shows a short rationale, impact and model-reported progress. A correction contains the entry ID, revision and the user's text. It stays pending until the model revises that entry. The model may miss a decision or report an incorrect status.
* The [store](src/store.rs) keeps a local SQLite event log and an enable flag in `$CODEX_HOME/decisions/<thread-id>/`. Revision checks reject stale edits. Hiding, accepting or disabling retains history. Recorded content can be read by the model through the tool. Corrections also enter regular chat history. Keep secrets out of both.

## Build

The tested environment is Linux x86-64 with Rust 1.99.1, Python 3.12, a C/C++ toolchain, CMake, Git, curl, binutils and tmux. Allow about 35 GB of temporary disk space for the build. You need the matching [official standalone release](https://github.com/openai/codex/releases/tag/rust-v0.179.0) for the helper executables and resources. Its package root contains `codex-package.json`, `bin/`, `codex-resources/` and `codex-path/`.

```sh
git clone https://github.com/1ring2rta/codex-decisions.git
cd codex-decisions
export CODEX_STOCK=/absolute/path/to/standalone/bin/codex
scripts/build.sh
bin/codex-decisions
```

The script downloads and verifies the pinned source archive, applies the integration patch, prepares upstream's pinned V8 inputs and builds a development binary. It runs isolated tests before selecting the package under `dist/current`. The temporary build directory is printed at startup. The launcher uses the matching embedded backend with `--no-daemon` and disables its own startup update check. It honors the caller's `CODEX_HOME`.

For optional integration with an existing standalone installation, link `dist/stock` to the **official package directory**. Use its moving `current` directory if available. Try the wrapper before changing your shell configuration.

```sh
ln -s /absolute/path/to/standalone/current dist/stock
bin/codex
CODEX_STOCK_ONLY=1 bin/codex
```

The wrapper routes local sessions to the patched build while the package manifests match. Updates, login, remote sessions and commands such as `exec` go through the official binary. An unmatched upgrade falls back to that binary. The build leaves the managed installation untouched.

## Source patch

The Rust files and [integration patch](codex-0.179.0.patch) are versioned together. To inspect all changes as one diff, use an unmodified [rust-v0.179.0](https://github.com/openai/codex/tree/rust-v0.179.0) source tree.

```sh
scripts/export-patch.sh > /tmp/codex-decisions.patch
git -C /path/to/codex apply --stat /tmp/codex-decisions.patch
git -C /path/to/codex apply --check /tmp/codex-decisions.patch
```

This export contains only the Rust changes. The [build preparation script](scripts/prepare.sh) separately synchronizes local crate versions in the release lockfile.

Use the pinned release for builds. A patch-only check passed on 0.178.0. The patch does **not** apply cleanly to [upstream main at c38deaa](https://github.com/openai/codex/commit/c38deaad741577294d6fc4769532ec6c3d07dc79), where the input loop and event dispatch have changed.

## Tests

```sh
python3 tests/launcher.py
python3 tests/terminal.py bin/codex-decisions
python3 tests/terminal.py bin/codex-decisions --enable code_mode_only
```

The launcher test uses temporary stand-ins for both packages. The terminal tests run the real TUI on a private tmux socket with an isolated home directory and a scripted localhost Responses endpoint. They cover grouped entries, corrections during and between turns, draft preservation, acceptance and restoration, off mode, resume, a narrow terminal, tool readback and thread isolation. Four Rust store tests run during the build. The scripted model exercises the mechanics, without measuring how often a live model notices an assumption.

## Attribution

This project modifies the [OpenAI Codex CLI](https://github.com/openai/codex) tool registry, state and terminal UI. The patch and additional Rust files are maintained here independently. Upstream licensing and attribution are retained in [LICENSE](LICENSE) and [NOTICE](NOTICE).
