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
    sessions = []
    failures, terminals = [], []
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(main.RuntimeManager, "initialize", lambda _self, **_: None)
    monkeypatch.setattr(main.RuntimeManager, "available", lambda _self: False)
    monkeypatch.setattr(main.RuntimeManager, "configured_provider", lambda _self: None)
    monkeypatch.setattr(main.RuntimeManager, "close", lambda _self: None)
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
    monkeypatch.setattr(main.RuntimeManager, "initialize", lambda _self, **_: None)
    monkeypatch.setattr(main.RuntimeManager, "available", lambda _self: False)
    monkeypatch.setattr(main.RuntimeManager, "close", lambda _self: None)
    monkeypatch.setattr(main, "_session_for_args", lambda _, **kwargs: Session(CoreSession(), **kwargs))
    monkeypatch.setattr("penhin_code.agent.session.load_plugin", lambda _: Plugin(
        "draft", "1", requires=(DraftEditor,), startup=lambda: started.append(True),
        contributions=(Command("insert", "Insert", lambda ctx: None),),
    ))
    with pytest.raises(ValueError, match="DraftEditor"):
        main.main(["--workspace", str(tmp_path), "--plugin", "fixture", "--once", "/draft:insert"])
    assert started == []


def test_restore_queued_commands_preserves_draft_without_running_them(tmp_path, monkeypatch):
    started, release, finished = threading.Event(), threading.Event(), threading.Event()
    executed = []

    async def wait(ctx):
        started.set()
        while not release.is_set():
            await asyncio.sleep(0.01)

    def after(ctx):
        executed.append("after")
        finished.set()

    plugin = Plugin("work", "1", contributions=(
        Command("wait", "Wait", wait),
        Command("first", "First", lambda ctx: executed.append("first")),
        Command("second", "Second", lambda ctx: executed.append("second")),
        Command("after", "After", after),
    ))

    async def scenario(terminal, pipe):
        pipe.send_text("/work:wait \r")
        await until(started.is_set)
        pipe.send_text("/work:first \r/work:second \rmy unfinished draft")
        await until(lambda: terminal.composer.text == "my unfinished draft")
        pipe.send_text("\x11!")
        await until(lambda: terminal.composer.text.endswith("!"))
        assert terminal.composer.text == "/work:first\n\n/work:second\n\nmy unfinished draft!"
        assert executed == []
        # Discard the recovered text, then prove the worker resumes with new work.
        terminal.composer.buffer.reset()
        release.set()
        pipe.send_text("/work:after \r")
        await until(finished.is_set)
        assert executed == ["after"]

    run_terminal(tmp_path, monkeypatch, plugin, scenario)


def test_restore_queue_during_question_keeps_pending_commands_and_answer_separate(tmp_path, monkeypatch):
    started, ask, answered, release = (threading.Event() for _ in range(4))
    answers, executed = [], []

    async def question(ctx):
        started.set()
        while not ask.is_set():
            await asyncio.sleep(0.01)
        answers.append(ui.prompt_text("Question"))
        answered.set()
        while not release.is_set():
            await asyncio.sleep(0.01)

    plugin = Plugin("work", "1", contributions=(
        Command("question", "Question", question),
        Command("later", "Later", lambda ctx: executed.append("later")),
    ))

    async def scenario(terminal, pipe):
        pipe.send_text("/work:question \r")
        await until(started.is_set)
        pipe.send_text("/work:later \r")
        await until(lambda: "/work:later" in terminal.transcript.render())
        ask.set()
        await until(lambda: terminal._input_request is not None)
        pipe.send_text("\x11my answer\r")
        await until(answered.is_set)
        assert answers == ["my answer"]
        pipe.send_text("\x11!")
        await until(lambda: terminal.composer.text.endswith("!"))
        assert terminal.composer.text == "/work:later!"
        assert executed == []
        release.set()
        await until(lambda: not ui.status_context.busy)
        assert executed == []

    run_terminal(tmp_path, monkeypatch, plugin, scenario)


@pytest.mark.parametrize("surface", ["recording", "waiting"])
def test_restore_queue_waits_until_special_input_finishes(tmp_path, monkeypatch, surface):
    started, release = threading.Event(), threading.Event()
    executed = []

    async def wait(ctx):
        started.set()
        while not release.is_set():
            await asyncio.sleep(0.01)

    plugin = Plugin("work", "1", contributions=(
        Command("wait", "Wait", wait),
        Command("later", "Later", lambda ctx: executed.append("later")),
    ))

    async def scenario(terminal, pipe):
        pipe.send_text("/work:wait \r")
        await until(started.is_set)
        pipe.send_text("/work:later \rworking draft")
        await until(lambda: terminal.composer.text == "working draft")
        if surface == "recording":
            # Represent the device-owned overlay without opening a microphone.
            terminal._recording_stop = threading.Event()
            terminal._recording_seconds = 30
        else:
            terminal.show_waiting("Waiting for authentication")
        pipe.send_text("\x11!")
        await until(lambda: terminal.composer.text.endswith("!"))
        assert terminal.composer.text == "working draft!"
        if surface == "recording":
            terminal._recording_stop = None
        else:
            terminal.clear_temporary_surface()
        pipe.send_text("\x11?")
        await until(lambda: terminal.composer.text.endswith("?"))
        assert terminal.composer.text == "/work:later\n\nworking draft!?"
        release.set()
        await until(lambda: not ui.status_context.busy)
        assert executed == []

    run_terminal(tmp_path, monkeypatch, plugin, scenario)
