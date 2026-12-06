import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from penhin_code.cli.commands import providers
from penhin_code.cli.commands import router
from penhin.auth import ApiKeyCredential, InMemoryCredentialStore
from penhin import Session as CoreSession
from penhin_code.agent.session import Session
from prompt_toolkit.document import Document


def empty_context() -> Session:
    return Session(CoreSession())


def test_handle_local_command_ignores_normal_input() -> None:
    assert router.CommandRouter().dispatch("hello") is False


def test_handle_local_command_shows_help() -> None:
    with patch("penhin_code.cli.commands.providers.ui.print_info") as mocked_print_info:
        assert router.CommandRouter().dispatch("/help") is True

    mocked_print_info.assert_any_call("/permission Show or set permission mode")
    mocked_print_info.assert_any_call("/help Show local commands")
    mocked_print_info.assert_any_call("/status Show session, runtime and context status")
    mocked_print_info.assert_any_call("/model Select model and thinking level")
    assert all("/provider" not in call.args[0] for call in mocked_print_info.call_args_list)
    mocked_print_info.assert_any_call("/module Browse, install and enable optional enhancements")
    mocked_print_info.assert_any_call("/compact Compact with Penhin, optionally with a hint")
    mocked_print_info.assert_any_call("/tree List checkpoints or restore a revision")
    mocked_print_info.assert_any_call("/fork Fork the core session at a revision")


def test_handle_local_command_shows_status() -> None:
    from tests.helpers import display_session
    context = display_session(provider="anthropic", model="claude-test")

    with (
        patch.dict(
            "penhin_code.cli.commands.providers.os.environ",
            {
                "PENHIN_VERSION": "2.6.11",
                "LLM_PROVIDER": "anthropic",
                "ANTHROPIC_BASE_URL": "https://api.example.com/v1",
                "HTTPS_PROXY": "http://127.0.0.1:15715",
            },
            clear=True,
        ),
        patch("penhin_code.cli.commands.providers.workspace_info", return_value={"cwd": "/tmp/project"}),
        patch("penhin_code.cli.commands.providers.get_permission_mode", return_value="default"),
        patch("penhin_code.cli.commands.providers.auth_resolver", return_value=SimpleNamespace(status=lambda _provider: {"configured": False, "type": None, "source": "not set", "backend": None})),
        patch("penhin_code.cli.commands.providers.setting_sources", return_value="User config, Project env"),
        patch("penhin_code.cli.commands.providers.ui.print_info") as mocked_print_info,
    ):
        assert router.CommandRouter().dispatch("/status", context) is True

    lines = [call.args[0] for call in mocked_print_info.call_args_list]
    assert lines[:17] == [
        "Version: 2.6.11",
        "Session name: /rename to add a name",
        f"Session ID: {context.core.id}",
        "cwd: /tmp/project",
        "API provider: Anthropic",
        "Authentication: not configured (-; not set)",
        "Anthropic base URL: https://api.example.com/v1",
        "Proxy: http://127.0.0.1:15715",
        "",
        "Model: claude-test",
        "Thinking: -",
        "Model compatibility: compatible",
        "Permission mode: default",
        "Setting sources: User config, Project env",
        f"Session status: {context.core.inspect().status}",
        f"Checkpoint: {context.revision}",
        "Authenticated providers: none",
    ]
    assert lines[17].startswith("Context: ~")
    context.close()


def test_status_uses_live_selection_and_permissions_instead_of_saved_defaults(make_runner, monkeypatch):
    from penhin_code.infrastructure import config
    from penhin import ModelClient
    from tests.helpers import Provider

    config.set_model_selection("anthropic", "saved-model", "low")
    config.set_permission_mode("default")
    context, _ = make_runner(mode="full-access")
    context.agent.model = ModelClient(Provider(), "custom-model", provider_id="custom", thinking_level="high")
    monkeypatch.setattr(providers, "auth_resolver", lambda: SimpleNamespace(status=lambda _: {"configured": False}))

    lines = providers.build_status_lines(context)

    assert "API provider: custom" in lines
    assert "Model: custom-model" in lines
    assert "Thinking: high" in lines
    assert "Permission mode: full-access" in lines


