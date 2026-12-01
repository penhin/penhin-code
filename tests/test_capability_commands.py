"""User-facing capabilities through the real CLI, JSON host, and command runner."""

import json
import sys
from types import ModuleType

import penhin.plugins as sdk_plugins
import pytest
from penhin import (
    Command,
    ModelClient,
    Plugin,
    PluginRuntime,
    tool,
)
from penhin import (
    Session as CoreSession,
)
from penhin.capabilities import DraftEditor, InvocationExpired
from penhin_code import core_host
from penhin_code.agent.runner import AgentRunner
from penhin_code.agent.session import Session
from penhin_code.agent.session_store import open_session, session_store
from penhin_code.cli import main as main_module
from penhin_code.cli.commands.router import CommandRouter, LocalCommandCompleter
from penhin_code.infrastructure import config
from penhin_code.tools.workspace import Workspace
from prompt_toolkit.document import Document

from tests.helpers import Provider, text


class EntryPoint:
    """Metadata boundary: loading remains explicit, just like an installed wheel."""

    def __init__(self, name, factory):
        self.name = name
        self.value = "implementation_details:create"
        self.factory = factory
        self.loads = 0

    def load(self):
        self.loads += 1
        return self.factory


@pytest.fixture(autouse=True)
def isolated_settings(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "config" / "config.json")
    monkeypatch.setattr(config, "ENV_FILE", tmp_path / "config" / ".env")


@pytest.fixture
def installed(monkeypatch):
    points = []

    def entry_points(*, group, name=None):
        assert group == "penhin.plugins"
        return tuple(point for point in points if name is None or point.name == name)

    monkeypatch.setattr(sdk_plugins, "entry_points", entry_points)
    return points


def forbid_model(*args, **kwargs):
    pytest.fail("metadata and local commands must not initialize or request a model")


def terminal_model(monkeypatch, model):
    monkeypatch.setattr(main_module.runtime_manager, "initialize", lambda **_: None)
    monkeypatch.setattr(main_module.runtime_manager, "current", lambda: model)
    monkeypatch.setattr(
        main_module.runtime_manager, "available", lambda: model is not None
    )
    monkeypatch.setattr(main_module.runtime_manager, "close", lambda: None)


@pytest.fixture
def local_host(tmp_path):
    router = CommandRouter()
    runtime = PluginRuntime(contribution_handlers={Command: router})
    session = Session(CoreSession())
    runner = AgentRunner(session, None, plugins=runtime, workspace=Workspace(tmp_path))
    try:
        yield router, session, runner
    finally:
        runner.close()


@pytest.mark.parametrize("host", ["terminal", "json"])
@pytest.mark.parametrize("option", ["--list-capabilities", "--help"])
def test_discovery_and_help_need_neither_factory_nor_model(
    host, option, installed, monkeypatch, capsys, tmp_path
):
    installed.extend(
        EntryPoint(name, lambda: pytest.fail("factory must stay unloaded"))
        for name in ("voice", "spellcheck")
    )
    monkeypatch.setattr(main_module.runtime_manager, "initialize", forbid_model)
    monkeypatch.setattr(main_module.runtime_manager, "current", forbid_model)
    monkeypatch.setattr(ModelClient, "connect", forbid_model)
    outputs = []
    monkeypatch.setattr(main_module.ui, "print_json", outputs.append)
    invoke = main_module.main if host == "terminal" else core_host.main

    if option == "--help":
        with pytest.raises(SystemExit) as stopped:
            invoke([option])
        assert stopped.value.code == 0
        help_text = capsys.readouterr().out
        assert "--enable" in help_text and "--list-capabilities" in help_text
        assert "--plugin" not in help_text and "module:factory" not in help_text
    else:
        invoke([option])
        result = (
            outputs[0] if host == "terminal" else json.loads(capsys.readouterr().out)
        )
        assert result == {"capabilities": ["spellcheck", "voice"]}

    assert all(point.loads == 0 for point in installed)
    assert not (tmp_path / ".penhin").exists()


