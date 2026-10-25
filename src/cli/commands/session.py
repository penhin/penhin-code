"""Coding dialogue and native core session controls."""

from penhin_code.agent.planning import PlanningState
from penhin_code.cli import ui
from .types import CommandSpec
from penhin import ToolResult


def handle_plan_command(args, context=None):
    if args or context is None:
        ui.print_error("Usage: /plan — then describe your request")
        return
    if not context.core.inspect().can_accept_query or context.planning.awaiting:
        ui.print_error("Finish the pending interaction before entering planning mode")
        return
    context.save_dialogue("planning", PlanningState(active=True))
    ui.print_info("规划模式已开启，请输入你的需求。最终批准前不会实施修改。")


def handle_compact_command(args, context=None):
    if context is None or context.runner is None:
        ui.print_error("No active session to compact.")
        return
    try:
        context.runner.compact(" ".join(args).strip() or None)
        ui.print_info("compact: done")
    except (ValueError, RuntimeError) as error:
        ui.print_error(str(error))


def handle_session_command(args, context=None):
    if context is None:
        ui.print_error("No active session")
        return
    view = context.core.inspect()
    ui.print_json(
        {
            "session": view.session_id,
            "revision": view.revision,
            "status": view.status,
            "name": context.core.state.metadata.get("name", ""),
            "waiting": view.waiting.model_dump(mode="json") if view.waiting else None,
            "interrupted": view.interrupted_call_id,
        }
    )


def handle_tree_command(args, context=None):
    if context is None or len(args) > 1:
        ui.print_error("Usage: /tree [revision]")
        return
    try:
        if args:
            context.core.restore(int(args[0]))
            ui.print_info(
                f"Restored revision {args[0]}; external file changes are not undone"
            )
        else:
            ui.print_json(
                {
                    "session": context.core.id,
                    "revision": context.revision,
                    "history": context.core.store.history(context.core.id),
                }
            )
    except (KeyError, ValueError) as error:
        ui.print_error(str(error))


def handle_fork_command(args, context=None):
    if context is None or len(args) > 1:
        ui.print_error("Usage: /fork [revision]")
        return
    try:
        context.core = context.core.fork(int(args[0]) if args else None)
        ui.print_info(f"fork: {context.core.id}")
    except (KeyError, ValueError) as error:
        ui.print_error(str(error))


def handle_rename_command(args, context=None):
    name = " ".join(args).strip()
    if context is None or not name:
        ui.print_error("Usage: /rename <name>")
        return
    context.update_metadata(name=name)
    ui.print_info(f"session name: {name}")


def handle_force_snip_command(args, context=None):
    from penhin_code.agent.context import conversation_turn_ranges, parse_snip_selectors

    if context is None:
        ui.print_error("No active session to snip.")
        return
    if not args:
        for number, start, end, summary in conversation_turn_ranges(context.messages):
            ui.print_info(f"{number}: messages {start + 1}-{end} {summary}")
        return
    try:
        count = context.force_snip_turns(parse_snip_selectors(args))
        ui.print_info(f"snip: marked {count} messages")
    except ValueError as error:
        ui.print_error(str(error))


def handle_continue_command(args, context=None):
    if args or context is None or context.runner is None:
        ui.print_error("Usage: /continue")
        return
    from penhin_code.cli.agent_adapter import drive_runner
    drive_runner(context.runner)


def handle_recover_command(args, context=None):
    if args or context is None or context.runner is None:
        ui.print_error("Usage: /recover")
        return
    runner = context.runner
    info = runner.recovery_info()
    if info is None:
        ui.print_info("No interrupted tool to reconcile.")
        return
    from penhin_code.cli.tool_preview import tool_preview
    ui.print_info(tool_preview(info))
    for command in info.get("commands", []):
        for output in command.get("outputs", []):
            if output["bytes"]:
                ui.print_info(f"Saved command output: /output {output['output']}")
    ui.print_info("Inspect the actual files or command outputs first. Recording a result will not rerun the tool.")
    try:
        choice = ui.prompt_select("Have you verified the outcome?", (
            ("later", "Leave unresolved"), ("success", "Verified success"), ("failure", "Verified failure"),
        ))
        if choice == "later":
            return
        observed = ui.prompt_text("Describe the verified outcome")
        if not observed.strip():
            return
        runner.resolve(info["call_id"], ToolResult(value=observed,
                       error="verified_failure" if choice == "failure" else None))
        ui.print_info("Recorded. Use /continue to resume the task.")
    except (EOFError, KeyboardInterrupt):
        return


def handle_output_command(args, context=None):
    if context is None or context.runner is None or not 1 <= len(args) <= 2:
        ui.print_error("Usage: /output output:ID [byte-offset, starting at 1]")
        return
    try:
        result = context.runner.workspace.outputs.read(args[0], offset=int(args[1]) - 1 if len(args) > 1 else 0)
        if not result.ok:
            ui.print_error(result.error)
            return
        from penhin_code.cli.tool_preview import terminal_text
        ui.print_info(terminal_text(result.message))
        if result.data["next_offset"] is not None:
            ui.print_info(f"Continue: /output {args[0]} {result.data['next_offset'] + 1}")
    except ValueError as error:
        ui.print_error(str(error))


def handle_changes_command(args, context=None):
    if context is not None and context.runner is not None:
        from penhin_code.cli.agent_adapter import report_text
        ui.print_info(report_text(context.runner.report.summary()))


def handle_context_command(args, context=None):
    if context is not None and context.runner is not None:
        report = context.runner.report.summary()
        ui.print_json({**context.runner.context_usage, "model_usage": report.get("usage", []),
                       "compactions": report.get("compactions", [])})


def handle_cancel_command(args, context=None):
    if context is not None and context.runner is not None:
        context.runner.cancel()


COMMANDS = (
    CommandSpec("/continue", "Continue an unfinished task", handle_continue_command),
    CommandSpec("/recover", "Reconcile an interrupted tool result", handle_recover_command),
    CommandSpec("/output", "Read saved command or plugin output", handle_output_command),
    CommandSpec("/changes", "Show this task's changes and commands", handle_changes_command),
    CommandSpec("/context", "Show context estimates, usage and compaction", handle_context_command),
    CommandSpec("/cancel", "Cancel the current run (also Esc)", handle_cancel_command),
    CommandSpec(
        "/plan", "Enter planning mode for the next request", handle_plan_command
    ),
    CommandSpec("/session", "Inspect the core session", handle_session_command),
    CommandSpec("/tree", "List checkpoints or restore a revision", handle_tree_command),
    CommandSpec("/fork", "Fork the core session at a revision", handle_fork_command),
    CommandSpec("/rename", "Set the current session name", handle_rename_command),
    CommandSpec(
        "/force-snip",
        "Mark selected history turns as snipped",
        handle_force_snip_command,
    ),
    CommandSpec(
        "/compact",
        "Compact with Penhin, optionally with a hint",
        handle_compact_command,
    ),
)
