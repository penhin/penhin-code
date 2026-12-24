"""Shared terminal interactions for headless integration tests."""

import asyncio
from types import SimpleNamespace

from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from penhin import Session as CoreSession
from penhin_code.agent.session import Session
from penhin_code.cli import main, ui


async def until(predicate):
    async def poll():
        while not predicate():
            await asyncio.sleep(0.01)
    await asyncio.wait_for(poll(), 5)


def screen_lines(terminal):
    screen = terminal.app.renderer.last_rendered_screen
    if screen is None:
        return []
    return ["".join(row[x].char for x in sorted(row)) for _, row in sorted(screen.data_buffer.items())]


def run_terminal(tmp_path, monkeypatch, plugin, scenario, *, use_capability=False):
    sessions = []
    failures, terminals = [], []
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(main.ModelManager, "initialize", lambda _self, **_: None)
    monkeypatch.setattr(main.ModelManager, "available", lambda _self: False)
    monkeypatch.setattr(main.ModelManager, "configured_provider", lambda _self: None)
    monkeypatch.setattr(main.ModelManager, "close", lambda _self: None)

    def open_session(args, **kwargs):
        session = Session(CoreSession(), **kwargs)
        sessions.append(session)
        return session

    monkeypatch.setattr(main, "_session_for_args", open_session)
    monkeypatch.setattr("penhin_code.agent.session.load_plugin", lambda _: plugin)
    if use_capability:
        point = SimpleNamespace(name="workflows", load=lambda: lambda: plugin)
        monkeypatch.setattr(
            "penhin.plugins.entry_points",
            lambda *, group, name=None: (point,) if name in (None, point.name) else (),
        )

    class Terminal(ui.TerminalInterface):
        def run(self, *, on_start=None):
            terminals.append(self)

            async def exercise():
                try:
                    await scenario(self, pipe)
                except BaseException as error:
                    failures.append(error)
                finally:
                    self.app.exit()

            def start():
                on_start()
                self.app.create_background_task(exercise())

            super().run(on_start=start)

    monkeypatch.setattr(ui, "TerminalInterface", Terminal)
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        try:
            selection = ["--enable", "workflows"] if use_capability else ["--plugin", "fixture"]
            main.main(["--workspace", str(tmp_path), *selection])
        finally:
            assert ui.active_terminal is None
            assert ui.restore_queued_prompts is None
            assert all(item._closed for item in terminals)
            assert sessions[0].messages == []
            if failures:
                raise failures[0]
    return terminals[0]
