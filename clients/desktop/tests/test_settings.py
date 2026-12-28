"""Settings calls run with a private home, no system keyring, browser or network."""

import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Timer

import pytest


HOST = Path(__file__).resolve().parents[1] / "host.py"
OFFLINE = r"""
import os
from threading import Event

import httpx
from penhin import ModelClient, auth
from penhin.auth.oauth import _flows
from penhin_code import auth as app_auth

def query_balance(request):
    assert str(request.url) == 'https://api.deepseek.com/user/balance'
    assert request.headers['Authorization'] == 'Bearer ' + os.environ['EXPECTED_KEY']
    return httpx.Response(200, json={'balance_infos': [{'currency':'CNY', 'total_balance':'13.4900'}]})

def no_keyring(*args, **kwargs):
    raise auth.CredentialStoreUnavailable("no keyring in tests")
app_auth.KeyringCredentialStore = no_keyring

def check_connection(provider, model, auth, provider_options, thinking_level, **kwargs):
    assert provider == "openai" and model == os.environ["EXPECTED_MODEL"]
    assert auth.resolve(provider).credential.key == os.environ["EXPECTED_KEY"]
    assert provider_options == {"base_url": os.environ["EXPECTED_URL"]}
    assert thinking_level == os.environ.get("EXPECTED_LEVEL")
    assert not os.getenv("PENHIN_OPENAI_OAUTH_AUTH_BASE_URL")
    raise RuntimeError("verified offline")
ModelClient.connect = staticmethod(check_connection)

def token(request):
    assert request.method == "POST"
    assert request.url.host == "platform.claude.com"
    assert b"test-code" in request.content
    return httpx.Response(200, json={
        "access_token": "test-access", "refresh_token": "test-refresh", "expires_in": 3600,
    })

class Callback:
    def __init__(self, host, port, path, state):
        if os.getenv("LOGIN") == "manual":
            raise OSError("loopback unavailable")
        self.state = state
        self.done = Event()
    def start(self): pass
    def close(self): pass
    def cancel(self): self.done.set()
    def wait(self, timeout):
        if os.getenv("LOGIN") == "automatic":
            return "test-code", self.state
        self.done.wait(timeout)

def offline(request):
    if request.url.host == "platform.claude.com":
        return token(request)
    return query_balance(request)

client = httpx.Client
httpx.Client = lambda **kw: client(transport=httpx.MockTransport(offline), **kw)
_flows.LoopbackCallback = Callback
auth.open_browser = lambda url: None

import io
import urllib.request
def release(request, timeout):
    assert request.full_url == "https://github.com/penhin/penhin-code/releases/download/desktop-latest/desktop.json"
    assert 0 < timeout <= 10
    return io.BytesIO(b'{"version":"1.2.3","body":"personal-secret"}')
urllib.request.urlopen = release
import runpy, sys
runpy.run_path(sys.argv[1], run_name="__main__")
"""


@pytest.fixture
def call(tmp_path):
    workspace = tmp_path / "project"
    workspace.mkdir()
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "COMSPEC") if k in os.environ}
    env.update(HOME=str(tmp_path), USERPROFILE=str(tmp_path))

    def invoke(setting=None, *, op=None, extra=None, reply=None, **fields):
        command = dict(op=op or ("configure" if setting else "settings"), setting=setting, **fields)
        with subprocess.Popen(
            [sys.executable, "-I", "-B", "-X", "utf8", "-u", "-c", OFFLINE, str(HOST)],
            cwd=workspace, env={**env, **(extra or {})},
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, encoding="utf-8",
        ) as child:
            timer = Timer(12, child.kill)
            timer.start()
            try:
                child.stdin.write(json.dumps(command) + "\n")
                child.stdin.flush()
                response = json.loads(child.stdout.readline())
                if response["type"] == "auth_url":
                    assert response["url"].startswith("https://claude.ai/")
                    if reply == "eof":
                        child.stdin.close()
                    elif reply:
                        child.stdin.write(json.dumps(reply) + "\n")
                        child.stdin.flush()
                    response = json.loads(child.stdout.readline())
                assert child.wait() == 0
            finally:
                timer.cancel()
        for secret in ("test-access", "test-refresh", "test-code", "personal-secret", "project-secret"):
            assert secret not in str(response)
        return response

    return invoke


def provider(data, name="openai"):
    return next(item for item in data["providers"] if item["id"] == name)


def test_external_code_without_history_returns_an_upgrade_message(tmp_path):
    child = subprocess.run(
        [sys.executable, "-IB", "-c", """
import runpy, sys
sys.modules["penhin_code.agent.history"] = None
runpy.run_path(sys.argv[1], run_name="__main__")
""", str(HOST)],
        cwd=tmp_path, input='{"op":"list"}\n', encoding="utf-8", capture_output=True, check=True, timeout=12,
    )
    response = json.loads(child.stdout)
    assert response["type"] == "error" and "更新 PENHIN_PYTHON" in response["message"]
    assert not (tmp_path / ".penhin").exists()


