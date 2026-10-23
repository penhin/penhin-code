from penhin_code.tools.workspace import current_workspace
import io
import logging
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from penhin_code.tools.execution.observability import input_summary
from penhin_code.approval_rules import bash_command_operations, bash_prefix_matches, suggest_bash_prefix
from penhin_code.agent.session import Session
from penhin_code.result import Result
from penhin_code.tools.execution import (
    ApprovalFlow,
    PermissionPolicy,
    run_tool,
    runtime_permission_setup,
)


def test_tool_runtime_policy_and_access() -> None:
    assert runtime_permission_setup("default")[0].allow == {"read", "edit", "bash", "ask_user"}
    denied = run_tool("read", {"path": "."}, PermissionPolicy(allow={"read"}, deny={"read"}))
    assert denied.result.meta["code"] == "tool_denied"
    allowed = run_tool("read", {"path": "."}, PermissionPolicy(allow={"read"}))
    assert allowed.result.ok
    not_allowed = run_tool("read", {"path": "."}, PermissionPolicy(allow=set()))
    assert not_allowed.result.meta["code"] == "tool_not_allowed"
    approval_required = run_tool(
        "edit", {"path": "README.md", "old": "before", "new": "after"},
        PermissionPolicy(allow={"edit"}), ApprovalFlow.require_confirmation({"edit"}),
    )
    assert approval_required.approval_required
    assert approval_required.result.meta["code"] == "tool_approval_required"


def empty_context() -> Session:
    return Session(
        messages=[],
        policy=PermissionPolicy(allow=set(), deny=set()),
        approval=ApprovalFlow.require_confirmation(set()),
    )


def test_host_snip_marks_selected_turns() -> None:
    context = empty_context()
    context.messages[:] = [
        {"role": "user", "content": "first request"},
        {"role": "assistant", "content": "answer"},
        {"role": "user", "content": "second request"},
    ]

    assert context.force_snip_turns([1]) == 2
    assert context.messages[0]["_meta"]["snipped"] is True
    assert context.messages[1]["_meta"]["snipped"] is True
    assert "_meta" not in context.messages[2]


def test_runtime_permission_setup_for_parent_modes() -> None:
    default_policy, default_approval = runtime_permission_setup("default")
    assert "edit" in default_policy.allow
    assert not default_approval.is_approved("edit", {"path": "demo.txt", "old": "before", "new": "hello"})

    auto_policy, auto_approval = runtime_permission_setup("auto-review")
    assert "read" in auto_policy.allow
    assert "task_show" not in auto_policy.allow
    assert "edit" in auto_policy.deny
    assert "bash" in auto_policy.allow
    assert not auto_approval.is_approved("bash", {"command": "git status"})
    assert not auto_approval.is_approved("edit", {"path": "demo.txt", "old": "before", "new": "hello"})

    full_policy, full_approval = runtime_permission_setup("full-access")
    assert "edit" in full_policy.allow
    assert full_approval.is_approved("edit", {"path": "demo.txt", "old": "before", "new": "hello"})


def test_bash_prefix_approval_allows_matching_commands() -> None:
    approval = ApprovalFlow.require_confirmation({"bash"})
    approval.approve_rule("bash", "pytest:*")

    assert approval.is_approved("bash", {"command": "pytest tests/test_agent.py -q"})
    assert approval.is_approved("bash", {"command": "pytest -q"})
    assert not approval.is_approved("bash", {"command": "pytest -q && rm -rf ."})
    assert not approval.is_approved("bash", {"command": "python -m pytest -q"})


def test_bash_prefix_rules_refuse_compound_or_ambiguous_shell_syntax() -> None:
    assert bash_command_operations("pytest -q && rm -rf scratch") == [["pytest", "-q"], ["rm", "-rf", "scratch"]]
    assert bash_command_operations("pytest -q > result.txt") is None
    assert bash_command_operations("pytest $(echo hidden)") is None
    assert suggest_bash_prefix("pytest -q && rm -rf scratch") is None
    assert not bash_prefix_matches("pytest -q; rm -rf scratch", "pytest:*")
    assert not bash_prefix_matches("pytest -q > result.txt", "pytest:*")
    assert suggest_bash_prefix("pytest -q &> result.txt") is None
    assert not bash_prefix_matches("pytest -q 2>&1", "pytest:*")
    assert not bash_prefix_matches("pytest -q |& tee result.txt", "pytest:*")


