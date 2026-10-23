"""Permissions commands and their terminal interaction."""
from penhin_code.cli import ui
from penhin_code.infrastructure.config import get_permission_mode, set_permission_mode
from penhin_code.agent.session import Session
from penhin_code.permissions import PERMISSION_CYCLE, PERMISSION_MODES, PermissionMode, transition_mode
from penhin_code.tools.execution import runtime_permission_setup
from .types import CommandSpec


def handle_permission_command(args: list[str], context: Session | None = None):
    if not args:
        try:
            mode = ui.prompt_select(
                "Choose permission mode",
                tuple((value, value + (" (current)" if value == get_permission_mode() else "")) for value in PERMISSION_CYCLE),
            )
        except KeyboardInterrupt:
            return
    else:
        mode = args[0]
    if mode not in PERMISSION_MODES:
        ui.print_error(f"Unknown permission mode: {mode}")
        ui.print_info(f"Available modes: {', '.join(sorted(PERMISSION_MODES))}")
        return

    if context is not None:
        current = PermissionMode(get_permission_mode())
        target = PermissionMode(mode)
        transition_mode(current, target, context)

    set_permission_mode(mode)
    policy, approval = runtime_permission_setup(mode)
    if context is not None:
        context.policy = policy
        context.approval = approval
    ui.print_info(f"permission: {mode}")


COMMANDS = (
    CommandSpec("/permission", "Show or set permission mode", handle_permission_command),
)
