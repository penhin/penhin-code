"""Exercise Escape through the real parser without test-only timeout overrides."""

import asyncio

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from penhin_code.cli import ui


async def until(predicate, timeout=2):
    async def poll():
        while not predicate():
            await asyncio.sleep(0.005)

    await asyncio.wait_for(poll(), timeout)


@pytest.mark.parametrize("surface", ["run", "selection", "input"])
def test_escape_responds_promptly_on_terminal_surfaces(surface):
    async def exercise(pipe):
        cancelled = asyncio.Event()
        terminal = ui.TerminalInterface(lambda _: None, cancel_run=cancelled.set)
        app = asyncio.create_task(terminal.app.run_async(set_exception_handler=False))
        request = None

        def prompt():
            try:
                if surface == "selection":
                    terminal.request_select("Login", (("oauth", "Sign in"),))
                else:
                    terminal.request_input("API key", secret=True)
            except ui.PromptBack:
                return "back"
            except KeyboardInterrupt:
                return "closed"

        try:
            await until(lambda: terminal.app.is_running)
            if surface != "run":
                request = asyncio.create_task(asyncio.to_thread(prompt))
                await until(lambda: terminal._selection is not None or terminal._input_request is not None)
            pipe.send_text("\x1b")
            if request is None:
                await asyncio.wait_for(cancelled.wait(), 0.25)
            else:
                assert await asyncio.wait_for(asyncio.shield(request), 0.25) == "back"
        finally:
            terminal.close()
            terminal.app.exit()
            await app
            if request is not None:
                await asyncio.gather(request, return_exceptions=True)

    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        asyncio.run(exercise(pipe))


def test_escape_responds_promptly_in_fallback_prompt(monkeypatch):
    # TERM=dumb selects a line reader that cannot process the simulated Escape.
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setattr(ui, "prompt_session", None)

    async def exercise(pipe):
        session = ui.get_prompt_session()

        async def prompt():
            try:
                await session.prompt_async("API key: ", is_password=True, bottom_toolbar=None)
            except ui.PromptBack:
                return "back"

        request = asyncio.create_task(prompt())
        try:
            await until(lambda: session.app.is_running)
            pipe.send_text("\x1b")
            assert await asyncio.wait_for(asyncio.shield(request), 0.25) == "back"
        finally:
            if session.app.is_running:
                session.app.exit()
            await asyncio.gather(request, return_exceptions=True)

    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        asyncio.run(exercise(pipe))


def test_arrow_alt_and_multikey_sequences_do_not_trigger_escape():
    async def exercise(pipe):
        cancelled = []
        terminal = ui.TerminalInterface(lambda _: None, cancel_run=lambda: cancelled.append(True))
        terminal.composer.text = "first second"
        terminal.composer.buffer.cursor_position = len(terminal.composer.text)
        app = asyncio.create_task(terminal.app.run_async(set_exception_handler=False))
        try:
            await until(lambda: terminal.app.is_running)
            # Ctrl-X is a human-entered prefix, not an Escape ambiguity. Its
            # second keystroke must still work after the short Escape deadline.
            pipe.send_text("\x18")
            await asyncio.sleep(0.2)
            pipe.send_text("\x18")
            await until(lambda: terminal.composer.buffer.cursor_position == 0)
            pipe.send_text("\x05")
            await until(lambda: terminal.composer.buffer.cursor_position == 12)
            pipe.send_text("\x1b[D")
            await until(lambda: terminal.composer.buffer.cursor_position == 11)
            # Alt+B is parsed as Escape followed by B, rather than a single key.
            pipe.send_text("\x1bb")
            await until(lambda: terminal.composer.buffer.cursor_position == 6)
            assert cancelled == []
            assert terminal.composer.text == "first second"
        finally:
            terminal.app.exit()
            await app
            terminal.close()

    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        asyncio.run(exercise(pipe))
