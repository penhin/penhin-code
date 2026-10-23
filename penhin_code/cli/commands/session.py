"""Session commands and their terminal interaction."""
from typing import Any
from penhin_code.cli import ui
from penhin_code.agent.session import Session
from penhin_code.agent.context import conversation_turn_ranges, parse_snip_selectors
from penhin_code.runtime import runtime_manager
from penhin_code.agent.session_store import sessions
from .types import CommandSpec


def handle_plan_command(args: list[str], context: Session | None = None):
    if args:
        ui.print_error("Usage: /plan — then describe your request")
        return
    if context is None:
        ui.print_error("No active session for planning.")
        return
    from penhin_code.agent.planning import PlanningState, save_planning
    if not context.planning.active:
        save_planning(context, PlanningState(active=True))
    ui.print_info("规划模式已开启，请输入你的需求。最终批准前不会实施修改。")

def handle_compact_command(args: list[str], context: Session | None = None):
    if context is None:
        ui.print_error("No active session to compact.")
        return

    hint = " ".join(args).strip()
    from penhin_code.agent.compaction import CompactionError
    try:
        from penhin_code.agent.context import compact_session
        compact_session(context, runtime_manager.current(), force=True, hint=hint or None)
    except (CompactionError, ValueError) as error:
        ui.print_error(str(error))
        return
    if hint:
        ui.print_info("compact: done with hint")
    else:
        ui.print_info("compact: done")

def handle_force_snip_command(args: list[str], context: Session | None = None):
    if context is None:
        ui.print_error("No active session to snip.")
        return

    if not args:
        turns = conversation_turn_ranges(context.messages)
        if not turns:
            ui.print_info("snip: no turns")
            return
        for turn_number, start, end, summary in turns:
            ui.print_info(f"{turn_number}: messages {start + 1}-{end} {summary}")
        return

    try:
        selectors = parse_snip_selectors(args)
    except ValueError:
        ui.print_error("Usage: /force-snip [turn|start-end] ...")
        return

    snipped = context.force_snip_turns(selectors)
    ui.print_info(f"snip: marked {snipped} messages")

def _session_manager(context: Session | None):
    if context is None or context.session_manager is None:
        ui.print_error("No active session.")
        return None
    return context.session_manager

def handle_session_command(args: list[str], context: Session | None = None):
    manager = _session_manager(context)
    if manager is None:
        return
    ui.print_info(f"session: {manager.id}")
    ui.print_info(f"file: {manager.path}")
    ui.print_info(f"leaf: {manager.leaf_id or '-'}")
    ui.print_info(f"name: {manager.get_session_name() or '-'}")

def handle_tree_command(args: list[str], context: Session | None = None):
    manager = _session_manager(context)
    if manager is None:
        return
    if not args:
        lines = render_tree(manager)
        if not lines:
            ui.print_info("tree: empty session")
            return
        options = tuple((line.split()[1], line) for line in lines)
        try:
            entry_id = ui.prompt_select(
                "Session tree",
                options,
                initial_value=manager.leaf_id,
                group_by_prefix=False,
            )
        except KeyboardInterrupt:
            return
    else:
        if len(args) != 1:
            ui.print_error("Usage: /tree [entry-id]")
            return
        entry_id = args[0]
    try:
        entry_id = manager.resolve_entry_id(entry_id)
        context.branch(entry_id)
    except (KeyError, ValueError) as error:
        ui.print_error(str(error))
        return
    ui.print_info(f"tree: moved to {entry_id}; the next message will create a branch")

def handle_fork_command(args: list[str], context: Session | None = None):
    manager = _session_manager(context)
    if manager is None:
        return
    if len(args) > 1:
        ui.print_error("Usage: /fork [entry-id]")
        return
    try:
        entry_id = manager.resolve_entry_id(args[0]) if args else manager.leaf_id
        forked = manager.fork(sessions.session_dir, entry_id)
    except (KeyError, ValueError) as error:
        ui.print_error(str(error))
        return
    context.use_session(forked)
    ui.print_info(f"fork: {forked.id}")

def handle_rename_command(args: list[str], context: Session | None = None):
    manager = _session_manager(context)
    if manager is None:
        return
    name = " ".join(args).strip()
    if not name:
        ui.print_error("Usage: /rename <name>")
        return
    manager.append_session_info(name)
    ui.print_info(f"session name: {name}")


COMMANDS = (
    CommandSpec("/plan", "Enter planning mode for the next request", handle_plan_command),
    CommandSpec("/session", "Show current session and tree leaf", handle_session_command),
    CommandSpec("/tree", "Show the session tree or branch from an entry", handle_tree_command),
    CommandSpec("/fork", "Fork the session from an entry", handle_fork_command),
    CommandSpec("/rename", "Set the current session name", handle_rename_command),
    CommandSpec("/compact", "Compact current session, optionally with a hint", handle_compact_command),
    CommandSpec("/force-snip", "Mark selected history turns as snipped", handle_force_snip_command),
)


def render_tree(manager) -> list[str]:
    lines: list[str] = []

    def visit(parent_id: str | None, prefix: str) -> None:
        children = manager.children(parent_id)
        for index, entry in enumerate(children):
            last = index == len(children) - 1
            connector = "└─" if last else "├─"
            marker = " *" if entry["id"] == manager.leaf_id else ""
            lines.append(f"{prefix}{connector} {entry['id']} {_entry_summary(entry)}{marker}")
            visit(entry["id"], prefix + ("   " if last else "│  "))

    visit(None, "")
    return lines

def _entry_summary(entry: dict[str, Any], limit: int = 72) -> str:
    entry_type = str(entry.get("type", "unknown"))
    if entry_type == "message":
        message = entry.get("message", {})
        role = str(message.get("role", "message")) if isinstance(message, dict) else "message"
        content = message.get("content", "") if isinstance(message, dict) else ""
        if isinstance(content, list):
            parts = []
            for block in content:
                if isinstance(block, dict):
                    value = block.get("text") or block.get("content") or block.get("name")
                    if isinstance(value, str):
                        parts.append(value)
            text = " ".join(parts)
        else:
            text = str(content)
        text = " ".join(text.split())
        return f"{role}: {text[:limit]}"
    if entry_type == "compaction":
        artifact = entry.get("artifact")
        reason = artifact.get("reason", "compact") if isinstance(artifact, dict) else entry.get("reason", "compact")
        return f"compaction ({reason})"
    if entry_type == "context_rewrite":
        return f"context rewrite ({entry.get('reason', 'rewrite')})"
    if entry_type == "session_info":
        return f"name: {entry.get('name', '')}"
    return entry_type
