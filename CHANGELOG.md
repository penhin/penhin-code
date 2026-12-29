# Changelog

## [Unreleased]

### Added

- Guide a running desktop task with a text update. Recall pending updates or use Ctrl+Shift+Enter to prioritize a correction. Updates follow the same tool and approval rules as the CLI.
- Type or paste a reason at a terminal approval prompt to decline the action and guide the next response.
- File searches can combine a literal query with a directory glob. Built-in file tools load applicable nested `AGENTS.md` instructions before edits.
- Solo reports show which commands ran after the last built-in edit and flag edited files that changed after a command ended.
- The CLI identifies project `.env` keys used for a model connection before connecting. Configuration warnings omit invalid values.
- Page Up and Page Down move half a screen. Ctrl+Page Up jumps to the start. Click the new reply count or press Ctrl+Page Down to follow the latest output.
- Press `?` for shortcut help and Alt+/ to run a command without losing your draft. Tab completes inline command names, emoji, GitHub issue references and local shell paths.
- Use `/settings editor` for Git-based opening prompts, optional local English spell checking, follow-up suggestions and omission reminders. Extra model requests are opt-in.
- Check `/status` during a task, cancel a pending message with `/queue`, or press Up on an empty draft to edit the latest one. Double Escape can withdraw an unanswered Solo prompt.
- Ctrl+X followed by Ctrl+S interrupts built-in file searches for a correction. Interrupted results are marked incomplete and never cached.
- Confirm `! command` to inspect local output, `$ command` to prepare editable evidence, or Alt+$ to enter a trusted local shell.
- During a task, press Enter to guide the next response or Alt+Enter to queue another task. Alt+Up and Ctrl+Q return unsent messages to the editor.
- Ask a side question with `/btw`. It uses recent saved messages and results in a separate model request, without tools or changes to the main conversation.
- The `write` tool creates a file or replaces a complete file using its current snapshot. It shares diff review and workspace checks with `edit`.
- Coordinator can reserve files for writers, assign read-only reviewers and restrict inputs with `/access`. Optional Git worktrees publish declared files after verification.
- Required checks gate dependent work. A corrected assignment can return to the original worker after a restart.
- Terminal replies support Markdown, expandable code blocks, file links and task details. Use `/chat history all` to list checkpoint revisions.
- Run development evaluations with `python -m evals`. The `coordinator compare` command regrades matched trials offline.

### Changed

- Penhin Code now requires Penhin 0.1.3 or later in the 0.1 series. Both desktop bundles use the 0.1.3 wheel for native image requests and keep observing account limits when the model connection refreshes.

- Resuming a completed task without new input preserves its original report.
- `auto-review` runs ordinary project edits and simple shell writes directly. Protected files and other commands get an independent review against your request. Repeated blocks pause automatic review until you approve an action.
- Independent reviews use the lowest thinking level supported by the current model. The main conversation keeps its own setting.
- Read-only queries can run without prompting when every step in a pipeline or command chain qualifies. Simple command chains still show which parts need permission.
- Session approvals cover exact commands in the current workspace. Changing the output preview length keeps the approval. Broad command-prefix grants have been removed.
- The model receives tools for the current task and a shorter system prompt. Planning exposes only `read` and `ask_user`. Tool results omit duplicate directory listings, old edit snapshots and completed question state.
- Pending `edit` and `bash` approvals from earlier versions expire when their tool descriptions change. Review the new request before continuing.
- Use `/settings` for language, theme and permissions, and `/chat` for history, restore, fork, rename and compaction. Ctrl+T switches work modes. Shift+Tab cycles permissions.
- Use `/memory --accept` or `/memory --reject` for suggested project decisions in every permission mode. Workers can receive selected topics directly.
- File reads support multiple search terms and reusable snapshots. Rereading a page preserves the requested line numbering. Resume inside a long line with `snapshot_id` and the returned `next_offset`. A supplied `limit` must be positive.
- Shell commands run in the foreground. Select an interpreter with `shell_path` and limit previews with `tail_lines`. Results include the exit code, both output streams and references for truncated logs. Reports no longer infer test outcomes.

### Removed

- Removed workspace test command suggestions, Python-specific approval shortcuts and test runner detection. Project commands follow the same review policy across languages.
- Removed `task_output`, `task_stop` and `run_in_background`. Reissue pending commands from older shell contracts. Saved output references remain readable.

### Fixed

- Reopening a Solo task on desktop keeps confirmed CLI and desktop updates with the original request, command results and file changes.
- Reopened conversations exclude hidden turns from the fallback context estimate. Side questions and automatic reviews retain reported usage when a standalone text response fails validation.

- A stale approval reply can no longer overwrite a completed task report when two clients open the same session.
- Desktop checks the saved conversation after a broken connection and keeps drafts and attachments if the refresh fails. Refreshing never resends an approval or command.
- Typing or pasting feedback during plan review opens the editor and keeps planning active.
- Resending recalled prompts preserves separate commands, task guidance and queued work. Unsent draft text stays in the editor.
- Workers can correct mistakes in isolated worktrees and rerun the assigned check before publishing.
- Allow retries after tool failures while preventing repeated prompts for actions the user declined in the same turn.
- Keep `penhin-core` JSON output readable by automation on Windows when the console encoding cannot represent the response.
- Preserve line endings, non-ASCII paths and the terminal reading position. Synchronize concurrent project settings updates on Windows.
- Allow login after an OAuth refresh failure at startup.

## [0.1.2] - 2026-12-20

- Added Solo and Coordinator modes, edit previews, task reports, resumable approvals and reconciliation of uncertain tool outcomes.
- Moved model execution, sessions, authentication and plugin lifecycle to the Penhin dependency. Both `penhin` and `penhin-core` use the same coding session.
- Switched to native Penhin plugins and explicit activation. Legacy YAML plugins are no longer loaded.
- Session checkpoints now live in `.penhin/core-sessions/`. Older JSONL files remain untouched and are not migrated automatically.
- Fixed pagination across empty lines and recovery after interrupted tools.

## [0.1.1] - 2026-08-02

- Added account and API-key login, keyring storage, model selection and DeepSeek support.
- Removed API keys from command arguments and added credential redaction for subprocesses, logs, transcripts and evaluation records.
- Improved task recovery, worktree isolation and browser authorization fallback.

## [0.1.0] - 2026-07-30

- Initial release with terminal coding tools, session recovery, configurable permissions, task orchestration and evaluations.

[Unreleased]: https://github.com/penhin/penhin-code/compare/v0.1.2...HEAD
[0.1.2]: https://github.com/penhin/penhin-code/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/penhin/penhin-code/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/penhin/penhin-code/releases/tag/v0.1.0