def test_status_uses_openai_compatible_base_url() -> None:
    with patch.dict(
        "penhin_code.cli.commands.providers.os.environ",
        {
            "LLM_PROVIDER": "openai",
            "OPENAI_BASE_URL": "https://api.deepseek.com/v1",
        },
        clear=True,
    ), patch("penhin_code.cli.commands.providers.auth_resolver", return_value=SimpleNamespace(status=lambda _provider: {"configured": False, "type": None, "source": "not set", "backend": None})):
        assert providers.build_status_lines()[4:7] == [
            "API provider: OpenAI",
        "Authentication: not configured (-; not set)",
            "OpenAI base URL: https://api.deepseek.com/v1",
        ]




def test_handle_local_command_reports_unknown_command() -> None:
    with patch("penhin_code.cli.commands.providers.ui.print_error") as mocked_print_error:
        assert router.CommandRouter().dispatch("/missing") is True

    mocked_print_error.assert_called_once_with("Unknown command: /missing")


def test_removed_auth_compatibility_commands_are_unknown() -> None:
    with patch("penhin_code.cli.commands.providers.ui.print_error") as mocked_print_error:
        assert router.CommandRouter().dispatch("/api-key") is True
        assert router.CommandRouter().dispatch("/auth migrate") is True

    assert [call.args[0] for call in mocked_print_error.call_args_list] == [
        "Unknown command: /api-key",
        "Unknown command: /auth",
    ]


def test_handle_permission_command_shows_current_mode() -> None:
    with (
        patch("penhin_code.cli.commands.settings.get_permission_mode", return_value="auto-review"),
        patch("penhin_code.cli.commands.settings.ui.prompt_select", return_value="auto-review") as prompt_select,
        patch("penhin_code.cli.commands.settings.ui.print_info") as mocked_print_info,
    ):
        assert router.CommandRouter().dispatch("/permission") is True

    assert prompt_select.call_args.args[0] == "Choose permission mode"
    mocked_print_info.assert_called_once_with("permission: auto-review")


def test_handle_permission_command_updates_config_and_context() -> None:
    context = empty_context()

    with (
        patch("penhin_code.infrastructure.config.set_permission_mode") as mocked_set_permission_mode,
        patch("penhin_code.cli.commands.settings.ui.print_info") as mocked_print_info,
    ):
        assert router.CommandRouter().dispatch("/permission full-access", context) is True

    mocked_set_permission_mode.assert_called_once_with("full-access")
    mocked_print_info.assert_called_once_with("permission: full-access")
    assert context.permission_mode == "full-access"
    assert not context.approval.approved


def test_handle_permission_command_rejects_unknown_mode() -> None:
    with (
        patch("penhin_code.cli.commands.settings.ui.print_error") as mocked_print_error,
        patch("penhin_code.cli.commands.settings.ui.print_info") as mocked_print_info,
    ):
        assert router.CommandRouter().dispatch("/permission unsafe") is True

    mocked_print_error.assert_called_once_with("Unknown permission mode: unsafe")
    mocked_print_info.assert_called_once()
    assert "verification" not in mocked_print_info.call_args.args[0]


def test_handle_compact_command_requires_context() -> None:
    with patch("penhin_code.cli.commands.session.ui.print_error") as mocked_print_error:
        assert router.CommandRouter().dispatch("/compact keep decisions") is True

    mocked_print_error.assert_called_once_with("No active session to compact.")




def test_handle_model_command_updates_config_and_runtime() -> None:
    context = empty_context()
    with (
        patch.object(context, "switch_model") as switch,
        patch("penhin_code.cli.commands.providers.configured_provider", return_value="anthropic"),
        patch("penhin_code.cli.commands.providers.ui.print_info") as mocked_print_info,
    ):
        assert router.CommandRouter().dispatch("/model claude-test", context) is True

    switch.assert_called_once_with("anthropic", "claude-test", thinking_level=None)
    mocked_print_info.assert_called_once_with("model: anthropic/claude-test")


