"""Terminal preferences and the active session's permission configuration."""

from penhin_code.agent.session import Session
from penhin_code.cli import ui
from penhin_code.cli.i18n import tr
from penhin_code.infrastructure.config import (
    get_language,
    get_permission_mode,
    set_language,
    set_permission_mode,
)
from penhin_code.permissions import PERMISSION_CYCLE, PERMISSION_MODES

from . import CommandSpec


def handle_permission_command(args: list[str], context: Session | None = None):
    if not args:
        current = context.status().permission_mode if context is not None else get_permission_mode()
        try:
            mode = ui.prompt_select(
                tr("Choose permission mode", "选择权限模式"),
                tuple((value, value + (tr(" (current)", "（当前）") if value == current else "")) for value in PERMISSION_CYCLE),
            )
        except KeyboardInterrupt:
            return
    else:
        mode = args[0]
    if mode not in PERMISSION_MODES:
        ui.print_error(tr("Unknown permission mode: {mode}", "未知权限模式：{mode}", mode=mode))
        ui.print_info(tr("Available modes: {modes}", "可用模式：{modes}", modes=", ".join(sorted(PERMISSION_MODES))))
        return

    if context is not None:
        context.set_permission_mode(mode)
    else:
        set_permission_mode(mode)
    ui.print_info(tr("permission: {mode}", "权限：{mode}", mode=mode))


def handle_language_command(args, context=None):
    if len(args) > 1 or args and args[0] not in {"en", "zh"}:
        ui.print_error(tr("Usage: /language [en|zh]", "用法：/language [en|zh]"))
        return
    try:
        language = args[0] if args else ui.prompt_select(
            tr("Choose a language", "选择界面语言"),
            (("en", "English"), ("zh", "简体中文")),
            initial_value=get_language(),
            group_by_prefix=False,
        )
        set_language(language)
    except (EOFError, KeyboardInterrupt):
        return
    except (OSError, ValueError) as error:
        ui.print_error(str(error))
        return
    ui.print_info(tr("Language: English", "界面语言：简体中文"))
    if ui.active_terminal is not None:
        ui.active_terminal.app.invalidate()


PERMISSION_COMMAND = CommandSpec(
    "/permission", "Show or set permission mode", handle_permission_command,
    description_zh="查看或设置权限模式",
)
LANGUAGE_COMMAND = CommandSpec(
    "/language", "Select interface language", handle_language_command,
    description_zh="选择界面语言",
)
