"""Only explicit menu choices may authorize a tool."""

import asyncio
import json
from threading import Event

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from penhin_code.cli import ui
from penhin_code.interaction import ApprovalFeedback
from tests.helpers import Provider, call, text
from tests.terminal import run_project, until


@pytest.mark.parametrize("keys, reason", [
    ("先别写，只给示例", "先别写，只给示例"),
    ("1. 仅展示", "1. 仅展示"),
    ("permission.allow_once", "permission.allow_once"),
    ("\x1b[200~1\x1b[201~", "1"),
    ("\x1b[200~别写\r\n只给示例\x1b[201~", "别写\n只给示例"),
    ("\x1b[B\x1b[B", None),
    ("", None),
])
def test_approval_preserves_draft_and_treats_prose_as_rejection(tmp_path, monkeypatch, keys, reason):
    release = Event()
    path = tmp_path / "example.txt"
    path.write_text("before")

    def propose(_):
        assert release.wait(5)
        return call("edit", {"path": path.name, "old": "before", "new": "after"})

    primary = Provider(propose, text())

    async def scenario(terminal, pipe):
        pipe.send_text("Update the example\r")
        try:
            await until(lambda: primary.requests)
            pipe.send_text("draft\x1b[D")
            await until(lambda: terminal.composer.buffer.cursor_position == 4)
            draft = terminal.composer.buffer.document
        finally:
            release.set()
        await until(lambda: terminal._selection is not None)
        approval = terminal._selection
        assert approval.card.kind == "approval"
        pipe.send_text(keys + "\r")
        await until(lambda: len(primary.requests) == 2)
        await until(lambda: terminal.composer.buffer.document == draft)
        result = json.loads(primary.requests[1].messages[-1]["content"][0]["content"])
        assert path.read_text() == ("before" if keys else "after")
        assert result["error"] == ("permission_denied" if keys else None)
        if reason:
            assert result["value"]["user_feedback"] == reason
            assert "declined" in result["value"]["message"]
            assert approval.card.status == "Rejected"

    run_project(tmp_path, monkeypatch, primary, Provider(), scenario, mode="solo")


def test_erasing_or_cancelling_an_approval_reason_keeps_request_pending(tmp_path, monkeypatch):
    primary = Provider(call("write", {"path": "new", "content": "text"}))

    async def scenario(terminal, pipe):
        pipe.send_text("Create a file\r")
        await until(lambda: terminal._selection is not None)
        pipe.send_text("x\x7f\r")
        await until(lambda: terminal._input_request is not None and not terminal.composer.text)
        pipe.send_text("pause\x1b")
        await until(lambda: terminal._input_request is None)
        assert ui.status_context.input_request.kind == "tool_approval"
        assert not (tmp_path / "new").exists()
        assert len(primary.requests) == 1

    run_project(tmp_path, monkeypatch, primary, Provider(), scenario, mode="solo")


OPTIONS = (("permission.allow_once", "Allow"), ("permission.reject", "Reject"))


def test_closing_while_editing_a_reason_cancels_the_request():
    async def exercise(pipe):
        terminal = ui.TerminalInterface(lambda _: pytest.fail("unexpected submit"))
        app = asyncio.create_task(terminal.app.run_async(set_exception_handler=False))
        try:
            await until(lambda: terminal.app.is_running)

            def wait_for_reply():
                with pytest.raises(KeyboardInterrupt):
                    terminal.request_select("Approve?", OPTIONS, inline_kind="approval")

            worker = asyncio.create_task(asyncio.to_thread(wait_for_reply))
            await until(lambda: terminal._selection is not None)
            pipe.send_text("pause")
            await until(lambda: terminal.composer.text == "pause")
            terminal.close()
            await asyncio.wait_for(worker, 5)
        finally:
            terminal.app.exit()
            await asyncio.wait_for(app, 5)

    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        asyncio.run(exercise(pipe))


def test_line_approval_distinguishes_paste_from_a_menu_key(monkeypatch):
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setattr(ui, "prompt_session", None)
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        history = ui.get_prompt_session().default_buffer.history
        history.append_string("1")
        pipe.send_text("\x1b[200~1\x1b[201~\r")
        assert ui.prompt_numbered_choice("Approve?", OPTIONS) == ApprovalFeedback("1")
        pipe.send_text("\x1b[A\r2\r")
        assert ui.prompt_numbered_choice("Approve?", OPTIONS) == "permission.reject"
        pipe.send_text(" 1\r")
        assert ui.prompt_numbered_choice("Approve?", OPTIONS) == ApprovalFeedback("1")
        assert ui.get_prompt_session().default_buffer.history is history
        assert history.get_strings() == ["1"]
        pipe.send_text("1\r")
        assert ui.prompt_numbered_choice("Approve?", OPTIONS) == "permission.allow_once"
