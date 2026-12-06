import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from penhin_code.agent import context as prompt
from penhin_code.agent.session import CODING_TOOLS, Session


def test_session_uses_tool_owned_guidance_without_changes_to_context_builder(make_runner, monkeypatch):
    from penhin_code.tools import files, shell
    from tests.helpers import text

    monkeypatch.setattr(files, "USAGE_INSTRUCTIONS", "File workflow changed here.")
    monkeypatch.setattr(shell, "USAGE_INSTRUCTIONS", "Shell workflow changed here.")
    session, provider = make_runner(text())

    session.run("Inspect the project")

    assert "File workflow changed here." in provider.requests[0].system
    assert "Shell workflow changed here." in provider.requests[0].system
    assert "Do not try to invoke plan" in provider.requests[0].system


def test_build_main_system_without_project_instructions() -> None:
    missing_path = Path(tempfile.mkdtemp()) / "AGENTS.md"

    with patch.object(prompt, "USER_PROMPT_PATH", missing_path):
        system = prompt.build_main_system(CODING_TOOLS, workflow=Session.workflow_instructions(), tool_instructions=Session.tool_instructions())

    assert system == prompt.build_main_system_base(CODING_TOOLS, workflow=Session.workflow_instructions(), tool_instructions=Session.tool_instructions())
    assert "# Project Instructions" not in system


def test_main_system_sections_use_xml_tags() -> None:
    system = prompt.build_main_system(CODING_TOOLS, workflow=Session.workflow_instructions(), tool_instructions=Session.tool_instructions())

    assert "<identity>" in system
    assert "</identity>" in system
    assert "<tool_usage>" in system
    assert "</tool_usage>" in system
    assert "Workspace discovery excludes" in system
    assert "snapshot_id before editing" in system
    assert "task_output(task_id=...)" in system
    assert "<task_workflow>" in system
    assert "</task_workflow>" in system
    assert "<planning_workflow>" not in system
    assert "local /plan command" in system
    assert "Do not try to invoke plan" in system
    assert "Simple explicit edits" in system
    for retired in ("agent_plan_create", "agent_dag_show", "task_start", "task_complete", "exit_plan", "load_skill"):
        assert retired not in system
    assert "<available_tools>" in system
    assert "</available_tools>" in system
    assert "<available_skills>" in system
    assert "</available_skills>" in system


def test_build_main_system_does_not_include_project_instructions() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        instructions_path = Path(tmpdir) / "AGENTS.md"
        instructions_path.write_text("Always run smoke tests.", encoding="utf-8")

        with patch.object(prompt, "USER_PROMPT_PATH", instructions_path):
            system = prompt.build_main_system(CODING_TOOLS, workflow=Session.workflow_instructions(), tool_instructions=Session.tool_instructions())

    assert system == prompt.build_main_system_base(CODING_TOOLS, workflow=Session.workflow_instructions(), tool_instructions=Session.tool_instructions())
    assert "Always run smoke tests." not in system


def test_project_instructions_are_first_user_message() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        instructions_path = Path(tmpdir) / "AGENTS.md"
        instructions_path.write_text("Always run smoke tests.", encoding="utf-8")
        messages = [{"role": "user", "content": "hello"}]

        with patch.object(prompt, "USER_PROMPT_PATH", instructions_path):
            prompt.ensure_project_instructions_message(messages)

    assert messages == [
        {
            "role": "user",
            "content": "<project_instructions>\nAlways run smoke tests.\n</project_instructions>",
        },
        {"role": "user", "content": "hello"},
    ]
