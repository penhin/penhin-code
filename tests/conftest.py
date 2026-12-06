from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolated_tool_workspace():
    from penhin_code.tools.workspace import Workspace, using_workspace

    with using_workspace(Workspace(Path.cwd().resolve())):
        yield


@pytest.fixture
def make_runner(tmp_path):
    from penhin import ModelClient
    from penhin_code.agent.session import Session
    from penhin_code.agent.runner import AgentRunner
    from penhin_code.agent.session import open_session
    from penhin_code.tools.workspace import Workspace
    from tests.helpers import Provider

    opened = []

    def create(*responses, mode="default", session_id=None, on_event=None, with_model=True):
        provider = Provider(*responses)
        session = Session(open_session(tmp_path, session_id), permission_mode=mode)
        runner = AgentRunner(
            session,
            ModelClient(provider, "offline") if with_model else None,
            workspace=Workspace(tmp_path),
            on_event=on_event,
        )
        opened.append(runner)
        return runner, provider

    yield create
    for runner in opened:
        runner.close()
