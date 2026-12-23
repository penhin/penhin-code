"""Terminal commands: declarations, registration, completion, and small handlers."""

from __future__ import annotations

import shlex
from dataclasses import dataclass
from typing import Callable

from penhin.commands import RegisteredCommand
from prompt_toolkit.completion import Completer, FuzzyCompleter, WordCompleter

from penhin_code.agent.session import Session
from penhin_code.cli import providers, ui
from penhin_code.cli.modules import handle_module_command
from penhin_code.cli.threads import show_overview
from penhin_code.cli.ui import tr
from penhin_code.config import (
    get_language, get_permission_mode, set_language, set_permission_mode,
)
from penhin_code.permissions import PERMISSION_CYCLE, PERMISSION_MODES
from penhin_code.result import Result
from penhin_code.skills import load_skill


CommandHandler = Callable[[list[str], Session | None], None]


@dataclass(frozen=True)
class CommandSpec:
    name: str
    description: str
    handler: CommandHandler
    description_zh: str = ""


def handle_mode_command(args, context=None):
    if len(args) > 2 or len(args) == 2 and args[0].lower() != "solo":
        ui.print_error(tr("Usage: /mode [solo [ID]|coordinator]", "用法：/mode [solo [ID]|coordinator]"))
        return
    if context is None or context.project is None:
        ui.print_error(tr("Switch modes in the interactive terminal.", "请在交互终端中切换模式。"))
        return
    try:
        mode = args[0].lower() if args else ui.prompt_select(
            tr("Choose how to work", "选择工作模式"),
            (("solo", tr("Solo         Work in one session", "Solo         直接与一个 Agent 协作")),
             ("coordinator", tr("Coordinator  Delegate and track work for me", "Coordinator  自动分派任务并汇总结果"))),
            initial_value=context.mode, group_by_prefix=False,
        )
        context.switch_mode(mode, args[1] if len(args) == 2 else None)
    except (EOFError, KeyboardInterrupt):
        return
    except (ValueError, KeyError) as error:
        ui.print_error(str(error))
        return
    ui.print_info(context.mode.title())
    if context.mode == "coordinator":
        show_overview(context.project)


def handle_memory_command(args, context=None):
    if context is None or not context.project:
        ui.print_error(tr("Project memory requires the interactive terminal.", "请在交互终端中使用项目记忆。"))
        return
    state = context.project.state
    try:
        if args == ["--clear"]:
            state.clear_memory()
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
    ui.print_info("\n".join(lines) or tr("No project notes.", "暂无项目记忆。"))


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


def handle_tree_command(args, context=None):
    if context is None or len(args) > 1:
        ui.print_error(tr("Usage: /tree [revision]", "用法：/tree [修订号]"))
        return
    try:
        if args:
            context.restore_session(int(args[0]))
            ui.print_info(
                tr("Restored revision {revision}; external file changes are not undone", "已恢复修订 {revision}；外部文件的修改不会撤销", revision=args[0])
            )
        else:
            ui.print_json(context.history())
    except (KeyError, ValueError) as error:
        ui.print_error(str(error))


def handle_fork_command(args, context=None):
    if context is None or len(args) > 1:
        ui.print_error(tr("Usage: /fork [revision]", "用法：/fork [修订号]"))
        return
    try:
        context.fork_session(int(args[0]) if args else None)
        ui.print_info(tr("fork: {id}", "会话分支：{id}", id=context.status().session_id))
    except (KeyError, ValueError) as error:
        ui.print_error(str(error))


def handle_rename_command(args, context=None):
    name = " ".join(args).strip()
    if context is None or not name:
        ui.print_error(tr("Usage: /rename <name>", "用法：/rename <名称>"))
        return
    context.rename(name)
    ui.print_info(tr("session name: {name}", "会话名称：{name}", name=name))


def normalize_command_input(text: str) -> str:
    """Accept the module picker shortcut without capturing ordinary prose."""
    return "/module" if text.strip() == "module" else text


