"""Terminal commands: declarations, registration, completion, and small handlers."""

from __future__ import annotations

import asyncio
import shlex
from dataclasses import dataclass
from typing import Callable, Literal

from penhin.commands import RegisteredCommand
from prompt_toolkit.completion import Completer, Completion, FuzzyCompleter, WordCompleter
from prompt_toolkit.document import Document

from penhin_code.agent.session import Session
from penhin_code.cli import providers, ui
from penhin_code.cli.completions import (
    InlineCompletion, emoji_completions, issue_completions, path_completions,
)
from penhin_code.cli.local_shell import parse_shell
from penhin_code.cli.modules import handle_module_command
from penhin_code.cli.spelling import dictionary
from penhin_code.cli.threads import show_overview
from penhin_code.cli.ui import tr
from penhin_code.config import (
    LANGUAGES, editor_options, get_language, get_permission_mode, set_editor_option, set_language, set_permission_mode,
)
from penhin_code.permissions import PERMISSION_CYCLE, PERMISSION_MODES
from penhin_code.result import Result
from penhin_code.skills import load_skill
from penhin_code.tools.workspace import current_workspace, using_workspace


CommandHandler = Callable[[list[str], Session | None], None]


@dataclass(frozen=True)
class CommandSpec:
    name: str
    description: str
    handler: CommandHandler
    description_zh: str = ""
    suggest: Callable[[Session | None], bool] | None = lambda _: True
    split: Callable[[str], list[str]] = str.split
    execution: Literal["queued", "idle", "immediate"] = "queued"

    @property
    def label(self) -> str:
        return tr(self.description, self.description_zh or self.description)


def _menu(title: tuple[str, str], *items: CommandSpec) -> CommandHandler:
    """Use the same actions for keyboard selection and direct input."""
    actions = {item.name: item for item in items}

    def select(args, context):
        try:
            while True:
                name = args[0] if args else ui.prompt_select(
                    tr(*title), tuple((key, item.label) for key, item in actions.items()),
                    group_by_prefix=False,
                )
                action = actions.get(name)
                if action is None:
                    ui.print_error(tr("Choose one of {choices}", "可选操作为 {choices}", choices=", ".join(actions)))
                    return
                try:
                    action.handler(args[1:], context)
                    return
                except ui.PromptBack:
                    if args:
                        return
        except (EOFError, KeyboardInterrupt):
            return

    return select


def handle_mode_command(args, context=None):
    if len(args) > 2 or len(args) == 2 and args[0].lower() != "solo":
        ui.print_error(tr("Usage: /mode [solo [ID]|coordinator]", "用法：/mode [solo [ID]|coordinator]"))
        return
    if context is None or context.project is None:
        ui.print_error(tr("Switch modes in the interactive terminal.", "请在交互终端中切换模式。"))
        return
    previous = context.mode
    try:
        mode = args[0].lower() if args else ui.prompt_select(
            tr("Select work mode", "选择工作模式"),
            (("solo", tr("Solo         Run tasks directly", "Solo         直接执行任务")),
             ("coordinator", tr("Coordinator  Delegate and track tasks", "Coordinator  分派任务并汇总结果"))),
            initial_value=previous, group_by_prefix=False,
        )
        context.switch_mode(mode, args[1] if len(args) == 2 else None)
    except (EOFError, KeyboardInterrupt):
        return
    except (ValueError, KeyError) as error:
        ui.print_error(str(error))
        return
    ui.print_setting_change("mode", previous.title(), context.mode.title())
    if context.mode == "coordinator":
        show_overview(context.project)


