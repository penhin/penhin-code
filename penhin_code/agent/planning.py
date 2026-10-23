"""Persisted planning dialogue, independent of the tool permission policy."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
import json
from typing import TYPE_CHECKING, Literal, TypedDict

from penhin_code.result import Result

if TYPE_CHECKING:
    from penhin_code.agent.session import Session


class PlanningQuestion(TypedDict):
    question: str
    options: list[str]


def valid_plan_input(questions: object, content: object) -> bool:
    if questions is not None:
        if content is not None or not isinstance(questions, list) or not questions:
            return False
        for item in questions:
            if not isinstance(item, dict) or set(item) != {"question", "options"}:
                return False
            if not isinstance(item["question"], str) or not item["question"].strip():
                return False
            options = item["options"]
            if not isinstance(options, list) or len(options) != 3:
                return False
            if not all(isinstance(option, str) and option.strip() for option in options):
                return False
            if len({" ".join(option.casefold().split()) for option in options}) != 3:
                return False
    return content is None or isinstance(content, str) and bool(content.strip())


PROTOCOL = (
    'Planning mode was explicitly enabled by the user through the CLI. '
    'Use read(path=".") to discover workspace files, read(path=".", pattern="**/*.py") to filter filenames, '
    'or read(path="src", query="literal text") to search contents without shell commands. '
    'Directory listings are live views: follow next_offset with the same path/pattern. '
    'Search matches include paths and line numbers; narrow query or path when truncated. '
    'Then read individual files for stable snapshot evidence. '
    'For each non-tool response, output ONLY one JSON object '
    '(no Markdown fences or surrounding prose): '
    '{"questions":[{"question":"...","options":["...","...","..."]}]} '
    'to clarify requirements, OR {"content":"complete Markdown plan"} for final review. '
    'Each question needs exactly three distinct options; the host adds Other. '
    'You may ask multiple groups, or further questions after answers. '
    'The final plan must cover scope, approach, risks, cost, and verification. '
    'Answers and feedback never approve implementation. Only the host records final user approval. '
    'Never output approval or invoke a planning tool. After feedback, revise and submit a new final plan.'
)


def parse_response(blocks: list[dict]) -> tuple[list[PlanningQuestion] | None, str | None]:
    text = "".join(block.get("text", "") for block in blocks if block.get("type") == "text")
    payload = json.loads(text)
    if not isinstance(payload, dict) or set(payload) not in ({"questions"}, {"content"}):
        raise ValueError("Expected questions or content")
    questions, content = payload.get("questions"), payload.get("content")
    if not valid_plan_input(questions, content) or questions is None and content is None:
        raise ValueError("Invalid questions or content")
    return questions, content


def answer_question(question: PlanningQuestion, reply: str, *, free_text: bool) -> str | None:
    """None selects free-text entry; numeric text inside that entry stays literal."""
    if not free_text:
        if reply == "4":
            return None
        if reply in {"1", "2", "3"}:
            return question["options"][int(reply) - 1]
    return reply


@dataclass
class PlanningState:
    active: bool = False
    questions: list[PlanningQuestion] = field(default_factory=list)
    answers: list[dict[str, str]] = field(default_factory=list)
    content: str = ""
    feedback: list[str] = field(default_factory=list)
    approved: bool = False
    awaiting: Literal["", "question", "answer", "approval", "feedback"] = ""

    @classmethod
    def from_entry(cls, entry: dict) -> PlanningState:
        # Retired three-alternative checkpoints require a fresh final approval.
        return cls(**entry["state"]) if "state" in entry else cls(active=True)


def save_planning(context: Session, state: PlanningState) -> None:
    context.save_dialogue("planning", state)


def accept_reply(context: Session, reply: str) -> None:
    """Interpret input only in its persisted stage; free text never approves."""
    state = context.planning
    reply = reply.strip()
    if not reply:
        return
    if state.awaiting in {"question", "answer"}:
        question = state.questions[0]
        answer = answer_question(question, reply, free_text=state.awaiting == "answer")
        if answer is None:
            save_planning(context, replace(state, awaiting="answer"))
            return
        save_planning(context, replace(
            state, questions=state.questions[1:],
            answers=[*state.answers, {"question": question["question"], "answer": answer}],
            awaiting="question" if len(state.questions) > 1 else "",
        ))
    elif state.awaiting == "approval" and reply == "1":
        save_planning(context, replace(state, active=False, approved=True, awaiting=""))
    elif state.awaiting == "approval" and reply == "2":
        save_planning(context, replace(state, awaiting="feedback"))
    elif state.awaiting in {"approval", "feedback"}:
        save_planning(context, replace(state, feedback=[*state.feedback, reply], awaiting=""))


def planning_feedback(context: Session) -> Result:
    if context.planning.approved:
        return Result.success("User approved the final plan. Continue implementation under the existing permission policy.", data=asdict(context.planning))
    return Result.success("Use the answers and feedback to continue planning. Submit a complete plan for final approval.", data=asdict(context.planning))


def handle_planning_response(context: Session, blocks: list[dict]) -> Result:
    """Consume structured assistant output only after the user enters /plan."""
    if not context.planning.active:
        return Result.failure("Planning is not active.", code="planning_inactive")
    try:
        questions, content = parse_response(blocks)
    except (ValueError, TypeError):
        return Result.failure("Invalid planning response. Submit questions or content using the required JSON format.", code="invalid_planning_response")
    save_planning(context, replace(
        context.planning, questions=questions or [],
        content=content if content is not None else context.planning.content,
        awaiting="question" if questions else "approval",
    ))
    return Result.success("Planning paused awaiting user input.", awaiting_input=True)
