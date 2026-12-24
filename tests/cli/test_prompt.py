import json
import os
import platform

import pytest
from penhin.context import estimate_text_tokens

from penhin_code.agent.session import CODING_TOOLS
from penhin_code.tools import files, shell
from tests.helpers import text


def test_normal_prompt_keeps_tool_descriptions_in_the_native_catalog(make_runner, tmp_path):
    session, provider = make_runner(text(), mode="auto-review")
    session.run("Inspect the project")
    request = provider.requests[0]

    assert str(tmp_path) in request.system
    assert estimate_text_tokens(request.system) <= 800
    assert request.tools == [tool.descriptor() for tool in CODING_TOOLS]
    assert all(tool.description not in request.system for tool in CODING_TOOLS)
    for tag in ("identity", "task_workflow", "tool_usage", "permissions"):
        assert f"<{tag}>" in request.system and f"</{tag}>" in request.system
    for tag in ("available_tools", "available_skills", "planning_state"):
        assert f"<{tag}>" not in request.system
    assert "/plan" not in request.system
    assert "snapshot_id" in request.system
    assert "python -m pytest -q" in request.system
    assert "tail_lines" in request.system
    assert "exit code" in request.system


@pytest.mark.parametrize("release,signal", [
    ("6.6.87-microsoft-standard-WSL2", None),
    ("4.4.0-19041-Microsoft", None),
    ("6.8.0-generic", "WSL_DISTRO_NAME"),
    ("6.8.0-generic", "WSL_INTEROP"),
    ("6.8.0-generic", None),
])
def test_wsl_browser_guidance_uses_only_host_capabilities(make_runner, monkeypatch, release, signal):
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    monkeypatch.setattr(platform, "release", lambda: release)
    for name in ("WSL_DISTRO_NAME", "WSL_INTEROP"):
        monkeypatch.delenv(name, raising=False)
    if signal:
        monkeypatch.setenv(signal, "private-host-detail")
    session, provider = make_runner(text())
    session.run("Open the page")
    system = provider.requests[0].system
    assert "private-host-detail" not in system
    assert estimate_text_tokens(system) <= 800
    if signal or "microsoft" in release.lower():
        assert all(term in system for term in ("WSL", "Windows", "wslpath", "explorer.exe"))
        assert "project root" in system
    else:
        assert "wslpath" not in system and "explorer.exe" not in system


def test_tool_modules_supply_their_own_guidance(make_runner, monkeypatch):
    monkeypatch.setattr(files, "USAGE_INSTRUCTIONS", "File workflow changed here.")
    monkeypatch.setattr(shell, "USAGE_INSTRUCTIONS", "Shell workflow changed here.")
    session, provider = make_runner(text())
    session.run("Inspect the project")

    system = provider.requests[0].system
    assert system.count(files.USAGE_INSTRUCTIONS) == 1
    assert system.count(shell.USAGE_INSTRUCTIONS) == 1


def test_model_knows_the_selected_shell(make_runner):
    session, provider = make_runner(text())
    session.run("check the environment")
    bash = next(tool for tool in provider.requests[0].tools if tool["name"] == "bash")
    shells = ("Git Bash", "bash.exe", "cmd.exe") if os.name == "nt" else ("/bin/bash", "bash", "/bin/sh", "sh")
    assert any(f"with {name} in" in bash["description"] for name in shells)


def test_project_rules_are_the_first_user_message_only(tmp_path, make_runner):
    (tmp_path / "AGENTS.md").write_text("Always run smoke tests.")
    session, provider = make_runner(text())
    session.run("hello")
    request = provider.requests[0]

    assert "Always run smoke tests." not in request.system
    assert request.messages[0] == {
        "role": "user",
        "content": "<project_instructions>\nAlways run smoke tests.\n</project_instructions>",
    }
    assert request.messages[1]["content"] == "hello"


def test_skills_add_only_metadata_while_available(tmp_path, make_runner):
    session, provider = make_runner(text(), text())
    skill = tmp_path / "skills" / "review" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: review\ndescription: Review a patch\n---\nFull skill instructions.")
    session.run("First")
    skill.unlink()
    session.run("Second")

    system = provider.requests[0].system
    assert "<available_skills>" in system
    assert "Review a patch" in system
    assert json.dumps(str(skill), ensure_ascii=False) in system
    assert "Full skill instructions." not in system
    assert "<available_skills>" not in provider.requests[1].system


def test_permission_guidance_follows_current_mode(make_runner):
    session, provider = make_runner(text(), text(), text())
    session.run("First")
    session.set_permission_mode("auto-review", persist=False)
    session.run("Second")
    session.set_permission_mode("full-access", persist=False)
    session.run("Third")

    default, review, full = [request.system for request in provider.requests]
    assert "permission mode: default" in default
    assert "permission mode: auto-review" in review
    assert "permission mode: full-access" in full
    assert "diffs for approval" in review and "diffs for approval" not in default + full
    assert all("permission_denied" in system for system in (default, review, full))


def test_planning_protocol_only_applies_until_approval(make_runner):
    session, provider = make_runner(text('{"content":"Check the public API"}'), text(), text())
    session.start_planning()
    session.run("Prepare a plan")
    session.resume(session.input_request.id, "1")
    session.run("Another task")

    planning, approved, normal = [request.system for request in provider.requests]
    assert "<planning_state>" in planning
    assert "/plan" in planning and "JSON object" in planning
    assert "Check the public API" in approved
    assert "JSON object" not in approved
    assert "<planning_state>" not in normal
    assert "Check the public API" not in normal
