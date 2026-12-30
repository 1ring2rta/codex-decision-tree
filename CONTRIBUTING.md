# Developing in Codex Decision Tree

Use the checkout you are changing. After [installation](docs/guide.md#install), start `bin/codex-decision-tree` in this repository. Try `--demo` first for an isolated project with a scripted model.

## Check a change in your own graph

1. Run `/decision`, pick a card and press **Esc**. Send an instruction. Check the working position above the graph and the original user text below it.
2. Run the [relevant tests](docs/guide.md#tests). For changes to terminal handling, try a narrow window, a wide window and a native picker such as `/model`.
3. If an active native goal needs to continue through the upgrade, use `/goal pause` before the current turn finishes. Otherwise Codex can start another turn immediately. Leave goals that were already paused alone.
4. Wait for the turn to finish and leave the input empty. Note the **Working** IDs. Press **Ctrl+D** and use the printed resume command. The launcher loads the changed Python files on startup.
5. Verify the thread, working cards and latest decisions. For a goal paused for this upgrade, choose **Leave paused** if prompted, then enter `/goal resume`. Check that the original objective starts a new turn from those cards.

Use a disposable thread to test `/decisions off`. Check that the stock CLI resumes that thread, that the slash menu no longer contains the adapter, and that a second thread still has its own settings.

## Where to look

| Change | Files | First check |
| --- | --- | --- |
| Navigation and layout | `plugin/project.py`, `canvas.py`, `preview.py` | `python3 tests/workspace_layout.py` |
| Cursor, input and exit | `plugin/terminal.py`, `viewport.py` | `python3 tests/workspace_input.py` |
| In-flight instructions and the native queue | `plugin/inputs.py`, `bridge.py`, `compose.py` | `python3 tests/steer.py bin/codex` |
| Revisions and review | `plugin/board.py`, `bridge.py`, `compose.py` | `python3 tests/continuity.py` |
| Working paths across joined reviews | `plugin/context_selector.py`, `compose.py`, `reviews.py` | `python3 -IS tests/review_work.py` and `python3 tests/join_reviews.py bin/codex` with and without `--late` |
| Joining a branch during a write | `plugin/bridge.py`, `compose.py`, `context_pages.py` | `python3 -IS tests/prerequisite_test.py` and `python3 tests/join_change.py bin/codex --compose` |
| Long reviews and whole-map reads | `plugin/record_pages.py`, `board.py` | `python3 -IS tests/record_pages_test.py` and `python3 tests/review_budget.py bin/codex` |
| Finding a saved branch after an interruption | `plugin/branch_pages.py`, `context_selector.py`, `actions.py` | `python3 -IS tests/branch_test.py` and `python3 tests/branches.py bin/codex --compose` with and without `--portable` |
| Changing an earlier decision in chat | `plugin/context_selector.py`, `board.py`, `bridge.py`, `patch_paths.py` | `python3 tests/chat_review.py bin/codex` and `python3 tests/patch_review.py bin/codex --chat` |
| Inputs from other branches during a review | `plugin/context_selector.py`, `context_pages.py`, `compose.py` | `python3 -IS tests/review_input_test.py` and `python3 tests/review_inputs.py bin/codex --graph --long` |
| Confirming a choice after its dependencies change | `plugin/reviews.py`, `graph.py`, `board.py` | `python3 -IS tests/review_reconnect_test.py` and `python3 tests/review_reconnect.py bin/codex --local --strict` |
| Changing an approved rule’s inputs | `plugin/graph.py`, `reviews.py` | `python3 tests/review_reconnect.py bin/codex --settled --strict` |
| Opening the thread in another directory | `plugin/workspaces.py`, `board.py`, `trials.py` | `python3 -IS tests/workspace_paths_test.py` and `python3 tests/cited_result.py bin/codex --compose` |
| Resuming a mixed review after compaction | `plugin/record_pages.py`, `compose.py`, `impact.py` | `python3 tests/workspace_review.py bin/codex --compose` |
| Repairing an older join across working directories | `plugin/workspaces.py`, `board.py`, `impact.py` | `python3 tests/workspace_repair.py bin/codex --compose` |
| Tracing a blocked path and handing off independent work | `plugin/context_selector.py`, `workspaces.py`, `handoff.py` | `python3 tests/workspace_blockers.py bin/codex --compose` |
| Matching each selected export to its blocking inputs | `plugin/context_selector.py`, `compose.py`, `context_pages.py` | `python3 tests/workspace_routes.py bin/codex --compose` |
| Retrying a stale approval in an open review | `plugin/board.py`, `bridge.py`, `impact.py` | `python3 -IS tests/review_stale_test.py` and `python3 tests/review_stale.py bin/codex --edit --strict` |
| Changing a shared user rule during review | `plugin/intent.py`, `board.py`, `compose.py` | `python3 -IS tests/review_constraint_test.py` and `python3 tests/review_constraint.py bin/codex --graph` |
| Resuming a review from a downstream card | `plugin/context_selector.py`, `context_pages.py`, `actions.py` | `python3 tests/review_path.py bin/codex` |
| Editing an input directly from its result | `plugin/actions.py`, `board.py`, `bridge.py`, `impact.py` | `python3 tests/input_edit.py bin/codex --compose` with and without `--portable` |
| Reviewing two results from a shared change | `plugin/context_selector.py`, `reviews.py`, `board.py`, `compose.py` | `python3 tests/selected_paths.py bin/codex --compose` (add `--working` for saved results) and `python3 tests/shared_input.py bin/codex` with and without `--portable` |
| Drawing a live map in a terminal or tmux | `plugin/graphics.py`, `map_view.py`, `pixel_map.py`, `tmux_images.py` | `python3 -IS tests/graphics_test.py` and `python3 tests/demo.py` |
| Reviewing only the pending inputs to one choice | `plugin/reviews.py`, `record_pages.py`, `compose.py` | `python3 tests/focused_review.py bin/codex --compose` with and without `--portable` |
| Keeping a confirmed report in view across two edits | `plugin/context_selector.py`, `board.py`, `context_pages.py` | `python3 tests/confirmed_report.py bin/codex --compose` with and without `--portable` |
| Recovering a changed review path after compaction | `plugin/bridge.py`, `compose.py`, `record_pages.py` | `python3 tests/review_refresh.py bin/codex --compose` with and without `--portable` |
| A workspace routing timeout on startup | `plugin/resume_flags.py`, `main.py`, `bridge.py` | `python3 tests/resume_flags_test.py` and `python3 tests/resume_timeout.py bin/codex --portable` |
| Retiring a metric before or after local approval | `plugin/reviews.py`, `board.py`, `graph.py` | `python3 tests/review_handoff.py bin/codex` and again with `--approved` |
| Scoped quotations | `plugin/intent.py`, `context_selector.py` | `python3 -IS tests/intent_review.py` |
| Recovering one rule across independent reports | `plugin/intent.py`, `context_selector.py`, `context_pages.py` | `python3 -IS tests/shared_intent.py` and `python3 tests/shared_recovery.py bin/codex` |
| Restoring one path and releasing another | `plugin/intent.py`, `context_selector.py`, `impact.py` | `python3 -IS tests/intent_resolution.py` and `python3 tests/resolve_paths.py bin/codex` with and without `--combined` |
| Finding a quoted rule after a review card retires | `plugin/intent.py`, `board.py` | `python3 tests/constraint_route.py bin/codex` |
| Starting a graph in an existing chat | `plugin/bootstrap.py`, `bridge.py`, `board.py` | `python3 -IS tests/history.py` |
| Thread-local tool registration and existing MCP settings | `plugin/registration.py`, `bridge.py` | `python3 tests/server_config.py bin/codex` |
| Launch permissions and stock handoff | `plugin/resume_flags.py`, `main.py`, `bridge.py` | `python3 -IS tests/resume_flags_test.py` and [resume tests](docs/guide.md#tests) |
| One-time previews with launch settings | `bin/codex`, `plugin/resume_flags.py`, `main.py` | `python3 tests/launcher.py` and `python3 tests/address.py bin/codex --compose` |
| Rewinding an earlier input | `plugin/reconcile.py`, `bridge.py`, `board.py`, `intent.py` | `python3 tests/rewind.py bin/codex` |
| Reopening after a rewind in stock or read-only mode | `plugin/reconcile.py`, `bridge.py`, `board.py`, `trials.py` | `python3 tests/offline_rewind.py bin/codex` and again with `--read-only` |
| Forking at a specific turn | `plugin/reconcile.py`, `bridge.py`, `board.py` | `python3 tests/partial_fork.py bin/codex` |
| Changing a shared rule on one branch | `plugin/intent.py`, `compose.py`, `trials.py` | `python3 tests/branch_intent.py bin/codex` |
| Withdrawal and reinstatement after compaction | `plugin/intent.py`, `compose.py`, `board.py` | `python3 tests/release_history.py bin/codex` |
| Inspecting or rechecking a single assignment | `plugin/handoff.py`, `context_selector.py` | `python3 -IS tests/handoff_test.py` and the [offline example](docs/handoff.md) |
| Reordering inputs while a worker runs | `plugin/handoff.py` | `python3 tests/return_order.py bin/codex --compose` with and without `--portable` |
| Opening the inputs that changed during a task | `plugin/handoff_changes.py`, `handoff.py` | `python3 -IS tests/handoff_changes_test.py` and `python3 tests/return_changes.py bin/codex --compose` with and without `--portable` |
| Looking up files and earlier answers after a return | `plugin/context_selector.py`, `patch_paths.py`, `reply_pages.py` | `python3 tests/evidence_order.py bin/codex --compose` with and without `--portable` |
| Editing a plan during a return or withdrawal | `plugin/handoff.py` | `python3 -IS tests/plan_file_test.py` |
| Returning evidence to the next model request | `plugin/agent_results.py`, `compose.py`, `context_pages.py` | `python3 -IS tests/result_test.py` and `python3 tests/return_result.py bin/codex --compose` |
| Finding changed inputs on the current path | `plugin/result_sources.py`, `context_selector.py`, `compose.py` | `python3 -IS tests/result_sources_test.py` and `python3 -IS tests/preview.py` |
| Updating one upstream report from the original work plan | `plugin/handoff.py`, `decision_index.py` | `python3 -IS tests/refresh_test.py` and [the saved thread example](docs/handoff.md#which-report-to-update-first) |
| Revisiting a choice after its evidence changes | `plugin/decision_index.py`, `board.py`, `graph.py` | `python3 -IS tests/result_test.py` and `python3 tests/cited_result.py bin/codex --compose` with and without `--portable` |
| Checking selected files after a result was accepted | `plugin/verify_inputs.py`, `handoff.py` | `python3 -IS tests/verify_inputs_test.py` and `python3 tests/recheck_result.py bin/codex --compose --portable` |
| Finding a cited report and checking its source | `plugin/context_selector.py`, `compose.py`, `context_pages.py`, `handoff.py` | `python3 -IS tests/result_test.py` and `python3 tests/indirect_result.py bin/codex --compose` with and without `--portable` |
| Opening a preview while a goal resumes | `bin/codex`, `plugin/bridge.py`, `project.py` | `python3 tests/address.py bin/codex --compose` |
| User rules over budget | `plugin/context_selector.py`, `context_pages.py`, `compose.py` | `python3 tests/context_budget.py bin/codex` |
| Long dependency paths | `plugin/context_pages.py`, `compose.py`, `bridge.py` | `python3 tests/decision_budget.py bin/codex` |
| Selected notes and discussion replies | `plugin/components.py`, `context_selector.py`, `context_pages.py` | `python3 tests/material_budget.py bin/codex` |
| Trial inheritance and merge | `plugin/trials.py`, `trial_view.py`, `intent.py` | `python3 -IS tests/alternatives.py` |
| Discussion paths during trial review | `plugin/trials.py`, `inputs.py`, `bridge.py` | `python3 tests/trial_context.py bin/codex` and again with `--rewind` |
| Selection policy | `plugin/context_selector.py` | `python3 -IS tests/selector.py` |
| Reply excerpts after compaction | `plugin/context_selector.py`, `compose.py`, `preview.py` | `python3 -IS tests/recall.py` and `python3 tests/branch_recall.py bin/codex` |
| Reply sources across branches | `native/decisions.rs`, `plugin/bridge.py`, `compose.py` | `python3 tests/reply_sources.py bin/codex` and again with `--reverse --diversion` |
| Following up on a joint answer | `plugin/compose.py`, `questions.py`, `context_selector.py` | `python3 tests/reply_inheritance.py bin/codex --compose` and `python3 tests/ask_budget.py bin/codex --compose`, both with and without `--portable` |
| Revisiting a discussion after an edit | `plugin/questions.py`, `components.py`, `bridge.py` | `python3 tests/reask.py bin/codex --compose` with native composition and again with `--portable` on a portable installation |
| Losing a graph connection during a question | `plugin/questions.py`, `bridge.py`, `compose.py` | `python3 tests/question_delivery.py bin/codex --compose` with native composition on Linux |
| Losing a graph connection during ordinary work | `plugin/bridge.py`, `compose.py` | `python3 tests/request_delivery.py bin/codex --compose` with native composition on Linux |
| More evidence at a join | `plugin/context_selector.py`, `reply_pages.py`, `compose.py` | `python3 -IS tests/recall.py` and `python3 tests/joined_scores.py bin/codex` |
| Comparing reports across pages | `plugin/context_selector.py`, `reply_pages.py`, `bridge.py` | `python3 tests/compare_replies.py bin/codex` and again with `--enable code_mode_only` |
| Original answer behind an excerpt | `plugin/reply_detail.py`, `bootstrap.py`, `bridge.py` | `python3 -IS tests/reply_detail_test.py` and `python3 tests/long_reply.py bin/codex` |
| Rows from several original answers | `plugin/reply_detail.py`, `compose.py`, `mcp.py` | `python3 tests/compare_originals.py bin/codex` and again with `--large` |
| Recompute a report after an early edit | `docs/validation/predictions.csv`, `plugin/reply_pages.py` | `python3 tests/validation_report.py bin/codex` with native composition |
| Find files after changing a choice | `plugin/patch_paths.py`, `bridge.py`, `compose.py` | `python3 -IS tests/patch_path_test.py` and `python3 tests/implementation.py bin/codex --portable` |
| Locate code on long paths and in large reviews | `plugin/patch_paths.py`, `context_pages.py` | `python3 -IS tests/patch_page_test.py` and `python3 tests/patch_review.py bin/codex --portable` |
| Shared files and new branches | `plugin/patch_paths.py`, `compose.py`, `preview.py` | `python3 tests/shared_file.py bin/codex` and `python3 tests/derived_file.py bin/codex` |
| File replacement and interruption | `plugin/patch_paths.py`, `compose.py` | `python3 tests/reused_file.py bin/codex` |
| Recording a choice after a patch | `plugin/patch_paths.py`, `bridge.py`, `compose.py`, `board.py` | `python3 tests/patch_ownership.py bin/codex --compose` |
| Reading a working file after resume | `plugin/compose.py`, `patch_paths.py` | `python3 tests/inline_file.py bin/codex --compose` |
| Native goal continuation | `plugin/bridge.py`, `compose.py` | `python3 tests/goal_resume.py bin/codex --compose` |
| Replaying an earlier decision after a user edit | `plugin/board.py`, `reviews.py`, `intent.py` | `python3 tests/goal_edit.py bin/codex --compose` |
| Retiring a working card during a goal | `plugin/compose.py`, `board.py`, `bridge.py` | `python3 tests/goal_review.py bin/codex --compose` |
| Side chats and automatic titles | `plugin/main.py`, `bridge.py` | `python3 tests/side_chat.py bin/codex` |
| Switching between native and portable mode | `plugin/inputs.py`, `compose.py`, `bridge.py`, `native/decisions.rs` | [Host switch test](docs/guide.md#tests) |
| Native builds and upgrades | `plugin/hosts.py`, `scripts/composer.py`, `scripts/prepare.py` | `python3 -IS tests/host_install.py` |

For a regression, include the shortest sequence that reproduces it and a test for what the user sees or what reaches the model. The tmux tests run a real CLI against a loopback provider. Keep real prompts, credentials and private thread data out of fixtures and issue reports.
