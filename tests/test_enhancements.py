"""Capability switches exercise installed metadata and the real plugin runtime."""

import asyncio

import pytest
from penhin import Plugin, PluginBusy, PluginRuntime, tool
from penhin.capabilities import AudioInput
from penhin.plugins import PluginCapabilityError
from penhin_code.modules import EnhancementManager, discover_enhancements


class EntryPoint:
    def __init__(self, name, factory):
        self.name, self.factory = name, factory
        self.loads = 0

    def load(self):
        self.loads += 1
        return self.factory


@pytest.fixture
def installed(monkeypatch):
    points = []

    def entry_points(*, group, name=None):
        assert group == "penhin.plugins"
        return tuple(point for point in points if name is None or point.name == name)

    monkeypatch.setattr("penhin.plugins.entry_points", entry_points)
    return points


def test_discovery_is_sorted_unique_and_never_imports_factories(installed):
    installed.extend(
        EntryPoint(name, lambda: pytest.fail("discovery imported a factory"))
        for name in (
            "voice-input",
            "notes",
            "voice-input",
            "pkg:create",
            "bad id",
            "1bad",
        )
    )
    assert discover_enhancements() == ("notes", "voice-input")
    manager = EnhancementManager(PluginRuntime())
    assert manager.snapshot() == [
        {"name": "notes", "enabled": False},
        {"name": "voice-input", "enabled": False},
    ]
    assert all(point.loads == 0 for point in installed)


def test_restricted_turn_keeps_live_plugin_hooks_without_exposing_tools():
    @tool
    def probe():
        """A tool for unrestricted turns."""
        return "ok"

    async def scenario():
        runtime = PluginRuntime()
        manager = EnhancementManager(runtime)
        hooks = manager.agent_plugins(allow_tools=False)
        plugin = Plugin("counter", "1", tools=(probe,))
        await runtime.activate(plugin)
        try:
            with hooks.lease():
                assert hooks.active == (plugin,) and not hooks.catalog()
                assert "counter__probe" in manager.agent_plugins(allow_tools=True).catalog()
        finally:
            await runtime.close()
        assert not hooks.active

    asyncio.run(scenario())


def test_enable_disable_uses_public_id_and_is_idempotent(installed):
    async def scenario():
        events = []
        plugin = Plugin(
            "implementation",
            "1",
            startup=lambda: events.append("start"),
            shutdown=lambda: events.append("stop"),
        )
        point = EntryPoint("voice-input", lambda: plugin)
        installed.append(point)
        runtime = PluginRuntime()
        manager = EnhancementManager(runtime)
        try:
            assert await manager.enable("voice-input") == "voice-input"
            assert await manager.enable("voice-input") == "voice-input"
            assert runtime.active == (plugin,) and point.loads == 1
            assert manager.snapshot() == [{"name": "voice-input", "enabled": True}]
            await manager.disable("voice-input")
            await manager.disable("voice-input")
            assert not runtime.active
            assert manager.snapshot() == [{"name": "voice-input", "enabled": False}]
            assert events == ["start", "stop"]
        finally:
            await runtime.close()

    asyncio.run(scenario())


def test_active_id_remains_visible_and_can_be_disabled_after_uninstall(installed):
    async def scenario():
        installed.append(
            EntryPoint("voice-input", lambda: Plugin("implementation", "1"))
        )
        runtime = PluginRuntime()
        manager = EnhancementManager(runtime)
        await manager.enable("voice-input")
        installed.clear()
        assert manager.snapshot() == [{"name": "voice-input", "enabled": True}]
        await manager.disable("voice-input")
        assert manager.snapshot() == []
        await runtime.close()

    asyncio.run(scenario())


def test_duplicate_installed_ids_fail_before_loading(installed):
    async def scenario():
        installed.extend(
            EntryPoint("voice-input", lambda: Plugin("implementation", "1"))
            for _ in range(2)
        )
        runtime = PluginRuntime()
        manager = EnhancementManager(runtime)
        with pytest.raises(ValueError, match="voice-input.*Multiple installed"):
            await manager.enable("voice-input")
        assert not runtime.active
        assert all(point.loads == 0 for point in installed)

    asyncio.run(scenario())


def test_different_ids_cannot_share_an_implementation_name(installed):
    async def scenario():
        starts = []
        installed.extend(
            EntryPoint(
                name,
                lambda: Plugin(
                    "implementation", "1", startup=lambda: starts.append(True)
                ),
            )
            for name in ("voice-input", "other-input")
        )
        runtime = PluginRuntime()
        manager = EnhancementManager(runtime)
        try:
            await manager.enable("voice-input")
            with pytest.raises(
                ValueError, match="other-input.*already enabled.*voice-input"
            ):
                await manager.enable("other-input")
            assert starts == [True]
            assert manager.snapshot() == [
                {"name": "other-input", "enabled": False},
                {"name": "voice-input", "enabled": True},
            ]
        finally:
            await runtime.close()

    asyncio.run(scenario())


