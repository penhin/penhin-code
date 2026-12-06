"""Draft capability checks run on the real terminal's owning UI thread."""

import asyncio
from threading import get_ident
from types import SimpleNamespace

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from penhin import CancellationToken
from penhin.capabilities import CapabilityUnavailable, DraftChanged, InvocationExpired
from penhin.commands import InvocationScope
from penhin_code.cli import ui
from penhin_code.cli.agent_adapter import TerminalAgentAdapter
from penhin_code.cli.commands import session as session_commands
from penhin_code.cli.ui import TerminalInterface, _UiDispatcher
from tests.helpers import text


async def until(predicate):
    async def poll():
        while not predicate():
            await asyncio.sleep(0.01)
    await asyncio.wait_for(poll(), 5)


@pytest.mark.parametrize("operation", ["restore_session", "fork_session"])
def test_history_change_invalidates_bound_draft_even_if_observer_fails(make_runner, operation):
    def broken_observer(*_args, **_kwargs):
        raise OSError("display unavailable")

    session, _ = make_runner(text("first"), text("second"), on_event=broken_observer)
    session.run("first")
    revision = session.revision
    session.run("second")

    async def exercise():
        terminal = TerminalInterface(lambda _: pytest.fail("must not submit"))
        try:
            editor = terminal.bind_draft(terminal.capture_draft(session), InvocationScope())
            draft = await editor.read()
            getattr(session, operation)(revision)
            with pytest.raises(CapabilityUnavailable, match="session changed"):
                await editor.replace("obsolete plugin result", expected_revision=draft.revision)
            assert terminal.composer.text == draft.text
        finally:
            terminal.close()

    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        asyncio.run(exercise())


def test_draft_revisions_edits_session_identity_and_invocation_lifetime():
    async def exercise():
        terminal = TerminalInterface(lambda _: pytest.fail("draft edits must not submit"))
        session = SimpleNamespace(interaction_identity=object())
        token = CancellationToken()
        scope = InvocationScope(token)
        editor = terminal.bind_draft(terminal.capture_draft(session), scope)
        try:
            snapshot = await editor.read()
            await editor.replace("editable", expected_revision=snapshot.revision)
            first = await editor.read()
            assert first.text == "editable" and first.revision > snapshot.revision
            # prompt_toolkit does not emit text-changed for identical text.
            await editor.replace(first.text, expected_revision=first.revision)
            assert (await editor.read()).revision > first.revision
            with pytest.raises(DraftChanged):
                await editor.replace("stale", expected_revision=first.revision)
            snapshot = await editor.read()
            terminal.composer.buffer.insert_text("user edit")
            with pytest.raises(DraftChanged):
                await editor.replace("overwrite", expected_revision=snapshot.revision)
            assert "user edit" in terminal.composer.text
            token.cancel()
            with pytest.raises(InvocationExpired):
                await editor.read()
            current = terminal.bind_draft(terminal.capture_draft(session), InvocationScope())
            session.interaction_identity = object()
            with pytest.raises(CapabilityUnavailable, match="session changed"):
                await current.read()
            current = terminal.bind_draft(terminal.capture_draft(session), InvocationScope())
            terminal.invalidate_draft()
            with pytest.raises(CapabilityUnavailable):
                await current.read()
            finished = InvocationScope()
            current = terminal.bind_draft(terminal.capture_draft(session), finished)
            finished.invalidate()
            with pytest.raises(InvocationExpired):
                await current.read()
        finally:
            terminal.close()

    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        asyncio.run(exercise())


@pytest.mark.parametrize(
    "command",
    [session_commands.handle_tree_command, session_commands.handle_fork_command],
    ids=["restore", "fork"],
)
def test_only_successful_history_changes_invalidate_draft_capabilities(make_runner, command):
    adapter = TerminalAgentAdapter()
    runner, _provider = make_runner(text("first"), text("second"), on_event=adapter.emit)
    runner.run("first")
    revision = runner.revision
    runner.run("second")

    async def exercise(pipe):
        terminal = TerminalInterface(lambda _: pytest.fail("history changes must not submit"))
        ui.activate_terminal(terminal, runner)
        task = asyncio.create_task(terminal.app.run_async(set_exception_handler=False))
        try:
            await until(lambda: terminal.app.is_running)
            pipe.send_text("未发送的草稿")
            await until(lambda: terminal.composer.text == "未发送的草稿")
            # The event must invalidate even a capability without a core-identity guard.
            editor = terminal.bind_draft(terminal.capture_draft(), InvocationScope())
            snapshot = await editor.read()
            core = runner.core
            current_revision = runner.revision

            await asyncio.wait_for(asyncio.to_thread(
                session_commands.handle_tree_command, [], runner,
            ), 5)
            assert await editor.read() == snapshot

            await asyncio.wait_for(asyncio.to_thread(
                command, [str(current_revision + 1000)], runner,
            ), 5)
            assert runner.core is core
            assert runner.revision == current_revision
            assert await editor.read() == snapshot
            await editor.replace("still editable", expected_revision=snapshot.revision)
            snapshot = await editor.read()
            draft = terminal.composer.buffer.document

            await asyncio.wait_for(asyncio.to_thread(
                command, [str(revision)], runner,
            ), 5)
            assert terminal.composer.buffer.document == draft
            with pytest.raises(CapabilityUnavailable):
                await editor.read()
            with pytest.raises(CapabilityUnavailable):
                await editor.replace("late overwrite", expected_revision=snapshot.revision)
            current = terminal.bind_draft(terminal.capture_draft(runner), InvocationScope())
            assert (await current.read()).text == draft.text
        finally:
            ui.deactivate_terminal()
            terminal.app.exit()
            await asyncio.wait_for(task, 5)

    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        asyncio.run(exercise(pipe))