def test_handle_model_command_switches_provider_with_pi_style_reference() -> None:
    context = empty_context()
    with (
        patch("penhin_code.cli.commands.providers.configured_provider", return_value="anthropic"),
        patch("penhin_code.cli.commands.providers._apply_provider_selection") as apply_selection,
        patch("penhin_code.cli.commands.providers.ui.print_info") as print_info,
    ):
        assert router.CommandRouter().dispatch("/model deepseek/deepseek-v4-pro:max", context) is True

    apply_selection.assert_called_once_with("deepseek", "deepseek-v4-pro", "max", context=context)
    print_info.assert_called_once_with("model: deepseek/deepseek-v4-pro · thinking max")


def test_login_refuses_to_collect_credentials_without_storage_consent() -> None:
    provider = Mock()
    with (
        patch("penhin_code.cli.commands.providers.credential_store", side_effect=providers.CredentialStoreUnavailable("unavailable")),
        patch("penhin_code.cli.commands.providers.ui.prompt_confirm", return_value=False),
        patch("penhin_code.cli.commands.providers.provider_auth", return_value=provider),
        patch("penhin_code.cli.commands.providers.ui.print_info") as print_info,
        patch("penhin_code.cli.commands.providers.ui.print_error") as print_error,
    ):
        providers._login_api_key("openai")

    provider.login.assert_not_called()
    assert "not encrypted" in print_info.call_args.args[0]
    assert print_error.call_args.args[0] == "login cancelled: no credential storage backend was selected"


def test_login_storage_consent_selects_file_before_collecting_secret() -> None:
    store = InMemoryCredentialStore()
    provider = Mock()
    provider.login.return_value = ApiKeyCredential(key="stored-secret")
    with (
        patch("penhin_code.cli.commands.providers.credential_store", side_effect=[providers.CredentialStoreUnavailable("unavailable"), store]),
        patch("penhin_code.cli.commands.providers.ui.prompt_confirm", return_value=True),
        patch("penhin_code.cli.commands.providers.set_credential_backend") as set_backend,
        patch("penhin_code.cli.commands.providers.provider_auth", return_value=provider),
        patch("penhin_code.cli.commands.providers._select_provider_model", return_value="gpt-5.4"),
        patch("penhin_code.cli.commands.providers._apply_provider_selection"),
        patch("penhin_code.cli.commands.providers.ui.print_info"),
    ):
        providers._login_api_key("openai")

    set_backend.assert_called_once_with("file")
    provider.login.assert_called_once()
    assert store.read("openai") == ApiKeyCredential(key="stored-secret")


def test_login_chooses_authentication_type_before_api_key_provider() -> None:
    with (
        patch("penhin_code.cli.commands.providers.ui.prompt_select", side_effect=["api_key", "gemini"]) as prompt_select,
        patch("penhin_code.cli.commands.providers._login_api_key") as login_api_key,
    ):
        providers.handle_login_command([])

    assert prompt_select.call_args_list[0].args == (
        "Choose how to sign in",
        (("oauth", "Sign in with an account"), ("api_key", "Sign in with an API key")),
    )
    assert prompt_select.call_args_list[0].kwargs == {"group_by_prefix": False}
    assert prompt_select.call_args_list[1].args == (
        "Choose a provider",
        (
            ("anthropic", "Anthropic"),
            ("openai", "OpenAI"),
            ("gemini", "Google Gemini"),
            ("deepseek", "DeepSeek"),
        ),
    )
    assert prompt_select.call_args_list[1].kwargs == {"group_by_prefix": False}
    login_api_key.assert_called_once_with("gemini", context=None)


def test_login_account_only_lists_account_providers() -> None:
    with (
        patch("penhin_code.cli.commands.providers.ui.prompt_select", side_effect=["oauth", "anthropic"]) as prompt_select,
        patch("penhin_code.cli.commands.providers._login_oauth") as login_oauth,
    ):
        providers.handle_login_command([])

    assert prompt_select.call_args_list[1].args == (
        "Choose a provider",
        (
            ("anthropic", "Anthropic"),
            ("openai-codex", "OpenAI Codex"),
        ),
    )
    login_oauth.assert_called_once_with("anthropic", context=None)


