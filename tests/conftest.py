from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolated_tool_workspace():
    from penhin_code.tools.workspace import Workspace, using_workspace
    with using_workspace(Workspace(Path.cwd().resolve())):
        yield
