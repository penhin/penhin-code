import sys
from pathlib import Path
from unittest.mock import patch
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from penhin_code.agent import runner as agent
from penhin_code.agent.runner import AgentRunner
from penhin_code.agent.runner import TerminalReason
from penhin_code.runtime.retry import CircuitBreakerOpen
from penhin_code.agent.session import Session
from penhin_code.agent.session_manager import SessionManager
from penhin_code.providers.protocols import LLMUsage
from penhin_code.tools.execution import ApprovalFlow, PermissionPolicy
from penhin_code.tools.catalog import ToolCatalog
from penhin_code.tools.registry import DEFAULT_TOOL_CATALOG


@pytest.fixture(autouse=True)
def isolated_project_instructions(tmp_path, monkeypatch):
    monkeypatch.setattr("penhin_code.agent.prompts.USER_PROMPT_PATH", tmp_path / "AGENTS.md")


def empty_policy() -> PermissionPolicy:
    return PermissionPolicy(allow=set(), deny=set())


class FakeResponse:
    def __init__(self, content, stop_reason="end_turn", usage=None):
        self.content = content
        self.stop_reason = stop_reason
        self.usage = usage or LLMUsage(input_tokens=1, output_tokens=1)




class FakeRuntime:
    max_tokens = 100
    context_window = 1000
    compaction_reserve_tokens = 200

    def call_with_retry(self, **kwargs):
        return FakeResponse([{"type": "text", "text": "done"}])


class RecordingRuntime:
    max_tokens = 123
    context_window = 1000
    compaction_reserve_tokens = 200

    def __init__(self):
        self.kwargs = None

    def call_with_retry(self, **kwargs):
        self.kwargs = kwargs
        return FakeResponse([{"type": "text", "text": "done"}])


class CircuitOpenRuntime:
    max_tokens = 100
    context_window = 1000
    compaction_reserve_tokens = 200

    def call_with_retry(self, **kwargs):
        raise CircuitBreakerOpen("open")


def test_runner_updates_session_messages(tmp_path: Path) -> None:
    context = Session(
        messages=[{"role": "user", "content": "hello"}],
        policy=empty_policy(),
        approval=ApprovalFlow.require_confirmation(set()),
    )

    with (
        patch("penhin_code.agent.runner.log_usage"),
        patch("penhin_code.agent.prompts.USER_PROMPT_PATH", tmp_path / "missing-AGENTS.md"),
    ):
        AgentRunner(context, FakeRuntime()).run()

    assert context.messages == [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": [{"type": "text", "text": "done"}]},
    ]


def test_runner_sends_project_instructions_once(tmp_path) -> None:
    (tmp_path / "AGENTS.md").write_text("Run smoke tests.", encoding="utf-8")
    context = Session([{"role": "user", "content": "hello"}], empty_policy(), ApprovalFlow())
    runtime = RecordingRuntime()
    with patch("penhin_code.agent.runner.log_usage"):
        AgentRunner(context, runtime).run()
        AgentRunner(context, runtime).run()
    expected = {"role": "user", "content": "<project_instructions>\nRun smoke tests.\n</project_instructions>"}
    assert runtime.kwargs["messages"][0] == expected
    assert context.messages.count(expected) == 1


def test_runner_prepares_context_before_llm_call() -> None:
    context = Session(
        messages=[{"role": "user", "content": "hello"}],
        policy=empty_policy(),
        approval=ApprovalFlow.require_confirmation(set()),
    )

    with (
        patch("penhin_code.agent.runner.log_usage"),
        patch("penhin_code.agent.runner.compact_session") as mocked_compact,
    ):
        AgentRunner(context, FakeRuntime()).run()

        mocked_compact.assert_called_once()
        assert mocked_compact.call_args.args[0] is context
        assert isinstance(mocked_compact.call_args.args[1], FakeRuntime)


def test_runner_records_message_when_circuit_is_open() -> None:
    context = Session(
        messages=[{"role": "user", "content": "hello"}],
        policy=empty_policy(),
        approval=ApprovalFlow.require_confirmation(set()),
    )

    AgentRunner(context, CircuitOpenRuntime()).run()

    assert context.messages[-1] == {
        "role": "assistant",
        "content": [{"type": "text", "text": agent.API_UNAVAILABLE_MESSAGE}],
    }


def test_runner_returns_terminal_state() -> None:
    context = Session(
        messages=[{"role": "user", "content": "hello"}],
        policy=empty_policy(),
        approval=ApprovalFlow.require_confirmation(set()),
    )

    with patch("penhin_code.agent.runner.log_usage"):
        state = AgentRunner(context, FakeRuntime()).run()

    assert state.terminal_reason == TerminalReason.END_TURN
    assert state.turn == 1
    assert state.last_stop_reason == "end_turn"