def test_login_anthropic_still_asks_for_authentication_type() -> None:
    with (
        patch("penhin_code.cli.commands.providers.ui.prompt_select", return_value="oauth") as prompt_select,
        patch("penhin_code.cli.commands.providers._login_oauth") as login_oauth,
    ):
        providers.handle_login_command(["anthropic"])

    prompt_select.assert_called_once_with(
        "Choose how to sign in to Anthropic",
        (("oauth", "Sign in with an account"), ("api_key", "Sign in with an API key")),
        group_by_prefix=False,
    )
    login_oauth.assert_called_once_with("anthropic", context=None)


def test_login_single_method_provider_skips_authentication_type_prompt() -> None:
    with (
        patch("penhin_code.cli.commands.providers.ui.prompt_select") as prompt_select,
        patch("penhin_code.cli.commands.providers._login_api_key") as login_api_key,
    ):
        providers.handle_login_command(["openai"])

    prompt_select.assert_not_called()
    login_api_key.assert_called_once_with("openai", context=None)


def test_login_command_cancels_silently_when_account_flow_is_interrupted() -> None:
    with (
        patch("penhin_code.cli.commands.providers._login_oauth", side_effect=KeyboardInterrupt),
        patch("penhin_code.cli.commands.providers.ui.print_error") as print_error,
    ):
        assert router.CommandRouter().dispatch("/login openai-codex") is True

    print_error.assert_not_called()


def test_account_login_continues_to_selected_protocol_method() -> None:
    credential = SimpleNamespace(type="oauth")
    oauth = Mock()
    oauth.login.return_value = credential
    with (
        patch("penhin_code.cli.commands.providers.ui.prompt_select", return_value="device_code") as prompt_select,
        patch("penhin_code.cli.commands.providers._writable_store", return_value=InMemoryCredentialStore()),
        patch("penhin_code.cli.commands.providers.provider_auth", return_value=oauth),
        patch("penhin_code.cli.commands.providers._save_login") as save_login,
    ):
        providers._login_oauth("openai-codex")

    prompt_select.assert_called_once_with(
        "Choose account login method",
        (("browser", "Browser login"), ("device_code", "Device code login (headless)")),
        group_by_prefix=False,
    )
    assert oauth.login.call_args.args[0] == "oauth"
    assert oauth.login.call_args.kwargs == {"oauth_method": "device_code"}
    assert save_login.call_args.args[:2] == ("openai-codex", credential)


def test_terminal_auth_always_shows_url_and_only_attempts_browser_launch() -> None:
    interaction = providers.TerminalAuthInteraction()
    with (
        patch("penhin_code.cli.commands.providers.ui.print_auth_url") as print_auth_url,
        patch("penhin_code.cli.commands.providers.open_browser") as open_browser,
        patch("penhin_code.cli.commands.providers.ui.print_info") as print_info,
    ):
        interaction.notify(
            "auth_url",
            url="https://provider.example/authorize?state=temporary",
            instructions="Complete login in your browser.",
        )

    print_auth_url.assert_called_once_with(
        "https://provider.example/authorize?state=temporary",
        "Complete login in your browser.",
    )
    open_browser.assert_called_once_with("https://provider.example/authorize?state=temporary")
    print_info.assert_not_called()


def test_provider_is_not_a_user_facing_command() -> None:
    with patch("penhin_code.cli.commands.providers.ui.print_error") as print_error:
        assert router.CommandRouter().dispatch("/provider openai gpt-4.1") is True

    print_error.assert_called_once_with("Unknown command: /provider")


def test_model_command_without_argument_opens_unified_model_selector() -> None:
    context = empty_context()
    with (
        patch("penhin_code.cli.commands.providers.configured_provider", return_value="anthropic"),
        patch("penhin_code.cli.commands.providers._select_authenticated_model", return_value=("anthropic", "claude-sonnet-5")) as select_model,
        patch.object(context, "switch_model"),
        patch("penhin_code.cli.commands.providers.ui.prompt_select", return_value="high"),
        patch("penhin_code.cli.commands.providers.ui.print_info"),
    ):
        assert router.CommandRouter().dispatch("/model", context) is True

    select_model.assert_called_once_with()


