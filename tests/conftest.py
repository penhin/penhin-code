from __future__ import annotations

import sys

import pytest


@pytest.fixture(scope="session", autouse=True)
def headless_windows_terminal():
    # prompt_toolkit defaults to a Win32 screen buffer, unavailable on CI.
    if sys.platform == "win32" and not (sys.__stdout__ and sys.__stdout__.isatty()):
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import DummyInput
        from prompt_toolkit.output import DummyOutput

        with create_app_session(input=DummyInput(), output=DummyOutput()):
            yield
    else:
        yield


@pytest.fixture(autouse=True)
def isolated_preferences(tmp_path, monkeypatch):
    """Command tests must never write the developer's saved preferences."""
    from penhin_code import config

    directory = tmp_path / "preferences"
    monkeypatch.setattr(config, "CONFIG_DIR", directory)
    monkeypatch.setattr(config, "CONFIG_FILE", directory / "config.json")
    monkeypatch.setattr(config, "ENV_FILE", directory / ".env")


@pytest.fixture(autouse=True)
def isolated_tool_workspace(tmp_path):
    """The command running pytest may already hold the project workspace's write lock."""
    from penhin_code.tools.workspace import Workspace, using_workspace

    with using_workspace(Workspace(tmp_path)):
        yield


@pytest.fixture
def make_runner(tmp_path):
    from penhin import ModelClient
    from penhin_code.agent.session import Session
    from penhin_code.agent.session import open_session
    from penhin_code.tools.workspace import Workspace
    from tests.helpers import Provider

    opened = []

    def create(*responses, mode="default", session_id=None, on_event=None, with_model=True, runtime=None):
        provider = Provider(*responses)
        runner = Session(
            open_session(tmp_path, session_id),
            ModelClient(provider, "offline") if with_model and runtime is None else None,
            permission_mode=mode, runtime=runtime,
            workspace=Workspace(tmp_path),
            on_event=on_event,
        )
        opened.append(runner)
        return runner, provider

    yield create
    for runner in opened:
        runner.close()


@pytest.fixture
def open_project(tmp_path):
    from penhin import ModelClient
    from penhin_code.coordinator.scheduler import Coordinator
    from penhin_code.agent.session import Session
    from penhin_code.config import set_credential_backend
    from penhin_code.tools.workspace import Workspace

    set_credential_backend("file")
    opened = []

    def create(*, root=tmp_path, provider=None, **options):
        model = ModelClient(provider, "offline", provider_id="openai") if provider else None
        project = Coordinator(root, **options)
        session = Session(project.open(), model, project=project, workspace=Workspace(root))
        opened.append(session)
        return session

    yield create
    for session in opened:
        session.close()
        if session.model:
            session.model.close()
