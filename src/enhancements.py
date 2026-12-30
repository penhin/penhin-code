"""Session-bound plugin commands shared by interactive hosts.

Penhin owns activation, invocation leases and cancellation. This registry exposes
only commands from a published activation and binds submissions to that instance.
"""

from __future__ import annotations

from dataclasses import dataclass
import shlex
from uuid import uuid4

from penhin import Command, PluginRuntime
from penhin.capabilities import AudioInput, CapabilityUnavailable, DraftChanged, DraftEditor, DraftSnapshot, InvocationExpired
from penhin.commands import RegisteredCommand
from penhin_code.audio import audio_available


@dataclass(frozen=True)
class PluginInvocation:
    """A queued submission must never rebind to a replacement plugin."""

    text: str
    command: RegisteredCommand
    args: tuple[str, ...]

    def invoke(self, session, *, bind_capabilities=None) -> str | None:
        return session.invoke_command(self.command, args=self.args, bind_capabilities=bind_capabilities)


@dataclass(frozen=True)
class _Entry:
    command: RegisteredCommand
    registration: str


class _Registration:
    def __init__(self, registry, commands):
        self.registry = registry
        self.entries = {f"/{item.id}": _Entry(item, uuid4().hex) for item in commands}
        self.revoked = False

    def publish(self) -> None:
        if self.revoked:
            raise RuntimeError("Command registration was revoked")
        self.registry._published = {**self.registry._published, **self.entries}

    def revoke(self) -> None:
        if self.revoked:
            return
        self.revoked = True
        snapshot = dict(self.registry._published)
        for name, entry in self.entries.items():
            if snapshot.get(name) is entry:
                del snapshot[name]
            if self.registry._reserved.get(name) is self:
                del self.registry._reserved[name]
        self.registry._published = snapshot


class PluginCommands:
    """Reserve an entire contribution before startup and publish atomically."""

    def __init__(self, builtins=()):
        self._builtins = frozenset(builtins)
        self._published: dict[str, _Entry] = {}
        self._reserved: dict[str, _Registration] = {}

    def prepare(self, commands: tuple[RegisteredCommand, ...]) -> _Registration:
        names = [f"/{item.id}" for item in commands]
        if len(set(names)) != len(names) or any(
            name in self._builtins or name in self._reserved or name.startswith("/skill:") for name in names
        ):
            raise ValueError("Plugin command conflicts with an existing registration")
        registration = _Registration(self, commands)
        self._reserved.update({name: registration for name in names})
        return registration

    def plugin_descriptions(self) -> dict[str, str]:
        return {name: entry.command.title for name, entry in self._published.items()}

    def published_commands(self) -> list[dict[str, str]]:
        return [
            dict(name=name, title=entry.command.title, registration=entry.registration)
            for name, entry in self._published.items()
        ]

    def capture_plugin(self, text: str, *, registration: str | None = None) -> PluginInvocation | None:
        name = text.split(maxsplit=1)[0] if text.strip() else ""
        entry = self._published.get(name)
        if entry is None:
            return None
        if registration is not None and registration != entry.registration:
            raise InvocationExpired("The command changed. Reopen the module list.")
        return PluginInvocation(text, entry.command, tuple(shlex.split(text)[1:]))


class SessionPlugins(PluginRuntime):
    """One command registry per foreground session. Activation stays explicit."""

    def __init__(self, *, commands=None, supported_capabilities=None):
        self.commands = commands if commands is not None else PluginCommands()
        if supported_capabilities is None:
            supported_capabilities = (DraftEditor, AudioInput) if audio_available() else (DraftEditor,)
        super().__init__(
            supported_capabilities=supported_capabilities,
            contribution_handlers={Command: self.commands},
        )


class _Draft:
    """Stage replacements locally. The editor commits against its captured draft."""

    def __init__(self, text, audio):
        self.snapshot = DraftSnapshot(text, 0)
        self.scope = None
        self.audio = audio

    def bind(self, scope):
        self.scope = scope
        bound = {DraftEditor: self}
        if self.audio is not None:
            bound[AudioInput] = self.audio.bind(scope)
        return bound

    async def read(self):
        self.scope.check()
        return self.snapshot

    async def replace(self, text: str, *, expected_revision: int) -> None:
        self.scope.check()
        if not isinstance(text, str):
            raise TypeError("Draft text must be a string")
        if self.snapshot.revision != expected_revision:
            raise DraftChanged("The draft changed. Your text was kept.")
        self.snapshot = DraftSnapshot(text, self.snapshot.revision + 1)


def _requires_audio(session, name: str) -> bool:
    owner = name.removeprefix("/").partition(":")[0]
    return any(item.name == owner and AudioInput in item.requires for item in session.plugins.active)


def capabilities(session, action: str, name: str | None = None):
    """Manage only public installed IDs. Discovery never imports a factory."""
    if action == "enable" and name:
        session.enable_capability(name)
    elif action == "disable" and name:
        session.disable_capability(name)
    elif action != "list" or name is not None:
        raise ValueError("Invalid capability action")
    commands = session.plugins.commands.published_commands()
    for command in commands:
        command["audio"] = _requires_audio(session, command["name"])
    return dict(capabilities=session.capability_status(), commands=commands)


def invoke_plugin(session, text: str, registration: str, draft: str, *, audio=None):
    """Invoke one exact registration without sending text to a model or submitting a draft."""
    if not isinstance(registration, str) or not registration or not isinstance(draft, str):
        raise ValueError("Invalid command or draft")
    invocation = session.plugins.commands.capture_plugin(text, registration=registration)
    if invocation is None:
        raise InvocationExpired("The command is no longer enabled.")
    if _requires_audio(session, invocation.command.id) != (audio is not None):
        raise CapabilityUnavailable("Microphone permission must match the selected command")
    target = _Draft(draft, audio)
    feedback = invocation.invoke(session, bind_capabilities=target.bind)
    return dict(feedback=feedback, replacement=target.snapshot.text if target.snapshot.revision else None)