def test_unified_model_selector_only_includes_authenticated_providers() -> None:
    statuses = {"anthropic": True, "openai": False, "openai-codex": True, "gemini": False, "deepseek": False}
    with (
        patch("penhin_code.cli.commands.providers.configured_provider", return_value="anthropic"),
        patch("penhin_code.cli.commands.providers.auth_resolver", return_value=SimpleNamespace(status=lambda provider: {"configured": statuses[provider]})),
        patch("penhin_code.cli.commands.providers.ui.prompt_select", return_value="openai-codex/gpt-5.6-sol") as select,
    ):
        assert providers._select_authenticated_model() == ("openai-codex", "gpt-5.6-sol")

    options = select.call_args.args[1]
    assert all(value.startswith(("anthropic/", "openai-codex/")) for value, _label in options)












def test_setup_command_completion_returns_completer() -> None:
    completer = router.LocalCommandCompleter(router.CommandRouter())
    completions = list(completer.get_completions(Document("/modu"), None))
    assert [completion.text for completion in completions] == ["/module"]


def test_command_completion_ranks_exact_then_prefix_then_fuzzy(tmp_path, monkeypatch):
    from penhin_code.cli.commands import CommandSpec
    from penhin_code.skills import SkillLoader

    monkeypatch.setattr(router, "load_skill", SkillLoader(tmp_path))
    commands = tuple(CommandSpec(name, "Description", lambda *_: None) for name in (
        "/h-e-l-p", "/helper", "/help", "/unrelated",
    ))
    completer = router.LocalCommandCompleter(router.CommandRouter(commands))
    def matches(text):
        return [item.text for item in completer.get_completions(Document(text), None)]

    assert matches("/help") == ["/help", "/helper", "/h-e-l-p"]
    assert matches("/HLP") == ["/help", "/helper", "/h-e-l-p"]
    assert matches("/zzq") == []
    assert matches("/help argument") == []
    assert matches("text /hlp") == []
    assert matches("/") == [command.name for command in commands]


def test_skill_completion_is_dynamic_and_keeps_builtin_commands_distinct(tmp_path, monkeypatch):
    from penhin_code.skills import SkillLoader

    monkeypatch.setattr(router, "load_skill", SkillLoader(tmp_path))
    completer = router.LocalCommandCompleter(router.CommandRouter())
    assert list(completer.get_completions(Document("/skill:"), None)) == []
    skill = tmp_path / "plan" / "SKILL.md"
    skill.parent.mkdir()
    skill.write_text("---\nname: plan\ndescription: Review a proposed plan\n---\nCheck the scope.\n")

    candidates = list(completer.get_completions(Document("/skill:pl"), None))
    assert [item.text for item in candidates] == ["/skill:plan"]
    assert candidates[0].display_meta_text == "Skill · Review a proposed plan"
    assert [item.text for item in completer.get_completions(Document("/skpln"), None)] == ["/skill:plan"]
    assert "/plan" in [item.text for item in completer.get_completions(Document("/pl"), None)]
    prompt = router.CommandRouter().skill_prompt("/skill:plan review this change")
    assert prompt.ok
    assert "Check the scope." in prompt.message
    assert "review this change" in prompt.message
    skill.unlink()
    assert list(completer.get_completions(Document("/skill:"), None)) == []
    assert not router.CommandRouter().skill_prompt("/skill:plan").ok








def test_retired_commands_are_not_executable_or_completable():
    commands = router.CommandRouter()
    retired = {"/workspace", "/circuit", "/session", "/auth", "/plugin", "/capability", "/changes"}
    completions = {item.text for item in router.LocalCommandCompleter(commands).get_completions(Document("/"), None)}
    assert not retired.intersection(completions)
    with patch("penhin_code.cli.ui.print_error") as error:
        for name in sorted(retired):
            assert commands.dispatch(name)
    assert [call.args[0] for call in error.call_args_list] == [f"Unknown command: {name}" for name in sorted(retired)]


