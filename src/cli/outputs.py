"""Browse saved task evidence without putting it back into the model context."""

from penhin_code.cli import ui
from penhin_code.cli.i18n import tr
from penhin_code.cli.tool_preview import terminal_text


def view_output(runner, reference: str) -> None:
    """Read one saved output, following the store's UTF-8-safe page offsets."""
    offset, page = 0, 1
    try:
        while True:
            result = runner.workspace.outputs.read(reference, offset=offset)
            if not result.ok:
                ui.print_error(tr(
                    "Unable to read saved output: {error}",
                    "无法读取已保存的输出：{error}",
                    error=terminal_text(result.error),
                ))
                next_offset = None
                title = tr("Saved output unavailable", "无法读取输出")
            elif not result.message and offset == 0:
                ui.print_info(tr("Saved output is empty.", "已保存的输出为空。"))
                next_offset = None
                title = tr("End of saved output.", "已到输出末尾。")
            else:
                ui.print_info(tr("Saved output · page {page}", "已保存的输出 · 第 {page} 页", page=page))
                ui.print_info(terminal_text(result.message))
                next_offset = result.data["next_offset"]
                title = (
                    tr("Read more output", "继续查看输出")
                    if next_offset is not None
                    else tr("End of saved output.", "已到输出末尾。")
                )
            options = (("", tr("Back", "返回")),)
            if next_offset is not None:
                options += (("next", tr("Next page", "下一页")),)
            # Inline choices keep the literal output visible, including its last page.
            choice = ui.prompt_plan_choice(title, options)
            if next_offset is None or choice != "next":
                return
            offset, page = next_offset, page + 1
    except (EOFError, KeyboardInterrupt):
        return
    except (OSError, ValueError) as error:
        ui.print_error(tr(
            "Unable to read saved output: {error}",
            "无法读取已保存的输出：{error}",
            error=terminal_text(str(error)),
        ))


def browse_outputs(runner, summary: dict | None = None) -> None:
    """Offer outputs from this task's persisted report, keeping IDs internal."""
    if summary is None:
        summary = runner.report.summary()
    choices = {}
    for number, command in enumerate(summary.get("commands", []), 1):
        for channel, output in zip(
            (tr("Output", "输出"), tr("Errors", "错误")), command.get("outputs", [])
        ):
            if output.get("bytes") == 0:
                continue
            label = tr(
                "Command {number} · {channel} · {command}",
                "命令 {number} · {channel} · {command}",
                number=number,
                channel=channel,
                command=command["command"],
            )
            choices.setdefault(output["output"], terminal_text(label, multiline=False))
    for number, output in enumerate(summary.get("outputs", []), 1):
        choices.setdefault(output["output"], tr(
            "Tool result {number}", "工具结果 {number}", number=number,
        ))
    if not choices:
        return
    try:
        while True:
            reference = ui.prompt_select(
                tr("Saved outputs", "已保存的输出"),
                tuple(choices.items()) + (("", tr("Back", "返回")),),
                initial_value="",
                group_by_prefix=False,
            )
            if reference not in choices:
                return
            view_output(runner, reference)
    except (EOFError, KeyboardInterrupt):
        return
    except ValueError as error:
        ui.print_error(terminal_text(str(error)))
