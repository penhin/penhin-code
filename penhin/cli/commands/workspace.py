"""Workspace commands and their terminal interaction."""
from penhin.cli import ui
from penhin.agent.session import Session
from penhin.tools.registry import DEFAULT_TOOL_CATALOG, tool_names
from penhin.tools.builtin.workspace import workspace_info
from .types import CommandSpec


def handle_workspace_command(args: list[str], context: Session | None = None, *, catalog=DEFAULT_TOOL_CATALOG):
    ui.print_json(workspace_info(tool_names(catalog.schemas())))


COMMANDS = (
    CommandSpec("/workspace", "Show workspace summary", handle_workspace_command),
)
