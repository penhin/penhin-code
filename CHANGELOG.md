# Changelog

All notable changes to this project will be documented in this file. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project follows
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Serialize overlapping Coordinator edits and reserve files across local terminals. Support opt-in Git worktrees for verified file delivery.
- Assign read-only reviewers, reserve private inputs with `/access` and run an assigned check with `run_required_check()`.
- Render Markdown replies, expandable code blocks, workspace file links, task details and tool summaries in the terminal. Keep the reading position stable during streaming.
- Show checkpoint and prompt counts with `/chat history`. Use `/chat history all` to list revisions.
- Search multiple literals with one read, resume matching snapshots across restarts and reuse snapshot IDs returned by edits. File reads default to 200 lines.
- Limit the lines returned per Bash stream with `tail_lines`, keeping live output, saved logs and the original shell exit code. Flag recognized test pipelines whose exit code cannot verify the test result.
- Count new approval requests by reason in task reports and evaluation results.

### Changed

- Review memory suggestions with `/memory --accept` or `/memory --reject` in every permission mode. Work continues while you decide.
- Share selected project decisions with workers, shorten repeated file pages and decisions in model requests, and stop repeated failed tool attempts.
- Show five common actions on `/`. Type a name to find more commands and skills, or use `/help` for the command list. Use `/module` in chat. Plain `module` is now a message.
- Move language and tool permissions to `/settings` alongside terminal color preferences. Keep `/logout` separate. Manage conversation names, branches, history and compaction from `/chat`.
- Shorten `/status` and `--sessions` output. Keep mode and model on the first status row and permissions and context usage on the second. Switch modes with Ctrl+T or permissions with Shift+Tab without submitting the draft.
- Keep four built-in coding tools. Shell commands run in the foreground and record their result once. Use a script for one-off service checks or an external manager for services that span calls.
- Prefer Bash with a fallback to sh on Unix or cmd.exe on Windows. Set `shell_path` in `~/.penhin/config.json` to override discovery. The model sees the shell name, and pending approvals are bound to its path.

### Removed

- Remove `task_output`, `task_stop` and the `run_in_background` argument. Pending calls from older Bash contracts must be reissued for version 5. Saved output references remain readable.

### Fixed

- Leave a blank line before each new user message, including after short system notices.
- Allow `/login` after an OAuth refresh failure at startup.
- Preserve LF and CRLF when editing files across operating systems. Match multi-line edits to the line endings of the original file.
- Preserve non-ASCII Git paths in change reports and default Python subprocess streams to UTF-8.
- Load prompt history before the next keypress and serialize configuration file access on Windows.

## [0.1.2] - 2026-12-20

### Added

- Resume reconciliation by call ID after a plugin raises `ToolOutcomeUnknown`, including after a restart.
- Add Solo and Coordinator modes. Ask the Coordinator to dispatch, inspect, pause or resume tasks in one conversation. It can answer worker questions from project context and brings decisions and permissions to you inline.
- Add opt-in coding evaluations on pinned Penhin Code workspaces with independent acceptance checks, regression tests on both revisions and an offline report benchmark.
- Stream cancellable foreground commands with configurable timeouts, process cleanup, bounded memory and paged output references.
- Add edit diff approval previews, task change reports and guided interrupted-result reconciliation.
- Add `/cancel`, `/continue`, `/recover`, `/output`, `/changes` and `/context` commands.
- Externalize oversized native/plugin tool results with preserved error status; report context compaction and per-call model usage.

### Changed

- Shorten the coding prompt, keep tool descriptions in their native definitions and show skill metadata, planning guidance and permission rules only when relevant.
- Guide the agent to reproduce bugs before editing and run tests directly so shell pipelines do not obscure failure evidence.
- Reuse directory checks within a Git report scan while continuing to hash file contents at every pause.
- Flatten the remaining `runtime` and `infrastructure` packages into root-level `models.py`, `config.py`, and `atomic_io.py`. Rename model lifecycle types to `ModelManager`, `ModelStatus`, and `ModelCleanupError`; keep only `agent`, `cli`, and `tools` as responsibility directories, with 30 Python source files and no old-path aliases.
- Consolidate terminal event handling into `cli/main.py`, UI language and process status into `cli/ui.py`, small commands and registration into `cli/commands.py`, and optional-module installation and activation into `modules.py`. Move provider dialogs to `cli/providers.py`; reduce Python source files from 39 to 32 without forwarding modules.
- Merge `AgentRunner` and the coding `Session` into one session owner for execution, planning, replies, model selection, history changes and shutdown. Internal callers now construct `Session(core, model)` or `Session(core, runtime=manager)`; remove the old runner module and global model manager.
- Share session status, JSON snapshots and semantic input choices across terminal and automation entry points; preserve numeric reply keys, persisted request IDs and native tool fingerprints.
- Keep tool instructions, edit approval previews and shell review rules beside their implementations; register tool modules once at session composition.
- Invalidate bound drafts on successful history changes even when display observers fail, and isolate command-test preferences from the user's configuration.