def test_close_then_same_name_developer_activation_does_not_inherit_old_binding(
    installed,
):
    async def scenario():
        installed.append(
            EntryPoint("voice-input", lambda: Plugin("implementation", "1"))
        )
        runtime = PluginRuntime()
        manager = EnhancementManager(runtime)
        await manager.enable("voice-input")
        await runtime.close()
        replacement = Plugin("implementation", "2")
        await runtime.activate(replacement)
        try:
            assert manager.snapshot() == [{"name": "voice-input", "enabled": False}]
            await manager.disable("voice-input")
            assert runtime.active == (replacement,)
            with pytest.raises(ValueError, match="voice-input.*developer entry"):
                await manager.enable("voice-input")
            assert runtime.active == (replacement,)
        finally:
            await runtime.close()

    asyncio.run(scenario())


def test_runtime_close_allows_a_fresh_managed_activation(installed):
    async def scenario():
        installed.append(
            EntryPoint("voice-input", lambda: Plugin("implementation", "1"))
        )
        runtime = PluginRuntime()
        manager = EnhancementManager(runtime)
        await manager.enable("voice-input")
        previous = runtime.active[0]
        await runtime.close()
        await manager.enable("voice-input")
        assert runtime.active[0] is not previous
        assert manager.snapshot() == [{"name": "voice-input", "enabled": True}]
        await runtime.close()

    asyncio.run(scenario())


def test_reconcile_separates_developer_reactivation_of_the_same_plugin(installed):
    async def scenario():
        plugin = Plugin("implementation", "1")
        installed.append(EntryPoint("voice-input", lambda: plugin))
        runtime = PluginRuntime()
        manager = EnhancementManager(runtime)
        await manager.enable("voice-input")
        await runtime.deactivate(plugin.name)
        manager.reconcile()
        await runtime.activate(plugin)
        try:
            assert manager.snapshot() == [{"name": "voice-input", "enabled": False}]
            await manager.disable("voice-input")
            assert runtime.active == (plugin,)
        finally:
            await runtime.close()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "name", ["", "pkg:create", "pkg.create", "/voice-input", "two words", "1bad"]
)
def test_invalid_public_ids_never_load_developer_modules(installed, name):
    async def scenario():
        installed.append(EntryPoint(name, lambda: pytest.fail("invalid ID imported")))
        manager = EnhancementManager(PluginRuntime())
        with pytest.raises(ValueError, match="Capability IDs"):
            await manager.enable(name)
        with pytest.raises(ValueError, match="Capability IDs"):
            await manager.disable(name)
        assert installed[0].loads == 0

    asyncio.run(scenario())


def test_unknown_and_case_mismatched_ids_are_not_inferred(installed):
    async def scenario():
        installed.append(
            EntryPoint("voice-input", lambda: pytest.fail("unknown ID imported"))
        )
        manager = EnhancementManager(PluginRuntime())
        with pytest.raises(ValueError, match="Voice-input.*not installed"):
            await manager.enable("Voice-input")
        with pytest.raises(ValueError, match="Unknown capability 'missing'"):
            await manager.disable("missing")
        assert installed[0].loads == 0

    asyncio.run(scenario())


def test_missing_dependency_keeps_actionable_cause(installed):
    async def scenario():
        failure = ModuleNotFoundError("No module named 'optional_engine'")

        def create():
            raise failure

        installed.append(EntryPoint("voice-input", create))
        manager = EnhancementManager(PluginRuntime())
        with pytest.raises(ValueError, match="voice-input.*optional_engine") as error:
            await manager.enable("voice-input")
        assert error.value.__cause__ is failure
        assert manager.snapshot() == [{"name": "voice-input", "enabled": False}]

    asyncio.run(scenario())


def test_missing_host_capability_is_reported_before_startup(installed):
    async def scenario():
        starts = []
        installed.append(
            EntryPoint(
                "voice-input",
                lambda: Plugin(
                    "implementation",
                    "1",
                    requires=(AudioInput,),
                    startup=lambda: starts.append(True),
                ),
            )
        )
        runtime = PluginRuntime()
        manager = EnhancementManager(runtime)
        with pytest.raises(ValueError, match="voice-input.*AudioInput") as error:
            await manager.enable("voice-input")
        assert isinstance(error.value.__cause__, PluginCapabilityError)
        assert not starts and not runtime.active

    asyncio.run(scenario())


