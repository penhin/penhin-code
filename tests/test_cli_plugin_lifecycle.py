"""Run the real terminal and command worker through cancellation and shutdown."""

import asyncio
import threading
from types import SimpleNamespace

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from penhin import Command, Plugin, Session as CoreSession
from penhin.capabilities import DraftEditor
from penhin_code.agent.session import Session
from penhin_code.cli import main, ui


async def until(predicate):
    async def poll():
        while not predicate():
            await asyncio.sleep(0.01)
    await asyncio.wait_for(poll(), 5)


def run_terminal(tmp_path, monkeypatch, plugin, scenario, *, use_capability=False):
    session = Session(CoreSession())
    failures, terminals = [], []
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(main.runtime_manager, "initialize", lambda **_: None)
    monkeypatch.setattr(main.runtime_manager, "available", lambda: False)
    monkeypatch.setattr(main.runtime_manager, "configured_provider", lambda: None)
    monkeypatch.setattr(main.runtime_manager, "close", lambda: None)
    monkeypatch.setattr(main, "_session_for_args", lambda _: session)
    monkeypatch.setattr("penhin_code.agent.runner.load_plugin", lambda _: plugin)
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
            assert session.messages == []
            if failures:
                raise failures[0]
    return terminals[0]


def test_cancel_waiting_coroutine_keeps_worker_alive_and_busy_changes_are_immediate(tmp_path, monkeypatch):
    started, cancelled, ran_again = threading.Event(), threading.Event(), threading.Event()
    stopped = []

    async def wait(ctx):
        started.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    def next_command(ctx):
        ran_again.set()
        return "still usable"

    plugin = Plugin("work", "1", contributions=(
        Command("wait", "Wait", wait), Command("next", "Next", next_command),
    ), shutdown=lambda: stopped.append(True))

    async def scenario(terminal, pipe):
        terminal.app.ttimeoutlen = 0.01
        pipe.send_text("/work:wait \r")
        await until(started.is_set)
        pipe.send_text("/module disable workflows\r")
        await until(lambda: "An operation is running" in terminal.transcript.render())
        assert stopped == []
        pipe.send_text("/cancel \r")
        await until(lambda: "/cancel" in terminal.transcript.render())
        assert not cancelled.is_set()
        pipe.send_text("\x1b")
        await until(cancelled.is_set)
        await until(lambda: "Unknown command: /cancel" in terminal.transcript.render())
        pipe.send_text("/work:next \r")
        await until(ran_again.is_set)
        await until(lambda: "still usable" in terminal.transcript.render())
        pipe.send_text("/module disable workflows\r")
        await until(lambda: bool(stopped))

    run_terminal(tmp_path, monkeypatch, plugin, scenario, use_capability=True)
    assert stopped == [True]


def test_exit_cancels_command_and_reports_worker_shutdown_failure(tmp_path, monkeypatch):
    started, cancelled = threading.Event(), threading.Event()
    stopped = []

    async def wait(ctx):
        editor = ctx.require(DraftEditor)
        await editor.read()
        started.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    def shutdown():
        stopped.append(True)
        raise RuntimeError("fixture shutdown failed")

    plugin = Plugin("work", "1", requires=(DraftEditor,), contributions=(Command("wait", "Wait", wait),), shutdown=shutdown)

    async def scenario(terminal, pipe):
        pipe.send_text("/work:wait \r")
        await until(started.is_set)

    with pytest.raises(RuntimeError, match="fixture shutdown failed"):
        run_terminal(tmp_path, monkeypatch, plugin, scenario)
    assert cancelled.is_set() and stopped == [True]


def test_once_rejects_draft_plugin_before_startup_without_model(tmp_path, monkeypatch):
    started = []
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(main.runtime_manager, "initialize", lambda **_: None)
    monkeypatch.setattr(main.runtime_manager, "available", lambda: False)
    monkeypatch.setattr(main.runtime_manager, "close", lambda: None)
    monkeypatch.setattr(main, "_session_for_args", lambda _: Session(CoreSession()))
    monkeypatch.setattr("penhin_code.agent.runner.load_plugin", lambda _: Plugin(
        "draft", "1", requires=(DraftEditor,), startup=lambda: started.append(True),
        contributions=(Command("insert", "Insert", lambda ctx: None),),
    ))
    with pytest.raises(ValueError, match="DraftEditor"):
        main.main(["--workspace", str(tmp_path), "--plugin", "fixture", "--once", "/draft:insert"])
    assert started == []
