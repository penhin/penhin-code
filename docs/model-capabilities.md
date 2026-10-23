# Model capability contract (issue #33)

This is the implementation contract for #33, including the user's scope changes:
no `load_skill` tool, no orchestration entrypoint in this delivery, and complete
retirement of task/progress management. Tool count is not an acceptance metric.

## Available interfaces

| Runtime | Model-visible core tools | Enforcement |
| --- | --- | --- |
| Ordinary Agent | `read`, `edit`, `bash`, `ask_user` | Permission policy and `run_tool` |
| Planning Agent | Same catalog | Only `read` and `ask_user` execute until the user approves the complete plan |
| Agent after approval | Same catalog | Existing permissions resume; no `orchestrate` is added |
| Plugin activated | Base catalog plus explicitly activated Contributions | Existing activation, generation and capability authorization contracts |

Multi-Agent orchestration and child runtimes are removed. The single core registry contains only read, edit, bash and ask_user. Model
projection, permission checks and execution share that catalog. Retired tool
registrations and adapters have been deleted; there is no parallel legacy catalog.

## Capability inventory

| Previous entries | Replacement / owner | Check |
| --- | --- | --- |
| `read`, `list`, `glob`, `search`, `workspace` | `read`: file snapshots, directory pagination, filename patterns and literal content search; current directory is in the system prompt. Files/workspace module retains workspace exclusions and bounded evidence. | `test_read_inspection.py`, `test_minimal_planning.py`, `test_capability_coverage.py` |
| `edit`, `edit_batch` | `edit(edits=[{path,snapshot_id,old,new}, ...])` validates every base before writing, then applies related edits atomically. `edit_batch` registration is removed. Existing `path/old/new` single-replacement calls remain supported for compatibility and do not claim snapshot validation. The files module owns writes and rollback. | `test_capability_coverage.py`, `test_tools.py` |
| `write` | File creation through `bash`, including parent-directory creation when needed. `edit` changes existing files; it does not create missing files. Bash permission approval, planning gate and workspace governance still apply. | Creation → exploration → snapshot edit → command check in `test_capability_coverage.py`; denial coverage in `test_minimal_planning.py` |
| `bash` | Retained for commands and ordinary test execution. Persistent process interaction is still #52; this delivery does not claim development-server lifecycle coverage. | `test_tools.py`, `test_runner.py` |
| `task`, `verify`, Agent Jobs, DAG and integration tools | Removed, including their core implementations, workers, database adapters and worktrees. Future delegation can be introduced when required; the current foundation is a single Agent. Ordinary command tests do not claim independent Agent verification. | `test_tool_catalog.py`, `test_package_boundaries.py` |
| `task_start/show/complete`, `todo_set/show/done/clear` | Product capability retired at the user's request, including handlers, persistent TaskStatus manager, implicit task/plan associations and progress prompts. No replacement, host tracker, new progress intent protocol or migration. Existing `.tasks` files are left untouched and excluded as old internal data. | `test_progress_management_is_removed_from_execution` |
| `enter_plan`, `exit_plan`, earlier `plan` | The old plan-mode handlers and separate plan-file store are deleted. User-only `/plan`; host planning protocol for successive questions and one complete plan. Three suggested answers plus free text, not three alternative plans. Clarifications never approve implementation. User approval resumes automatically under unchanged permissions; feedback revises the plan. | `test_minimal_planning.py` |
| `compact`, `snip` | Host automatic compaction, `/compact`, `/force-snip`; session commands own restore/fork/branch. Retired tool effects, manual-compaction result flags and post-delegation guards are removed. Runtime execution facts remain distinct from the retired progress tracker; #54 owns durable fact reconstruction. | `test_compact.py`, `test_commands.py`, `test_session_manager.py` |
| `load_skill` | Removed from registry. Before each model call, scan the current workspace `skills/**/SKILL.md` and inject `name`, `description`, absolute `location` metadata into the system prompt, with instructions to load the selected file through `read`. Bodies stay out of the initial prompt. `read` supports bounded continuation and the usual workspace/sensitive-path rules. Metadata refreshes on the next model call. Explicit `/skill:name` still loads current local or activated Plugin skill content through the host. | `test_startup_skill_metadata_delivers_content_through_model_read`, `test_skills.py`, `test_commands.py`, `test_plugin_contributions.py` |

## Focused clarification addition

`ask_user` exists because ordinary work previously had no structured clarification
flow without entering planning. Its schema is:

```json
{"questions":[{"question":"Which compatibility target?","options":["3.11","3.12","3.13"]}]}
```

Each question has three distinct nonempty suggestions. The UI adds free text;
users can answer successive questions, including entering a numeric free-text
answer without turning it into a selection. This tool is serial. After validation and authorization, `run_tool` asks the
owning Session to persist the pending questions; no generic Tool Effect protocol is needed.
It needs no permission approval because it requests information, not authority.

Escape, interrupt or EOF pauses on the unanswered question. Pending questions,
answers and free-text mode are persisted in the session, survive fork/restore,
and block subsequent tools (including later calls in the same response) until
answered. On resume, host feedback carries the recorded answers to the model.
Neither a selection nor free text changes permission grants or planning approval.
The planning response protocol remains available in `/plan` without requiring a
tool call. Coverage: `test_capability_coverage.py` and `test_minimal_planning.py`.

## Delivery boundaries

The current catalog is usable for local coding, skills and clarification, with
planning and compaction owned by the host. Session restoration and pending tool
checkpoints are retained; multi-Agent orchestration, persistent process management
and broader recovery remain future work. The independent evaluation platform and
sandbox preparation code are removed. No unavailable replacement is
advertised as delivered. The
[trusted local execution decision](adr/0003-trusted-local-execution-before-sandboxing.md)
defers Sandbox delivery; trusted Plugin work does not require an OS isolation backend. Existing permission and Plugin
activation contracts remain in force; broker checks do not confine arbitrary
local Plugin code. #32 and #43 reference this catalog and planning contract;
#36 remains a future high-level interface rather than something approval
exposes today.
