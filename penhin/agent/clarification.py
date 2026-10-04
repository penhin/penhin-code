"""Durable user questions; answers never change planning or permission state."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from typing import TYPE_CHECKING, Literal

from penhin.agent.planning_protocol import PlanningQuestion, valid_plan_input
from penhin.result import Result
from penhin.agent.questions import answer_question, prompt_question

if TYPE_CHECKING:
    from penhin.agent.context import RunContext


@dataclass
class ClarificationState:
    questions: list[PlanningQuestion] = field(default_factory=list)
    answers: list[dict[str, str]] = field(default_factory=list)
    awaiting: Literal['', 'question', 'answer'] = ''


def save_clarification(context: RunContext, state: ClarificationState) -> None:
    if context.session_manager is not None:
        context.session_manager.append_entry('clarification', state=asdict(state))
    context.clarification = state


def accept_reply(context: RunContext, reply: str) -> None:
    state = context.clarification
    reply = reply.strip()
    if not reply or not state.awaiting:
        return
    question = state.questions[0]
    answer = answer_question(question, reply, free_text=state.awaiting == 'answer')
    if answer is None:
        save_clarification(context, replace(state, awaiting='answer'))
        return
    remaining = state.questions[1:]
    save_clarification(context, replace(
        state, questions=remaining,
        answers=[*state.answers, {'question': question['question'], 'answer': answer}],
        awaiting='question' if remaining else '',
    ))


def collect_replies(context: RunContext) -> Result:
    try:
        while context.clarification.awaiting:
            state = context.clarification
            reply = prompt_question(state.questions[0], free_text=state.awaiting == 'answer')
            accept_reply(context, reply)
    except (EOFError, KeyboardInterrupt, ValueError):
        return Result.success('Questions paused awaiting user input.', data=asdict(context.clarification), awaiting_input=True)
    return Result.success('Clarification answers received. These are not plan or permission approval.', data=asdict(context.clarification))


def ask_user(payload: dict, context: RunContext | None) -> Result:
    if context is None:
        return Result.failure('No active session for questions.', code='missing_context')
    questions = payload['questions']
    if not questions or not valid_plan_input(questions, None):
        return Result.failure('Provide questions with three distinct suggested answers; the host adds free text.', code='invalid_tool_input')
    if context.clarification.awaiting or context.planning.awaiting:
        return Result.failure('Answer the pending questions first.', code='user_input_required')
    save_clarification(context, ClarificationState(questions=questions, awaiting='question'))
    return collect_replies(context)
