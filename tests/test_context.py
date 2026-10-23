import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from penhin_code.agent.session import Session
from penhin_code.tools.execution import ApprovalFlow, PermissionPolicy


def empty_policy() -> PermissionPolicy:
    return PermissionPolicy(allow=set(), deny=set())


def test_run_context_adds_messages() -> None:
    context = Session(
        messages=[],
        policy=empty_policy(),
        approval=ApprovalFlow.require_confirmation(set()),
    )

    context.add_user_message("hello")
    context.add_assistant_message([{"type": "text", "text": "done"}])
    context.add_tool_results([{"type": "tool_result", "tool_use_id": "tool-1", "content": "{}"}])

    assert context.messages == [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": [{"type": "text", "text": "done"}]},
        {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": "tool-1", "content": "{}"}],
        },
    ]


def test_run_context_stores_session_path() -> None:
    session_path = Path(".penhin/sessions/session_test.jsonl")
    context = Session(
        messages=[],
        policy=empty_policy(),
        approval=ApprovalFlow.require_confirmation(set()),
        session_path=session_path,
    )

    assert context.session_path == session_path