def handle_access_command(args, context=None):
    if context is None or not context.project:
        ui.print_error(tr("Use the interactive terminal.", "请在交互终端中使用。"))
        return
    state = context.project.state
    try:
        if args:
            if len(args) < 2 or args[0] not in ("--reserve", "--release"):
                raise ValueError("/access [--reserve|--release] PATH")
            state.restrict(" ".join(args[1:]), release=args[0] == "--release")
        names = state.settings.private_inputs
        if names:
            ui.print_info(tr("Coordinator private inputs (shell disabled)", "Coordinator 专属输入（已停用命令执行）")
                          + "\n" + "\n".join(names))
        else:
            ui.print_info(tr("No private inputs.", "暂无专属输入。"))
    except (OSError, RuntimeError, ValueError) as error:
        ui.print_error(str(error))


def handle_memory_command(args, context=None):
    if context is None or not context.project:
        ui.print_error(tr("Project memory requires the interactive terminal.", "请在交互终端中使用项目记忆。"))
        return
    state = context.project.state
    try:
        if args == ["--clear"]:
            state.clear_memory()
        elif args[:1] in (["--accept"], ["--reject"]):
            if len(args) != 2:
                raise ValueError(tr("Choose a suggestion ID from /memory", "请使用 /memory 中的建议编号"))
            state.decide(args[1], accept=args[0] == "--accept")
        elif args[:1] == ["--set"]:
            topic, _, note = " ".join(args[1:]).partition("=")
            if not topic.strip() or not note.strip():
                raise ValueError(tr("Usage: /memory --set TOPIC = NOTE", "用法：/memory --set 主题 = 内容"))
            state.remember(note, topic=topic)
        elif args[:1] == ["--forget"]:
            state.forget(" ".join(args[1:]))
        elif args:
            state.remember(" ".join(args))
        settings = state.settings
    except (ValueError, OSError) as error:
        ui.print_error(str(error))
        return
    lines = [f"- {note}" for note in settings.notes]
    lines.extend(f"- [{title}] {note}" for title, note in settings.topics.items())
    for key, (title, note, _) in state.suggestions.copy().items():
        lines.append(tr("Pending", "待确认") + f" [{title or tr('Pinned', '固定')}] {note}")
        lines.append(f"  /memory --accept {key}   /memory --reject {key}")
    ui.print_info("\n".join(lines) or tr("No project notes.", "暂无项目记忆。"))


def handle_permission_command(args: list[str], context: Session | None = None):
    if len(args) > 1:
        ui.print_error(tr("Choose one permission mode.", "请选择一种权限模式。"))
        return
    current = context.status().permission_mode if context is not None else get_permission_mode()
    if args:
        mode = args[0]
    else:
        descriptions = {
            "default": tr("Allow read-only checks, ask before edits and other commands", "放行只读检查，编辑和其他命令先询问"),
            "auto-review": tr("Allow routine queries and project edits, review protected files and other commands", "放行常见只读查询和普通项目编辑，审核受保护文件和其他命令"),
            "full-access": tr("Run tools without approval", "直接运行工具，跳过审批"),
        }
        mode = ui.prompt_select(
            tr("Choose permission mode", "选择权限模式"),
            tuple((value, f"{ui.permission_label(value)}  {descriptions[value]}") for value in PERMISSION_CYCLE),
            initial_value=current, group_by_prefix=False,
        )
    if mode not in PERMISSION_MODES:
        ui.print_error(tr("Unknown permission mode: {mode}", "未知权限模式：{mode}", mode=mode))
        ui.print_info(tr("Available modes: {modes}", "可用模式：{modes}", modes=", ".join(sorted(PERMISSION_MODES))))
        return

    if context is not None:
        context.set_permission_mode(mode)
    else:
        set_permission_mode(mode)
    ui.print_setting_change(
        "permissions", ui.permission_label(current, localized=False), ui.permission_label(mode, localized=False),
    )


def handle_language_command(args, context=None):
    if len(args) > 1 or args and args[0] not in LANGUAGES:
        ui.print_error(tr("Available languages: {choices}", "可选语言：{choices}", choices=", ".join(LANGUAGES)))
        return
    try:
        language = args[0] if args else ui.prompt_select(
            tr("Choose a language", "选择界面语言"), tuple(LANGUAGES.items()),
            initial_value=get_language(), group_by_prefix=False,
        )
        set_language(language)
    except (OSError, ValueError) as error:
        ui.print_error(str(error))
        return
    ui.print_info(tr("Language: {name}", "界面语言：{name}", name=LANGUAGES[language]))
    if ui.active_terminal is not None:
        ui.active_terminal.app.invalidate()


