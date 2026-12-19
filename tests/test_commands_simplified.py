"""Retired commands have no dispatch aliases; useful session controls stay."""

import asyncio

import pytest
from penhin import Plugin
from prompt_toolkit.document import Document

from penhin_code.cli import ui
from penhin_code.cli.commands import CommandRouter, LocalCommandCompleter
from tests.test_cli_plugin_lifecycle import run_terminal, until


RETIRED = {"/force-snip", "/thinking", "/context", "/recover", "/continue", "/output", "/cancel", "/changes", "/report", "/threads"}
RETAINED = {
    "/help", "/login", "/logout", "/model", "/permission", "/status", "/plan",
    "/compact", "/tree", "/fork", "/rename", "/language", "/module", "/mode", "/memory",
}


@pytest.mark.parametrize("language", ["en", "zh"])
def test_retired_commands_leave_help_completion_and_dispatch(language, monkeypatch):
    monkeypatch.setattr("penhin_code.cli.ui.get_language", lambda: language)
    router = CommandRouter()
    monkeypatch.setattr(router, "skill_descriptions", lambda *_: {})
    lines, errors = [], []
    monkeypatch.setattr(ui, "print_info", lines.append)
    monkeypatch.setattr(ui, "print_error", errors.append)
    assert set(router.command_names) == RETAINED
    router.dispatch("/help")
    assert {line.split()[0] for line in lines} == RETAINED
    completions = LocalCommandCompleter(router).get_completions(Document("/"), None)
    assert {item.text for item in completions} == RETAINED
    for name in RETIRED:
        router.dispatch(name)
        assert errors[-1] == ("未知命令：" if language == "zh" else "Unknown command: ") + name


def test_unsent_prompt_restores_beside_new_input_and_does_not_replace_dialogs(tmp_path, monkeypatch):
    async def scenario(terminal, pipe):
        terminal.app.ttimeoutlen = 0.01
        terminal.composer.text = "newer draft"
        assert await asyncio.to_thread(ui.restore_prompt, "之前的需求")
        assert terminal.composer.text == "之前的需求\n\nnewer draft"

        def select():
            try:
                return ui.prompt_select("Choose", (("a", "A"), ("b", "B")))
            except KeyboardInterrupt:
                return None

        selection = asyncio.create_task(asyncio.to_thread(select))
        await until(lambda: terminal._selection is not None)
        terminal.composer.text = "filter"
        assert not await asyncio.to_thread(ui.restore_prompt, "do not insert")
        assert terminal.composer.text == "filter"
        pipe.send_text("\x1b")
        assert await selection is None
        await until(lambda: terminal._selection is None)
        terminal._quiet_input = True
        terminal.composer.text = "secret"
        assert not await asyncio.to_thread(ui.restore_prompt, "do not insert")
        assert terminal.composer.text == "secret"
        terminal._quiet_input = False

    run_terminal(tmp_path, monkeypatch, Plugin("fixture", "1"), scenario)
    assert not ui.restore_prompt("closed terminal")


def test_pause_and_reconciliation_prompts_preserve_an_existing_draft(tmp_path, monkeypatch):
    from penhin_code.cli.main import _continue_task

    async def scenario(terminal, pipe):
        terminal.app.ttimeoutlen = 0.01
        terminal.composer.buffer.document = Document("草稿 typed during the previous task", 3)
        draft = terminal.composer.buffer.document

        def pause():
            try:
                return _continue_task()
            except KeyboardInterrupt:
                return None

        for key in ("\r", "\x1b"):
            choice = asyncio.create_task(asyncio.to_thread(pause))
            await until(lambda: terminal._selection is not None)
            assert terminal._selection.inline
            pipe.send_text(key)
            assert await choice in (False, None)
            assert terminal.composer.buffer.document == draft

        answer = asyncio.create_task(asyncio.to_thread(ui.prompt_text, "Describe the outcome"))
        await until(lambda: terminal._input_request is not None)
        assert terminal.composer.text == ""
        pipe.send_text("Observed one write\r")
        assert await answer == "Observed one write"
        assert terminal.composer.buffer.document == draft

        assert await asyncio.to_thread(ui.restore_prompt, "An earlier queued request")
        draft = terminal.composer.buffer.document
        choice = asyncio.create_task(asyncio.to_thread(pause))
        await until(lambda: terminal._selection is not None)
        pipe.send_text("\r")
        assert await choice is False
        assert terminal.composer.buffer.document == draft
        assert draft.text == "An earlier queued request\n\n草稿 typed during the previous task"

    run_terminal(tmp_path, monkeypatch, Plugin("fixture", "1"), scenario)
