"""A review can become feedback without exposing the user's ordinary draft."""

import json
from threading import Event

import pytest

from penhin_code.cli import ui
from tests.helpers import Provider, text
from tests.terminal import run_project, screen_lines, until


@pytest.mark.parametrize(
    "keys,feedback",
    [
        ("保留旧列名", "保留旧列名"),
        ("1. 保留旧列名", "1. 保留旧列名"),
        ("123", "123"),
        ("2\x1b[A修订", "修订"),
        ("1", None),
        ("Keep APIx\x7f", "Keep API"),
        ("\x1b[200~1. 保留旧列名\r\n2. 检查兼容性\x1b[201~", "1. 保留旧列名\n2. 检查兼容性"),
        ("\x1b[200~1\x1b[201~", "1"),
        ("plan.implement", "plan.implement"),
        ("2\r", "1"),
        ("", None),
        ("\x1b[B\x1b[A", None),
    ],
)
def test_review_feedback_is_literal_and_only_selected_implementation_approves(
    tmp_path, monkeypatch, keys, feedback,
):
    release = Event()

    def plan(_):
        assert release.wait(5)
        return text('{"content":"Rename ID"}')

    primary = Provider(plan, text('{"content":"Revised plan"}' if feedback else "Implemented"))

    async def scenario(terminal, pipe):
        pipe.send_text("/plan\rInspect\r")
        try:
            await until(lambda: primary.requests)
            pipe.send_text("draft\x1b[D")
            await until(lambda: terminal.composer.buffer.cursor_position == 4)
            draft = terminal.composer.buffer.document
        finally:
            release.set()
        await until(lambda: terminal._selection is not None)
        assert terminal._selection.title == "Rename ID"
        pipe.send_text(keys)
        if keys == "2\r":
            await until(lambda: terminal._input_request is not None)
            pipe.send_text("1")
        if feedback:
            await until(lambda: terminal.composer.text == feedback)
            await until(lambda: all(line in "\n".join(screen_lines(terminal)) for line in feedback.splitlines()))
            assert terminal.composer.buffer.complete_state is None
        pipe.send_text("\r")
        await until(lambda: len(primary.requests) == 2)
        request = primary.requests[-1]
        data = json.loads(request.messages[-1]["content"].split("\n", 1)[1])
        assert data["feedback"] == ([feedback] if feedback else [])
        assert data["approved"] is (feedback is None)
        tools = {tool["name"] for tool in request.tools}
        if feedback:
            assert tools == {"read", "ask_user"}
            await until(lambda: terminal._selection is not None and terminal._selection.title == "Revised plan")
            pipe.send_text("\x1b")
        else:
            assert {"edit", "write", "bash"} <= tools
        await until(lambda: terminal.composer.buffer.document == draft)
        assert len(primary.requests) == 2

    run_project(tmp_path, monkeypatch, primary, Provider(), scenario, mode="solo")


def test_cancelled_or_erased_feedback_cannot_approve_the_plan(tmp_path, monkeypatch):
    primary = Provider(text('{"content":"First plan"}'))

    async def scenario(terminal, pipe):
        pipe.send_text("/plan\rInspect\r")
        await until(lambda: terminal._selection is not None)
        pipe.send_text("x\x7f\r")
        await until(lambda: terminal._input_request is not None and not terminal.composer.text)
        pipe.send_text("change this\x1b")
        await until(lambda: terminal._input_request is None)
        assert not terminal.composer.text
        assert len(primary.requests) == 1
        assert ui.status_context.input_request.kind == "plan_review"
        assert not ui.status_context.planning.approved

    run_project(tmp_path, monkeypatch, primary, Provider(), scenario, mode="solo")


def test_line_prompt_also_distinguishes_a_pasted_number_from_a_menu_key(monkeypatch):
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    from penhin_code.interaction import PlanFeedback

    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setattr(ui, "prompt_session", None)
    options = (("plan.implement", "Implement plan"), ("plan.revise", "Revise plan"))
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        pipe.send_text("\x1b[200~1\x1b[201~\r")
        assert ui.prompt_plan_choice("Review", options) == PlanFeedback("1")
        pipe.send_text("1\r")
        assert ui.prompt_plan_choice("Review", options) == "plan.implement"
