"""Session-owned state. Durable writes precede publication to the live view."""
from __future__ import annotations

import copy
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from penhin_code.agent.planning import PlanningState
from penhin_code.agent.clarification import ClarificationState, ask_user
from penhin_code.agent.context import conversation_turn_ranges, selected_turn_numbers
from penhin_code.agent.projection import mark_message_snipped
from penhin_code.result import Result
from penhin_code.tools.execution.approval import ApprovalFlow, PermissionPolicy
from penhin_code.tools.catalog import ToolCategory, ToolSpec

if TYPE_CHECKING:
    from .session_manager import SessionManager


@dataclass
class Session:
    messages: list[dict[str, Any]]
    policy: PermissionPolicy
    approval: ApprovalFlow
    session_path: Path | None = None
    session_manager: SessionManager | None = None
    planning: PlanningState = field(default_factory=PlanningState)
    clarification: ClarificationState = field(default_factory=ClarificationState)
    pending_tools: dict[str, Any] | None = None
    revision: int = 0

    def __post_init__(self) -> None:
        if self.session_manager is not None:
            self.session_path = self.session_manager.path
            self.restore_planning()

    def restore_planning(self) -> None:
        self.planning = PlanningState()
        self.clarification = ClarificationState()
        self.pending_tools = None
        if self.session_manager is not None:
            for entry in self.session_manager.branch_entries():
                if entry['type'] == 'planning':
                    self.planning = PlanningState.from_entry(entry)
                elif entry['type'] == 'clarification':
                    self.clarification = ClarificationState(**entry['state'])
                elif entry.get('completed_tool_batch'):
                    self.pending_tools = None
                elif entry['type'] == 'pending_tools':
                    self.pending_tools = entry['state']
        self.revision += 1

    def save_dialogue(self, kind: str, state: PlanningState | ClarificationState) -> None:
        if kind not in {'planning', 'clarification'}:
            raise ValueError(f'Unknown dialogue: {kind}')
        if self.session_manager is not None:
            self.session_manager.append_entry(kind, state=asdict(state))
        setattr(self, kind, state)
        self.revision += 1

    def save_pending_tools(self, state: dict[str, Any] | None) -> None:
        state = copy.deepcopy(state)
        if self.session_manager is not None:
            self.session_manager.append_entry('pending_tools', state=state)
        self.pending_tools = state
        self.revision += 1

    def append_message(self, message: dict[str, Any]) -> None:
        message = copy.deepcopy(message)
        if self.session_manager is not None:
            self.session_manager.append_message(message)
        self.messages.append(message)
        self.revision += 1

    def add_user_message(self, content: Any) -> None:
        self.append_message({'role': 'user', 'content': content})

    def add_assistant_message(self, content: Any, usage: Any = None) -> None:
        message = {'role': 'assistant', 'content': content}
        context_tokens = getattr(usage, 'context_tokens', None)
        if isinstance(context_tokens, int) and context_tokens > 0:
            message['_meta'] = {'usage': {name: getattr(usage, name, None) for name in (
                'input_tokens', 'output_tokens', 'cache_read_input_tokens',
                'cache_creation_input_tokens', 'reasoning_tokens', 'context_tokens',
            )}}
        self.append_message(message)

    def add_tool_results(self, results: list[dict[str, Any]]) -> None:
        message = {'role': 'user', 'content': copy.deepcopy(results)}
        if self.session_manager is not None:
            self.session_manager.append_entry('message', message=message, completed_tool_batch=True)
        self.messages.append(message)
        self.pending_tools = None
        self.revision += 1

    def check_tool_access(self, name: str, spec: ToolSpec | None) -> Result | None:
        if self.clarification.awaiting:
            return Result.failure('Answer pending questions before further tools.', code='user_input_required')
        if self.planning.active and spec is not None and spec.category != ToolCategory.readonly and name != 'ask_user':
            return Result.failure('Implementation waits for final plan approval.', code='plan_selection_required')
        return None

    def ask_user(self, questions: list[dict]) -> Result:
        return ask_user({'questions': questions}, self)

    def branch(self, entry_id: str) -> None:
        if self.session_manager is None:
            raise ValueError('No persistent session')
        messages = self.session_manager.branch(entry_id)
        self.messages[:] = messages
        self.restore_planning()

    def use_session(self, manager: SessionManager) -> None:
        messages = manager.build_context()
        self.session_manager, self.session_path = manager, manager.path
        self.messages[:] = messages
        self.restore_planning()

    def force_snip_turns(self, selectors: list[int | tuple[int, int]]) -> int:
        messages = copy.deepcopy(self.messages)
        selected = selected_turn_numbers(selectors)
        count = 0
        for number, start, end, _summary in conversation_turn_ranges(messages):
            if number in selected:
                for message in messages[start:end]:
                    mark_message_snipped(message, reason='force_snip')
                    count += 1
        if count:
            if self.session_manager is not None:
                self.session_manager.sync_messages(messages)
            self.messages[:] = messages
            self.revision += 1
        return count
