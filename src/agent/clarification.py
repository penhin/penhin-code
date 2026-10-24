"""Durable user questions; answers never change planning or permission state."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Literal

from penhin_code.agent.planning import PlanningQuestion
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
