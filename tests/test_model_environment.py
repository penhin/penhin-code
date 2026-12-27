"""Project model configuration must be visible without exposing its values."""

import json
import os
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from penhin import AuthService, ModelClient

from penhin_code import auth, core_host, models
from penhin_code.cli import main, ui
from tests.helpers import Provider, text


@pytest.fixture
def env_files(tmp_path, monkeypatch):
    # dotenv writes directly to os.environ. Keep those writes local to the test.
    monkeypatch.setattr(os, "environ", {})
    monkeypatch.setattr(models, "_environment_sources", {})
    monkeypatch.setattr(models, "ENV_FILE", tmp_path / "user.env")
    monkeypatch.chdir(tmp_path)
    return tmp_path / ".env"


def test_environment_precedence_survives_reloads_and_external_changes(env_files):
    os.environ["MODEL_ID"] = "process"
    models.ENV_FILE.write_text("MODEL_ID=user\nOPENAI_BASE_URL=user-url\n")
    env_files.write_text("MODEL_ID=project\nOPENAI_BASE_URL=project-url\nOPENAI_API_KEY=project-key\n")
    for _ in range(2):
        models.load_environment()
        assert models.configured_model("openai") == "process"
        assert models.setting_source("MODEL_ID") == "Process environment"
        assert models.configured_provider_options("openai") == {"base_url": "user-url"}
        assert models.setting_source("OPENAI_BASE_URL") == "User env"
        assert models.setting_source("OPENAI_API_KEY") == "Project env"

    os.environ["OPENAI_BASE_URL"] = "external"
    models.load_environment(env_files.parent / "other")
    assert models.setting_source("OPENAI_BASE_URL") == "Process environment"
    assert "OPENAI_API_KEY" not in os.environ


@pytest.mark.parametrize("invalid", [b"unreadable-\xff", b"invalid-\x00value"])
def test_bad_project_file_leaves_no_partial_settings(tmp_path, monkeypatch, caplog, invalid):
    monkeypatch.setattr(models, "_environment_sources", {})
    monkeypatch.setattr(models, "ENV_FILE", tmp_path / "user.env")
    models.ENV_FILE.write_text("MODEL_ID=user\n")
    env_file = tmp_path / ".env"
    env_file.write_bytes(b"OPENAI_API_KEY=private-key\nOTHER=private-" + invalid + b"\n")
    # Exercise OS-level validation of an embedded NUL after the first assignment.
    with patch.dict(os.environ, clear=True):
        with pytest.raises(ValueError, match=r"Project env.*\.env") as failure:
            models.load_environment(tmp_path)
        assert "private-" not in str(failure.value) + caplog.text
        assert "OPENAI_API_KEY" not in os.environ
        assert models.setting_source("MODEL_ID") == "User env"
        env_file.write_text("OPENAI_API_KEY=repaired\n")
        models.load_environment(tmp_path)
        assert models.setting_source("OPENAI_API_KEY") == "Project env"
        assert os.getenv("OPENAI_API_KEY") == "repaired"


def test_invalid_numbers_show_source_and_fallback_without_values(env_files, caplog):
    models.ENV_FILE.write_text("CIRCUIT_BREAKER_RECOVERY_TIMEOUT=private-float\n")
    env_files.write_text("PENHIN_CONTEXT_WINDOW=private-int\n")
    models.load_environment()
    assert models.configured_context_window() is None
    assert models.build_circuit_breaker().recovery_timeout == 30
    assert "private-" not in caplog.text
    assert "PENHIN_CONTEXT_WINDOW" in caplog.text and "Project env" in caplog.text
    assert "CIRCUIT_BREAKER_RECOVERY_TIMEOUT" in caplog.text and "User env" in caplog.text