def handle_theme_command(args, context=None):
    if len(args) > 1 or args and args[0] not in ui.THEMES:
        ui.print_error(tr("Available themes: {choices}", "可选配色：{choices}", choices=", ".join(ui.THEMES)))
        return
    options = {key: tr(*labels) for key, (labels, _) in ui.THEMES.items()}
    name = args[0] if args else ui.prompt_select(
        tr("Color theme", "界面配色"), tuple(options.items()),
        initial_value=ui.current_theme(), group_by_prefix=False,
    )
    ui.set_theme(name)
    ui.print_info(tr("Theme: {name}", "界面配色：{name}", name=options[name]))


def handle_editor_command(args, context=None):
    options = editor_options()
    labels = {
        "opening": tr("Opening prompt from local Git", "根据本地 Git 提供开场提示"),
        "spelling": tr("Underline English typos locally", "本地标注英文拼写错误"),
        "suggestions": tr("Suggest a follow-up · extra model usage", "建议后续提问 · 额外模型用量"),
        "reminders": tr("Check for one omission · extra model usage", "检查一处可能遗漏 · 额外模型用量"),
    }
    states = {"off": tr("Off", "关闭"), "on": tr("On", "开启")}
    title = tr("Editor", "编辑器")
    if ui.active_terminal is not None:
        policy = ui.active_terminal.hints.policy
        if policy.calls:
            title += tr(
                " · {calls} calls · {accepted} accepted · {tokens} tokens reported ({metered} calls)",
                " · {calls} 次请求 · 采纳 {accepted} 条 · 已回报 {tokens} token（{metered} 次）",
                calls=policy.calls, accepted=policy.acceptances, tokens=policy.input_tokens + policy.output_tokens,
                metered=policy.metered,
            )
    key = args[0] if args else ui.prompt_select(title, tuple(
        (name, f"{label}  ·  {states['on' if options[name] else 'off']}") for name, label in labels.items()
    ), group_by_prefix=False)
    if key not in labels or len(args) > 2 or len(args) == 2 and args[1] not in states:
        ui.print_error(tr("Usage", "用法") + " /settings editor " + "|".join(labels) + " on|off")
        return
    choice = args[1] if len(args) == 2 else ui.prompt_select(
        labels[key], tuple(states.items()), initial_value="on" if options[key] else "off", group_by_prefix=False,
    )
    if key == "spelling" and choice == "on":
        try:
            dictionary()
        except (ImportError, ValueError, OSError):
            ui.print_error(tr("Install penhin-code[spell] for local spelling.", "请安装 penhin-code[spell] 以启用本地拼写检查。"))
            return
    set_editor_option(key, choice == "on")
    if ui.active_terminal is not None:
        ui.active_terminal.refresh_editor_options()
    ui.print_info(f"{labels[key]}  ·  {states[choice]}")


def handle_queue_command(args, context=None):
    if args or ui.active_terminal is None:
        ui.print_error(tr("Use /queue in the interactive terminal.", "请在交互终端中使用 /queue。"))
        return
    ui.active_terminal.choose_pending()


def handle_aside_command(args, context=None):
    if not args:
        ui.print_error(tr("Usage: /btw <question>", "用法：/btw <问题>"))
        return
    if context is None or context.model is None:
        ui.print_error(tr("Use /login to ask a side question.", "请先用 /login 登录再旁问。"))
        return
    try:
        question = args[0]
        snapshot = context.side_question(question)
        if ui.active_terminal is None:
            ui.print_info(snapshot.answer())
        else:
            ui.active_terminal.show_aside(question, snapshot)
    except Exception as error:
        ui.print_error(tr("Side question failed: {error}", "旁问失败：{error}", error=error))


