# Changelog

## [Unreleased]

### Added

- During a task, press Enter to guide the next response or Alt+Enter to queue another task. Alt+Up and Ctrl+Q return unsent messages to the editor.
- The `write` tool creates a file or replaces a complete file using its current snapshot. It shares diff review and workspace checks with `edit`.
- Coordinator can reserve files for writers, assign read-only reviewers and restrict inputs with `/access`. Optional Git worktrees publish declared files after verification.
- Required checks gate dependent work. A corrected assignment can return to the original worker after a restart.
- Terminal replies support Markdown, expandable code blocks, file links and task details. Use `/chat history all` to list checkpoint revisions.
- Run development evaluations with `python -m evals`. The `coordinator compare` command regrades matched trials offline.

### Changed

- Tool results for the model omit duplicate directory listings, old edit snapshots and completed question state. File reads can resume inside a long line with `snapshot_id` and the returned `next_offset`. A supplied `limit` must be positive.
- The model receives tools for the current task and a shorter system prompt. Planning exposes only `read` and `ask_user`. Shell results show the exit code, both output streams and references for truncated logs.
- Pending `edit` and `bash` approvals from earlier versions expire when their tool descriptions change. Review the new request before continuing.
- Use `/settings` for language, theme and permissions, and `/chat` for history, restore, fork, rename and compaction. Ctrl+T switches work modes. Shift+Tab cycles permissions.
- Use `/memory --accept` or `/memory --reject` for suggested project decisions in every permission mode. Workers can receive selected topics directly.
- File reads support multiple search terms and reusable snapshots. Rereading a page preserves the requested line numbering.
- Shell commands run in the foreground. Select an interpreter with `shell_path` and limit output previews with `tail_lines`. Recognized test pipelines with uncertain results are flagged.

### Removed

- Removed `task_output`, `task_stop` and `run_in_background`. Reissue pending commands from older shell contracts. Saved output references remain readable.

### Fixed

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