def test_only_penhin_012_gets_the_missing_astra_profile(monkeypatch):
    import importlib.metadata
    import runpy
    from penhin import models
    from penhin_code import models as settings

    # Reproduce the 0.1.2 catalog gap without requiring another install in CI.
    version = importlib.metadata.version
    monkeypatch.setattr(models, "model_profiles", lambda provider: ())
    monkeypatch.setattr(settings, "model_thinking_levels", lambda provider, model: ())
    monkeypatch.setattr(settings, "get_provider_thinking_level", lambda provider: "")
    for kernel in ("0.1.2", "0.1.3"):
        monkeypatch.setattr(importlib.metadata, "version", lambda name: kernel if name == "penhin" else version(name))
        options = runpy.run_path(str(HOST))["model_options"]
        assert options("anthropic", "") == []
        for account in ("openai", "openai-codex"):
            assert options(account, "") == ([{
                "model": "gpt-6.3-astra", "levels": ("low", "medium", "high", "xhigh", "max"), "thinking": "high",
            }] if kernel == "0.1.2" else [])


def test_release_check_returns_only_desktop_version(call):
    assert call(op="release") == {"type": "result", "latest": "1.2.3"}


def test_usage_respects_workspace_keys_without_returning_credentials(call, tmp_path):
    project = tmp_path / "project" / ".env"
    call("login", provider="openai", api_key="personal-secret", backend="file")
    project.write_text("DEEPSEEK_API_KEY=project-secret\n")
    assert call(op="usage", provider="deepseek")["status"] == "unconfigured"
    data = call(op="usage", provider="deepseek", workspace=True, extra={"EXPECTED_KEY": "project-secret"})
    assert data == {
        "type": "result", "kind": "api", "provider": "deepseek", "status": "ok",
        "balances": [{"currency": "CNY", "amount": "13.4900"}],
    }
    options = call(op="list")["models"]
    deep = next(m for m in options if m["model"] == "deepseek-flash")
    assert deep["configured"] and deep["project_auth"] and deep["method"] == "api_key"
    assert deep["thinking"] in deep["levels"]
    call("login", provider="deepseek", api_key="personal-secret", backend="file")
    assert call(op="usage", workspace=True, provider="deepseek", extra={"EXPECTED_KEY": "personal-secret"}) == data
    project.write_text("DEEPSEEK_BASE_URL=https://gateway.invalid\nDEEPSEEK_API_KEY=project-secret\n")
    assert call(op="usage", workspace=True, provider="deepseek")["status"] == "unsupported"
    call("logout", provider="deepseek")
    project.write_text("DEEPSEEK_API_KEY=${OPENAI_API_KEY}\n")
    result = call(op="usage", workspace=True, provider="deepseek", extra={"OPENAI_API_KEY": "personal-secret"})
    assert result["status"] == "unsupported" and result["custom"]


def test_api_key_does_not_claim_subscription_credit(call):
    call("login", provider="openai", api_key="personal-secret", backend="file")
    result = call(op="usage", provider="openai")
    assert result["kind"] == "api" and result["status"] == "unsupported"
    assert "plan" not in result and "credits" not in result


def test_invalid_environment_url_is_hidden_and_blocked(call):
    extra = {"OPENAI_BASE_URL": "https://unsafe.invalid/?key=personal-secret"}
    item = provider(call(extra=extra))
    assert item["base_url_invalid"] and item["base_url_locked"] and not item["base_url"]
    result = call(op="run", text="probe", provider="openai", model=item["models"][0]["model"], extra=extra)
    assert result["type"] == "error" and "Base URL" in result["message"]


def test_settings_ignore_project_and_persist_defaults(call, tmp_path):
    (tmp_path / "project" / ".env").write_text(
        "LLM_PROVIDER=deepseek\nMODEL_ID=local\nOPENAI_API_KEY=project-secret\n"
        "OPENAI_BASE_URL=https://project.invalid/\n"
    )
    result = call()
    assert result["permission"] == "default" and result["version"] and not result["model_locked"]
    assert not provider(result)["configured"] and not provider(result)["base_url"]
    assert not provider(result, "gemini")["supports_base_url"]
    assert call("permission", permission="auto-review")["permission"] == "auto-review"
    profile = provider(result)["models"][0]
    target = dict(provider="openai", model=profile["model"])
    assert call("model", **target, thinking="bad")["type"] == "error"
    call("model", **target, thinking=profile["levels"][0])
    saved = call()
    assert saved["permission"] == "auto-review" and saved["provider"] == "openai"
    assert saved["model"] == target["model"] and saved["thinking"] == profile["levels"][0]
    assert call(op="list")["model"] == "local"