def handle_plan_command(args, context=None):
    if args or context is None:
        ui.print_error(tr("Usage: /plan", "用法：/plan"))
        return
    try:
        context.start_planning()
    except ValueError:
        ui.print_error(tr("Finish the pending interaction before entering planning mode", "请先完成待处理的交互，再进入规划模式"))
        return
    ui.print_info(tr(
        "Planning mode enabled. Describe the task. Execution requires plan approval.",
        "已启用规划模式。请描述任务，确认计划后开始执行。",
    ))


def handle_compact_command(args, context=None):
    if context is None:
        ui.print_error(tr("No active session to compact.", "没有可压缩的活动会话。"))
        return
    try:
        before = context.refresh_context_usage()["estimated_input_tokens"]
        context.compact(" ".join(args).strip() or None)
        after = context.context_usage["estimated_input_tokens"]
        ui.print_info(tr("Context compacted: ~{before:,} → ~{after:,} input tokens", "上下文已压缩：输入 token 约 {before:,} → {after:,}", before=before, after=after))
    except (ValueError, RuntimeError) as error:
        ui.print_error(str(error))


def handle_history_command(args, context=None):
    if context is None or (args and args != ["all"]):
        ui.print_error(tr("Usage: /chat history [all]", "用法：/chat history [all]"))
        return
    summary = context.history()
    revisions = summary["history"]
    lines = [
        tr("Session {session} · Current revision {revision}", "会话 {session} · 当前修订 {revision}", **summary),
        tr("Current context · User prompts {prompts} · Worker report batches {report_batches}",
           "当前上下文 · 用户输入 {prompts} 次 · 子任务汇报 {report_batches} 批", **summary),
        tr("Checkpoints {count} · Includes tool progress and session updates",
           "共 {count} 个检查点，包含工具执行进度和会话状态更新", count=len(revisions)),
    ]
    if args:
        lines.append("  ".join(map(str, revisions)))
    else:
        lines.append(tr("/chat history all lists all revision numbers", "/chat history all 查看全部修订号"))
    lines.append(tr("/chat restore <revision> restores the conversation only",
                    "/chat restore <修订号> 仅恢复对话，不回滚文件"))
    ui.print_info("\n".join(lines))


def _choose_checkpoint(context, *, fork=False):
    before = None
    while True:
        turns, before = context.previous_turns(before=before)
        options = [(str(revision), f"{revision}  {request}") for revision, request in turns]
        if fork:
            options.insert(0, ("current", tr("Current conversation", "当前会话")))
        if before is not None:
            options.append(("older", tr("Earlier turns…", "更早的对话…")))
        if not options:
            ui.print_info(tr("No earlier turns to restore.", "暂无可恢复的历史对话。"))
            return None
        selected = ui.prompt_select(
            tr("Branch from", "选择分支起点") if fork else tr("Restore after", "恢复到以下请求结束时"),
            tuple(options), group_by_prefix=False,
        )
        if selected != "older":
            return context.revision if selected == "current" else int(selected)


def handle_restore_command(args, context=None):
    if context is None or (args and (len(args) != 1 or not args[0].isdecimal())):
        ui.print_error(tr("Usage: /chat restore [revision]", "用法：/chat restore [检查点编号]"))
        return
    try:
        revision = int(args[0]) if args else _choose_checkpoint(context)
        if revision is None:
            return
        if not args and not ui.prompt_confirm(tr(
            "Restore the conversation to #{n}? Files will stay as they are.",
            "将会话恢复到 #{n}？已修改的文件会保持现状。", n=revision,
        ), default=False):
            return
        context.restore_session(revision)
        ui.print_info(tr("Conversation restored to #{n}. Files unchanged.", "会话已恢复到 #{n}，文件保持原样。", n=revision))
    except KeyError:
        ui.print_error(tr("Checkpoint not found.", "找不到该检查点。"))
    except ValueError as error:
        ui.print_error(str(error))


