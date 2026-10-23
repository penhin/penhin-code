"""One execution owner for a session, model client and governed tools."""
from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import asdict, dataclass
from enum import Enum
import logging
from typing import Any
from threading import RLock
from pathlib import Path
from penhin_code.tools.workspace import Workspace, using_workspace

from penhin_code.approval_rules import suggest_bash_prefix
from penhin_code.agent import clarification, planning
from penhin_code.agent.context import compact_session
from penhin_code.agent.session import Session
from penhin_code.tools.registry import DEFAULT_TOOL_CATALOG
from penhin_code.tools.execution import run_tool
from penhin_code.agent.projection import messages_for_api
from penhin_code.agent.prompts import build_main_system, ensure_project_instructions_message
from penhin_code.runtime.retry import CircuitBreakerOpen
from penhin_code.runtime.client import log_usage


logger = logging.getLogger("penhin_code.agent")
API_UNAVAILABLE_MESSAGE = "API is temporarily unavailable because the circuit breaker is open. Please try again later."


class TerminalReason(str, Enum):
    PLAN_SELECTION_REQUIRED = "plan_selection_required"
    USER_INPUT_REQUIRED = "user_input_required"
    END_TURN = "end_turn"
    CIRCUIT_OPEN = "circuit_open"
    NO_TOOL_RESULTS = "no_tool_results"
    ERROR = "error"


@dataclass(frozen=True)
class RunResult:
    terminal_reason: TerminalReason
    turn: int = 0
    last_stop_reason: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class InputRequest:
    id: str
    kind: str
    message: str
    options: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class ToolCall:
    index: int
    tool_name: str
    tool_input: dict[str, Any]
    tool_use_id: str


