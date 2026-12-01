"""Permissions commands and their terminal interaction."""
from penhin_code.cli import ui
from penhin_code.cli.i18n import tr
from penhin_code.infrastructure.config import get_permission_mode, set_permission_mode
from penhin_code.agent.session import Session
from penhin_code.permissions import ApprovalFlow, PERMISSION_CYCLE, PERMISSION_MODES
from .types import CommandSpec


def handle_permission_command(args: list[str], context: Session | None = None):
    if not args:
        try:
            mode = ui.prompt_select(
                tr("Choose permission mode", "选择权限模式"),
                tuple((value, value + (tr(" (current)", "（当前）") if value == get_permission_mode() else "")) for value in PERMISSION_CYCLE),
            )
        except KeyboardInterrupt:
            return
    else:
        mode = args[0]
    if mode not in PERMISSION_MODES:
        ui.print_error(tr("Unknown permission mode: {mode}", "未知权限模式：{mode}", mode=mode))
        ui.print_info(tr("Available modes: {modes}", "可用模式：{modes}", modes=", ".join(sorted(PERMISSION_MODES))))
        return

    set_permission_mode(mode)
    if context is not None:
        context.permission_mode = mode
        context.approval = ApprovalFlow()
    ui.print_info(tr("permission: {mode}", "权限：{mode}", mode=mode))


COMMANDS = (
    CommandSpec("/permission", "Show or set permission mode", handle_permission_command, description_zh="查看或设置权限模式"),
)