def handle_fork_command(args, context=None):
    if context is None or (args and (len(args) != 1 or not args[0].isdecimal())):
        ui.print_error(tr("Usage: /chat fork [revision]", "用法：/chat fork [检查点编号]"))
        return
    if context.mode == "coordinator":
        ui.print_error(tr("Switch to Solo before starting a branch.", "请先切换到 Solo 再创建会话分支。"))
        return
    try:
        revision = int(args[0]) if args else None
        if not args and ui.active_terminal is not None:
            revision = _choose_checkpoint(context, fork=True)
        identifier = context.fork_session(revision)
        ui.print_info(tr("Switched to new branch {id}", "已切换到新分支 {id}", id=identifier))
    except KeyError:
        ui.print_error(tr("Checkpoint not found.", "找不到该检查点。"))
    except ValueError as error:
        ui.print_error(str(error))


def handle_rename_command(args, context=None):
    if context is None:
        ui.print_error(tr("No active conversation.", "没有活动会话。"))
        return
    name = " ".join(args).strip() or ui.prompt_text(tr("Conversation name", "会话名称"))
    if name:
        context.rename(name)
        ui.print_info(tr("Renamed to {name}", "已重命名为 {name}", name=name))


def is_local_command(text: str) -> bool:
    return text.startswith("/") and not text.startswith("/skill:")


@dataclass(frozen=True)
class PluginInvocation:
    """Keep the activation instance captured when input was submitted."""

    text: str
    command: RegisteredCommand
    args: tuple[str, ...]


class _CommandRegistration:
    def __init__(self, router, commands):
        self._router, self._commands = router, commands
        self._revoked = False

    def publish(self) -> None:
        if self._revoked:
            raise RuntimeError("Command registration was revoked")
        self._router._plugin_commands = {
            **self._router._plugin_commands,
            **{f"/{item.id}": item for item in self._commands},
        }

    def revoke(self) -> None:
        if self._revoked:
            return
        self._revoked = True
        snapshot = dict(self._router._plugin_commands)
        for item in self._commands:
            name = f"/{item.id}"
            if snapshot.get(name) is item:
                del snapshot[name]
            if self._router._reserved.get(name) is self:
                del self._router._reserved[name]
        self._router._plugin_commands = snapshot


