"""Exercise the actual composer, local confirmation and return to the draft."""

import json
import os

import pytest
from prompt_toolkit.document import Document

from penhin_code.cli import local_shell, ui
from tests.helpers import Provider
from tests.terminal import run_project, until


def offline_terminal(tmp_path, monkeypatch, scenario, *, mode="solo"):
    provider = Provider()
    terminal = run_project(tmp_path, monkeypatch, provider, provider, scenario, mode=mode)
    assert not provider.requests
    assert not terminal.composer.buffer.history.get_strings()
    return terminal


async def confirm(terminal, pipe, keys):
    pipe.send_text(keys)
    await until(lambda: terminal._selection is not None)
    selection = terminal._selection
    assert selection.options[selection.selected][0] == "cancel"
    pipe.send_text("\x1b[B\r")
    await until(lambda: terminal._selection is not selection)


def test_tab_arriving_with_the_path_completes_without_running_a_command(tmp_path, monkeypatch):
    (tmp_path / "two words.txt").touch()

    async def scenario(terminal, pipe):
        pipe.send_text("! cat ./tw\t")
        await until(lambda: "./two words.txt" in terminal.composer.text)
        assert terminal._selection is None and terminal._shell_cancel is None
        command = terminal.composer.text
        pipe.send_text("\r")
        await until(lambda: terminal._selection is not None)
        assert "two words.txt" in terminal._selection.details
        pipe.send_text("\r")
        await until(lambda: terminal._selection is None)
        assert terminal.composer.text == command

    offline_terminal(tmp_path, monkeypatch, scenario)


@pytest.mark.parametrize("back", ["\x1b", "\r"])
def test_bang_output_is_temporary_and_never_enters_transcript_or_history(tmp_path, monkeypatch, back):
    async def scenario(terminal, pipe):
        cards = list(terminal.cards)
        pipe.send_text("! echo cancelled > marker\r")
        await until(lambda: terminal._selection is not None)
        assert "echo cancelled > marker" in terminal._selection.details
        pipe.send_text("\r")
        await until(lambda: terminal._selection is None)
        assert terminal.composer.text == "! echo cancelled > marker"
        assert not (tmp_path / "marker").exists()
        terminal.composer.buffer.reset()
        await confirm(terminal, pipe, "! echo local-output\r")
        await until(lambda: terminal._selection is not None)
        assert "local-output" in terminal._selection.details
        assert "Exit code 0" in terminal._selection.details
        assert terminal.cards == cards
        pipe.send_text(back)
        await until(lambda: terminal._selection is None)
        assert not terminal.composer.text
        assert terminal.cards == cards

    terminal = offline_terminal(tmp_path, monkeypatch, scenario)
    assert "local-output" not in terminal.transcript.render()


def test_dollar_command_only_inserts_editable_evidence(tmp_path, monkeypatch):
    async def scenario(terminal, pipe):
        await confirm(terminal, pipe, "$ echo observed\r")
        await until(lambda: "observed" in terminal.composer.text and terminal._shell_cancel is None)
        label, quoted = terminal.composer.text.splitlines()
        assert "untrusted" in label
        evidence = json.loads(quoted)
        assert evidence["command"] == "echo observed"
        assert evidence["stdout"].strip() == "observed" and evidence["returncode"] == 0
        assert "observed" not in terminal.transcript.render()
        pipe.send_text(" explain")
        await until(lambda: terminal.composer.text.endswith(" explain"))

    offline_terminal(tmp_path, monkeypatch, scenario)


