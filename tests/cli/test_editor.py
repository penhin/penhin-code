"""Keyboard interactions should leave the user's draft and intent intact."""

from threading import Event
from types import SimpleNamespace

import pytest
from penhin import Plugin
from prompt_toolkit.document import Document

from penhin_code import config
from penhin_code.cli import commands, completions, spelling, ui
from tests.helpers import Provider, text
from tests.terminal import run_project, run_terminal, screen_lines, until


def test_question_mark_is_transient_and_paste_is_literal(tmp_path, monkeypatch):
    async def scenario(terminal, pipe):
        pipe.send_text("?")
        await until(lambda: any("Alt+/" in row for row in screen_lines(terminal)))
        pipe.send_text("?where")
        await until(lambda: terminal.composer.text == "?where")
        assert not terminal._quick_help
        pipe.send_text("\x15?\x1b")
        await until(lambda: not terminal.composer.text and not terminal._quick_help)
        pipe.send_text("?\r")
        await until(lambda: terminal.composer.text == "?" and not terminal._quick_help)
        pipe.send_text("\x15")
        await until(lambda: not terminal.composer.text)
        pipe.send_text("\x1b[200~?\x1b[201~")
        await until(lambda: terminal.composer.text == "?")
        assert not terminal._quick_help

    run_terminal(tmp_path, monkeypatch, Plugin("test", "1"), scenario)


def test_status_while_model_blocked_restores_draft_cursor_and_delivery(tmp_path, monkeypatch):
    release = Event()

    def hold(_):
        assert release.wait(8)
        return text("Done")

    primary = Provider(hold, text("Followed up"))

    async def scenario(terminal, pipe):
        pipe.send_text("Start\r")
        try:
            await until(lambda: primary.requests)
            terminal.restore_prompt([ui.PendingPrompt("Another question", follow_up=True)])
            terminal.composer.buffer.cursor_position = 5
            draft = terminal.composer.document
            pipe.send_text("\x1b/status\r")
            await until(lambda: "Workspace:" in terminal.transcript.render())
            assert terminal.composer.document == draft
            assert ui.status_context.steering_active and terminal._recalled.prompts[0].follow_up
            pipe.send_text("\x1b/set")
            await until(lambda: terminal.composer.text == "/set")
            pipe.send_text("\x1b")
            await until(lambda: terminal.composer.document == draft)
            pipe.send_text("\r")
            await until(lambda: terminal._prompt_queue.size == 1)
            assert terminal._prompt_queue.snapshot()[0][1].follow_up
        finally:
            release.set()
        await until(lambda: "Followed up" in terminal.transcript.render())
        assert primary.requests[1].messages[-1]["content"] == "Another question"
        assert "/status" not in str(primary.requests)

    run_project(tmp_path, monkeypatch, primary, Provider(), scenario, mode="solo")


def test_inline_tab_completes_without_execution_and_enter_sends_literal(tmp_path, monkeypatch):
    primary = Provider(text("Done"))

    async def scenario(terminal, pipe):
        buffer = terminal.composer.buffer
        pipe.send_text("Explain /he\t")
        await until(lambda: buffer.text == "Explain /help")
        assert not primary.requests
        pipe.send_text(" :smile:\t")
        await until(lambda: buffer.text == "Explain /help 😄")
        pipe.send_text(" :smi")
        await until(lambda: buffer.complete_state and buffer.complete_state.completions)
        pipe.send_text("\r")
        await until(lambda: primary.requests)
        assert primary.requests[0].messages[-1]["content"] == "Explain /help 😄 :smi"

    run_project(tmp_path, monkeypatch, primary, Provider(), scenario, mode="solo")


def test_issue_tab_requires_explicit_acceptance_and_stale_body_cannot_replace_typing(tmp_path, monkeypatch):
    started, release, done = Event(), Event(), Event()

    def fetch(item):
        if item.number == "2":
            started.set()
            release.wait(8)
            done.set()
        return item.text + " details"

    monkeypatch.setattr(completions, "run_git", lambda args: SimpleNamespace(stdout="git@github.com:owner/repo.git"))
    monkeypatch.setattr(completions.IssueCompletion, "fetch", fetch)

    async def scenario(terminal, pipe):
        buffer = terminal.composer.buffer
        buffer.document = Document("Read  now", 5)
        pipe.send_text("#1\t")
        await until(lambda: buffer.text == "Read https://github.com/owner/repo/issues/1 details now")
        assert buffer.document.text_after_cursor == " now"
        try:
            buffer.reset()
            pipe.send_text("#2")
            await until(lambda: buffer.complete_state and buffer.complete_state.completions)
            assert not started.is_set()
            pipe.send_text("\t")
            await until(started.is_set)
            pipe.send_text(" continue")
            await until(lambda: buffer.text.endswith(" continue"))
        finally:
            release.set()
        await until(done.is_set)
        assert buffer.text == "https://github.com/owner/repo/issues/2 continue"
        assert not terminal._issue_pending

    run_terminal(tmp_path, monkeypatch, Plugin("test", "1"), scenario)


