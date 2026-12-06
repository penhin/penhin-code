"""Coding dialogue and native core session controls."""

from penhin_code.cli import ui
from penhin_code.cli.i18n import tr
from . import CommandSpec


def handle_plan_command(args, context=None):
    if args or context is None:
        ui.print_error(tr("Usage: /plan — then describe your request", "用法：/plan，然后输入你的需求"))
        return
    try:
        context.start_planning()
    except ValueError:
        ui.print_error(tr("Finish the pending interaction before entering planning mode", "请先完成待处理的交互，再进入规划模式"))
        return
    ui.print_info(tr("Planning mode enabled. Describe your request; changes will wait for your final approval.", "规划模式已开启，请输入你的需求。最终批准前不会实施修改。"))


def handle_compact_command(args, context=None):
    if context is None or context.runner is None:
        ui.print_error(tr("No active session to compact.", "没有可压缩的活动会话。"))
        return
    try:
        before = context.runner.refresh_context_usage()["estimated_input_tokens"]
        context.runner.compact(" ".join(args).strip() or None)
        after = context.runner.context_usage["estimated_input_tokens"]
        ui.print_info(tr("Context compacted: ~{before:,} → ~{after:,} input tokens", "上下文已压缩：输入 token 约 {before:,} → {after:,}", before=before, after=after))
    except (ValueError, RuntimeError) as error:
        ui.print_error(str(error))


def handle_tree_command(args, context=None):
    if context is None or context.runner is None or len(args) > 1:
        ui.print_error(tr("Usage: /tree [revision]", "用法：/tree [修订号]"))
        return
    try:
        if args:
            context.runner.restore_session(int(args[0]))
            ui.print_info(
                tr("Restored revision {revision}; external file changes are not undone", "已恢复修订 {revision}；外部文件的修改不会撤销", revision=args[0])
            )
        else:
            ui.print_json(
                {
                    "session": context.core.id,
                    "revision": context.revision,
                    "history": context.core.store.history(context.core.id),
                }
            )
    except (KeyError, ValueError) as error:
        ui.print_error(str(error))


def handle_fork_command(args, context=None):
    if context is None or context.runner is None or len(args) > 1:
        ui.print_error(tr("Usage: /fork [revision]", "用法：/fork [修订号]"))
        return
    try:
        context.runner.fork_session(int(args[0]) if args else None)
        ui.print_info(tr("fork: {id}", "会话分支：{id}", id=context.core.id))
    except (KeyError, ValueError) as error:
        ui.print_error(str(error))


def handle_rename_command(args, context=None):
    name = " ".join(args).strip()
    if context is None or not name:
        ui.print_error(tr("Usage: /rename <name>", "用法：/rename <名称>"))
        return
    context.update_metadata(name=name)
    ui.print_info(tr("session name: {name}", "会话名称：{name}", name=name))


COMMANDS = (
    CommandSpec(
        "/plan", "Enter planning mode for the next request", handle_plan_command,
        description_zh="为下一项需求进入规划模式",
    ),
    CommandSpec("/tree", "List checkpoints or restore a revision", handle_tree_command, description_zh="列出检查点或恢复修订"),
    CommandSpec("/fork", "Fork the core session at a revision", handle_fork_command, description_zh="从指定修订创建会话分支"),
    CommandSpec("/rename", "Set the current session name", handle_rename_command, description_zh="设置当前会话名称"),
    CommandSpec(
        "/compact",
        "Compact with Penhin, optionally with a hint",
        handle_compact_command,
        description_zh="压缩上下文，可附加提示",
    ),
)