def test_alt_dollar_requires_trust_and_returns_to_the_same_cursor(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(local_shell, "_local_tty", lambda: True)
    monkeypatch.setattr(local_shell, "interactive_shell", lambda workspace: calls.append(workspace.root) or 0)

    async def scenario(terminal, pipe):
        draft = Document("keep this draft", 4)
        terminal.composer.buffer.document = draft
        pipe.send_text("\x1b$")
        await until(lambda: terminal._selection is not None)
        assert not calls and "Trust" in terminal._selection.options[1][1]
        pipe.send_text("\x1b")
        await until(lambda: terminal._selection is None)
        assert not calls and terminal.composer.document == draft
        await confirm(terminal, pipe, "\x1b$")
        await until(lambda: calls and terminal._shell_cancel is None)
        assert calls == [tmp_path.resolve()] and terminal.composer.document == draft

    offline_terminal(tmp_path, monkeypatch, scenario)


def test_escape_stops_the_running_command_and_unlocks_the_composer(tmp_path, monkeypatch):
    (tmp_path / "slow.py").write_text(
        "import pathlib, time\npathlib.Path('running').touch()\ntime.sleep(10)\n"
    )
    python = "python" if os.name == "nt" else "python3"

    async def scenario(terminal, pipe):
        await confirm(terminal, pipe, f"$ {python} slow.py\r")
        await until(lambda: (tmp_path / "running").exists())
        token = terminal._shell_cancel
        assert token is not None
        pipe.send_text("\x1b")
        await until(lambda: terminal._shell_cancel is None)
        assert token.cancelled and terminal._selection is None
        pipe.send_text("new draft")
        await until(lambda: terminal.composer.text == "new draft")

    offline_terminal(tmp_path, monkeypatch, scenario)


def test_reserving_a_private_input_while_confirming_prevents_execution(tmp_path, monkeypatch):
    async def scenario(terminal, pipe):
        command = "! echo disallowed > marker"
        pipe.send_text(command + "\r")
        await until(lambda: terminal._selection is not None)
        ui.status_context.memory_state.restrict("private.txt")
        pipe.send_text("\x1b[B\r")
        await until(lambda: "Shell unavailable" in terminal.transcript.render())
        assert terminal._selection is None and terminal._shell_cancel is None
        assert terminal.composer.text == command
        assert not (tmp_path / "marker").exists()

    offline_terminal(tmp_path, monkeypatch, scenario, mode="coordinator")


@pytest.mark.parametrize("prefix", ["!", "$"])
def test_a_recalled_prompt_edited_into_a_local_command_requires_confirmation(tmp_path, monkeypatch, prefix):
    async def scenario(terminal, pipe):
        terminal.restore_prompt([ui.PendingPrompt("echo private", follow_up=True)])
        pipe.send_text("\x01" + prefix + " \r")
        await until(lambda: terminal._selection is not None)
        assert "echo private" in terminal._selection.details
        pipe.send_text("\x1b")
        await until(lambda: terminal._selection is None)
        assert terminal.composer.text == prefix + " echo private"

    offline_terminal(tmp_path, monkeypatch, scenario)


def test_a_local_command_in_a_group_never_leaks_other_prompts_or_the_command(tmp_path, monkeypatch):
    async def scenario(terminal, pipe):
        terminal.restore_prompt([ui.PendingPrompt("start"), ui.PendingPrompt("! echo private")])
        pipe.send_text("\r")
        await until(lambda: "Nothing sent" in terminal.transcript.render())
        assert "private" not in terminal.transcript.render()
        assert terminal.composer.text == "start\n\n! echo private"

    offline_terminal(tmp_path, monkeypatch, scenario)


def test_history_navigation_during_local_command_cannot_change_evidence(tmp_path, monkeypatch):
    import asyncio
    from threading import Event

    from tests.helpers import text

    release, running = Event(), Event()

    def run(*args):
        running.set()
        assert release.wait(8)
        return local_shell.LocalResult("ok", "Evidence")

    monkeypatch.setattr(local_shell, "run_local_command", run)
    primary = Provider(text("Reviewed"))

    async def scenario(terminal, pipe):
        pipe.send_text("Earlier\r")
        await until(lambda: "Reviewed" in terminal.transcript.render() and not ui.status_context.steering_active)
        try:
            await confirm(terminal, pipe, "$ echo test\r")
            await until(running.is_set)
            pipe.send_text("\x1b[A\x10")
            await asyncio.sleep(0.05)
        finally:
            release.set()
        await until(lambda: terminal._shell_cancel is None)
        assert terminal.composer.text == "Evidence"
        assert len(primary.requests) == 1

    run_project(tmp_path, monkeypatch, primary, Provider(), scenario, mode="solo")