class CommandRouter:
    """The only public dispatcher for interactive slash commands."""

    def __init__(
        self,
        commands: tuple[CommandSpec, ...] | None = None,
    ):
        registered = commands if commands is not None else (
            CommandSpec("/login", "Log in or add an API key", providers.handle_login_command, "登录或添加 API 密钥",
                        suggest=lambda session: session is None or session.model is None),
            CommandSpec("/model", "Set model and reasoning", providers.handle_model_command, "设置模型与推理强度",
                        suggest=lambda session: session is not None and session.model is not None),
            CommandSpec("/plan", "Enable planning mode", handle_plan_command, "启用规划模式"),
            CommandSpec("/mode", "Switch work mode", handle_mode_command, "切换工作模式"),
            CommandSpec("/settings", "Edit preferences", _menu(
                ("Settings", "设置"),
                CommandSpec("language", "Interface language", handle_language_command, "界面语言"),
                CommandSpec("theme", "Color theme", handle_theme_command, "界面配色"),
                CommandSpec("permission", "Tool permissions", handle_permission_command, "工具权限"),
                CommandSpec("editor", "Draft hints and spelling", handle_editor_command, "草稿提示与拼写检查"),
            ), "修改偏好设置"),
            CommandSpec("/help", "List commands", self._help, "查看命令列表"),
            CommandSpec("/btw", "Ask about recent messages without tools", handle_aside_command,
                        "根据最近的对话旁问，不调用工具", suggest=None,
                        split=lambda text: text.split(maxsplit=1), execution="immediate"),
            CommandSpec("/chat", "Manage conversation", _menu(
                ("Current conversation", "当前会话"),
                CommandSpec("rename", "Rename conversation", handle_rename_command, "重命名会话"),
                CommandSpec("fork", "Create a branch", handle_fork_command, "创建会话分支"),
                CommandSpec("history", "View checkpoints", handle_history_command, "查看检查点"),
                CommandSpec("restore", "Restore a checkpoint", handle_restore_command, "恢复至检查点"),
                CommandSpec("compact", "Compact context", handle_compact_command, "压缩上下文"),
            ), "管理当前会话", suggest=None),
            CommandSpec("/status", "View session status", providers.handle_status_command, "查看会话状态",
                        suggest=None, execution="immediate"),
            CommandSpec("/queue", "Cancel a pending message", handle_queue_command, "取消一条待发送消息",
                        suggest=None, execution="immediate"),
            CommandSpec("/logout", "Log out", providers.handle_logout_command, "退出登录", suggest=None),
            CommandSpec("/memory", "Manage project memory", handle_memory_command, "管理项目记忆", suggest=None),
            CommandSpec("/access", "Manage private inputs", handle_access_command, "管理专属输入", suggest=None, execution="idle"),
            CommandSpec(
                "/module",
                "Manage modules",
                handle_module_command,
                "管理增强模块",
                suggest=None, split=shlex.split, execution="idle",
            ),
        )
        self._commands = {command.name: command for command in registered}
        self._plugin_commands: dict[str, RegisteredCommand] = {}
        self._reserved: dict[str, _CommandRegistration] = {}

    def prepare(self, commands: tuple[RegisteredCommand, ...]) -> _CommandRegistration:
        """Reserve a complete contribution without publishing executable entries."""
        names = [f"/{item.id}" for item in commands]
        if len(set(names)) != len(names) or any(
            name in self._commands or name in self._reserved for name in names
        ):
            raise ValueError("Plugin command conflicts with an existing registration")
        registration = _CommandRegistration(self, commands)
        self._reserved.update({name: registration for name in names})
        return registration

    def suggestions(self, context: Session | None) -> dict[str, str]:
        return {
            name: item.label for name, item in self._commands.items()
            if item.suggest and item.suggest(context)
        }

    def command_descriptions(self) -> dict[str, str]:
        """Read one published snapshot for help and completion across threads."""
        snapshot = self._plugin_commands
        return {
            **{
                name: command.label
                for name, command in self._commands.items()
            },
            **{name: command.title for name, command in snapshot.items()},
        }

    def execution(self, name: str) -> str:
        command = self._commands.get(name)
        return command.execution if command else "queued"

    def capture_plugin(self, text: str) -> PluginInvocation | None:
        name = text.split(maxsplit=1)[0] if text.strip() else ""
        command = self._plugin_commands.get(name)
        if command is None:
            return None
        args = tuple(shlex.split(text)[1:])
        return PluginInvocation(text, command, args)

    def invoke_plugin(self, invocation, context, *, bind_capabilities=None) -> str | None:
        if context is None:
            raise ValueError("No active session")
        feedback = context.invoke_command(
            invocation.command, args=invocation.args, bind_capabilities=bind_capabilities,
        )
        if feedback is not None:
            ui.print_info(feedback)
        return feedback

    @property
    def command_names(self) -> tuple[str, ...]:
        return tuple(self.command_descriptions())

    def command_description(self, name: str) -> str:
        return self.command_descriptions()[name]

    def skill_descriptions(self, context: Session | None = None) -> dict[str, str]:
        return load_skill.list_skills()

    def skill_prompt(self, text: str, context: Session | None = None) -> Result | None:
        if not text.startswith("/skill:"):
            return None
        name = text.split(maxsplit=1)[0].removeprefix("/skill:")
        loaded = load_skill(name)
        if not loaded.ok:
            return loaded
        return Result.success(
            f"Use the following skill for this request.\n\n{text}\n\n{loaded.message}"
        )

    def dispatch(self, text: str, context: Session | None = None) -> bool:
        if not is_local_command(text):
            return False
        invocation = self.capture_plugin(text)
        if invocation is not None:
            self.invoke_plugin(invocation, context)
            return True
        command_name = text.split(maxsplit=1)[0]
        command = self._commands.get(command_name)
        if command is None:
            ui.print_error(tr("Unknown command: {name}", "未知命令：{name}", name=command_name))
            return True
        try:
            args = command.split(text)[1:]
        except ValueError as error:
            ui.print_error(f"{command_name}: {error}")
            return True
        command.handler(args, context)
        return True

    def _help(self, _args: list[str], _context: Session | None = None) -> None:
        ui.print_info_lines([f"{name} {description}" for name, description in self.command_descriptions().items()])


