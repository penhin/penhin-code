import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from penhin.agent.context import RunContext
from penhin.agent.messages import (
    ToolCall,
    add_tool_result_cache_control,
    build_tool_execution_context,
    collect_tool_calls,
    execute_tool_blocks,
)
from penhin.result import Result
from penhin.tools.execution import ApprovalFlow, PermissionPolicy, ToolRun


def test_add_tool_result_cache_control_marks_last_large_result() -> None:
    tool_results = [
        {"type": "tool_result", "content": "x" * 3000},
        {"type": "tool_result", "content": "short"},
        {"type": "tool_result", "content": "y" * 3000},
    ]

    add_tool_result_cache_control(tool_results)

    assert "cache_control" not in tool_results[0]
    assert "cache_control" not in tool_results[1]
    assert tool_results[2]["cache_control"] == {"type": "ephemeral"}


def test_add_tool_result_cache_control_skips_small_results() -> None:
    tool_results = [
        {"type": "tool_result", "content": "short"},
    ]

    add_tool_result_cache_control(tool_results)

    assert "cache_control" not in tool_results[0]


def test_collect_tool_calls_preserves_original_indexes_and_inputs() -> None:
    content = [
        {"type": "text", "text": "checking"},
        {"type": "tool_use", "id": "read-1", "name": "read", "input": {"path": "a.py"}},
        {"type": "tool_use", "id": "read-directory", "name": "read"},
    ]

    assert collect_tool_calls(content) == [
        ToolCall(index=1, tool_name="read", tool_input={"path": "a.py"}, tool_use_id="read-1"),
        ToolCall(index=2, tool_name="read", tool_input={}, tool_use_id="read-directory"),
    ]


def test_collect_tool_calls_skips_non_list_content() -> None:
    assert collect_tool_calls("no tools") == []


def test_build_tool_execution_context_groups_shared_execution_inputs() -> None:
    context = RunContext(
        messages=[],
        policy=PermissionPolicy(allow=set(), deny=set()),
        approval=ApprovalFlow.preapproved(set()),
    )

    execution_context = build_tool_execution_context(
        context.policy,
        context.approval,
        context=context,
    )

    assert execution_context.policy is context.policy
    assert execution_context.approval is context.approval
    assert execution_context.approval_resolver is None
    assert execution_context.run_context is context


def test_parallel_safe_tool_calls_preserve_result_order() -> None:
    context = RunContext(
        messages=[],
        policy=PermissionPolicy(allow={"read"}, deny=set()),
        approval=ApprovalFlow.preapproved({"read"}),
    )
    content = [
        {"type": "tool_use", "id": "read-1", "name": "read", "input": {"path": "a.py"}},
        {"type": "tool_use", "id": "read-directory", "name": "read", "input": {}},
        {"type": "tool_use", "id": "read-2", "name": "read", "input": {"path": "b.py"}},
    ]

    def fake_run_tool(_invocation, tool_name, tool_input, policy, approval, context=None, catalog=None):
        return ToolRun(Result.success(f"{tool_name}:{tool_input.get('path', '')}"))

    with patch("penhin.tools.execution.invocation.ToolInvocation.invoke", autospec=True, side_effect=fake_run_tool):
        tool_results = execute_tool_blocks(
            content,
            build_tool_execution_context(
                context.policy,
                context.approval,
                context=context,
            ),
        )

    assert [result["tool_use_id"] for result in tool_results] == ["read-1", "read-directory", "read-2"]
    assert "read:a.py" in tool_results[0]["content"]
    assert "read:" in tool_results[1]["content"]
    assert "read:b.py" in tool_results[2]["content"]


def test_tool_execution_context_limits_total_tool_calls() -> None:
    context = RunContext(
        messages=[],
        policy=PermissionPolicy(allow={"read"}, deny=set()),
        approval=ApprovalFlow.preapproved({"read"}),
    )
    content = [
        {"type": "tool_use", "id": "read-1", "name": "read", "input": {"path": "a.py"}},
        {"type": "tool_use", "id": "read-2", "name": "read", "input": {"path": "b.py"}},
        {"type": "tool_use", "id": "read-3", "name": "read", "input": {"path": "c.py"}},
    ]

    def fake_run_tool(_invocation, tool_name, tool_input, policy, approval, context=None, catalog=None):
        return ToolRun(Result.success(f"{tool_name}:{tool_input.get('path', '')}"))

    execution_context = build_tool_execution_context(
        context.policy,
        context.approval,
        context=context,
        max_tool_calls=2,
    )
    with patch("penhin.tools.execution.invocation.ToolInvocation.invoke", autospec=True, side_effect=fake_run_tool) as mocked_run_tool:
        tool_results = execute_tool_blocks(content, execution_context)

    assert [call.args[2]["path"] for call in mocked_run_tool.call_args_list] == ["a.py", "b.py"]
    assert [result["tool_use_id"] for result in tool_results] == ["read-1", "read-2", "read-3"]
    assert '"code": "tool_budget_exhausted"' in tool_results[2]["content"]
    assert execution_context.tool_calls_used == 2


def test_non_parallel_tool_splits_parallel_batches() -> None:
    context = RunContext(
        messages=[],
        policy=PermissionPolicy(allow={"read", "bash"}, deny=set()),
        approval=ApprovalFlow.preapproved({"read", "bash"}),
    )
    content = [
        {"type": "tool_use", "id": "read-1", "name": "read", "input": {"path": "a.py"}},
        {"type": "tool_use", "id": "bash-1", "name": "bash", "input": {"command": "pwd"}},
        {"type": "tool_use", "id": "read-2", "name": "read", "input": {"path": "b.py"}},
    ]

    def fake_run_tool(_invocation, tool_name, tool_input, policy, approval, context=None, catalog=None):
        return ToolRun(Result.success(f"{tool_name} ok"))

    with patch("penhin.tools.execution.invocation.ToolInvocation.invoke", autospec=True, side_effect=fake_run_tool) as mocked_run_tool:
        tool_results = execute_tool_blocks(
            content,
            build_tool_execution_context(
                context.policy,
                context.approval,
                context=context,
            ),
        )

    assert [call.args[1] for call in mocked_run_tool.call_args_list] == ["read", "bash", "read"]
    assert [result["tool_use_id"] for result in tool_results] == ["read-1", "bash-1", "read-2"]