def is_local_command(text: str) -> bool:
    text = normalize_command_input(text)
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
            CommandSpec("/mode", "Switch between Solo and Coordinator", handle_mode_command, "切换 Solo 和 Coordinator 模式"),
            CommandSpec("/memory", "Project notes and decisions (--set, --forget, --clear)", handle_memory_command, "项目约定与决策（--set、--forget、--clear）"),
            CommandSpec("/permission", "Show or set permission mode", handle_permission_command, "查看或设置权限模式"),
            CommandSpec("/help", "Show local commands", self._help, "查看本地命令"),
            CommandSpec("/status", "Show session, runtime and context status", providers.handle_status_command, description_zh="查看会话、运行和上下文状态"),
            CommandSpec("/model", "Select model and thinking level", providers.handle_model_command, description_zh="选择模型和推理级别"),
            CommandSpec("/login", "Configure provider authentication", providers.handle_login_command, description_zh="配置服务商登录凭据"),
            CommandSpec("/logout", "Remove a stored provider credential", providers.handle_logout_command, description_zh="移除已保存的服务商凭据"),
            CommandSpec(
                "/plan", "Enter planning mode for the next request", handle_plan_command,
                description_zh="为下一项需求进入规划模式",
            ),
            CommandSpec("/tree", "List checkpoints or restore a revision", handle_tree_command, description_zh="列出检查点或恢复修订"),
            CommandSpec("/fork", "Fork the core session at a revision", handle_fork_command, description_zh="从指定修订创建会话分支"),
            CommandSpec("/rename", "Set the current session name", handle_rename_command, description_zh="设置当前会话名称"),
            CommandSpec(
                "/compact", "Compact with Penhin, optionally with a hint", handle_compact_command,
                description_zh="压缩上下文，可附加提示",
            ),
            CommandSpec("/language", "Select interface language", handle_language_command, "选择界面语言"),
            CommandSpec(
                "/module",
                "Browse, install and enable optional enhancements",
                handle_module_command,
                "浏览、安装和启用增强模块",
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

    def command_descriptions(self) -> dict[str, str]:
        """Read one published snapshot for help and completion across threads."""
        snapshot = self._plugin_commands
        return {
            **{
                name: tr(command.description, command.description_zh or command.description)
                for name, command in self._commands.items()
            },
            **{name: command.title for name, command in snapshot.items()},
        }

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
        text = normalize_command_input(text)
        if not text.startswith("/"):
            return False
        invocation = self.capture_plugin(text)
        if invocation is not None:
            self.invoke_plugin(invocation, context)
            return True
        command_name, *args = text.split()
        command = self._commands.get(command_name)
        if command is None:
            ui.print_error(tr("Unknown command: {name}", "未知命令：{name}", name=command_name))
            return True
        if command_name == "/module":
            try:
                args = shlex.split(text)[1:]
            except ValueError as error:
                ui.print_error(f"module: {error}")
                return True
        command.handler(args, context)
        return True

    def _help(self, _args: list[str], _context: Session | None = None) -> None:
        ui.print_info_lines([f"{name} {description}" for name, description in self.command_descriptions().items()])


class LocalCommandCompleter(Completer):
    def __init__(self, router: CommandRouter, context: Session | None = None):
        self._router = router
        self._context = context

    def get_completions(self, document, _complete_event):
        text = document.text_before_cursor
        if not text.startswith("/") or any(character.isspace() for character in text):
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
        names = sorted(descriptions, key=len) if text != "/" else list(descriptions)
        fuzzy = FuzzyCompleter(
            WordCompleter(names, sentence=True, meta_dict=descriptions),
            pattern=r"^[^\s/]+",
        )
        matches = list(fuzzy.get_completions(document, _complete_event))
        query = text.casefold()

        def priority(completion):
            name = completion.text.casefold()
            return 0 if name == query else 1 if name.startswith(query) else 2

        # Stable sorting preserves the library's relevance ordering within each tier.
        yield from sorted(matches, key=priority)