def test_spelling_marks_prose_only_and_skips_partial_code_blocks():
    draft = (
        "Check (speling), /my/mispeled.txt --mispeled https://mispeled.example "
        "fooBar mispeled_flag APICALL user@mispeled.dev 'speling'\n"
        "`mispeled words` check\n```sh\necho mispeled\n```\nspeling! `notfinished"
    )
    errors = list(spelling.misspellings(draft, {"check"}))
    assert [draft[a:b] for a, b in errors] == ["speling"] * 3
    for other in ("/model incorrect", "! echo mispeled", "$ cat mispeled"):
        assert not list(spelling.misspellings(other, set()))


def test_spelling_is_optional_configurable_and_never_corrects_input(tmp_path, monkeypatch):
    monkeypatch.setattr(commands, "dictionary", lambda: {"check"})
    monkeypatch.setattr(ui, "dictionary", lambda: {"check"})

    async def scenario(terminal, pipe):
        assert terminal._spelling.words is None
        pipe.send_text("/settings editor spelling on\r")
        await until(lambda: terminal._spelling.words is not None)
        pipe.send_text("Check speling /tmp/mispeled ")
        await until(lambda: terminal._spelling._errors)
        assert terminal.composer.text == "Check speling /tmp/mispeled "
        assert terminal._spelling._errors == ((6, 13),)
        assert config.editor_options()["spelling"]
        screen = terminal.app.renderer.last_rendered_screen
        underlined = "".join(c.char for row in screen.data_buffer.values() for c in row.values() if "underline" in c.style)
        assert "speling" in underlined and "mispeled" not in underlined
        pipe.send_text("\x1b/settings editor spelling off\r")
        await until(lambda: terminal._spelling.words is None)
        assert terminal.composer.text == "Check speling /tmp/mispeled "

    run_terminal(tmp_path, monkeypatch, Plugin("test", "1"), scenario)


def test_unavailable_dictionary_does_not_enable_spelling(monkeypatch):
    def unavailable():
        raise ImportError

    errors = []
    monkeypatch.setattr(commands, "dictionary", unavailable)
    monkeypatch.setattr(ui, "print_error", errors.append)
    commands.CommandRouter().dispatch("/settings editor spelling on")
    assert "[spell]" in errors[0] and not config.editor_options()["spelling"]


def test_real_optional_local_dictionary():
    pytest.importorskip("spellchecker")
    assert list(spelling.misspellings("Check speling", spelling.dictionary())) == [(6, 13)]


def test_pending_issue_tab_cannot_change_permissions_or_survive_escape(tmp_path, monkeypatch):
    import asyncio

    config.set_permission_mode("auto-review")
    release, started = Event(), Event()
    fetched = []

    def lookup(args):
        started.set()
        release.wait(8)
        return SimpleNamespace(stdout="git@github.com:owner/repo.git")

    monkeypatch.setattr(completions, "run_git", lookup)
    monkeypatch.setattr(completions.IssueCompletion, "fetch", lambda item: fetched.append(item.number) or item.text)

    async def scenario(terminal, pipe):
        try:
            pipe.send_text("Read #12\t")
            await until(started.is_set)
            pipe.send_text("\x1b[Z\x1b")
            await until(lambda: terminal._complete_on_arrival is None)
        finally:
            release.set()
        await asyncio.sleep(0.1)
        assert config.get_permission_mode() == "auto-review"
        assert not fetched and terminal.composer.text == "Read #12"

    run_project(tmp_path, monkeypatch, Provider(), Provider(), scenario, mode="solo")


@pytest.mark.parametrize("prefix", ["/", "\x1b/"])
def test_shift_tab_in_first_slash_keystroke_cannot_change_permissions(tmp_path, monkeypatch, prefix):
    config.set_permission_mode("auto-review")

    async def scenario(terminal, pipe):
        pipe.send_text(prefix + "\x1b[Z")
        await until(lambda: terminal.composer.buffer.complete_state is not None)
        assert config.get_permission_mode() == "auto-review"
        assert terminal._prompt_queue.size == 0

    run_project(tmp_path, monkeypatch, Provider(), Provider(), scenario, mode="solo")
