from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from penhin import ModelClient, Session as CoreSession
from penhin_code.agent.session import Session
from penhin_code.cli import ui
from penhin_code.cli import providers as commands
from penhin_code.cli.commands import CommandRouter, LocalCommandCompleter
from penhin_code import config
from penhin_code import models as runtime
from prompt_toolkit.document import Document
from tests.helpers import text


@pytest.fixture
def selection(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path / "settings")
    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "settings" / "config.json")
    config.set_model_selection("deepseek", "deepseek-v4-pro", "low")
    manager = runtime.ModelManager()
    previous = SimpleNamespace(
        provider_id="deepseek", model="deepseek-v4-pro", thinking_level="low", context_window=128_000, max_tokens=8_000, close=Mock(),
    )
    manager._runtime = previous
    connections = []

    def connect(provider, model, **kwargs):
        client = SimpleNamespace(
            provider_id=provider, model=model, thinking_level=kwargs["thinking_level"], context_window=128_000, max_tokens=8_000, close=Mock(),
        )
        connections.append(client)
        return client

    monkeypatch.setattr(ModelClient, "connect", connect)
    monkeypatch.setattr(runtime, "auth_service", lambda: object())
    monkeypatch.setattr(commands, "provider_auth_ids", lambda: ("deepseek",))
    monkeypatch.setattr(commands, "auth_resolver", lambda: SimpleNamespace(
        status=lambda provider: {"configured": True, "type": "api_key", "source": "test"},
    ))
    messages, errors = [], []
    monkeypatch.setattr(ui, "print_info", lambda message, **_: messages.append(message))
    monkeypatch.setattr(ui, "print_error", errors.append)
    session = Session(CoreSession(), runtime=manager)
    yield SimpleNamespace(
        session=session, manager=manager, previous=previous, connections=connections, messages=messages, errors=errors,
    )
    session.close()


@pytest.mark.parametrize("language, thinking_title", [("en", "Choose a thinking level"), ("zh", "选择推理级别")])
def test_model_picker_applies_model_and_thinking_after_both_choices(selection, monkeypatch, language, thinking_title):
    config.set_language(language)
    original_config = config.CONFIG_FILE.read_bytes()
    prompts = []

    def choose(title, options, **kwargs):
        assert selection.manager.current() is selection.previous
        assert config.CONFIG_FILE.read_bytes() == original_config
        prompts.append((title, options, kwargs))
        return "deepseek/deepseek-v4-pro" if len(prompts) == 1 else "high"

    monkeypatch.setattr(ui, "prompt_select", choose)
    assert CommandRouter().dispatch("/model", selection.session)

    assert prompts[1][0] == thinking_title
    assert prompts[1][2]["initial_value"] == "low"
    assert ("high", "high") in prompts[1][1]
    assert len(selection.connections) == 1
    assert selection.manager.current().thinking_level == "high"
    assert config.get_provider_model("deepseek") == "deepseek-v4-pro"
    assert config.get_provider_thinking_level("deepseek") == "high"
    selection.previous.close.assert_called_once_with()
    assert selection.errors == []


@pytest.mark.parametrize("stage", [0, 1])
@pytest.mark.parametrize("interruption", [EOFError, KeyboardInterrupt])
def test_cancel_model_or_thinking_picker_preserves_runtime_and_settings(selection, monkeypatch, stage, interruption):
    original_config = config.CONFIG_FILE.read_bytes()
    answers = iter(["deepseek/deepseek-v4-pro"][:stage])

    def choose(*args, **kwargs):
        try:
            return next(answers)
        except StopIteration:
            raise interruption

    monkeypatch.setattr(ui, "prompt_select", choose)
    commands.handle_model_command([], selection.session)

    assert selection.manager.current() is selection.previous
    assert config.CONFIG_FILE.read_bytes() == original_config
    assert selection.connections == []
    selection.previous.close.assert_not_called()
    assert selection.messages == []
    assert selection.errors == []


def test_unsupported_saved_thinking_level_uses_valid_initial_choice(selection, monkeypatch):
    config.set_provider_thinking_level("deepseek", "unsupported")
    prompts = Mock(side_effect=["deepseek/deepseek-v4-pro", "high"])
    monkeypatch.setattr(ui, "prompt_select", prompts)

    commands.handle_model_command([], selection.session)

    assert prompts.call_args.kwargs["initial_value"] == "high"
    assert selection.manager.current().thinking_level == "high"


def test_model_without_thinking_support_skips_thinking_picker(selection, monkeypatch):
    monkeypatch.setattr(commands, "_select_authenticated_model", lambda: ("deepseek", "custom-model"))
    prompt = Mock(side_effect=AssertionError("Unexpected thinking prompt"))
    monkeypatch.setattr(ui, "prompt_select", prompt)

    commands.handle_model_command([], selection.session)

    prompt.assert_not_called()
    assert selection.manager.current().model == "custom-model"
    assert selection.manager.current().thinking_level is None
    assert config.get_provider_thinking_level("deepseek") == ""


