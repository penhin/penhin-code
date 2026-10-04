# Model capability contract (issue #33)

This is the implementation contract for #33, including the user's scope changes:
no `load_skill` tool, no orchestration entrypoint in this delivery, and complete
retirement of task/progress management. Tool count is not an acceptance metric.

## Available interfaces

| Runtime | Model-visible core tools | Enforcement |
| --- | --- | --- |
| Ordinary parent | `read`, `edit`, `bash`, `ask_user` | Existing permission policy and Tool Invocation |
| Planning parent | Same catalog | Only `read` and `ask_user` execute until the user approves the complete plan |
| Parent after approval | Same catalog | Existing permissions resume; no `orchestrate` is added |
| General child | `read`, `edit`, `bash` | Role and inherited RuntimeEnvelope may narrow access |
| Explore/planner child | `read` | Read-only role |
| Verification child | `read`, `bash` | Existing verification worktree/write policy |
| Plugin activated | Base catalog plus explicitly activated Contributions | Existing activation, generation, permission and envelope contracts |

Children cannot ask the user or delegate. Internal orchestration remains available
to core callers for the future #36 implementation; this release does not expose it
to the model. The single core registry contains only read, edit, bash and ask_user. Model
projection, permission checks and execution share that catalog. Retired tool
registrations and adapters have been deleted; there is no parallel legacy catalog.

## Capability inventory

| Previous entries | Replacement / owner | Check |
| --- | --- | --- |
| `read`, `list`, `glob`, `search`, `workspace` | `read`: file snapshots, directory pagination, filename patterns and literal content search; current directory is in the system prompt. Files/workspace module retains workspace exclusions and bounded evidence. | `test_read_inspection.py`, `test_minimal_planning.py`, `test_capability_coverage.py` |
| `edit`, `edit_batch` | `edit(edits=[{path,snapshot_id,old,new}, ...])` validates every base before writing, then applies related edits atomically. `edit_batch` registration is removed. Existing `path/old/new` single-replacement calls remain supported for compatibility and do not claim snapshot validation. The files module owns writes and rollback. | `test_capability_coverage.py`, `test_tools.py` |
| `write` | File creation through `bash`, including parent-directory creation when needed. `edit` changes existing files; it does not create missing files. Bash permission approval, planning gate, worktree write policy and workspace governance still apply. | Creation → exploration → snapshot edit → command check in `test_capability_coverage.py`; denial coverage in `test_minimal_planning.py` and `test_workspace_permissions.py` |
| `bash` | Retained for commands and ordinary test execution. Persistent process interaction is still #52; this delivery does not claim development-server lifecycle coverage. | `test_tools.py`, `test_workspace_permissions.py` |
| `task`, `verify`, `agent_job_start/show/list/cancel/wait`, `agent_artifact_show`, `agent_plan_create`, `agent_dag_show/finalize`, `integration_start/show/verify` | No current model replacement, explicitly deferred by user direction. Their former tool adapters are deleted. Core Jobs, DAGs, worktrees, Artifacts, verification and integration remain intact. #36 must deliver and verify `orchestrate` before delegation coverage is declared complete. Running a test command does not replace independent Agent verification. | Existing core `test_orchestration.py`, `test_scheduler.py`; future model flow belongs to #36 |
| `task_start/show/complete`, `todo_set/show/done/clear` | Product capability retired at the user's request, including handlers, persistent TaskStatus manager, implicit task/plan associations and progress prompts. No replacement, host tracker, new progress intent protocol or migration. Existing `.tasks` files are left untouched and excluded as old internal data. | `test_progress_management_is_removed_from_execution` |
| `enter_plan`, `exit_plan`, earlier `plan` | The old plan-mode handlers and separate plan-file store are deleted. User-only `/plan`; host planning protocol for successive questions and one complete plan. Three suggested answers plus free text, not three alternative plans. Clarifications never approve implementation. User approval resumes automatically under unchanged permissions; feedback revises the plan. | `test_minimal_planning.py` |
| `compact`, `snip` | Host automatic compaction, `/compact`, `/force-snip`; session commands own restore/fork/branch. Retired tool effects, manual-compaction result flags and post-delegation guards are removed. Runtime execution facts remain distinct from the retired progress tracker; #54 owns durable fact reconstruction. | `test_compact.py`, `test_commands.py`, `test_session_manager.py` |
| `load_skill` | Removed from registry. At startup, scan workspace `skills/**/SKILL.md` and inject `name`, `description`, absolute `location` metadata into the system prompt, with instructions to load the selected file through `read`. Bodies stay out of the initial prompt. `read` supports bounded continuation and the usual workspace/sensitive-path rules. Restart to refresh automatic metadata. Explicit `/skill:name` still loads current local or activated Plugin skill content through the host. | `test_startup_skill_metadata_delivers_content_through_model_read`, `test_skills.py`, `test_commands.py`, `test_plugin_contributions.py` |

## Focused clarification addition

`ask_user` exists because ordinary work previously had no structured clarification
flow without entering planning. Its schema is:

```json
{"questions":[{"question":"Which compatibility target?","options":["3.11","3.12","3.13"]}]}
```

Each question has three distinct nonempty suggestions. The UI adds free text;
users can answer successive questions, including entering a numeric free-text
answer without turning it into a selection. This parent-only tool is serial and
declares an `ask_user` Tool Effect, applied and observed by Tool Invocation.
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
planning and compaction owned by the host. Overall orchestration/process/recovery
coverage remains dependent on #36, #52 and #54. No unavailable replacement is
advertised as delivered. Plugin and Sandbox contracts remain in their owning
issues. #32 and #43 now reference this catalog and planning contract; #36 explicitly remains a
future high-level interface rather than something approval exposes today.
