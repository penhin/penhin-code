import sys
from pathlib import Path
from unittest.mock import patch
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from penhin.agent import loop as agent
from penhin.cli import ui
from penhin.agent.state import AgentDeps, AgentPhase, AgentState, TerminalReason, step_agent
from penhin.runtime.retry import CircuitBreakerOpen
from penhin.agent.context import RunContext
from penhin.agent.session_manager import SessionManager
from penhin.providers.protocols import LLMUsage
from penhin.result import Result
from penhin.tools.execution import ApprovalFlow, PermissionPolicy, ToolRun
from penhin.tools.catalog import ToolCatalog
from penhin.tools.registry import DEFAULT_TOOL_CATALOG


@pytest.fixture(autouse=True)
def isolated_project_instructions(tmp_path, monkeypatch):
    monkeypatch.setattr("penhin.agent.prompts.USER_PROMPT_PATH", tmp_path / "AGENTS.md")


def empty_policy() -> PermissionPolicy:
    return PermissionPolicy(allow=set(), deny=set())


class FakeResponse:
    def __init__(self, content, stop_reason="end_turn", usage=None):
        self.content = content
        self.stop_reason = stop_reason
        self.usage = usage


class FakeToolBlock:
    type = "tool_use"

    def __init__(self, name="read", tool_input=None, block_id="tool-1"):
        self.name = name
        self.input = {} if tool_input is None else tool_input
        self.id = block_id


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


def test_resolve_approval_approves_for_session() -> None:
    approval = ApprovalFlow.require_confirmation({"edit"})
    policy = PermissionPolicy(allow={"edit"}, deny=set())
    tool_input = {"path": "demo.txt", "old": "before", "new": "hello"}

    with patch("builtins.input", return_value="ys"), patch("penhin.agent.loop.run_tool") as mocked_run_tool:
        mocked_run_tool.return_value = ToolRun(Result.success("ok"))
        tool_run = agent.resolve_approval("edit", tool_input, policy, approval)

    assert tool_run.result.message == "ok"
    assert approval.is_approved("edit", tool_input)
    mocked_run_tool.assert_called_once()


def test_resolve_approval_approves_bash_prefix_for_session() -> None:
    approval = ApprovalFlow.require_confirmation({"bash"})
    policy = PermissionPolicy(allow={"bash"}, deny=set())
    tool_input = {"command": "pytest tests/test_agent.py -q"}

    with patch("builtins.input", return_value="3"), patch("penhin.agent.loop.run_tool") as mocked_run_tool:
        mocked_run_tool.return_value = ToolRun(Result.success("ok"))
        tool_run = agent.resolve_approval("bash", tool_input, policy, approval)

    assert tool_run.result.message == "ok"
    assert approval.is_approved("bash", {"command": "pytest tests/test_tools.py -q"})
    mocked_run_tool.assert_called_once()


def test_resolve_approval_rejects_when_input_is_unavailable() -> None:
    approval = ApprovalFlow.require_confirmation({"edit"})
    policy = PermissionPolicy(allow={"edit"}, deny=set())
    tool_input = {"path": "demo.txt", "old": "before", "new": "hello"}

    with patch("builtins.input", side_effect=EOFError), patch("penhin.agent.loop.run_tool") as mocked_run_tool:
        mocked_run_tool.return_value = ToolRun(Result.failure("rejected"))
        tool_run = agent.resolve_approval("edit", tool_input, policy, approval)

    assert tool_run.result.ok is False
    assert approval.is_rejected("edit", tool_input) is False
    rejected_approval = mocked_run_tool.call_args.args[3]
    assert rejected_approval.is_rejected("edit", tool_input)


def test_auto_review_allows_static_bash_without_prompt() -> None:
    approval = ApprovalFlow.require_confirmation({"bash"})
    policy = PermissionPolicy(allow={"bash"}, mode="auto-review")
    tool_input = {"command": "git status --short"}
    with patch("builtins.input", side_effect=AssertionError("should not prompt")), patch("penhin.agent.loop.run_tool") as mocked_run_tool:
        mocked_run_tool.return_value = ToolRun(Result.success("ok"))
        tool_run = agent.resolve_approval("bash", tool_input, policy, approval)

    assert tool_run.result.ok
    assert mocked_run_tool.call_args.args[3].is_approved("bash", tool_input)


def test_agent_loop_updates_run_context_messages(tmp_path: Path) -> None:
    context = RunContext(
        messages=[{"role": "user", "content": "hello"}],
        policy=empty_policy(),
        approval=ApprovalFlow.require_confirmation(set()),
    )

    with (
        patch("penhin.agent.loop.runtime_manager.current", return_value=FakeRuntime()),
        patch("penhin.agent.loop.log_usage"),
        patch("penhin.agent.prompts.USER_PROMPT_PATH", tmp_path / "missing-AGENTS.md"),
    ):
        agent.agent_loop(context)

    assert context.messages == [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": [{"type": "text", "text": "done"}]},
    ]


