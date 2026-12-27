"""Present task reports and browse saved evidence outside the model context."""

from penhin import ToolResult
from penhin_code.agent.report import command_facts, file_facts
from penhin_code.cli import ui
from penhin_code.cli.ui import tr
from penhin_code.cli.tool_preview import terminal_text, tool_preview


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
    changes = file_facts(summary) or ()
    for item in changes[:5]:
        existing = tr(" (already modified before this task)", "（此任务开始前已有修改）") if item.preexisting_change else ""
        operation = f"{item.operation}: " if item.operation else ""
        lines.append(f"{operation}{item.path}{existing}")
    if len(changes) > 5:
        lines.append(tr("… and {count} more files", "…另有 {count} 个文件", count=len(changes) - 5))
    commands = command_facts(summary)
    if commands.rows:
        lines.append(tr(
            "Commands: {count} recorded, {passed} exited with code 0",
            "命令：共 {count} 条记录，{passed} 条退出码为 0",
            count=len(commands.rows), passed=sum(row.exited_zero for row in commands.rows),
        ))
    if commands.before_last_edit is not None:
        recent = commands.rows[commands.before_last_edit:]
        if recent:
            lines.append(tr(
                "{count} ran after the last built-in edit ({zero} exited with code 0)",
                "最后一次内置编辑后运行了 {count} 条命令，{zero} 条退出码为 0",
                count=len(recent), zero=sum(row.exited_zero for row in recent),
            ))
            for status, en, zh in (
                ("changed", "Edited files changed after {numbers}.", "编辑目标在命令 {numbers} 结束后有变化。"),
                ("unknown", "Could not compare edited files after {numbers}.",
                 "无法比对命令 {numbers} 结束时的编辑目标。"),
            ):
                numbers = [f"#{row.number}" for row in recent if row.comparison_recorded and row.comparison == status]
                if numbers:
                    visible = numbers if len(numbers) <= 5 else ["…", *numbers[-5:]]
                    lines.append(tr(en, zh, numbers=", ".join(visible)))
        else:
            lines.append(tr("No commands ran after the last built-in edit.", "最后一次内置编辑后未运行命令。"))
    elif commands.rows and changes and "edit_outcomes" not in summary:
        lines.append(tr(
            "The order of file changes and commands is unknown.",
            "无法确定文件变动与命令的先后顺序。",
        ))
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
                ui.print_info(tr("Saved output (page {page})", "已保存的输出（第 {page} 页）", page=page))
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
                "Command {number} ({channel})  {command}",
                "命令 {number}（{channel}）  {command}",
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


def reconcile_tool(session, info) -> bool:
    """Record only an outcome the user has inspected, without rerunning a tool."""
    ui.print_info(tool_preview(info))
    ui.print_info(tr(
        "This tool's outcome is uncertain. Inspect the actual files or saved output before recording a result.",
        "此工具的执行结果尚不确定。请先检查实际文件或已保存输出，再记录结果。",
    ))
    options = (
        ("later", tr("Leave unresolved", "暂不处理")),
        ("success", tr("Verified success", "已核实成功")),
        ("failure", tr("Verified failure", "已核实失败")),
    )
    if any(output.get("bytes") for command in info.get("commands", [])
           for output in command.get("outputs", [])):
        options += (("outputs", tr("View saved output", "查看已保存输出")),)
    while True:
        choice = ui.prompt_plan_choice(
            tr("Have you verified the outcome?", "是否已核实执行结果？"),
            options,
        )
        if choice == "outputs":
            browse_outputs(session, info)
            continue
        if choice not in {"success", "failure"}:
            return False
        observed = ui.prompt_text(tr("Describe the verified outcome", "描述已核实的结果")).strip()
        if not observed:
            ui.print_info(tr("No result recorded; the task remains paused.", "未记录结果，任务保持暂停。"))
            return False
        session.resolve(info["call_id"], ToolResult(
            value=observed, error="verified_failure" if choice == "failure" else None,
        ))
        ui.print_info(tr("Observed result recorded. The tool was not rerun.", "已记录实际结果，未重新执行工具。"))
        return True
