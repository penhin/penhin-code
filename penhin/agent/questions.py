"""Shared question interaction for planning and ordinary clarification."""
from __future__ import annotations

from penhin.agent.planning_protocol import PlanningQuestion


def answer_question(question: PlanningQuestion, reply: str, *, free_text: bool) -> str | None:
    """None selects free-text entry; numeric text inside that entry stays literal."""
    if not free_text:
        if reply == "4":
            return None
        if reply in {"1", "2", "3"}:
            return question["options"][int(reply) - 1]
    return reply


def prompt_question(question: PlanningQuestion, *, free_text: bool) -> str:
    from penhin.cli import ui

    if free_text:
        return ui.prompt_text("")
    options = tuple((str(i), label) for i, label in enumerate(question["options"], 1))
    return ui.prompt_plan_choice(question["question"], options + (("4", "其它"),))
