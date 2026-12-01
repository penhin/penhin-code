"""User capability switches over the existing in-process plugin runtime."""

from __future__ import annotations

import re

from penhin import Plugin, PluginRuntime, discover_plugins, load_plugin

_PUBLIC_ID = re.compile(r"[A-Za-z][A-Za-z0-9_-]*\Z")


def _valid_name(name: object) -> bool:
    return isinstance(name, str) and _PUBLIC_ID.fullmatch(name) is not None


def _check_name(name: str) -> None:
    if not _valid_name(name):
        raise ValueError(
            "Capability IDs must start with a letter and contain only ASCII "
            "letters, digits, hyphens or underscores; factory references are developer-only"
        )


def discover_enhancements() -> tuple[str, ...]:
    """List installed public IDs without importing factories or claiming readiness.

    IDs are case-sensitive and have no imposed length limit. Ambiguous installed
    names appear once here, but enabling them fails before any factory is loaded.
    """
    return tuple(sorted({name for name in discover_plugins() if _valid_name(name)}))


class EnhancementManager:
    """Map user IDs to activation instances; the caller owns and closes the runtime.

    Enable and disable run on the runtime's owning loop, serialized with other
    host controls. A developer activation outside this manager stays separate.
    """

    def __init__(self, runtime: PluginRuntime) -> None:
        self._runtime = runtime
        self._enabled: dict[str, Plugin] = {}

    def _active_bindings(self) -> dict[str, Plugin]:
        active = {plugin.name: plugin for plugin in self._runtime.active}
        return {
            name: plugin
            for name, plugin in tuple(self._enabled.items())
            if active.get(plugin.name) is plugin
        }

    def reconcile(self) -> None:
        """Forget stopped bindings after a host-owned developer lifecycle change."""
        self._enabled = self._active_bindings()

    def snapshot(self) -> list[dict[str, str | bool]]:
        """Include still-active IDs even if their installation is no longer visible."""
        active = self._active_bindings()
        names = set(discover_enhancements()) | active.keys()
        return [{"name": name, "enabled": name in active} for name in sorted(names)]

    async def enable(self, name: str) -> str:
        _check_name(name)
        if name in self._active_bindings():
            return name
        self._enabled.pop(name, None)
        try:
            count = discover_plugins().count(name)
            if not count:
                raise ValueError("Capability is not installed")
            if count != 1:
                raise ValueError(
                    "Multiple installed packages declare this capability ID"
                )
            plugin = load_plugin(name)
            active = self._active_bindings()
            if any(item.name == plugin.name for item in self._runtime.active):
                owner = next(
                    (key for key, item in active.items() if item.name == plugin.name),
                    None,
                )
                if owner is not None:
                    raise ValueError(
                        f"Implementation is already enabled as capability {owner!r}"
                    )
                raise ValueError(
                    "Implementation is already active through a developer entry"
                )
            await self._runtime.activate(plugin)
        except Exception as error:
            raise ValueError(f"Cannot enable capability {name!r}: {error}") from error
        self._enabled[name] = plugin
        return name

    async def disable(self, name: str) -> None:
        _check_name(name)
        plugin = self._enabled.get(name)
        if plugin is None:
            if name not in discover_enhancements():
                raise ValueError(f"Unknown capability {name!r}")
            return
        if name not in self._active_bindings():
            self._enabled.pop(name, None)
            return
        try:
            await self._runtime.deactivate(plugin.name)
        except Exception as error:
            raise ValueError(f"Cannot disable capability {name!r}: {error}") from error
        finally:
            # Runtime removes an activation before shutdown, which may itself fail
            # or be cancelled. A busy rejection leaves the original binding alive.
            if (
                self._enabled.get(name) is plugin
                and name not in self._active_bindings()
            ):
                self._enabled.pop(name, None)
