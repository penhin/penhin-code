"""Persist the terminal language and apply it to the next UI render."""

from penhin_code.cli import ui
from penhin_code.cli.i18n import tr
from penhin_code.infrastructure.config import get_language, set_language

from .types import CommandSpec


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


COMMANDS = (
    CommandSpec("/language", "Select interface language", handle_language_command, "选择界面语言"),
)