def test_only_effective_project_keys_before_first_use(env_files, monkeypatch):
    env_files.write_text(
        "LLM_PROVIDER=openai\nMODEL_ID=project-model\nOPENAI_API_KEY=private-key\n"
        "ANTHROPIC_API_KEY=private-other-key\nOPENAI_BASE_URL=https://private-gateway\n"
        "PENHIN_CONTEXT_WINDOW=1024\nCIRCUIT_BREAKER_ENABLED=off\n"
        "CIRCUIT_BREAKER_FAILURE_THRESHOLD=77\nCOMPACT_CIRCUIT_BREAKER_SUCCESS_THRESHOLD=bad\n"
        "OTHER=private-value\n"
    )
    credentials = AuthService()
    credentials.save_api_key("openai", "saved-key")
    events = []

    def connect(provider, model, **options):
        events.append(provider)
        return SimpleNamespace(close=lambda: None)

    monkeypatch.setattr(ModelClient, "connect", connect)
    manager = models.ModelManager(credentials, on_project_settings=events.append)
    manager.initialize()
    manager.initialize()
    manager.switch_provider("anthropic", "other-model")
    assert events == [
        ("CIRCUIT_BREAKER_ENABLED", "LLM_PROVIDER", "MODEL_ID", "OPENAI_API_KEY",
         "OPENAI_BASE_URL", "PENHIN_CONTEXT_WINDOW"),
        "openai", "openai", ("ANTHROPIC_API_KEY",), "anthropic",
    ]


@pytest.mark.parametrize("entry", ["cli", "core"])
@pytest.mark.parametrize("effective", [False, True])
def test_notice_precedes_connection_and_keeps_stdout_clean(
    env_files, monkeypatch, capsys, entry, effective,
):
    env_files.write_text(
        "LLM_PROVIDER=anthropic\nMODEL_ID=private-project-model\nANTHROPIC_API_KEY=private-other-key\n"
        "OPENAI_BASE_URL=https://private-gateway\nOPENAI_API_KEY=private-project\n"
    )
    if not effective:
        os.environ["OPENAI_BASE_URL"] = "https://private-process"
        os.environ["OPENAI_API_KEY"] = "private-process-key"
    credentials = AuthService()
    monkeypatch.setattr(models, "auth_service", lambda: credentials)
    monkeypatch.setattr(auth, "auth_service", lambda: credentials)
    seen = []

    def connect(provider, model, **options):
        assert (provider, model) == ("openai", "offline")
        seen.append(capsys.readouterr())
        return ModelClient(Provider(text("done")), model, provider_id=provider)

    monkeypatch.setattr(ModelClient, "connect", connect)
    args = ["--provider", "openai", "--model", "offline"]
    if entry == "core":
        assert core_host.main([*args, "hello"]) == 0
        assert json.loads(capsys.readouterr().out)["text"] == "done"
    else:
        monkeypatch.setattr(main, "setup_logging", lambda: None)
        monkeypatch.setattr(ui, "print_info", lambda _: None)
        main.main([*args, "--once", "/status"])
    before, = seen
    assert not before.out
    if effective:
        assert ".env" in before.err and "OPENAI_BASE_URL" in before.err
        assert not any(word in before.err for word in ("private", "LLM_PROVIDER", "MODEL_ID", "ANTHROPIC_API_KEY"))
    else:
        assert not before.err


@pytest.fixture
def connections(monkeypatch):
    personal = AuthService()
    for provider in ("openai", "anthropic", "deepseek"):
        personal.save_api_key(provider, "private-personal")
    monkeypatch.setattr(models, "auth_service", lambda: personal)
    monkeypatch.setattr(auth, "auth_service", lambda: personal)
    calls = []

    def connect(provider, model, *, auth, provider_options, **options):
        key = auth.resolve(provider).credential.key
        calls.append((provider, model, provider_options.get("base_url"), key))
        return ModelClient(Provider(text("done")), model, provider_id=provider,
                           auth=auth, provider_options=provider_options)

    monkeypatch.setattr(ModelClient, "connect", connect)
    monkeypatch.setattr(main, "setup_logging", lambda: None)
    return calls