def test_local_help_and_completion_present_capabilities_without_loading_them(
    installed, monkeypatch
):
    point = EntryPoint("voice", lambda: pytest.fail("factory must stay unloaded"))
    installed.append(point)
    router = CommandRouter()
    lines, outputs = [], []
    monkeypatch.setattr(main_module.ui, "print_info", lines.append)
    monkeypatch.setattr(main_module.ui, "print_json", outputs.append)
    monkeypatch.setattr(ModelClient, "connect", forbid_model)

    assert router.dispatch("/help")
    assert any(line.startswith("/module ") for line in lines)
    assert not any(line.startswith("/plugin ") for line in lines)
    completions = {
        item.text
        for item in LocalCommandCompleter(router).get_completions(Document("/"), None)
    }
    assert "/module" in completions and "/plugin" not in completions
    assert router.dispatch("/module list --json")
    assert next(item for item in outputs[-1]["modules"] if item["id"] == "voice")["enabled"] is False
    assert point.loads == 0


def test_capability_commands_enable_and_revoke_the_real_registration(
    installed, local_host, monkeypatch
):
    router, session, runner = local_host
    lifecycle, outputs, feedback = [], [], []
    installed.append(
        EntryPoint(
            "voice",
            lambda: Plugin(
                "implementation",
                "1",
                startup=lambda: lifecycle.append("start"),
                shutdown=lambda: lifecycle.append("stop"),
                contributions=(
                    Command("say", "Speak locally", lambda ctx: " ".join(ctx.args)),
                ),
            ),
        )
    )
    monkeypatch.setattr(main_module.ui, "print_json", outputs.append)
    monkeypatch.setattr(main_module.ui, "print_info", feedback.append)
    monkeypatch.setattr(main_module.ui, "print_error", pytest.fail)
    monkeypatch.setattr(ModelClient, "connect", forbid_model)

    assert router.dispatch("/module enable voice", session)
    assert router.dispatch("/module active", session)
    assert outputs[-1] == {"enabled": ["voice"]}
    assert feedback[-1] == "Module enabled: voice"
    invocation = router.capture_plugin('/implementation:say "local words"')
    assert invocation is not None
    assert router.invoke_plugin(invocation, session) == "local words"
    assert router.dispatch("/module disable voice", session)
    assert router.capture_plugin("/implementation:say") is None
    with pytest.raises(InvocationExpired):
        runner.invoke_command(invocation.command)
    assert router.dispatch("/module list --json", session)
    assert next(item for item in outputs[-1]["modules"] if item["id"] == "voice")["enabled"] is False
    assert lifecycle == ["start", "stop"]
    assert session.messages == []


def test_user_switch_rejects_a_factory_and_retired_plugin_command(
    installed, local_host, monkeypatch
):
    router, session, runner = local_host
    lifecycle, errors = [], []
    module = ModuleType("capability_test_factory")

    def create():
        lifecycle.append("factory")
        return Plugin("implementation", "1", shutdown=lambda: lifecycle.append("stop"))

    module.create = create
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setattr(main_module.ui, "print_error", errors.append)
    reference = f"{module.__name__}:create"

    assert router.dispatch(f"/module enable {reference}", session)
    assert len(errors) == 1 and "developer" in errors[0].lower()
    assert lifecycle == []
    assert router.dispatch(f"/plugin activate {reference}", session)
    assert lifecycle == []
    assert runner.capability_status() == []
    assert errors[-1] == "Unknown command: /plugin"
    assert session.messages == []


@pytest.mark.parametrize("host", ["terminal", "json"])
def test_enable_flag_rejects_developer_factory_before_loading(
    host, installed, monkeypatch
):
    factories = []
    module = ModuleType("capability_rejected_factory")

    def create():
        factories.append(True)
        return Plugin("implementation", "1")

    module.create = create
    monkeypatch.setitem(sys.modules, module.__name__, module)
    reference = f"{module.__name__}:create"
    provider = Provider()
    with (
        ModelClient(provider, "offline") as model,
        pytest.raises(ValueError, match="developer"),
    ):
        if host == "terminal":
            terminal_model(monkeypatch, model)
            main_module.main(["--enable", reference, "--once", "hello"])
        else:
            core_host.main(
                ["--enable", reference, "--model", "offline", "hello"],
                connect=lambda *_: model,
            )
    assert factories == [] and provider.requests == []


