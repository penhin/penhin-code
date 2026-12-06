"""Present task reports and browse saved evidence outside the model context."""

from penhin_code.cli import ui
from penhin_code.cli.i18n import tr
from penhin_code.cli.tool_preview import terminal_text


def report_text(summary):
    status = summary.get("status", tr("unknown", "未知"))
    labels = {
        "complete": tr("Turn ended", "本轮结束"),
        "waiting": tr("Waiting for input", "等待输入"),
        "cancelled": tr("Run cancelled", "本轮已取消"),
        "limit": tr("Run limit reached; work may remain", "达到本轮执行上限，可能仍有未完成工作"),
    }
    lines = [labels.get(status, tr("Run: {status}", "本轮状态：{status}", status=status))]
    if summary.get("save_error"):
        lines.append(tr("Report could not be saved: {error}", "报告保存失败：{error}", error=summary["save_error"]))
    changes = summary.get("changes", [])
    for item in changes[:5]:
        existing = tr(" (already modified before this task)", "（此任务开始前已有修改）") if item["preexisting_change"] else ""
        lines.append(f"{item['operation']}: {item['path']}{existing}")
    if len(changes) > 5:
        lines.append(tr("… and {count} more files", "…另有 {count} 个文件", count=len(changes) - 5))
    commands = summary.get("commands", [])
    if commands:
        passed = sum(item.get("returncode") == 0 and not item.get("timeout") and not item.get("cancelled") and item.get("state") != "running" for item in commands)
        lines.append(tr(
            "Commands: {count} recorded, {passed} exited with code 0",
            "命令：共 {count} 条记录，{passed} 条退出码为 0",
            count=len(commands), passed=passed,
        ))
        running = [item for item in commands if item.get("state") == "running"]
        if running:
            lines.append(tr("Background [running]: {count}", "后台任务 [运行中]：{count}", count=len(running)))
    if summary.get("failures"):
        lines.append(tr("Earlier tool failures: {count}", "过程记录含 {count} 次工具失败", count=len(summary["failures"])))
    return terminal_text("\n".join(lines))


def view_output(session, reference: str) -> None:
    """Read one saved output, following the store's UTF-8-safe page offsets."""
    offset, page = 0, 1
    try:
        while True:
            result = session.workspace.outputs.read(reference, offset=offset)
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


def browse_outputs(session, summary: dict | None = None) -> None:
    """Offer outputs from this task's persisted report, keeping IDs internal."""
    if summary is None:
        summary = session.report.summary()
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
            view_output(session, reference)
    except (EOFError, KeyboardInterrupt):
        return
    except ValueError as error:
        ui.print_error(terminal_text(str(error)))