def test_status_includes_other_authenticated_providers():
    with (
        patch("penhin_code.cli.commands.providers.configured_provider", return_value="anthropic"),
        patch("penhin_code.cli.commands.providers.provider_auth_ids", return_value=("anthropic", "gemini")),
        patch("penhin_code.cli.commands.providers.auth_resolver", return_value=SimpleNamespace(status=lambda provider: {"configured": provider == "gemini", "type": None, "source": "not set"})),
    ):
        assert "Authenticated providers: Google Gemini" in providers.build_status_lines()


@pytest.fixture
def command_runtime(tmp_path, make_runner, monkeypatch):
    from penhin import AuthService, AuthenticationRequired, ModelClient
    from penhin_code.infrastructure import config
    from penhin_code.runtime import models
    from tests.helpers import Provider, text

    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "config" / "config.json")
    monkeypatch.setattr(models, "load_environment", lambda: None)
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.delenv("MODEL_ID", raising=False)
    store = InMemoryCredentialStore()
    auth = AuthService(store, environment={})
    auth.save_api_key("openai", "offline-openai-key")
    auth.save_api_key("anthropic", "offline-anthropic-key")
    manager = models.RuntimeManager(auth)
    clients, errors = [], []

    def connect(provider, model, *, auth, **options):
        if auth.resolve(provider) is None:
            raise AuthenticationRequired("No saved credentials")
        client = ModelClient(
            Provider(text("offline answer")), model, provider_id=provider,
            auth=auth, **options,
        )
        clients.append(client)
        return client

    monkeypatch.setattr(ModelClient, "connect", staticmethod(connect))
    monkeypatch.setattr(providers, "credential_store", lambda: store)
    monkeypatch.setattr(providers.ui, "print_error", errors.append)
    runner, _ = make_runner(runtime=manager)
    runner.switch_model("openai", "old-model")
    yield SimpleNamespace(
        runner=runner, manager=manager, store=store, clients=clients, errors=errors,
    )
    manager.close()


@pytest.mark.parametrize("cleanup_fails", [False, True])
def test_model_dispatch_switches_runner_before_next_request(
    command_runtime, monkeypatch, cleanup_fails,
):
    runtime = command_runtime
    previous = runtime.manager.current()
    if cleanup_fails:
        monkeypatch.setattr(previous, "close", Mock(side_effect=RuntimeError("close failed")))

    assert router.CommandRouter().dispatch("/model new-model", runtime.runner)

    current = runtime.manager.current()
    assert current is not previous
    assert runtime.runner.model is current
    assert runtime.runner.agent.model is current
    if cleanup_fails:
        assert len(runtime.errors) == 1
        assert "previous connection cleanup failed" in runtime.errors[0]
    else:
        assert runtime.errors == []
    assert runtime.runner.run("use the selected model").status == "complete"
    assert current.provider.requests[-1].model == "new-model"
    assert previous.provider.requests == []


def test_login_dispatch_saves_credentials_and_attaches_runtime_to_existing_runner(
    command_runtime, monkeypatch,
):
    runtime = command_runtime
    commands = router.CommandRouter()
    assert commands.dispatch("/logout openai", runtime.runner)
    assert runtime.runner.model is None
    monkeypatch.setattr(providers.ui, "prompt_secret", lambda *_: "new-offline-key")
    monkeypatch.setattr(providers, "_select_provider_model", lambda _: "login-model")

    assert commands.dispatch("/login openai", runtime.runner)

    assert runtime.errors == []
    assert runtime.store.read("openai") == ApiKeyCredential(key="new-offline-key")
    current = runtime.manager.current()
    assert runtime.runner.model is current
    assert runtime.runner.agent.model is current
    assert runtime.runner.run("use the new credentials").status == "complete"
    assert current.provider.requests[-1].model == "login-model"


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_logout_dispatch_updates_only_the_selected_provider(command_runtime, provider):
    from penhin import AuthenticationRequired

    runtime = command_runtime
    previous = runtime.manager.current()

    assert router.CommandRouter().dispatch(f"/logout {provider}", runtime.runner)

    assert runtime.errors == []
    assert runtime.store.read(provider) is None
    if provider == "openai":
        assert not runtime.manager.available()
        assert runtime.runner.model is None
        assert runtime.runner.agent.model is None
        with pytest.raises(AuthenticationRequired):
            runtime.runner.run("must not use the logged-out connection")
        assert previous.provider.requests == []
    else:
        assert runtime.manager.current() is previous
        assert runtime.runner.model is previous
        assert runtime.runner.run("keep using the selected provider").status == "complete"
        assert previous.provider.requests[-1].model == "old-model"