def test_explicit_model_thinking_reference_remains_noninteractive(selection, monkeypatch):
    prompt = Mock(side_effect=AssertionError("Explicit selection must not prompt"))
    monkeypatch.setattr(ui, "prompt_select", prompt)

    assert CommandRouter().dispatch("/model deepseek/deepseek-v4-pro:max", selection.session)

    prompt.assert_not_called()
    assert selection.manager.current().thinking_level == "max"
    assert config.get_provider_thinking_level("deepseek") == "max"


def test_escape_from_thinking_returns_to_models_then_preserves_draft(
    selection, tmp_path, monkeypatch,
):
    from penhin import Plugin
    from tests.test_cli_plugin_lifecycle import run_terminal, until

    original_config = config.CONFIG_FILE.read_bytes()

    async def scenario(terminal, pipe):
        terminal.app.ttimeoutlen = 0.01
        pipe.send_text("/model \r")
        await until(lambda: terminal._selection is not None)
        pipe.send_text("deepseek-v4-pro\r")
        await until(lambda: terminal._selection is not None and terminal._selection.title == "Choose a thinking level")
        pipe.send_text("\x1b")
        await until(lambda: terminal._selection is not None and terminal._selection.title == "Choose a model")
        assert selection.connections == []
        assert config.CONFIG_FILE.read_bytes() == original_config
        pipe.send_text("\x1b")
        await until(lambda: terminal._selection is None)
        pipe.send_text("unfinished draft")
        await until(lambda: terminal.composer.text == "unfinished draft")

    run_terminal(tmp_path, monkeypatch, Plugin("fixture", "1"), scenario)
    assert selection.connections == []
    assert selection.errors == []


def test_escape_from_custom_model_returns_to_model_picker(selection, monkeypatch):
    original_config = config.CONFIG_FILE.read_bytes()
    select = Mock(side_effect=["deepseek/__custom__", ui.PromptBack])
    monkeypatch.setattr(ui, "prompt_select", select)
    monkeypatch.setattr(ui, "prompt_text", Mock(side_effect=ui.PromptBack))

    commands.handle_model_command([], selection.session)

    assert select.call_count == 2
    assert selection.connections == []
    assert selection.errors == []
    assert config.CONFIG_FILE.read_bytes() == original_config


def test_thinking_command_is_removed_from_dispatch_and_completion(selection):
    router = CommandRouter()
    completions = list(LocalCommandCompleter(router).get_completions(Document("/thinking"), None))

    assert completions == []
    assert router.dispatch("/thinking high")
    assert selection.errors == ["Unknown command: /thinking"]
    assert selection.connections == []


@pytest.mark.parametrize("language, context_label, window_label", [("en", "Context:", "tokens"), ("zh", "上下文：", "token")])
def test_status_before_login_estimates_context_without_model_calls(selection, make_runner, language, context_label, window_label):
    config.set_language(language)
    runner, provider = make_runner(with_model=False)
    selection.manager._runtime = None

    assert CommandRouter().dispatch("/status", runner)

    context_line = next(line for line in selection.messages if line.startswith(context_label))
    assert window_label in context_line and "128,000" not in context_line
    assert any("/login" in line and "/model" in line for line in selection.messages)
    assert runner.context_usage["estimated_input_tokens"] > 0
    assert runner.context_usage["reserve_output_tokens"] == 0
    assert provider.requests == []
    assert selection.connections == []
    assert selection.errors == []


def test_status_refreshes_context_and_includes_latest_usage_and_compaction(selection, make_runner):
    runner, provider = make_runner(text("long answer " * 1000), text("concise summary"))
    router = CommandRouter()
    router.dispatch("/status", runner)
    initial_tokens = runner.context_usage["estimated_input_tokens"]
    runner.run("Investigate this task")
    router.dispatch("/status", runner)
    assert runner.context_usage["estimated_input_tokens"] > initial_tokens + 1000
    runner.compact()
    requests_before = len(provider.requests)
    selection.messages.clear()

    router.dispatch("/status", runner)

    usage = runner.context_usage
    assert any(f"{usage['estimated_input_tokens']:,}" in line and f"{usage['context_window']:,}" in line for line in selection.messages)
    assert any(line.startswith("Last model usage:") for line in selection.messages)
    assert any(line.startswith("Last compaction:") for line in selection.messages)
    assert all("/compact" not in line for line in selection.messages)
    assert len(provider.requests) == requests_before
    assert selection.connections == []
