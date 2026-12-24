"""Present project sessions inline without changing the foreground conversation."""

from __future__ import annotations

import json

from penhin import redact_text, safe_value
from penhin_code.coordinator.scheduler import ThreadInfo
from penhin_code.cli import outputs, ui
from penhin_code.cli.tool_preview import terminal_text
from penhin_code.cli.ui import tr


def thread_label(status):
    labels = {
        "queued": ("○ Queued", "○ 排队中"),
        "blocked": ("○ Waiting for prerequisites", "○ 等待前置任务"),
        "running": ("◉ Running", "◉ 运行中"),
        "waiting": ("◇ Waiting for an answer", "◇ 等待答复"),
        "paused": ("Ⅱ Paused", "Ⅱ 已暂停"),
        "interrupted": ("! Check interrupted tool", "! 需核对中断的工具"),
        "failed": ("! Failed", "! 失败"),
        "complete": ("● Turn ended", "● 本轮结束"),
    }
    return tr(*labels[status]) if status in labels else status


def thread_details(project, info):
    lines = []
    for message in project.conversation(info.id):
        content = message["content"]
        if isinstance(content, str):
            lines.append(tr("Request", "请求") + "  " + content)
            continue
        for block in content:
            kind = block.get("type")
            if kind == "text":
                lines.append("Agent  " + block["text"])
            elif kind == "tool_use":
                lines.append(f'→ {block["name"]}\n' + ui.format_terminal_data(block.get("input")))
            elif kind == "tool_result":
                value = block["content"]
                try:
                    value = ui.format_terminal_data(safe_value(json.loads(value)))
                except (TypeError, ValueError):
                    pass
                lines.append(f'← {block.get("tool_name", "")}\n{value}')
    if info.status not in {"queued", "blocked", "running"}:
        with project.review(info.id) as session:
            if summary := session.report.summary():
                lines.append(outputs.report_text(summary))
            if request := session.input_request:
                lines.append(request.message)
    return redact_text("\n\n".join(lines)) or tr("No messages yet", "还没有消息")


def show_thread(project, info: ThreadInfo, *, expanded=None):
    terminal = ui.active_terminal
    header = tr("○ Archived", "○ 已归档") if info.archived else thread_label(info.status)
    if info.delivery == "incomplete":
        header = tr("! Incomplete", "! 未交付")
    if terminal is None:
        if expanded:
            ui.print_info(f"{header}  {info.name}\n{thread_details(project, info)}")
        return
    status = info.status
    if status == "waiting":
        request = project.input_request(info.id)
        if request and request.kind in {"tool_approval", "plan_review"}:
            header = tr("◇ Awaiting approval", "◇ 等待审批")
            status = "approval"
    details = None
    if expanded or (expanded is None and terminal.transcript.expanded(info.id)):
        details = thread_details(project, info)
    preview = " ".join(info.summary.split()) if info.status in {"running", "failed", "complete"} else ""
    if info.blocked_by:
        preview = tr("Waiting for {names}", "等待前置任务 {names}", names=", ".join(info.blocked_by))
        if info.status == "paused":
            preview = tr("Paused · ", "已暂停 · ") + preview
    if len(preview) > 180:
        preview = preview[:179] + "…"
    content = "\n".join(part for part in (info.name, preview) if part)
    terminal.transcript.update_thread(
        info.id, header, content, status, details=details, expanded=expanded,
    )


def show_overview(project):
    outstanding = [info for info in project.sessions() if info.managed and info.status != "complete"]
    if ui.active_terminal is not None:
        for info in outstanding:
            show_thread(project, info)
    elif outstanding:
        ui.print_list([f"{thread_label(item.status)}  {item.name}" for item in outstanding])
    if any(info.status in {"paused", "interrupted"} for info in outstanding):
        ui.print_info(tr(
            "Tell me which work to continue or review.",
            "直接告诉我想继续或查看哪项工作。",
        ))


def present_decisions(project, updates):
    """Recheck after the Coordinator had a chance to answer from existing context."""
    for info in updates:
        if info.status == "interrupted":
            review_interrupted(project, info)
        elif info.status == "waiting" and project.thread(info.id).status == "waiting":
            request = project.input_request(info.id)
            if request and (not info.request_id or info.request_id == request.id):
                present_request(project, info, request)


def review_interrupted(project, info):
    """A request to continue cannot settle an uncertain tool outcome."""
    with project.review(info.id) as session:
        recovery = session.recovery_info()
        if not recovery:
            return
        ui.print_info(terminal_text(info.name))
        try:
            if outputs.reconcile_tool(session, recovery):
                project.resume(info.id)
        except (EOFError, KeyboardInterrupt):
            return


def present_request(project, info, request):
    """Only a deliberate response to this exact dialog goes back to the worker."""
    label = terminal_text(safe_value(f"{info.name}\n{request.message}"))
    try:
        if request.kind == "text":
            ui.print_info(label, kind="question")
            answer = ui.prompt_text("")
        else:
            options = request.display_options(ui.get_language())
            approval = request.kind in {"tool_approval", "plan_review"}
            if approval:
                # An incidental Enter while the user is typing must never approve a tool.
                options += (("later", tr("Decide later", "稍后处理")),)
            if ui.active_terminal is not None:
                answer = ui.active_terminal.request_select(
                    label, options, group_by_prefix=False, inline_kind="approval" if approval else "question",
                    initial_value="later" if approval else None,
                )
            else:
                answer = ui.prompt_plan_choice(label, options, initial_value="later" if approval else None)
        if answer != "later" or request.kind == "text":
            project.reply(info.id, request.id, answer)
            return
    except (EOFError, KeyboardInterrupt):
        pass
    ui.print_info(tr(
        "{name} is waiting. Ask me to continue when ready.",
        "「{name}」仍在等待，准备好后告诉我继续即可。", name=info.name,
    ))