def test_tool_runtime_input_summary_hides_sensitive_values() -> None:
    summary = input_summary(
        {
            "path": "penhin_code.agent.loop.py",
            "content": "secret content",
            "command": "echo secret",
            "unknown": {"hidden": True},
        }
    )

    assert 'path="penhin_code.agent.loop.py"' in summary
    assert 'content_sha="' in summary
    assert "content_chars=14" in summary
    assert 'command_sha="' in summary
    assert "command_chars=11" in summary
    assert "unknown=<hidden:dict>" in summary
    assert "secret content" not in summary
    assert "echo secret" not in summary
    assert "True" not in summary


def capture_tool_logs():
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    logger = logging.getLogger("penhin_code.tool_runtime")
    original_level = logger.level
    original_propagate = logger.propagate
    logger.setLevel(logging.INFO)
    logger.propagate = False
    logger.addHandler(handler)
    return stream, handler, logger, original_level, original_propagate


def restore_tool_logs(handler, logger, original_level, original_propagate) -> None:
    logger.removeHandler(handler)
    logger.setLevel(original_level)
    logger.propagate = original_propagate


def test_tool_runtime_logs_result_status() -> None:
    stream, handler, logger, original_level, original_propagate = capture_tool_logs()
    try:
        with patch(
            "penhin_code.tools.registry.run_read",
            return_value=Result.failure("broken", code="tool_error"),
        ):
            result = run_tool("read", {"path": "."}, PermissionPolicy(allow={"read"}, deny=set()))
    finally:
        restore_tool_logs(handler, logger, original_level, original_propagate)

    output = stream.getvalue()
    assert result.result.ok is False
    assert "[tool] start call_id=tool-" in output
    assert 'name=read input=path="."' in output
    assert "status=error" in output
    assert "duration_ms=" in output
    assert "code=tool_error" in output
    assert "approval_required=false" in output
    assert "message_chars=0" in output
    assert "error_chars=6" in output
    assert 'data_type="none"' in output
    assert 'meta_keys=["code"]' in output


def test_tool_runtime_logs_input_summary(tmp_path: Path, monkeypatch) -> None:

    monkeypatch.setattr(current_workspace(), "root", tmp_path)
    monkeypatch.setattr(current_workspace(), "root", tmp_path)
    (tmp_path / "penhin_code.agent.loop.py").write_text("before")
    stream, handler, logger, original_level, original_propagate = capture_tool_logs()
    try:
        result = run_tool(
            "edit",
            {"path": "penhin_code.agent.loop.py", "old": "before", "new": "secret content"},
            PermissionPolicy(allow={"edit"}, deny=set()),
            ApprovalFlow.preapproved({"edit"}),
        )
    finally:
        restore_tool_logs(handler, logger, original_level, original_propagate)

    output = stream.getvalue()
    assert result.result.ok is True
    assert (tmp_path / "penhin_code.agent.loop.py").read_text() == "secret content"
    assert "[tool] start call_id=tool-" in output
    assert "status=ok" in output
    assert "approval_required=false" in output
    assert 'input=new_sha="' in output
    assert "new_chars=14" in output
    assert 'path="penhin_code.agent.loop.py"' in output
    assert "secret content" not in output


def test_tool_runtime_logs_blocked_access() -> None:
    stream, handler, logger, original_level, original_propagate = capture_tool_logs()
    try:
        result = run_tool(
            "edit",
            {"path": "penhin_code.agent.loop.py", "old": "before", "new": "secret content"},
            PermissionPolicy(allow={"edit"}, deny=set()),
            ApprovalFlow.require_confirmation({"edit"}),
        )
    finally:
        restore_tool_logs(handler, logger, original_level, original_propagate)

    output = stream.getvalue()
    assert result.approval_required is True
    assert result.result.ok is False
    assert "[tool] blocked call_id=tool-" in output
    assert "name=edit" in output
    assert "status=approval_required" in output
    assert "duration_ms=" in output
    assert "code=tool_approval_required" in output
    assert 'path="penhin_code.agent.loop.py"' in output
    assert 'new_sha="' in output
    assert "new_chars=14" in output
    assert "secret content" not in output


