"""Model changes commit through the same host boundary as model execution."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event, get_ident
from types import SimpleNamespace

import pytest

from penhin import AuthenticationRequired, ModelClient
from penhin.auth import AuthService, InMemoryCredentialStore

from penhin_code.agent.session import Session, open_session
from penhin_code.infrastructure import config
from penhin_code.runtime import models as runtime
from penhin_code.tools.workspace import Workspace
from tests.helpers import Provider, text


class Transport(Provider):
    def __init__(self, *responses):
        super().__init__(*responses)
        self.client = self
        self.close_calls = 0
        self.close_error = None

    def close(self):
        self.close_calls += 1
        if self.close_error is not None:
            raise self.close_error


@pytest.fixture
def lifecycle(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "config" / "config.json")
    config.set_model_selection("openai", "old", None)
    auth = AuthService(
        InMemoryCredentialStore(), environment={"OPENAI_API_KEY": "offline-key"}
    )
    manager = runtime.RuntimeManager(auth)
    previous_transport = Transport(text("old answer"))
    previous = ModelClient(previous_transport, "old", provider_id="openai")
    manager._runtime = previous
    connections = []

    def connect(*args, **kwargs):
        transport = Transport(text("new answer"))
        connections.append(transport)
        return transport

    monkeypatch.setattr("penhin.models.client.create_provider", connect)
    monkeypatch.setattr(runtime, "configured_context_window", lambda *_: 32_000)
    runner = Session(
        open_session(tmp_path), runtime=manager, workspace=Workspace(tmp_path)
    )
    runner.context_usage = {"estimated_input_tokens": 100}
    yield SimpleNamespace(
        runner=runner,
        manager=manager,
        previous=previous,
        previous_transport=previous_transport,
        connections=connections,
    )
    runner.close()
    manager.close()


def test_switch_commits_model_and_executes_the_new_client(lifecycle):
    state = lifecycle

    state.runner.switch_model(
        "openai", "new", thinking_level="high"
    )

    assert state.runner.model is state.runner.agent.model is state.manager.current()
    assert state.runner.context_usage == {}
    assert state.previous_transport.close_calls == 1
    assert config.get_provider_model("openai") == "new"
    assert config.get_provider_thinking_level("openai") == "high"
    assert state.runner.run("Use the selected model").text == "new answer"
    request = state.connections[0].requests[0]
    assert (request.model, request.thinking_level) == ("new", "high")
    assert state.previous_transport.requests == []
    assert state.runner.context_usage["context_window"] == 32_000


@pytest.mark.parametrize("failure", ["connect", "persist"])
def test_failed_switch_preserves_the_executable_model(lifecycle, monkeypatch, failure):
    state = lifecycle
    saved_config = config.CONFIG_FILE.read_bytes()

    def fail(*args, **kwargs):
        raise OSError(f"{failure} failed")

    if failure == "connect":
        monkeypatch.setattr("penhin.models.client.create_provider", fail)
    else:
        monkeypatch.setattr(runtime, "set_model_selection", fail)

    with pytest.raises(OSError, match=f"{failure} failed"):
        state.runner.switch_model("openai", "new")

    assert state.runner.model is state.runner.agent.model is state.previous
    assert state.manager.current() is state.previous
    assert state.runner.context_usage == {"estimated_input_tokens": 100}
    assert state.previous_transport.close_calls == 0
    assert config.CONFIG_FILE.read_bytes() == saved_config
    if failure == "persist":
        assert state.connections[0].close_calls == 1
    else:
        assert state.connections == []
    assert state.runner.run("Continue with the old model").text == "old answer"


def test_cleanup_failure_keeps_the_new_model_executable(lifecycle):
    state = lifecycle
    state.previous_transport.close_error = OSError("old transport close failed")

    with pytest.raises(runtime.RuntimeCleanupError, match="old transport close failed"):
        state.runner.switch_model("openai", "new")

    assert state.runner.model is state.runner.agent.model is state.manager.current()
    assert state.runner.model is not state.previous
    assert state.runner.context_usage == {}
    assert config.get_provider_model("openai") == "new"
    assert state.runner.run("Continue after cleanup failure").text == "new answer"
    assert state.previous_transport.close_calls == 1


def test_reload_reconnects_the_execution_model(lifecycle, monkeypatch):
    state = lifecycle
    monkeypatch.setattr(runtime, "load_environment", lambda: None)
    monkeypatch.setattr(runtime, "configured_provider", lambda: "openai")
    monkeypatch.setattr(runtime, "configured_model", lambda _: "old")
    saved_config = config.CONFIG_FILE.read_bytes()

    state.runner.reload_model()

    assert state.runner.model is state.runner.agent.model is state.manager.current()
    assert state.runner.model is not state.previous
    assert state.runner.context_usage == {}
    assert state.previous_transport.close_calls == 1
    assert config.CONFIG_FILE.read_bytes() == saved_config
    assert state.runner.run("Use the refreshed credentials").text == "new answer"
    assert state.connections[0].requests[0].model == "old"


@pytest.mark.parametrize("cleanup_fails", [False, True])
def test_reload_without_live_credentials_clears_execution_model(
    lifecycle, monkeypatch, cleanup_fails
):
    state = lifecycle
    state.manager.auth = AuthService(InMemoryCredentialStore(), environment={})
    monkeypatch.setattr(runtime, "load_environment", lambda: None)
    monkeypatch.setattr(runtime, "configured_provider", lambda: "openai")
    monkeypatch.setattr(runtime, "configured_model", lambda _: "old")
    if cleanup_fails:
        state.previous_transport.close_error = OSError("old transport close failed")
        with pytest.raises(OSError, match="old transport close failed"):
            state.runner.reload_model()
    else:
        state.runner.reload_model()

    assert state.runner.model is state.runner.agent.model is None
    assert not state.manager.available()
    assert state.runner.context_usage == {}
    assert state.previous_transport.close_calls == 1
    assert state.connections == []
    with pytest.raises(AuthenticationRequired):
        state.runner.run("Cannot use the logged-out client")
    assert state.previous_transport.requests == []


def test_session_closes_its_owned_runtime(lifecycle):
    state = lifecycle
    state.runner.close()
    assert state.previous_transport.close_calls == 1
    assert not state.manager.available()


def test_session_closes_owned_model_after_plugin_shutdown_failure(lifecycle, monkeypatch):
    async def fail_shutdown():
        raise OSError("plugin shutdown failed")

    monkeypatch.setattr(lifecycle.runner.plugins, "close", fail_shutdown)
    with pytest.raises(OSError, match="plugin shutdown failed"):
        lifecycle.runner.close()
    assert lifecycle.previous_transport.close_calls == 1
    assert not lifecycle.manager.available()


def test_sessions_keep_independent_model_ownership(lifecycle, tmp_path):
    other_transport = Transport(text("other session"))
    other_manager = runtime.RuntimeManager(lifecycle.manager.auth)
    other_model = ModelClient(other_transport, "other", provider_id="openai")
    other_manager._runtime = other_model
    other = Session(open_session(tmp_path / "other"), runtime=other_manager)
    try:
        lifecycle.runner.switch_model("openai", "new", persist=False)
        lifecycle.runner.close()

        assert other.model is other_model
        assert other.status().model == "other"
        assert other_transport.close_calls == 0
        assert other.run("Continue independently").text == "other session"
    finally:
        other.close()
    assert other_transport.close_calls == 1


def test_session_does_not_close_a_borrowed_client(tmp_path):
    transport = Transport(text("still available"))
    model = ModelClient(transport, "offline")
    session = Session(open_session(tmp_path), model)
    session.close()
    assert transport.close_calls == 0
    assert model.generate_text(system="", prompt="Continue") == "still available"
    model.close()
    assert transport.close_calls == 1


def test_switch_waits_for_the_inflight_run_to_finish(lifecycle):
    state = lifecycle
    model_entered, release_model, switch_entered = Event(), Event(), Event()
    switch_thread = []
    original_lock = state.runner._lock

    class ObservedLock:
        def __enter__(self):
            if switch_thread and get_ident() == switch_thread[0]:
                switch_entered.set()
            return original_lock.__enter__()

        def __exit__(self, *args):
            return original_lock.__exit__(*args)

    state.runner._lock = ObservedLock()

    def blocked_response(request):
        model_entered.set()
        assert release_model.wait(5), "test did not release the old model"
        return text("old run completed")

    state.previous_transport.responses = iter([blocked_response])

    def switch():
        switch_thread.append(get_ident())
        state.runner.switch_model("openai", "new")

    with ThreadPoolExecutor(max_workers=2) as pool:
        running = pool.submit(state.runner.run, "Finish this request first")
        try:
            assert model_entered.wait(5), "old model did not start"
            switching = pool.submit(switch)
            assert switch_entered.wait(5), "model switch bypassed runner serialization"
            assert state.connections == []
            assert state.previous_transport.close_calls == 0
        finally:
            release_model.set()
        assert running.result(timeout=5).text == "old run completed"
        switching.result(timeout=5)

    assert state.runner.model is state.runner.agent.model is state.manager.current()
    assert state.previous_transport.close_calls == 1
    assert state.runner.run("Use the replacement now").text == "new answer"