def test_login_escape_walks_back_through_custom_model_secret_and_provider(
    tmp_path, monkeypatch,
):
    from penhin import Plugin
    from tests.test_cli_plugin_lifecycle import run_terminal, until

    store = InMemoryCredentialStore()
    monkeypatch.setattr(providers, "_writable_store", lambda: store)
    applied = Mock()
    monkeypatch.setattr(providers, "_apply_provider_selection", applied)

    async def scenario(terminal, pipe):
        async def page(title):
            await until(lambda: terminal._selection is not None and terminal._selection.title == title)

        pipe.send_text("/login \r")
        await page("Choose how to sign in")
        pipe.send_text("\x1b[B\r")
        await page("Choose a provider")
        pipe.send_text("openai\r")
        await until(lambda: terminal._input_request is not None)
        pipe.send_text("pending-offline-key\r")
        await page("Choose a model for OpenAI")
        pipe.send_text("Custom model ID\r")
        await until(lambda: terminal._input_request is not None)
        pipe.send_text("\x1b")
        await page("Choose a model for OpenAI")
        pipe.send_text("\x1b")
        await until(lambda: terminal._input_request is not None)
        assert not store.list()
        assert "pending-offline-key" not in terminal.transcript.render()
        pipe.send_text("\x1b")
        await page("Choose a provider")
        pipe.send_text("\x1b")
        await page("Choose how to sign in")
        pipe.send_text("\x1b")
        await until(lambda: terminal._selection is None and terminal._input_request is None)
        pipe.send_text("/help \r")
        await until(lambda: "/help Show local commands" in terminal.transcript.render())

    run_terminal(tmp_path, monkeypatch, Plugin("fixture", "1"), scenario)
    assert not store.list()
    applied.assert_not_called()


def test_oauth_back_from_model_reuses_completed_exchange(monkeypatch):
    credential = SimpleNamespace(type="oauth")
    oauth = Mock()
    oauth.login.return_value = credential
    monkeypatch.setattr(providers, "_writable_store", InMemoryCredentialStore)
    monkeypatch.setattr(providers, "provider_auth", lambda _: oauth)
    select = Mock(side_effect=["browser", "browser"])
    save = Mock(side_effect=[providers.ui.PromptBack(), None])
    monkeypatch.setattr(providers.ui, "prompt_select", select)
    monkeypatch.setattr(providers, "_save_login", save)

    providers._login_oauth("openai-codex")

    assert select.call_count == 2
    oauth.login.assert_called_once()
    assert save.call_count == 2
    assert all(call.args[1] is credential for call in save.call_args_list)


@pytest.mark.parametrize("interruption", [EOFError, KeyboardInterrupt])
def test_login_interrupt_aborts_instead_of_returning_to_previous_page(monkeypatch, interruption):
    select = Mock(side_effect=["api_key", "openai"])
    monkeypatch.setattr(providers.ui, "prompt_select", select)
    monkeypatch.setattr(providers, "_writable_store", InMemoryCredentialStore)
    monkeypatch.setattr(providers.ui, "prompt_secret", Mock(side_effect=interruption))
    errors = Mock()
    monkeypatch.setattr(providers.ui, "print_error", errors)

    providers.handle_login_command([])

    assert select.call_count == 2
    errors.assert_not_called()


def test_logout_escape_returns_without_removing_credentials(command_runtime, monkeypatch):
    runtime = command_runtime
    previous = runtime.manager.current()
    monkeypatch.setattr(providers.ui, "prompt_select", Mock(side_effect=providers.ui.PromptBack))

    assert router.CommandRouter().dispatch("/logout", runtime.runner)

    assert runtime.errors == []
    assert runtime.store.read("openai") is not None
    assert runtime.manager.current() is previous
    assert runtime.runner.model is previous
