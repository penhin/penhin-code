"""Workspace commands and their terminal interaction."""
from penhin_code.cli import ui
from penhin_code.agent.session import Session
from penhin_code.tools.coding import CODING_TOOLS
from penhin_code.tools.builtin.workspace import workspace_info
from .types import CommandSpec


def handle_workspace_command(args: list[str], context: Session | None = None):
    tools = context.runner.tools if context is not None and context.runner is not None else CODING_TOOLS
    ui.print_json(workspace_info([item.name for item in tools]))


COMMANDS = (
    CommandSpec("/workspace", "Show workspace summary", handle_workspace_command),
)