def test_tool_runtime_reports_missing_required_input() -> None:
    result = run_tool(
        "read",
        {},
        PermissionPolicy(allow={"read"}, deny=set()),
    )

    assert result.result.ok is False
    assert "Missing required input: path" in result.result.error
    assert result.result.meta["code"] == "invalid_tool_input"
    assert result.result.meta["missing"] == ["path"]


def test_tool_runtime_reports_invalid_input_type() -> None:
    path_result = run_tool(
        "read",
        {"path": 123},
        PermissionPolicy(allow={"read"}, deny=set()),
    )

    assert path_result.result.ok is False
    assert "Invalid input type: path expected string" in path_result.result.error
    assert path_result.result.meta["code"] == "invalid_tool_input"
    assert path_result.result.meta["field"] == "path"
    assert path_result.result.meta["expected"] == "string"
    assert path_result.result.meta["actual"] == "int"

    limit_result = run_tool(
        "read",
        {"path": "README.md", "limit": True},
        PermissionPolicy(allow={"read"}, deny=set()),
    )

    assert limit_result.result.ok is False
    assert "Invalid input type: limit expected integer" in limit_result.result.error
    assert limit_result.result.meta["code"] == "invalid_tool_input"
    assert limit_result.result.meta["field"] == "limit"
    assert limit_result.result.meta["expected"] == "integer"
    assert limit_result.result.meta["actual"] == "bool"


def test_tool_runtime_reports_invalid_enum_value() -> None:
    from penhin_code.tools.catalog import ToolCatalog
    from penhin_code.tools.catalog import ToolSpec, ToolCategory
    catalog = ToolCatalog([ToolSpec(
        name="choose", description="Choose a mode", category=ToolCategory.readonly,
        input_schema={"type": "object", "properties": {"mode": {"type": "string", "enum": ["fast", "thorough"]}}},
        handler=lambda **kwargs: Result.success(),
    )])
    result = run_tool("choose", {"mode": "unknown"}, PermissionPolicy(allow={"choose"}), catalog=catalog)

    assert result.result.ok is False
    assert "Invalid input value: mode must be one of fast, thorough" in result.result.error
    assert result.result.meta["code"] == "invalid_tool_input"
    assert result.result.meta["field"] == "mode"
    assert result.result.meta["expected"] == "enum"
    assert result.result.meta["allowed"] == ["fast", "thorough"]
    assert result.result.meta["actual"] == "unknown"


def test_tool_runtime_logs_unknown_input_fields_without_blocking() -> None:
    stream, handler, logger, original_level, original_propagate = capture_tool_logs()
    try:
        with patch(
            "penhin_code.tools.registry.run_read",
            return_value=Result.success("ok"),
        ):
            result = run_tool(
                "read",
                {"path": "README.md", "extra": "value"},
                PermissionPolicy(allow={"read"}, deny=set()),
            )
    finally:
        restore_tool_logs(handler, logger, original_level, original_propagate)

    output = stream.getvalue()
    assert result.result.ok is True
    assert "[tool] unknown_input call_id=tool-" in output
    assert "name=read" in output
    assert 'fields=["extra"]' in output
    assert "status=ok" in output
    assert "extra=<hidden:str>" in output
    assert "value" not in output


def test_ask_user_requires_session_and_pauses_without_granting_approval():
    questions = [{"question": "Target?", "options": ["A", "B", "C"]}]
    policy, approval = runtime_permission_setup("default")
    assert run_tool("ask_user", {"questions": questions}, policy).result.meta["code"] == "missing_context"
    session = Session([], policy, approval)
    result = run_tool("ask_user", {"questions": questions}, policy, approval, session).result
    assert result.ok and result.meta["awaiting_input"]
    assert run_tool("read", {"path": "."}, policy, approval, session).result.meta["code"] == "user_input_required"
    from penhin_code.agent.clarification import accept_reply
    accept_reply(session, "2")
    assert session.clarification.answers == [{"question": "Target?", "answer": "B"}]
    assert not session.planning.approved and not approval.approved
