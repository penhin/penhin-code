"""Pure context selection helpers and context compaction orchestration."""
from typing import Any

def is_human_user_message(message: dict[str, Any]) -> bool:
    if message.get("role") != "user":
        return False
    content = message.get("content")
    return not is_tool_result_content(content)


def is_tool_result_content(content: Any) -> bool:
    if not isinstance(content, list):
        return False
    return any(isinstance(block, dict) and block.get("type") == "tool_result" for block in content)


def message_summary(message: dict[str, Any], limit: int = 80) -> str:
    content = message.get("content")
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict):
                value = block.get("text") or block.get("content")
                if isinstance(value, str):
                    parts.append(value)
        text = " ".join(parts)
    else:
        text = str(content)

    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    return text[: limit - 3] + "..."


def conversation_turn_ranges(messages: list[dict[str, Any]]) -> list[tuple[int, int, int, str]]:
    starts = [
        index for index, message in enumerate(messages)
        if is_human_user_message(message)
    ]
    ranges = []
    for offset, start in enumerate(starts):
        end = starts[offset + 1] if offset + 1 < len(starts) else len(messages)
        ranges.append((offset + 1, start, end, message_summary(messages[start])))
    return ranges


def selected_turn_numbers(selectors: list[int | tuple[int, int]]) -> set[int]:
    selected = set()
    for selector in selectors:
        if isinstance(selector, int):
            selected.add(selector)
        else:
            start, end = selector
            low, high = sorted((start, end))
            selected.update(range(low, high + 1))
    return selected


def parse_snip_selectors(args: list[str]) -> list[int | tuple[int, int]]:
    selectors = []
    for arg in args:
        if "-" in arg:
            start_text, end_text = arg.split("-", 1)
            selectors.append((int(start_text), int(end_text)))
        else:
            selectors.append(int(arg))
    return selectors


def compact_session(session, runtime, *, force: bool = False, hint: str | None = None) -> bool:
    """Prepare against a stable view; publish only after the checkpoint is durable."""
    from penhin_code.agent.compaction import CompactionCommitter, CompactionError, CompactionPolicy, log_compact_decision, prepare_compaction

    if session.pending_tools or session.planning.awaiting or session.clarification.awaiting:
        if force:
            raise ValueError('Finish the pending interaction before compacting')
        return False
    decision = CompactionPolicy(runtime.context_window, runtime.compaction_reserve_tokens).evaluate(
        session.messages, force=force, reason='forced' if force else 'automatic')
    log_compact_decision(decision)
    if not decision.should_compact:
        return False
    try:
        prepared = prepare_compaction(session.messages, decision, hint=hint, runtime=runtime)
        CompactionCommitter.commit(session.messages, prepared, session.session_manager)
    except CompactionError:
        if force:
            raise
        return False
    session.revision += 1
    return True
