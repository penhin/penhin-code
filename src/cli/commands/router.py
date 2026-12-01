from __future__ import annotations

import shlex
from dataclasses import dataclass

from penhin.commands import RegisteredCommand
from prompt_toolkit.completion import Completer, FuzzyCompleter, WordCompleter

from penhin_code.agent.session import Session
from penhin_code.cli import ui
from penhin_code.cli.i18n import tr
from penhin_code.result import Result
from penhin_code.skills import load_skill

from .auth import COMMANDS as AUTH_COMMANDS
from .language import COMMANDS as LANGUAGE_COMMANDS
from .permissions import COMMANDS as PERMISSION_COMMANDS
from .runtime import COMMANDS as RUNTIME_COMMANDS
from .session import COMMANDS as SESSION_COMMANDS
from .types import CommandSpec
from .modules import handle_module_command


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
            *PERMISSION_COMMANDS,
            CommandSpec("/help", "Show local commands", self._help, "查看本地命令"),
            *RUNTIME_COMMANDS,
            *AUTH_COMMANDS,
            *SESSION_COMMANDS,
            *LANGUAGE_COMMANDS,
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
        if context is None or context.runner is None:
            raise ValueError("No active session")
        feedback = context.runner.invoke_command(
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
        for name, description in self.command_descriptions().items():
            ui.print_info(f"{name} {description}")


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
                f"/skill:{name}": tr("Skill", "技能") + f" · {' '.join(description.split())}"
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