def test_failed_startup_rolls_back_without_adding_a_binding(installed):
    async def scenario():
        failure = RuntimeError("Missing configured model directory")
        stopped = []

        def start():
            raise failure

        installed.append(
            EntryPoint(
                "voice-input",
                lambda: Plugin(
                    "implementation",
                    "1",
                    startup=start,
                    shutdown=lambda: stopped.append(True),
                ),
            )
        )
        runtime = PluginRuntime()
        manager = EnhancementManager(runtime)
        with pytest.raises(ValueError, match="voice-input.*configured model") as error:
            await manager.enable("voice-input")
        assert error.value.__cause__ is failure
        assert not runtime.active and stopped == [True]
        assert manager.snapshot() == [{"name": "voice-input", "enabled": False}]
        await runtime.close()
        assert stopped == [True]

    asyncio.run(scenario())


def test_failed_shutdown_still_removes_the_active_binding(installed):
    async def scenario():
        failure = OSError("device cleanup failed")

        def stop():
            raise failure

        installed.append(
            EntryPoint(
                "voice-input", lambda: Plugin("implementation", "1", shutdown=stop)
            )
        )
        runtime = PluginRuntime()
        manager = EnhancementManager(runtime)
        await manager.enable("voice-input")
        with pytest.raises(
            ValueError, match="Cannot disable capability 'voice-input'"
        ) as error:
            await manager.disable("voice-input")
        assert error.value.__cause__ is failure
        assert not runtime.active
        assert manager.snapshot() == [{"name": "voice-input", "enabled": False}]
        await manager.disable("voice-input")
        await runtime.close()

    asyncio.run(scenario())


def test_busy_disable_keeps_the_binding_active(installed):
    async def scenario():
        installed.append(
            EntryPoint("voice-input", lambda: Plugin("implementation", "1"))
        )
        runtime = PluginRuntime()
        manager = EnhancementManager(runtime)
        await manager.enable("voice-input")
        with runtime.lease():
            with pytest.raises(ValueError, match="voice-input") as error:
                await manager.disable("voice-input")
            assert isinstance(error.value.__cause__, PluginBusy)
            assert manager.snapshot() == [{"name": "voice-input", "enabled": True}]
        await manager.disable("voice-input")

    asyncio.run(scenario())


def test_cancelled_startup_propagates_cancellation_and_finishes_cleanup(installed):
    async def scenario():
        started, stopped = asyncio.Event(), []

        async def start():
            started.set()
            await asyncio.Event().wait()

        installed.append(
            EntryPoint(
                "voice-input",
                lambda: Plugin(
                    "implementation",
                    "1",
                    startup=start,
                    shutdown=lambda: stopped.append(True),
                ),
            )
        )
        runtime = PluginRuntime()
        manager = EnhancementManager(runtime)
        pending = asyncio.create_task(manager.enable("voice-input"))
        await asyncio.wait_for(started.wait(), timeout=2)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        assert not runtime.active and stopped == [True]
        assert manager.snapshot() == [{"name": "voice-input", "enabled": False}]
        await runtime.close()

    asyncio.run(scenario())


def test_cancelled_shutdown_removes_binding_after_cleanup(installed):
    async def scenario():
        started, release, stopped = asyncio.Event(), asyncio.Event(), []

        async def stop():
            started.set()
            await release.wait()
            stopped.append(True)

        installed.append(
            EntryPoint(
                "voice-input", lambda: Plugin("implementation", "1", shutdown=stop)
            )
        )
        runtime = PluginRuntime()
        manager = EnhancementManager(runtime)
        await manager.enable("voice-input")
        pending = asyncio.create_task(manager.disable("voice-input"))
        await asyncio.wait_for(started.wait(), timeout=2)
        assert manager.snapshot() == [{"name": "voice-input", "enabled": False}]
        pending.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await pending
        assert stopped == [True] and not runtime.active
        await manager.disable("voice-input")
        await runtime.close()

    asyncio.run(scenario())


def test_unlisted_developer_plugin_is_not_a_public_capability(installed):
    async def scenario():
        runtime = PluginRuntime()
        manager = EnhancementManager(runtime)
        plugin = Plugin("developer_only", "1")
        await runtime.activate(plugin)
        try:
            assert manager.snapshot() == []
            with pytest.raises(ValueError, match="Unknown capability"):
                await manager.disable("developer_only")
            assert runtime.active == (plugin,)
        finally:
            await runtime.close()

    asyncio.run(scenario())
