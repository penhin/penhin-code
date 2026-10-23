"""Durable user questions; answers never change planning or permission state."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from typing import TYPE_CHECKING, Literal

from penhin_code.agent.planning import PlanningQuestion, valid_plan_input
from penhin_code.result import Result
from penhin_code.agent.planning import answer_question

if TYPE_CHECKING:
    from penhin_code.agent.session import Session


@dataclass
class ClarificationState:
    questions: list[PlanningQuestion] = field(default_factory=list)
    answers: list[dict[str, str]] = field(default_factory=list)
    awaiting: Literal['', 'question', 'answer'] = ''


def save_clarification(context: Session, state: ClarificationState) -> None:
    context.save_dialogue('clarification', state)


def accept_reply(context: Session, reply: str) -> None:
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


def ask_user(payload: dict, context: Session | None) -> Result:
    if context is None:
        return Result.failure('No active session for questions.', code='missing_context')
    questions = payload['questions']
    if not questions or not valid_plan_input(questions, None):
        return Result.failure('Provide questions with three distinct suggested answers; the host adds free text.', code='invalid_tool_input')
    if context.clarification.awaiting or context.planning.awaiting:
        return Result.failure('Answer the pending questions first.', code='user_input_required')
    save_clarification(context, ClarificationState(questions=questions, awaiting='question'))
    return Result.success('Questions paused awaiting user input.', data=asdict(context.clarification), awaiting_input=True)