class LocalCommandCompleter(Completer):
    def __init__(self, router: CommandRouter, context: Session | None = None):
        self._router = router
        self._context = context

    async def get_completions_async(self, document, complete_event):
        results = self.get_completions(document, complete_event)
        # Directory walks and git config must not stall keyboard input. Keep
        # ordinary typing and the existing top-level slash menu synchronous.
        text = document.text_before_cursor
        if text.startswith(("!", "$")):
            background = "/" in text
        else:
            token = document.get_word_before_cursor(WORD=True)
            background = token.startswith("#") or (token.startswith("/") and token != text)
        if background:
            results = await asyncio.to_thread(list, results)
        for item in results:
            yield item

    def get_completions(self, document, complete_event):
        text = document.text_before_cursor
        if text.startswith("/") and not any(character.isspace() for character in text):
            yield from self._commands(document, complete_event)
            return
        if text.startswith(("$", "!")):
            if "/" not in text or not parse_shell(text):
                return
            if document.current_char and not document.current_char.isspace():
                return
            # The project can reserve files before this session's next tool
            # call refreshes the workspace visibility filter.
            try:
                state = getattr(self._context, "memory_state", None)
                if state is not None and state.settings.private_inputs:
                    return
            except (OSError, ValueError):
                return
            with using_workspace(self._context.workspace if self._context else current_workspace()):
                yield from path_completions(text[1:], complete_event)
            return
        token = document.get_word_before_cursor(WORD=True)
        if not token.startswith(("/", "#", ":")) or text.lstrip().startswith(("/", "!", "$")):
            return
        if document.current_char and not document.current_char.isspace() and document.current_char not in ".,!?，。！？)]）":
            return
        if text.count("`") % 2 or text.count("```") % 2 or text.count("~~~") % 2:
            return
        if token.startswith("#"):
            with using_workspace(self._context.workspace if self._context else current_workspace()):
                yield from issue_completions(token)
        elif token.startswith(":"):
            yield from emoji_completions(token)
        else:
            # Prefixes only in prose. Fuzzy matches for ordinary path fragments
            # would keep popping up as the user types.
            for item in self._commands(Document(token), complete_event):
                if item.text.casefold().startswith(token.casefold()) and item.text != token:
                    yield InlineCompletion(item.text, start_position=-len(token), display_meta=item.display_meta)

    def _commands(self, document, complete_event):
        text = document.text_before_cursor
        if text == "/":
            for name, label in self._router.suggestions(self._context).items():
                yield Completion(name, start_position=-1, display_meta=label)
            return
        descriptions = self._router.command_descriptions()
        descriptions.update(
            {
                f"/skill:{name}": tr("Skill", "技能") + f"  {' '.join(description.split())}"
                for name, description in self._router.skill_descriptions(
                    self._context
                ).items()
            }
        )
        names = sorted(descriptions, key=len)
        fuzzy = FuzzyCompleter(
            WordCompleter(names, sentence=True, meta_dict=descriptions),
            pattern=r"^[^\s/]+",
        )
        matches = list(fuzzy.get_completions(document, complete_event))
        query = text.casefold()

        def priority(completion):
            name = completion.text.casefold()
            return 0 if name == query else 1 if name.startswith(query) else 2

        # Stable sorting preserves the library's relevance ordering within each tier.
        yield from sorted(matches, key=priority)
