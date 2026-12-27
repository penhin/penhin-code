import json

from penhin import Context

from penhin_code.agent.context import RequestInputs, mark_message_snipped, messages_for_api, prepare_context


def test_worker_request_uses_only_the_supplied_assignment_and_selected_decisions():
    original = Context("", [{"role": "user", "content": "Export in our Format"}])
    inputs = RequestInputs(
        permissions="", assignment={"your_task": "Export"}, notes=("Keep headers",),
        topics={"Format": "Use ISO-8601", "Billing": "Private cost estimate"},
        selected_topics=("Format",),
    )
    projected, usage, _ = prepare_context(inputs, None, (), original, None)
    memory, assignment, request = projected.messages
    assert json.loads(memory["content"].splitlines()[1]) == {
        "pinned": ["Keep headers"], "topics": ["Format"], "decisions": {"Format": "Use ISO-8601"},
    }
    assert json.loads(assignment["content"].splitlines()[1]) == {"your_task": "Export"}
    assert "Stay within your assignment" in projected.system
    assert "Coordinator" not in projected.system
    assert original.messages == [request]
    assert usage["estimated_input_tokens"] > 0


def test_messages_for_api_filters_snipped_messages() -> None:
    snipped = {"role": "user", "content": "old"}
    mark_message_snipped(snipped)
    messages = [
        snipped,
        {"role": "user", "content": "current"},
    ]

    assert messages_for_api(messages) == [{"role": "user", "content": "current"}]
    assert snipped["content"] == "old"


def test_messages_for_api_is_stable_and_strips_internal_metadata() -> None:
    block = {
        "type": "tool_result",
        "tool_use_id": "tool-1",
        "content": "x" * 200,
        "_meta": {"id": "internal"},
    }
    messages = [
        {"role": "assistant", "content": [{"type": "tool_use", "id": "tool-1", "name": "read", "input": {"path": "."}}]},
        {"role": "user", "content": [block]},
    ]

    projected = messages_for_api(messages)

    assert block["_meta"] == {"id": "internal"}
    assert projected == messages_for_api(messages)
    assert projected[1]["content"][0] == {
        "type": "tool_result", "tool_use_id": "tool-1", "content": "x" * 200,
    }