@pytest.mark.parametrize("host", ["terminal", "json"])
def test_enable_contributes_tools_to_the_shared_agent_run(
    host, installed, monkeypatch, tmp_path, capsys
):
    lifecycle = []

    @tool
    def ping() -> str:
        """Report readiness."""
        return "ready"

    installed.append(
        EntryPoint(
            "readiness",
            lambda: Plugin(
                "implementation",
                "1",
                tools=(ping,),
                startup=lambda: lifecycle.append("start"),
                shutdown=lambda: lifecycle.append("stop"),
            ),
        )
    )
    provider = Provider(text("done"))
    with ModelClient(provider, "offline") as model:
        if host == "terminal":
            terminal_model(monkeypatch, model)
            main_module.main(["--enable", "readiness", "--once", "hello"])
        else:
            assert (
                core_host.main(
                    ["--enable", "readiness", "--model", "offline", "hello"],
                    connect=lambda *_: model,
                )
                == 0
            )
            result = json.loads(capsys.readouterr().out)
            assert result["status"] == "complete" and result["text"] == "done"

    assert lifecycle == ["start", "stop"]
    assert installed[0].loads == 1
    assert len(provider.requests) == 1
    assert "implementation__ping" in {
        item["name"] for item in provider.requests[0].tools
    }
    ids = session_store(tmp_path).list()
    assert len(ids) == 1
    stored = open_session(tmp_path, ids[0])
    assert [m["content"] for m in stored.state.messages if m["role"] == "user"] == [
        "hello"
    ]


@pytest.mark.parametrize("host", ["terminal", "json"])
def test_enable_reports_missing_host_capability_before_startup_or_model_request(
    host, installed, monkeypatch, tmp_path
):
    started = []
    installed.append(
        EntryPoint(
            "voice",
            lambda: Plugin(
                "implementation",
                "1",
                requires=(DraftEditor,),
                startup=lambda: started.append(True),
            ),
        )
    )
    provider = Provider()
    with (
        ModelClient(provider, "offline") as model,
        pytest.raises(ValueError, match="voice.*DraftEditor"),
    ):
        if host == "terminal":
            terminal_model(monkeypatch, model)
            main_module.main(["--enable", "voice", "--once", "hello"])
        else:
            core_host.main(
                ["--enable", "voice", "--model", "offline", "hello"],
                connect=lambda *_: model,
            )
    assert started == [] and provider.requests == []
    assert all(
        open_session(tmp_path, identifier).state.messages == []
        for identifier in session_store(tmp_path).list()
    )


def test_json_status_needs_no_model_or_factory(
    installed, monkeypatch, tmp_path, capsys
):
    point = EntryPoint("voice", lambda: pytest.fail("factory must stay unloaded"))
    installed.append(point)
    core = open_session(tmp_path)
    before = core.inspect()
    monkeypatch.setattr(ModelClient, "connect", forbid_model)

    assert core_host.main(["--session", core.id, "--status"], connect=forbid_model) == 0

    result = json.loads(capsys.readouterr().out)
    assert result["session"] == core.id and result["revision"] == before.revision
    assert point.loads == 0
    assert open_session(tmp_path, core.id).inspect() == before


def test_hidden_cli_plugin_flag_retains_developer_factory_compatibility(
    installed, monkeypatch
):
    lifecycle, outputs = [], []
    module = ModuleType("capability_cli_factory")
    module.create = lambda: Plugin(
        "implementation",
        "1",
        startup=lambda: lifecycle.append("start"),
        shutdown=lambda: lifecycle.append("stop"),
    )
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setattr(main_module.ui, "print_json", outputs.append)
    monkeypatch.setattr(ModelClient, "connect", forbid_model)
    terminal_model(monkeypatch, None)

    main_module.main(
        [
            "--plugin",
            f"{module.__name__}:create",
            "--once",
            "/help",
        ]
    )

    assert outputs == []
    assert lifecycle == ["start", "stop"]