- Resolve Penhin from the package index using its declared version range, so a standalone CLI checkout can install without a sibling core repository or a Git source override.
- Require Penhin 0.1.2 and use `Agent.project_history` to exclude hidden turns from model requests and manual and automatic summaries. Existing checkpoints keep the original messages.
- Apply the same budget recovery to ordinary runs and approval/clarification resumes without repeating completed effects.
- Version the bash tool contract as 2; pending calls from older contracts must be reissued.
- Use strict editable installs and a local VS Code interpreter to make source imports discoverable by Pylance/Pyright.

- Make Penhin a mandatory dependency and run both `penhin` and `penhin-core` through its Agent, native tools and FileSessionStore.
- Delegate Providers, authentication, retry, compaction and plugin lifecycle to Penhin; keep coding UI, workspace tools, planning and permissions in the host.
- Use `.penhin/core-sessions/` and numeric checkpoint revisions for restore/fork. Keep old JSONL files untouched without automatic migration.
- Preserve durable planning, clarification, per-call tool approval and interrupted-result reconciliation on the core session contract.
- Replace the application plugin platform with explicit native Penhin plugin activation; retire YAML artifacts, the installer, broker and subprocess Host.
- Read model capability choices from Penhin and preserve the application's credential locations.
- Move application sources to `src/`, retaining the installed `penhin_code` namespace and CLI entry points.
- Remove the duplicate tool catalog, execution package, unused persistence helpers and command facades; use native tool contracts for session approvals.
- Consolidate current usage and ownership documentation in README; remove superseded design, sandbox and workflow documents.

### Fixed

- Advance unnumbered file reads across empty lines, including pages cut off by the byte limit.
- Check the installed coding Session in CI after the runner consolidation.
- Make authorization-surface cleanup tolerate concurrent terminal shutdown while preserving unrelated dispatcher errors.

## [0.1.1] - 2026-08-02

### Added

- Added Pi-style `/login`, `/logout`, and `/auth` commands with account/API-key selection and hidden API-key input.
- Added system-keyring credential storage with an explicit, permission-hardened file fallback.
- Added experimental Claude Pro/Max and ChatGPT Plus/Pro OAuth with PKCE, loopback/manual callbacks, device authorization, and serialized token refresh.
- Added an isolated `openai-codex` SSE provider for ChatGPT subscription credentials.
- Added DeepSeek V4 Pro/Flash with tool calling, reasoning replay, and Pi-style model/thinking selection.
- Expanded Agent evaluation with trace diagnostics, budget controls, resumable runs, and regression reporting.

### Changed

- Established stable CLI, Agent, runtime, auth, Provider, tool, orchestration, evaluation, and infrastructure package boundaries.
- Removed legacy background-task, credential migration, runtime compatibility, and duplicate state layers.
- Simplified user-facing configuration around `/login`; `pyproject.toml` is now the dependency source of truth.

### Fixed

- Removed benchmark-specific multi-agent planning behavior and added generic DAG protocol recovery.
- Isolated default tests from developer database configuration and made PostgreSQL integration opt-in.
- Prevented Agent shell commands from traversing outside their assigned worktree.
- Added explicit DAG finalization into an isolated, verifiable integration worktree.
- Fixed browser authorization fallback behavior and restored normal terminal input after interrupted secret prompts.

### Security

- Removed API keys from command arguments and scrubbed credentials from tool subprocess environments, logs, and evaluation events.
- Added source-aware authentication status while keeping project `.env` files untouched.
- Added secret sentinels and unified redaction across transcripts, events, reports, artifacts, logs, and worker environments.

## [0.1.0] - 2026-07-30

### Added

- Interactive coding-agent CLI with Anthropic, OpenAI, and Gemini providers.
- Structured filesystem, shell, task, planning, and workspace tools.
- Session persistence, recovery, compaction, and transcript inspection.
- Configurable permission modes, approval rules, quality gates, and circuit breakers.
- Isolated sub-agent worktrees, persistent SQLite/PostgreSQL orchestration, and integration flows.
- Deterministic and judge-based evaluation framework with the `penhin-eval` CLI.
- Python package metadata, console entry points, and trusted PyPI publishing workflow.

### Changed

- Unified task and todo persistence so each task owns its checklist.
- Standardized project verification on pytest and removed the obsolete smoke-test runner.
- Removed superseded compatibility helpers and unused runtime APIs.

[Unreleased]: https://github.com/penhin/penhin-code/compare/v0.1.2...HEAD
[0.1.2]: https://github.com/penhin/penhin-code/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/penhin/penhin-code/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/penhin/penhin-code/releases/tag/v0.1.0