@pytest.mark.parametrize("surface", ["credentials", "selection", "waiting"])
def test_special_input_and_submit_invalidate_original_draft(surface):
    async def exercise(pipe):
        submitted = []
        terminal = TerminalInterface(submitted.append)
        terminal.app.ttimeoutlen = 0.01
        task = asyncio.create_task(terminal.app.run_async(set_exception_handler=False))
        request = None
        try:
            await until(lambda: terminal.app.is_running)
            editor = terminal.bind_draft(terminal.capture_draft(), InvocationScope())
            snapshot = await editor.read()
            pipe.send_text("ordinary\r")
            await until(lambda: submitted == ["ordinary"])
            with pytest.raises(CapabilityUnavailable):
                await editor.replace("late", expected_revision=snapshot.revision)
            editor = terminal.bind_draft(terminal.capture_draft(), InvocationScope())
            snapshot = await editor.read()
            if surface == "credentials":
                request = asyncio.create_task(asyncio.to_thread(terminal.request_input, "API key", secret=True))
                await until(lambda: terminal._input_request is not None)
            elif surface == "selection":
                request = asyncio.create_task(asyncio.to_thread(terminal.request_select, "Choose", (("a", "A"),)))
                await until(lambda: terminal._selection is not None)
            else:
                await asyncio.to_thread(terminal.show_waiting, "Browser sign-in")
            with pytest.raises(CapabilityUnavailable):
                terminal.capture_draft()
            with pytest.raises(CapabilityUnavailable):
                await editor.replace("do not write here", expected_revision=snapshot.revision)
            if surface != "waiting":
                pipe.send_text("accepted\r" if surface == "credentials" else "\r")
                assert await asyncio.wait_for(request, 5) == ("accepted" if surface == "credentials" else "a")
            else:
                terminal.clear_temporary_surface()
            with pytest.raises(CapabilityUnavailable):
                await editor.read()
            assert terminal.composer.text == ""
        finally:
            terminal.close()
            terminal.app.exit()
            await asyncio.wait_for(task, 5)

    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        asyncio.run(exercise(pipe))


def test_worker_draft_operations_are_atomic_on_ui_thread():
    async def exercise():
        terminal = TerminalInterface(lambda _: pytest.fail("unexpected submit"))
        task = asyncio.create_task(terminal.app.run_async(set_exception_handler=False))
        owner = get_ident()
        changed_on = []
        terminal.composer.buffer.on_text_changed += lambda _: changed_on.append(get_ident())
        try:
            await until(lambda: terminal.app.is_running)
            editor = terminal.bind_draft(terminal.capture_draft(), InvocationScope())

            async def edit():
                assert get_ident() != owner
                snapshot = await editor.read()
                await editor.replace("from worker", expected_revision=snapshot.revision)

            await asyncio.wait_for(asyncio.to_thread(lambda: asyncio.run(edit())), 5)
            assert terminal.composer.text == "from worker"
            assert changed_on == [owner]
        finally:
            terminal.close()
            terminal.app.exit()
            await asyncio.wait_for(task, 5)

    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        asyncio.run(exercise())


def test_close_rejects_queued_ui_requests_without_waiting_for_loop():
    async def exercise():
        queued = []
        loop = SimpleNamespace(is_closed=lambda: False, call_soon_threadsafe=queued.append)
        dispatcher = _UiDispatcher(lambda: loop)
        writes = []
        future = await asyncio.to_thread(dispatcher.submit, lambda: writes.append("late"))
        assert len(queued) == 1 and not future.done()
        dispatcher.close()
        with pytest.raises(CapabilityUnavailable, match="closed"):
            await asyncio.wrap_future(future)
        queued[0]()
        assert writes == []
        with pytest.raises(CapabilityUnavailable, match="closed"):
            await dispatcher.acall(lambda: writes.append("after close"))

    asyncio.run(exercise())