def test_agent_loop_sends_project_instructions_once(tmp_path) -> None:
    (tmp_path / "AGENTS.md").write_text("Run smoke tests.", encoding="utf-8")
    context = RunContext([{"role": "user", "content": "hello"}], empty_policy(), ApprovalFlow())
    runtime = RecordingRuntime()
    with patch("penhin.agent.loop.runtime_manager.current", return_value=runtime), patch("penhin.agent.loop.log_usage"):
        agent.agent_loop(context)
        agent.agent_loop(context)
    expected = {"role": "user", "content": "<project_instructions>\nRun smoke tests.\n</project_instructions>"}
    assert runtime.kwargs["messages"][0] == expected
    assert context.messages.count(expected) == 1


def test_agent_loop_prepares_context_before_llm_call() -> None:
    context = RunContext(
        messages=[{"role": "user", "content": "hello"}],
        policy=empty_policy(),
        approval=ApprovalFlow.require_confirmation(set()),
    )

    with (
        patch("penhin.agent.loop.runtime_manager.current", return_value=FakeRuntime()),
        patch("penhin.agent.loop.log_usage"),
        patch("penhin.agent.loop.compact_context_for_llm") as mocked_compact,
    ):
        agent.agent_loop(context)

        mocked_compact.assert_called_once()
        assert mocked_compact.call_args.args[0] is context
        assert isinstance(mocked_compact.call_args.args[1], FakeRuntime)


def test_agent_loop_records_message_when_circuit_is_open() -> None:
    context = RunContext(
        messages=[{"role": "user", "content": "hello"}],
        policy=empty_policy(),
        approval=ApprovalFlow.require_confirmation(set()),
    )

    with patch("penhin.agent.loop.runtime_manager.current", return_value=CircuitOpenRuntime()):
        agent.agent_loop(context)

    assert context.messages[-1] == {
        "role": "assistant",
        "content": [{"type": "text", "text": agent.API_UNAVAILABLE_MESSAGE}],
    }


def test_agent_loop_returns_terminal_state() -> None:
    context = RunContext(
        messages=[{"role": "user", "content": "hello"}],
        policy=empty_policy(),
        approval=ApprovalFlow.require_confirmation(set()),
    )

    with patch("penhin.agent.loop.runtime_manager.current", return_value=FakeRuntime()), patch("penhin.agent.loop.log_usage"):
        state = agent.agent_loop(context)

    assert state.phase == AgentPhase.FINISHED
    assert state.terminal_reason == TerminalReason.END_TURN
    assert state.turn == 1
    assert state.last_stop_reason == "end_turn"


def test_call_llm_uses_run_context_messages() -> None:
    context = RunContext(
        messages=[{"role": "user", "content": "hello"}],
        policy=empty_policy(),
        approval=ApprovalFlow.require_confirmation(set()),
    )
    runtime = RecordingRuntime()

    response = agent.call_llm(context, runtime)

    assert response.content == [{"type": "text", "text": "done"}]
    assert runtime.kwargs["messages"] == context.messages
    assert runtime.kwargs["messages"] is not context.messages
    assert runtime.kwargs["max_tokens"] == 123
    assert {tool["name"] for tool in runtime.kwargs["tools"]} == {"read", "edit", "bash", "ask_user"}
    assert isinstance(runtime.kwargs["system"], str)


def test_agent_dependencies_read_a_fresh_catalog_before_each_model_turn() -> None:
    context = RunContext(
        messages=[{"role": "user", "content": "hello"}],
        policy=empty_policy(),
        approval=ApprovalFlow.require_confirmation(set()),
    )
    runtime = RecordingRuntime()
    catalogs = [DEFAULT_TOOL_CATALOG, ToolCatalog(())]
    deps = agent.build_agent_deps(runtime, catalog_provider=lambda: catalogs.pop(0))

    deps.call_llm(context)
    first_tools = runtime.kwargs["tools"]
    deps.call_llm(context)
    second_tools = runtime.kwargs["tools"]

    assert {tool["name"] for tool in first_tools} == {"read", "edit", "bash", "ask_user"}
    assert second_tools == []


def test_record_llm_response_updates_context_and_logs_usage() -> None:
    context = RunContext(
        messages=[{"role": "user", "content": "hello"}],
        policy=empty_policy(),
        approval=ApprovalFlow.require_confirmation(set()),
    )
    response = FakeResponse([{"type": "text", "text": "done"}])

    with patch("penhin.agent.loop.log_usage") as mocked_log_usage:
        agent.record_llm_response(context, response)

    assert context.messages == [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": [{"type": "text", "text": "done"}]},
    ]
    mocked_log_usage.assert_called_once_with("main", response)