def test_file_login_is_explicit_and_logout_keeps_environment(call, tmp_path):
    request = dict(provider="openai", api_key="personal-secret")
    assert not call()["store_available"]
    assert call("login", **request)["type"] == "error"
    assert not (tmp_path / ".penhin" / "auth.json").exists()
    saved = call("login", **request, backend="file")
    assert saved["backend"] == "file" and saved["store_available"]
    assert provider(saved)["source"] == "store" and provider(saved)["method"] == "api_key"
    assert not provider(saved, "deepseek")["configured"]
    logged_out = call("logout", provider="openai", extra={"OPENAI_API_KEY": "personal-secret"})
    assert provider(logged_out)["source"] == "environment"
    assert not provider(call())["configured"]


def test_base_url_and_thinking_reach_only_selected_provider(call, tmp_path):
    login = call("login", provider="openai", api_key="personal-secret", backend="file")
    profile = provider(login)["models"][0]
    model, level = profile["model"], profile["levels"][0]
    call("model", provider="openai", model=model, thinking=level)
    url = "http://127.0.0.1:8123/v1"
    saved = call("base_url", provider="openai", base_url=url)
    assert provider(saved)["base_url"] == url and not provider(saved, "deepseek")["base_url"]
    assert provider(call())["base_url"] == url
    project = tmp_path / "project" / ".env"
    project.write_text("OPENAI_BASE_URL=https://project.invalid/\nPENHIN_OPENAI_OAUTH_AUTH_BASE_URL=https://project.invalid/\n")
    env = dict(EXPECTED_MODEL=model, EXPECTED_KEY="personal-secret", EXPECTED_LEVEL=level, EXPECTED_URL=url)
    assert call(op="run", text="probe", extra=env)["message"] == "verified offline"
    higher = profile["levels"][-1]
    assert call(op="run", text="probe", thinking=higher, extra={**env, "EXPECTED_LEVEL": higher})["message"] == "verified offline"
    assert "推理级别" in call(op="run", text="probe", thinking="unsupported", extra=env)["message"]
    assert call()["thinking"] == level
    assert not provider(call("base_url", provider="openai", base_url=""))["base_url"]
    assert "个人凭据" in call(op="run", text="probe", extra=env)["message"]
    project.write_text("OPENAI_BASE_URL=https://project.invalid/\nOPENAI_API_KEY=${DEEPSEEK_API_KEY}\n")
    assert "个人凭据" in call(op="run", text="probe", extra={"DEEPSEEK_API_KEY": "personal-secret"})["message"]
    project.write_text("OPENAI_BASE_URL=https://project.invalid/\nOPENAI_API_KEY=project-secret\n")
    env.update(EXPECTED_KEY="project-secret", EXPECTED_URL="https://project.invalid/")
    assert call(op="run", text="probe", extra=env)["message"] == "verified offline"


def test_endpoint_restrictions_and_environment_precedence(call):
    for url in ("http://public.invalid/", "https://user:personal-secret@example.org/", "https://example.org/?token=personal-secret"):
        assert call("base_url", provider="openai", base_url=url)["type"] == "error"
    url = "https://test.invalid/"
    assert call("base_url", provider="openai-codex", base_url=url)["type"] == "error"
    extra = dict(OPENAI_BASE_URL=url, MODEL_ID="locked")
    overview = call(extra=extra)
    assert provider(overview)["base_url_locked"] and overview["model_locked"]
    assert call("base_url", provider="openai", base_url="", extra=extra)["type"] == "error"
    assert call("model", provider="openai", model="another", extra=extra)["type"] == "error"


@pytest.mark.parametrize("mode", ["manual", "race", "automatic"])
def test_browser_login_uses_provider_flow(call, mode):
    reply = None if mode == "automatic" else {"op": "auth_code", "text": "test-code"}
    saved = call("oauth", provider="anthropic", backend="file", extra={"LOGIN": mode}, reply=reply)
    assert provider(saved, "anthropic")["method"] == "oauth"
    assert call("base_url", provider="anthropic", base_url="https://proxy.invalid/")["type"] == "error"


def test_browser_address_requires_https(call, tmp_path):
    result = call("oauth", provider="anthropic", backend="file",
                  extra={"PENHIN_ANTHROPIC_OAUTH_AUTHORIZE_URL": "http://example.invalid/"})
    assert result["type"] == "error"
    assert not (tmp_path / ".penhin" / "auth.json").exists()


@pytest.mark.parametrize("reply", ["eof", {"op": "cancel"}])
def test_browser_cancel_does_not_save_credentials(call, tmp_path, reply):
    cancelled = call("oauth", provider="anthropic", backend="file", reply=reply)
    assert cancelled["type"] == "error" and "取消" in cancelled["message"]
    assert not (tmp_path / ".penhin" / "auth.json").exists()
    assert call()["backend"] == "keyring"
