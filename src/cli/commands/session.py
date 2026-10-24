"""Coding dialogue and native core session controls."""

from penhin_code.agent.planning import PlanningState
from penhin_code.cli import ui
from .types import CommandSpec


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


COMMANDS = (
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