def test_record_llm_response_persists_normalized_context_usage() -> None:
    context = RunContext(
        messages=[{"role": "user", "content": "hello"}],
        policy=empty_policy(),
        approval=ApprovalFlow.require_confirmation(set()),
    )
    response = FakeResponse(
        [{"type": "text", "text": "done"}],
        usage=LLMUsage(input_tokens=10, output_tokens=4, context_tokens=14),
    )

    with patch("penhin.agent.loop.log_usage"):
        agent.record_llm_response(context, response)

    assert context.messages[-1]["_meta"]["usage"]["context_tokens"] == 14


def test_normalized_context_usage_survives_session_reopen(tmp_path: Path) -> None:
    manager = SessionManager.create(tmp_path, [{"role": "user", "content": "hello"}])
    context = RunContext(
        messages=manager.build_context(),
        policy=empty_policy(),
        approval=ApprovalFlow.require_confirmation(set()),
        session_manager=manager,
    )
    response = FakeResponse(
        [{"type": "text", "text": "done"}],
        usage=LLMUsage(input_tokens=10, output_tokens=4, context_tokens=14),
    )

    with patch("penhin.agent.loop.log_usage"):
        agent.record_llm_response(context, response)

    reopened = SessionManager.open(manager.path)
    assert reopened.build_context()[-1]["_meta"]["usage"]["context_tokens"] == 14


def test_should_continue_with_tools() -> None:
    assert agent.should_continue_with_tools(FakeResponse([], stop_reason="tool_use")) is True
    assert agent.should_continue_with_tools(FakeResponse([], stop_reason="end_turn")) is False


def test_step_agent_uses_injected_deps_without_runtime() -> None:
    events = []
    response = FakeResponse([{"type": "text", "text": "done"}], stop_reason="end_turn")
    context = RunContext(
        messages=[{"role": "user", "content": "hello"}],
        policy=empty_policy(),
        approval=ApprovalFlow.require_confirmation(set()),
    )

    deps = AgentDeps(
        compact_context=lambda ctx: events.append("compact"),
        call_llm=lambda ctx: response,
        record_llm_response=lambda ctx, resp: events.append("record_response"),
        should_continue_with_tools=lambda resp: False,
        execute_tool_uses=lambda ctx, resp: [],
        record_tool_results=lambda ctx, results: events.append("record_tools"),
        handle_circuit_open=lambda ctx, error: events.append("circuit"),
    )

    state = AgentState()
    state = step_agent(context, state, deps)
    state = step_agent(context, state, deps)
    state = step_agent(context, state, deps)

    assert events == ["compact", "record_response"]
    assert state.phase == AgentPhase.FINISHED
    assert state.terminal_reason == TerminalReason.END_TURN
    assert state.turn == 1


def test_step_agent_records_tools_and_loops_to_compact() -> None:
    response = FakeResponse([], stop_reason="tool_use")
    tool_results = [{"type": "tool_result", "tool_use_id": "tool-1", "content": "{}"}]
    events = []
    context = RunContext(
        messages=[],
        policy=empty_policy(),
        approval=ApprovalFlow.require_confirmation(set()),
    )

    deps = AgentDeps(
        compact_context=lambda ctx: events.append("compact"),
        call_llm=lambda ctx: response,
        record_llm_response=lambda ctx, resp: events.append("record_response"),
        should_continue_with_tools=lambda resp: True,
        execute_tool_uses=lambda ctx, resp: tool_results,
        record_tool_results=lambda ctx, results: events.append(("record_tools", results)),
        handle_circuit_open=lambda ctx, error: events.append("circuit"),
    )

    state = AgentState()
    for _ in range(5):
        state = step_agent(context, state, deps)

    assert events == ["compact", "record_response", ("record_tools", tool_results)]
    assert state.phase == AgentPhase.COMPACT_CONTEXT
    assert state.turn == 1
    assert state.response is None
    assert state.tool_results is None


def test_execute_tool_uses_returns_tool_results() -> None:
    context = RunContext(
        messages=[],
        policy=PermissionPolicy(allow={"read"}, deny=set()),
        approval=ApprovalFlow.require_confirmation(set()),
    )
    response = FakeResponse([FakeToolBlock(name="read", block_id="tool-1")], stop_reason="tool_use")

    with patch("penhin.tools.execution.invocation.ToolInvocation.invoke", return_value=ToolRun(Result.success("ok"))):
        tool_results = agent.execute_tool_uses(context, response)

    assert len(tool_results) == 1
    assert tool_results[0]["type"] == "tool_result"
    assert tool_results[0]["tool_name"] == "read"
    assert tool_results[0]["tool_use_id"] == "tool-1"
    assert '"ok": true' in tool_results[0]["content"]
    assert "cache_control" not in tool_results[0]