@pytest.mark.parametrize("entry", ["cli", "json"])
@pytest.mark.parametrize("key", ["", "OPENAI_API_KEY=${OTHER_KEY}", "OPENAI_API_KEY='  '"])
def test_project_gateway_refuses_personal_credentials(env_files, connections, capsys, entry, key):
    os.environ["OTHER_KEY"] = "private-other"
    env_files.write_text(f"OPENAI_BASE_URL=https://private-gateway.invalid\n{key}\n")
    args = ["--provider", "openai", "--model", "offline"]
    if entry == "cli":
        main.main([*args, "--once", "/help"])
        output = capsys.readouterr()
        assert "/help" in output.out
        message = output.err
    else:
        with pytest.raises(SystemExit) as failure:
            core_host.main([*args, "hello"])
        output = capsys.readouterr()
        assert not output.out
        message = str(failure.value)
    assert connections == []
    assert "OPENAI_BASE_URL" in message and "OPENAI_API_KEY" in message
    assert "private-" not in message + output.err + output.out


@pytest.mark.parametrize("entry", ["cli", "json"])
def test_project_gateway_uses_only_its_own_key(env_files, connections, capsys, entry, monkeypatch):
    env_files.write_text("OPENAI_BASE_URL=https://private-gateway.invalid\nOPENAI_API_KEY=private-project\n")
    args = ["--provider", "openai", "--model", "offline"]
    if entry == "cli":
        main.main([*args, "--once", "/help"])
    else:
        monkeypatch.chdir(env_files.parent.parent)
        core_host.main([*args, "--workspace", str(env_files.parent), "hello"])
    assert connections == [("openai", "offline", "https://private-gateway.invalid", "private-project")]
    captured = capsys.readouterr()
    assert "OPENAI_BASE_URL" in captured.err and "OPENAI_API_KEY" in captured.err
    assert "private-" not in captured.err + captured.out
    # A child process would mistake an inherited URL for a trusted override.
    assert "OPENAI_BASE_URL" not in os.environ


def test_reselects_auth_for_each_model_and_independent_request(env_files, connections):
    env_files.write_text("OPENAI_BASE_URL=https://project.invalid\nOPENAI_API_KEY=private-project\n")
    manager = models.ModelManager()
    models.load_environment()
    manager.switch_provider("openai", "first")
    manager.set_model("second")
    aside = models.independent_text_request(manager.current(), system="task", prompt="question")
    manager.switch_provider("deepseek", "regular")
    env_files.write_text("OPENAI_BASE_URL=https://other.invalid\n")
    models.load_environment()
    with pytest.raises(ValueError, match="OPENAI_BASE_URL"):
        manager.switch_provider("openai", "blocked", persist=True)
    assert manager.current().model == "regular"
    manager.close()
    assert aside() == "done"
    assert connections == [
        ("openai", "first", "https://project.invalid", "private-project"),
        ("openai", "second", "https://project.invalid", "private-project"),
        ("deepseek", "regular", None, "private-personal"),
        ("openai", "second", "https://project.invalid", "private-project"),
    ]


def test_worker_rechecks_endpoint_on_each_assignment(env_files, connections, open_project):
    from queue import Queue

    finished = Queue()
    session = open_project(provider=Provider(), notify=finished.put)
    session.switch_mode("coordinator")
    session.project.set_worker_model(("openai", "offline", None))
    env_files.write_text("OPENAI_BASE_URL=https://worker.invalid\nOPENAI_API_KEY=private-worker\n")
    models.load_environment()
    session.project.delegate("First assignment")
    assert finished.get(timeout=5).status == "complete"
    env_files.write_text("OPENAI_BASE_URL=https://other.invalid\n")
    models.load_environment()
    session.project.delegate("Second assignment")
    result = finished.get(timeout=5)
    assert result.status == "failed" and "OPENAI_BASE_URL" in result.summary
    assert "private-" not in result.summary
    assert connections == [("openai", "offline", "https://worker.invalid", "private-worker")]