def test_call_llm_uses_session_messages() -> None:
    context = Session(
        messages=[{"role": "user", "content": "hello"}],
        policy=empty_policy(),
        approval=ApprovalFlow.require_confirmation(set()),
    )
    runtime = RecordingRuntime()

    AgentRunner(context, runtime).run()

    assert context.messages[-1]["content"] == [{"type": "text", "text": "done"}]
    assert runtime.kwargs["messages"] == context.messages[:-1]
    assert runtime.kwargs["messages"] is not context.messages
    assert runtime.kwargs["max_tokens"] == 123
    assert {tool["name"] for tool in runtime.kwargs["tools"]} == {"read", "edit", "bash", "ask_user"}
    assert isinstance(runtime.kwargs["system"], str)


def test_runner_reads_current_plugin_catalog_before_each_model_turn() -> None:
    context = Session(
        messages=[{"role": "user", "content": "hello"}],
        policy=empty_policy(),
        approval=ApprovalFlow.require_confirmation(set()),
    )
    runtime = RecordingRuntime()
    catalogs = [DEFAULT_TOOL_CATALOG, ToolCatalog(())]
    from types import SimpleNamespace
    runner = AgentRunner(context, runtime, plugins=SimpleNamespace(catalog=lambda: catalogs.pop(0)))

    runner.run()
    first_tools = runtime.kwargs["tools"]
    runner.run()
    second_tools = runtime.kwargs["tools"]

    assert {tool["name"] for tool in first_tools} == {"read", "edit", "bash", "ask_user"}
    assert second_tools == []


def test_record_llm_response_updates_context_and_logs_usage() -> None:
    context = Session(
        messages=[{"role": "user", "content": "hello"}],
        policy=empty_policy(),
        approval=ApprovalFlow.require_confirmation(set()),
    )
    response = FakeResponse([{"type": "text", "text": "done"}])

    with patch("penhin_code.agent.runner.log_usage") as mocked_log_usage:
        runtime = FakeRuntime()
        runtime.call_with_retry = lambda **_kwargs: response
        AgentRunner(context, runtime).run()

    assert context.messages == [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": [{"type": "text", "text": "done"}]},
    ]
    mocked_log_usage.assert_called_once_with("main", response)


def test_record_llm_response_persists_normalized_context_usage() -> None:
    context = Session(
        messages=[{"role": "user", "content": "hello"}],
        policy=empty_policy(),
        approval=ApprovalFlow.require_confirmation(set()),
    )
    response = FakeResponse(
        [{"type": "text", "text": "done"}],
        usage=LLMUsage(input_tokens=10, output_tokens=4, context_tokens=14),
    )

    with patch("penhin_code.agent.runner.log_usage"):
        runtime = FakeRuntime()
        runtime.call_with_retry = lambda **_kwargs: response
        AgentRunner(context, runtime).run()

    assert context.messages[-1]["_meta"]["usage"]["context_tokens"] == 14


def test_normalized_context_usage_survives_session_reopen(tmp_path: Path) -> None:
    manager = SessionManager.create(tmp_path, [{"role": "user", "content": "hello"}])
    context = Session(
        messages=manager.build_context(),
        policy=empty_policy(),
        approval=ApprovalFlow.require_confirmation(set()),
        session_manager=manager,
    )
    response = FakeResponse(
        [{"type": "text", "text": "done"}],
        usage=LLMUsage(input_tokens=10, output_tokens=4, context_tokens=14),
    )

    with patch("penhin_code.agent.runner.log_usage"):
        runtime = FakeRuntime()
        runtime.call_with_retry = lambda **_kwargs: response
        AgentRunner(context, runtime).run()

    reopened = SessionManager.open(manager.path)
    assert reopened.build_context()[-1]["_meta"]["usage"]["context_tokens"] == 14


@pytest.mark.parametrize("size", [2, 3000])
def test_runner_records_ordered_tool_results_and_caches_large_result(size):
    from penhin_code.result import Result
    from penhin_code.tools.catalog import ToolSpec, ToolCategory
    from tests.test_minimal_planning import ScriptedProvider, call

    catalog = ToolCatalog([ToolSpec("echo", "echo", {"type": "object", "properties": {"value": {"type": "string"}}, "required": ["value"]},
                                    ToolCategory.readonly, lambda value: Result.success(value))])
    model = ScriptedProvider([call("echo", value="x" * size), call("echo", value="last")], [{"type": "text", "text": "done"}])
    session = Session([], PermissionPolicy({"echo"}), ApprovalFlow())
    state = AgentRunner(session, model, catalog=catalog).run("hello")
    results = session.messages[-2]["content"]
    import json
    assert [json.loads(block["content"])["message"] for block in results] == ["x" * size, "last"]
    assert all(block["tool_name"] == "echo" and block["type"] == "tool_result" for block in results)
    assert ("cache_control" in results[0]) == (size == 3000)
    assert "cache_control" not in results[1]
    assert state.turn == 2 and state.terminal_reason == TerminalReason.END_TURN
    assert session.pending_tools is None