def test_execute_tool_uses_renders_the_model_tool_call(monkeypatch) -> None:
    context = RunContext(
        messages=[],
        policy=PermissionPolicy(allow={"read"}, deny=set()),
        approval=ApprovalFlow.require_confirmation(set()),
    )
    response = FakeResponse([FakeToolBlock(name="read", block_id="tool-1")], stop_reason="tool_use")
    terminal = ui.TerminalInterface(lambda _message: None)
    monkeypatch.setattr(ui, "active_terminal", terminal)

    with patch("penhin.tools.execution.invocation.ToolInvocation.invoke", return_value=ToolRun(Result.success("ok"))):
        agent.execute_tool_uses(context, response)

    assert [(card.kind, card.name, card.status) for card in terminal.cards] == [
        ("tool", "read", "done"),
    ]


def test_execute_tool_uses_caches_large_tool_result() -> None:
    context = RunContext(
        messages=[],
        policy=PermissionPolicy(allow={"read"}, deny=set()),
        approval=ApprovalFlow.require_confirmation(set()),
    )
    response = FakeResponse([FakeToolBlock(name="read", block_id="tool-1")], stop_reason="tool_use")
    large_result = Result.success("x" * 3000)

    with patch("penhin.tools.execution.invocation.ToolInvocation.invoke", return_value=ToolRun(large_result)):
        tool_results = agent.execute_tool_uses(context, response)

    assert tool_results[0]["cache_control"] == {"type": "ephemeral"}


@pytest.mark.parametrize("content", ["[]", "null", "true", "not json", '{"ok": false}', '{"ok": "true"}', None])
def test_tool_card_completion_handles_malformed_results(monkeypatch, content) -> None:
    context = RunContext(messages=[], policy=empty_policy(), approval=ApprovalFlow.require_confirmation(set()))
    response = FakeResponse([FakeToolBlock(name="read", block_id="tool-1")], stop_reason="tool_use")
    terminal = ui.TerminalInterface(lambda _: None)
    monkeypatch.setattr(ui, "active_terminal", terminal)
    results = [{"content": content}]
    monkeypatch.setattr(agent, "execute_tool_blocks", lambda *args, **kwargs: results)

    assert agent.execute_tool_uses(context, response) is results
    assert terminal.cards[0].status == "failed"


def test_tool_cards_finish_when_results_are_missing_without_duplicating_output(monkeypatch) -> None:
    context = RunContext(messages=[], policy=empty_policy(), approval=ApprovalFlow.require_confirmation(set()))
    response = FakeResponse([
        FakeToolBlock(name="read", block_id="tool-1"),
        FakeToolBlock(name="read", block_id="tool-2"),
    ], stop_reason="tool_use")
    terminal = ui.TerminalInterface(lambda _: None)
    monkeypatch.setattr(ui, "active_terminal", terminal)
    results = [{"content": '{"ok": true, "message": "full result is model-only"}'}]
    monkeypatch.setattr(agent, "execute_tool_blocks", lambda *args, **kwargs: results)

    assert agent.execute_tool_uses(context, response) is results
    assert [card.status for card in terminal.cards] == ["done", "failed"]
    assert "full result is model-only" not in terminal.transcript.render()


@pytest.mark.parametrize("error", [RuntimeError("failed execution"), KeyboardInterrupt()])
def test_tool_cards_finish_on_execution_failure_or_cancellation(monkeypatch, error) -> None:
    context = RunContext(messages=[], policy=empty_policy(), approval=ApprovalFlow.require_confirmation(set()))
    response = FakeResponse([FakeToolBlock(name="read", block_id="tool-1")], stop_reason="tool_use")
    terminal = ui.TerminalInterface(lambda _: None)
    monkeypatch.setattr(ui, "active_terminal", terminal)

    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(agent, "execute_tool_blocks", fail)
    with pytest.raises(type(error)):
        agent.execute_tool_uses(context, response)
    assert terminal.cards[0].status == "failed"


def test_record_tool_results_updates_context_without_forcing_compaction() -> None:
    context = RunContext(
        messages=[],
        policy=empty_policy(),
        approval=ApprovalFlow.require_confirmation(set()),
    )
    tool_results = [{"type": "tool_result", "tool_use_id": "tool-1", "content": "{}"}]

    with patch.object(context, "force_auto_compact") as mocked_compact:
        agent.record_tool_results(context, tool_results)

    assert context.messages == [
        {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": "tool-1", "content": "{}"}],
        },
    ]
    mocked_compact.assert_not_called()
