# Changelog

## [Unreleased]

### Added

- The desktop client supports Solo and Coordinator conversations, task updates, file review and workspace settings. Enable inline input prediction, local English spelling checks and individual completions in Settings → Features.
- Guide a running task, queue another request or recall unsent messages. Use `/btw` for a read-only side question.
- Use nested `AGENTS.md` files for directory-specific instructions. Solo reports link file changes and command results to the task that produced them.
- Coordinate dependent work with required checks, reserved inputs and optional Git worktrees.

### Changed

- Penhin Code requires Penhin 0.1.3 or later in the 0.1 series.
- Use `/settings` for terminal preferences and `/chat` for conversation history, restore, branching and compaction.
- `auto-review` permits routine project edits and reviews protected changes and other commands. Session grants apply to matching commands in the current workspace.
- Project-defined model endpoints require dedicated credentials in the same project `.env`. Personal credentials cannot be used with those endpoints.
- Pending tool approvals can expire when tool definitions change. Review the new operation before approving it.

### Removed

- Removed background shell operations, command-prefix grants and language-specific test shortcuts. Existing output references remain readable.

### Fixed

- Reopening a completed task preserves its report. Stale approvals cannot overwrite newer progress.
- The desktop client rereads saved progress after a disconnect and keeps drafts and attachments when a refresh fails.
- Improved Windows handling of non-ASCII output, file paths and concurrent settings updates.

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