class AgentRunner:
    def __init__(self, session: Session, model, *, catalog=DEFAULT_TOOL_CATALOG,
                 plugins=None, on_event=None, workspace: Workspace | None = None) -> None:
        self.workspace = workspace or Workspace(Path.cwd().resolve())
        self.session, self.model = session, model
        self.plugins, self._catalog = plugins, catalog
        self.on_event = on_event or (lambda *_args, **_kwargs: None)
        self._lock = RLock()
        self._closed = False

    def catalog(self):
        return self.plugins.catalog() if self.plugins is not None else self._catalog

    @property
    def input_request(self) -> InputRequest | None:
        session = self.session
        state = session.clarification if session.clarification.awaiting else session.planning
        pending = session.pending_tools
        kind, message, options = '', '', ()
        if state.awaiting in {'question', 'answer'}:
            kind = 'question' if state.awaiting == 'question' else 'text'
            message = state.questions[0]['question'] if kind == 'question' else ''
            if kind == 'question':
                options = tuple((str(i), label) for i, label in enumerate(state.questions[0]['options'], 1)) + (('4', '其它'),)
        elif state.awaiting == 'approval':
            kind, message = 'plan_review', state.content
            options = (('1', '实施计划'), ('2', '计划有问题'))
        elif state.awaiting == 'feedback':
            kind = 'text'
        elif pending and pending.get('approval'):
            call = pending['calls'][pending['next']]
            kind, message = 'tool_approval', f"{call['tool_name']}\n" + json.dumps(call['tool_input'], ensure_ascii=False, indent=2)
            options = (('1', 'allow once'), ('2', 'allow this invocation for this session'))
            prefix = suggest_bash_prefix(str(call['tool_input'].get('command', ''))) if call['tool_name'] == 'bash' else None
            if prefix:
                options += (('3', f'allow command prefix this session: {prefix}'),)
            options += (('4', 'reject'),)
        if not kind:
            return None
        version = session.session_manager.leaf_id if session.session_manager else session.revision
        identity = session.session_path or id(session)
        digest = hashlib.sha256(repr((identity, version, kind, message, options)).encode()).hexdigest()[:24]
        return InputRequest(digest, kind, message, options)

    def run(self, query: str | None = None) -> RunResult:
        with self._lock, using_workspace(self.workspace):
            self._require_open()
            self._require_recoverable()
            if self.input_request is not None:
                return self._waiting()
            if self.session.pending_tools:
                results = self._execute_pending()
                if not results:
                    return self._waiting()
                self.session.add_tool_results(results)
            if query is not None:
                if self.session.planning.approved:
                    planning.save_planning(self.session, planning.PlanningState())
                self.session.add_user_message(query)
            return self._continue()

    def resume(self, request_id: str, reply: str) -> RunResult:
        with self._lock, using_workspace(self.workspace):
            self._require_open()
            self._require_recoverable()
            request = self.input_request
            if request is None or request.id != request_id:
                raise ValueError('Input request is stale or belongs to another session')
            approval = None
            if request.kind == 'tool_approval':
                pending = self.session.pending_tools
                call = pending['calls'][pending['next']]
                name, arguments = call['tool_name'], call['tool_input']
                approval = self.session.approval.copy()
                if reply in {'1', 'y'}:
                    approval.approve(name, arguments, self.catalog())
                elif reply in {'2', 'ys'}:
                    self.session.approval.approve(name, arguments, self.catalog())
                    approval = self.session.approval
                elif reply in {'3', 'yp'} and name == 'bash' and (prefix := suggest_bash_prefix(str(arguments.get('command', '')))):
                    self.session.approval.approve_rule(name, prefix)
                    approval = self.session.approval
                elif reply in {'4', 'n'}:
                    approval.reject(name, arguments, self.catalog())
                else:
                    raise ValueError('Choose one of the offered approval options')
            elif self.session.clarification.awaiting:
                clarification.accept_reply(self.session, reply)
                if not self.session.clarification.awaiting:
                    data = asdict(self.session.clarification)
                    pending = self.session.pending_tools
                    if not pending:
                        self.session.add_user_message('Clarification answers (not approval): ' + json.dumps(data, ensure_ascii=False))
            else:
                planning.accept_reply(self.session, reply)
                if not self.session.planning.awaiting:
                    result = planning.planning_feedback(self.session)
                    self.session.add_user_message(result.message + '\n' + json.dumps(result.data, ensure_ascii=False))
            if self.session.clarification.awaiting or self.session.planning.awaiting:
                return self._waiting()
            if self.session.pending_tools:
                results = self._execute_pending(approval)
                if not results:
                    return self._waiting()
                self.session.add_tool_results(results)
            return self._continue()

    def _continue(self) -> RunResult:
        if self.model is None:
            from penhin_code.auth.models import AuthenticationRequired
            raise AuthenticationRequired("No authenticated model is available. Use /login first.")
        turn, stop_reason = 0, None
        while True:
            if self.input_request is not None:
                return self._waiting(turn, stop_reason)
            compact_session(self.session, self.model)
            try:
                response = self._call_model()
            except CircuitBreakerOpen as error:
                logger.warning("[circuit] %s (%s)", API_UNAVAILABLE_MESSAGE, error)
                self.session.add_assistant_message([{"type": "text", "text": API_UNAVAILABLE_MESSAGE}])
                return RunResult(TerminalReason.CIRCUIT_OPEN, turn, stop_reason, str(error))
            self.session.add_assistant_message(response.content, response.usage)
            log_usage("main", response)
            turn += 1
            stop_reason = response.stop_reason
            if stop_reason != "tool_use":
                if self.session.planning.active:
                    result = planning.handle_planning_response(self.session, response.content)
                    if not result.ok:
                        return RunResult(TerminalReason.ERROR, turn, stop_reason, result.error or result.message)
                    continue
                return RunResult(TerminalReason.END_TURN, turn, stop_reason)
            calls = [asdict(ToolCall(index, block["name"], block.get("input", {}), block["id"]))
                     for index, block in enumerate(response.content) if block.get("type") == "tool_use"]
            if not calls:
                return RunResult(TerminalReason.NO_TOOL_RESULTS, turn, stop_reason)
            self.session.save_pending_tools({'calls': calls, 'next': 0, 'results': [], 'approval': False})
            results = self._execute_pending()
            if not results:
                return self._waiting(turn, stop_reason)
            self.session.add_tool_results(results)

    def _call_model(self):
        ensure_project_instructions_message(self.session.messages)
        streamed = False

        def on_text(text: str) -> None:
            nonlocal streamed
            if self.session.planning.active:
                return
            if not streamed:
                self.on_event('assistant_started')
                streamed = True
            self.on_event('text_delta', text=text)

        response = None
        try:
            catalog = self.catalog()
            response = self.model.call_with_retry(
                system=build_main_system(catalog, self.session.planning),
                messages=messages_for_api(self.session.messages), tools=catalog.schemas(),
                max_tokens=self.model.max_tokens, stream_callback=on_text)
            return response
        finally:
            if streamed:
                usage = getattr(response, 'usage', None)
                total = (getattr(usage, 'input_tokens', 0) or 0) + (getattr(usage, 'output_tokens', 0) or 0)
                self.on_event('assistant_finished', tokens=total or None)

    def _execute_pending(self, approval=None):
        pending = copy.deepcopy(self.session.pending_tools)
        self._require_recoverable()
        if pending['next'] and not self.session.clarification.awaiting:
            previous = pending['calls'][pending['next'] - 1]
            if previous['tool_name'] == 'ask_user':
                block = pending['results'][-1]
                result = json.loads(block['content'])
                if result.get('meta', {}).get('awaiting_input'):
                    result['message'] = 'Clarification answers received. These are not plan or permission approval.'
                    result['data'] = asdict(self.session.clarification)
                    result['meta'].pop('awaiting_input')
                    block['content'] = json.dumps(result, ensure_ascii=False)
        while pending['next'] < len(pending['calls']):
            call = ToolCall(**pending['calls'][pending['next']])
            pending['executing'] = call.tool_use_id
            self.session.save_pending_tools(pending)
            self.on_event('tool_started', call=call)
            try:
                run = run_tool(call.tool_name, call.tool_input, self.session.policy,
                    approval or self.session.approval, self.session, self.catalog())
                approval = None
                if run.approval_required and self.session.policy.mode == 'auto-review' and call.tool_name == 'bash':
                    from penhin_code.tools.auto_review import ALLOW, review_bash
                    decision = review_bash(call.tool_input.get('command'), self.model)
                    logger.info('[auto-review] decision=%s evidence=%s', decision.decision, decision.evidence)
                    if decision.decision == ALLOW:
                        approved = self.session.approval.copy()
                        approved.approve(call.tool_name, call.tool_input, self.catalog())
                        run = run_tool(call.tool_name, call.tool_input, self.session.policy, approved, self.session, self.catalog())
                pending.pop('executing', None)
                if run.approval_required:
                    pending['approval'] = True
                    self.session.save_pending_tools(pending)
                    self.on_event('tool_waiting', call=call)
                    return []
                pending['approval'] = False
                pending['results'].append({'type': 'tool_result', 'tool_name': call.tool_name,
                                          'tool_use_id': call.tool_use_id, 'content': run.result.to_json()})
                pending['next'] += 1
                self.session.save_pending_tools(pending)
                self.on_event('tool_finished', call=call, ok=run.result.ok)
                if self.session.clarification.awaiting:
                    return []
            except BaseException:
                self.on_event('tool_finished', call=call, ok=False)
                raise
        for block in reversed(pending['results']):
            if len(block['content']) >= 2048:
                block['cache_control'] = {'type': 'ephemeral'}
                break
        return pending['results']

    def _waiting(self, turn: int = 0, stop_reason: str | None = None) -> RunResult:
        reason = TerminalReason.PLAN_SELECTION_REQUIRED if self.session.planning.awaiting else TerminalReason.USER_INPUT_REQUIRED
        return RunResult(reason, turn, stop_reason)

    def compact(self, hint: str | None = None) -> None:
        with self._lock, using_workspace(self.workspace):
            self._require_open()
            if self.input_request is not None:
                raise ValueError('Answer the pending request before compacting')
            compact_session(self.session, self.model, force=True, hint=hint)

    def control(self, action):
        """Serialize host controls with model turns; callers never take the lock themselves."""
        with self._lock, using_workspace(self.workspace):
            self._require_open()
            return action()

    def _require_recoverable(self) -> None:
        pending = self.session.pending_tools
        if pending and pending.get('executing') is not None:
            raise RuntimeError('A tool was interrupted before its result was saved. Inspect its effects and branch to a safe checkpoint before continuing.')

    def _require_open(self) -> None:
        if self._closed:
            raise RuntimeError('Agent runner is closed')

    def close(self) -> None:
        with self._lock, using_workspace(self.workspace):
            if not self._closed and self.plugins is not None:
                self.plugins.close()
            self._closed = True
