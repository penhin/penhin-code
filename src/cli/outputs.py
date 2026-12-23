"""Present task reports and browse saved evidence outside the model context."""

from penhin import ToolResult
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
    changes = summary.get("changes", [])
    for item in changes[:5]:
        existing = tr(" (already modified before this task)", "（此任务开始前已有修改）") if item["preexisting_change"] else ""
        lines.append(f"{item['operation']}: {item['path']}{existing}")
    if len(changes) > 5:
        lines.append(tr("… and {count} more files", "…另有 {count} 个文件", count=len(changes) - 5))
    commands = summary.get("commands", [])
    if commands:
        passed = sum(item.get("returncode") == 0 and not item.get("timeout") and not item.get("cancelled") for item in commands)
        lines.append(tr(
            "Commands: {count} recorded, {passed} exited with code 0",
            "命令：共 {count} 条记录，{passed} 条退出码为 0",
            count=len(commands), passed=passed,
        ))
        pipelines = sum(bool(item.get("test_pipeline")) for item in commands)
        if pipelines:
            lines.append(tr(
                "Piped test commands: {count}. Shell exit codes alone cannot confirm their test results.",
                "含 {count} 条测试管道，单凭管道退出码无法确认测试结果。",
                count=pipelines,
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
