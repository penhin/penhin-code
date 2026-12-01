"""Terminal adapter for Agent events and correlated input requests."""
from penhin_code.cli import ui
from penhin_code.cli.i18n import tr
from penhin import InterruptedTool, ToolResult
from penhin_code.cli.tool_preview import terminal_text, tool_preview


def report_text(summary):
    lines = [tr("Task: {status}", "任务：{status}", status=summary.get("status", tr("unknown", "未知")))]
    if summary.get("save_error"):
        lines.append(tr("Report could not be saved: {error}", "报告保存失败：{error}", error=summary["save_error"]))
    for item in summary.get("changes", []):
        existing = tr(" (already modified before this task)", "（此任务开始前已有修改）") if item["preexisting_change"] else ""
        lines.append(f"{item['operation']}: {item['path']}{existing}")
    for item in summary.get("commands", []):
        status = tr("cancelled", "已取消") if item["cancelled"] else tr("timeout", "超时") if item["timeout"] else tr("exit {code}", "退出码 {code}", code=item["returncode"])
        lines.append(tr("Command [{status}]: {command}", "命令 [{status}]：{command}", status=status, command=item["command"]))
        for channel, output in zip(("stdout", "stderr"), item.get("outputs", [])):
            if output["bytes"]:
                suffix = tr(" (saved prefix reached 32 MiB limit)", "（已保存内容达到 32 MiB 上限）") if output["storage_truncated"] else ""
                lines.append(f"  {channel}: {output['output']}{suffix}")
    for output in summary.get("outputs", []):
        lines.append(tr("Saved result: {output} ({size} bytes retained)", "已保存结果：{output}（保留 {size} 字节）", output=output["output"], size=output["saved_bytes"]))
    for item in summary.get("failures", []):
        lines.append(tr("Tool failure: {tool} — {error}", "工具失败：{tool} — {error}", tool=item["tool"], error=item["error"]))
    usage = summary.get("usage", [])
    if usage:
        lines.append(tr(
            "Model usage: {input_tokens} input / {output_tokens} output tokens",
            "模型用量：输入 {input_tokens} / 输出 {output_tokens} token",
            input_tokens=sum(item["input_tokens"] for item in usage),
            output_tokens=sum(item["output_tokens"] for item in usage),
        ))
    return terminal_text("\n".join(lines))


class TerminalAgentAdapter:
    def __init__(self) -> None:
        self._stream = None
        self._cards = {}

    def emit(self, kind: str, **payload) -> None:
        if kind == 'assistant_started':
            self._stream = ui.start_assistant_message()
        elif kind == 'text_delta':
            self._stream.write(payload['text'])
        elif kind == 'assistant_finished':
            ui.finish_stream(self._stream, tokens=payload.get('tokens'))
            self._stream = None
        elif kind == 'tool_started':
            call = payload['call']
            if call.tool_use_id not in self._cards:
                self._cards[call.tool_use_id] = ui.start_tool_call(call.tool_name, call.tool_input)
        elif kind == 'tool_finished':
            card = self._cards.pop(payload['call'].tool_use_id, None)
            ui.finish_tool_call(card, ok=payload['ok'])
        elif kind == 'tool_output':
            ui.append_tool_output(self._cards.get(payload['call_id']), payload['text'])
        elif kind == 'context_compacted':
            ui.print_info(tr("Context compacted: ~{before} → ~{after} tokens", "上下文已压缩：约 {before} → {after} token", before=payload["before_tokens"], after=payload["after_tokens"]))
        elif kind == 'run_summary':
            for card in self._cards.values():
                ui.finish_tool_call(card, ok=False)
            self._cards.clear()
            ui.print_info(report_text(payload['summary']))

    def answer(self, request) -> str:
        if request.kind == 'text':
            return ui.prompt_text(request.message)
        if request.kind == 'tool_approval':
            labels = {
                "1": tr("allow once", "允许一次"),
                "2": tr("allow this invocation for this session", "本会话允许此调用"),
                "4": tr("reject", "拒绝"),
            }
            prefix_label = "allow command prefix this session: "
            options = tuple(
                (
                    key,
                    tr("allow command prefix this session: {prefix}", "本会话允许命令前缀：{prefix}", prefix=label[len(prefix_label):])
                    if key == "3" and label.startswith(prefix_label) else labels.get(key, label),
                )
                for key, label in request.options
            )
            return ui.prompt_select(terminal_text(request.message), options, group_by_prefix=False)
        labels = (
            {"1": tr("Implement plan", "实施计划"), "2": tr("Revise plan", "计划有问题")}
            if request.kind == "plan_review" else {"4": tr("Other", "其它")}
            if request.kind == "question" else {}
        )
        options = tuple((key, labels.get(key, label)) for key, label in request.options)
        return ui.prompt_plan_choice(request.message, options)


def _reconcile_tool(runner, info) -> bool:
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
            from penhin_code.cli.outputs import browse_outputs
            browse_outputs(runner, info)
            continue
        if choice not in {"success", "failure"}:
            return False
        observed = ui.prompt_text(tr("Describe the verified outcome", "描述已核实的结果")).strip()
        if not observed:
            ui.print_info(tr("No result recorded; the task remains paused.", "未记录结果，任务保持暂停。"))
            return False
        runner.resolve(info["call_id"], ToolResult(
            value=observed, error="verified_failure" if choice == "failure" else None,
        ))
        ui.print_info(tr("Observed result recorded. The tool was not rerun.", "已记录实际结果，未重新执行工具。"))
        return True


def _continue_task() -> bool:
    return ui.prompt_plan_choice(
        tr("The task is paused. Continue its unfinished work?", "任务已暂停，是否继续未完成的工作？"),
        (("pause", tr("Leave paused", "保持暂停")),
         ("continue", tr("Continue task", "继续任务"))),
    ) == "continue"


def drive_runner(runner, query: str | None = None, *, adapter=None):
    """Interactively resume old work; new text is never substituted for it."""
    adapter = adapter or TerminalAgentAdapter()
    pending = runner.input_request
    view = runner.session.core.inspect()
    unfinished = not view.can_accept_query or bool(
        runner.session.core.state.metadata.get("planning_submission")
    )
    saved_query = query if pending is None and unfinished else None
    if saved_query is not None:
        query = None
        ui.print_info(tr(
            "The previous task is unfinished. Your new message will be kept as a draft while you review it.",
            "上一项任务尚未完成。处理暂停状态期间，你的新消息会保留为草稿。",
        ))
    state = None
    needs_continue = unfinished and pending is None
    try:
        while True:
            if (info := runner.recovery_info()) is not None:
                if not _reconcile_tool(runner, info):
                    return state
                needs_continue = True
            if needs_continue and not _continue_task():
                return state
            needs_continue = False
            request = runner.input_request
            try:
                if request is not None:
                    reply = query if query is not None else adapter.answer(request)
                    query = None
                    state = runner.resume(request.id, reply)
                else:
                    submitted, query = query, None
                    state = runner.run(submitted)
            except InterruptedTool:
                if runner.recovery_info() is None:
                    raise
                continue
            if runner.input_request is not None:
                continue
            if state.status not in {"limit", "cancelled"}:
                return state
            needs_continue = True
    except (EOFError, KeyboardInterrupt):
        return state
    finally:
        if saved_query is not None:
            if ui.restore_prompt(saved_query):
                ui.print_info(tr("Your message was returned to the draft; it was not sent.", "你的消息已放回草稿，尚未发送。"))
            else:
                ui.print_info(tr("Not sent: {query}", "尚未发送：{query}", query=terminal_text(saved_query)))
