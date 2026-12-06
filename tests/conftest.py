from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolated_preferences(tmp_path, monkeypatch):
    """Command tests must never write the developer's saved preferences."""
    from penhin_code.infrastructure import config

    directory = tmp_path / "preferences"
    monkeypatch.setattr(config, "CONFIG_DIR", directory)
    monkeypatch.setattr(config, "CONFIG_FILE", directory / "config.json")
    monkeypatch.setattr(config, "ENV_FILE", directory / ".env")


@pytest.fixture(autouse=True)
def isolated_tool_workspace():
    from penhin_code.tools.workspace import Workspace, using_workspace

    with using_workspace(Workspace(Path.cwd().resolve())):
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