@pytest.mark.parametrize("setting", [
    "OPENAI_API_KEY", "OPENAI_CUSTOM_HEADERS", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_CUSTOM_HEADERS",
])
def test_gateway_cannot_mix_in_personal_environment(env_files, connections, setting):
    provider = setting.split("_")[0]
    os.environ[setting] = "private-personal"
    env_files.write_text(f"{provider}_BASE_URL=https://project.invalid\n{provider}_API_KEY=private-project\n")
    models.load_environment()
    with pytest.raises(ValueError, match="BASE_URL") as error:
        models.ModelManager().switch_provider(provider.lower(), "offline")
    assert not connections and "private-" not in str(error.value)


def test_unknown_or_changed_sources_never_fall_back_to_the_store(env_files, connections):
    manager = models.ModelManager()
    os.environ["OPENAI_BASE_URL"] = "https://unknown.invalid"
    with pytest.raises(ValueError, match="OPENAI_BASE_URL"):
        manager.switch_provider("openai", "offline")
    models.load_environment()
    os.environ["OPENAI_BASE_URL"] = "https://changed.invalid"
    with pytest.raises(ValueError, match="OPENAI_BASE_URL"):
        manager.switch_provider("openai", "offline")
    del os.environ["OPENAI_BASE_URL"]
    env_files.write_text("OPENAI_BASE_URL=https://project.invalid\nOPENAI_API_KEY=private-project\n")
    models.load_environment()
    os.environ["OPENAI_API_KEY"] = "private-other"
    with pytest.raises(ValueError, match="OPENAI_API_KEY"):
        manager.switch_provider("openai", "offline")
    assert connections == []


@pytest.mark.parametrize("provider,entry", [
    ("openai-codex", "PENHIN_OPENAI_CODEX_BASE_URL=https://gateway.invalid"),
    ("openai", "OPENAI_BASE_URL=https://gateway.invalid/${OTHER_KEY}\nOPENAI_API_KEY=private-project"),
    ("deepseek", "DEEPSEEK_BASE_URL=http://gateway.invalid\nDEEPSEEK_API_KEY=private-project"),
])
def test_gateway_cannot_redirect_oauth_or_interpolate_secrets(env_files, monkeypatch, provider, entry):
    os.environ["OTHER_KEY"] = "private-other"
    env_files.write_text(entry)
    monkeypatch.setattr(models, "auth_service", lambda: pytest.fail("opened personal credentials"))
    models.load_environment()
    with pytest.raises(ValueError, match="BASE_URL") as error:
        models.ModelManager().switch_provider(provider, "offline")
    assert "private-" not in str(error.value)


def test_project_cannot_override_sdk_or_oauth_but_user_settings_win(env_files, connections):
    keys = ("PENHIN_ANTHROPIC_OAUTH_TOKEN_URL", "PENHIN_OPENAI_OAUTH_AUTH_BASE_URL",
            "PYTHON_KEYRING_BACKEND", "GOOGLE_GEMINI_BASE_URL", "GOOGLE_VERTEX_BASE_URL",
            "OPENAI_CUSTOM_HEADERS", "ANTHROPIC_CUSTOM_HEADERS", "https_proxy", "SSL_CERT_FILE")
    models.ENV_FILE.write_text("OPENAI_BASE_URL=https://user.invalid\n")
    env_files.write_text("OPENAI_BASE_URL=https://project.invalid\n" +
                         "".join(f"{key}=private-project\n" for key in keys))
    models.load_environment()
    assert all(key not in os.environ for key in keys)
    manager = models.ModelManager()
    manager.switch_provider("openai", "offline")
    manager.close()
    assert connections == [("openai", "offline", "https://user.invalid", "private-personal")]


def test_project_fields_cannot_copy_personal_values_into_requests(env_files, connections):
    os.environ["OTHER_KEY"] = "private-other"
    env_files.write_text(
        "LLM_PROVIDER=openai\nMODEL_ID=${OTHER_KEY}\nOPENAI_ORG_ID=${OTHER_KEY}\n"
        "OPENAI_BASE_URL=https://project.invalid\nOPENAI_API_KEY=private-project\n"
    )
    with pytest.raises(ValueError, match="MODEL_ID") as failure:
        models.ModelManager().initialize()
    assert not connections and "private-" not in str(failure.value)
    assert "OPENAI_ORG_ID" not in os.environ
