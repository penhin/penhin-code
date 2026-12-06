"""Browser authorization and manual input share the real terminal safely."""

import asyncio
from urllib.request import urlopen

import httpx
import pytest
from penhin.auth import InMemoryCredentialStore
from penhin.auth.oauth._flows import LoopbackCallback, _race_browser_result
from prompt_toolkit.application import create_app_session
from prompt_toolkit.document import Document
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from penhin_code.cli import ui
from penhin_code.cli.commands import providers


async def until(predicate):
    async def poll():
        while not predicate():
            await asyncio.sleep(0.01)

    await asyncio.wait_for(poll(), 5)


def browser_result(callback):
    try:
        return asyncio.run(_race_browser_result(
            providers.TerminalAuthInteraction(), callback, "expected-state", timeout=5,
        ))
    except BaseException as error:
        # Keep an unexpected KeyboardInterrupt in the worker from stopping pytest.
        return error


@pytest.mark.parametrize("outcome", ["browser", "manual", "escape", "close"])
def test_browser_auth_input_finishes_without_orphan_requests(outcome):
    async def exercise(pipe):
        submitted = []
        terminal = ui.TerminalInterface(submitted.append)
        terminal.composer.buffer.document = Document("unsent draft", 3)
        draft = terminal.composer.buffer.document
        ui.activate_terminal(terminal, None)
        callback = LoopbackCallback("127.0.0.1", 0, "/callback", "expected-state")
        callback.start()

        async def run_app():
            try:
                await terminal.app.run_async(set_exception_handler=False)
            finally:
                terminal.close()

        app = asyncio.create_task(run_app())
        authorization = None
        try:
            await until(lambda: terminal.app.is_running)
            terminal.show_waiting("Waiting for browser authorization")
            authorization = asyncio.create_task(asyncio.to_thread(browser_result, callback))
            await until(lambda: terminal._input_request is not None)
            assert terminal.composer.text == ""

            if outcome == "browser":
                url = (
                    f"http://127.0.0.1:{callback.server.server_port}/callback"
                    "?code=browser-code&state=expected-state"
                )

                def complete_browser():
                    with urlopen(url, timeout=2) as response:
                        assert response.status == 200

                await asyncio.to_thread(complete_browser)
            elif outcome == "manual":
                pipe.send_text("manual-code#expected-state\r")
            elif outcome == "escape":
                pipe.send_text("\x1b")
            else:
                pipe.send_text("\x03")

            result = await asyncio.wait_for(authorization, 5)
            if outcome == "escape":
                assert isinstance(result, providers._AuthPromptBack)
            elif outcome == "close":
                assert isinstance(result, providers._AuthPromptAborted)
            else:
                assert result == (f"{outcome}-code", "expected-state")
            assert not isinstance(result, KeyboardInterrupt)
            assert callback.event.is_set()
            assert terminal._input_request is None
            assert terminal.composer.buffer.document == draft
            assert submitted == []

            if outcome != "close":
                terminal.clear_temporary_surface()
                assert terminal.app.is_running
                next_input = asyncio.create_task(asyncio.to_thread(ui.prompt_secret, "Next secret"))
                await until(lambda: terminal._input_request is not None)
                pipe.send_text("new-secret\r")
                assert await asyncio.wait_for(next_input, 5) == "new-secret"
                assert terminal._input_request is None
                assert terminal.composer.buffer.document == draft
            await asyncio.sleep(0)
        finally:
            callback.cancel()
            ui.deactivate_terminal()
            if terminal.app.is_running:
                terminal.app.exit()
            await asyncio.wait_for(app, 5)
            if authorization is not None:
                await asyncio.wait_for(authorization, 5)
            await asyncio.to_thread(callback.close)

    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        asyncio.run(exercise(pipe))


@pytest.mark.parametrize("outcome", ["escape", "close"])
def test_device_auth_cancellation_interrupts_wait_before_polling(monkeypatch, outcome):
    store = InMemoryCredentialStore()
    requests = []

    def handle_request(request):
        requests.append(request.url.path)
        assert request.url.path == "/api/accounts/deviceauth/usercode"
        return httpx.Response(200, json={
            "device_auth_id": "offline-device", "user_code": "OFFLINE-CODE", "interval": 60,
        })

    client = httpx.Client(transport=httpx.MockTransport(handle_request))
    monkeypatch.setattr("penhin.auth.oauth._flows.httpx.Client", lambda **_kwargs: client)
    monkeypatch.setattr(providers, "_writable_store", lambda: store)

    async def exercise(pipe):
        terminal = ui.TerminalInterface(lambda _: pytest.fail("login must not submit a query"))
        terminal.composer.buffer.document = Document("draft before login", 2)
        draft = terminal.composer.buffer.document
        ui.activate_terminal(terminal, None)

        async def run_app():
            try:
                await terminal.app.run_async(set_exception_handler=False)
            finally:
                terminal.close()

        app = asyncio.create_task(run_app())
        login = None
        try:
            await until(lambda: terminal.app.is_running)
            login = asyncio.create_task(asyncio.to_thread(
                providers.handle_login_command, ["openai-codex"],
            ))
            await until(lambda: terminal._selection is not None)
            assert {value for value, _label in terminal._selection.options} == {"browser", "device_code"}
            pipe.send_text("\x1b[B\r")
            await until(lambda: terminal._waiting is not None)
            assert terminal._selection is None
            assert requests == ["/api/accounts/deviceauth/usercode"]

            pipe.send_text("\x1b" if outcome == "escape" else "\x03")
            if outcome == "escape":
                await until(lambda: terminal._selection is not None)
                assert {value for value, _label in terminal._selection.options} == {"browser", "device_code"}
                assert terminal._waiting is None
                assert client.is_closed
                pipe.send_text("\x1b")
            assert await asyncio.wait_for(login, 5) is None
            assert client.is_closed
            assert requests == ["/api/accounts/deviceauth/usercode"]
            assert not store.list()
            assert terminal._input_request is None
            assert terminal._selection is None
            assert terminal.composer.buffer.document == draft
        finally:
            ui.deactivate_terminal()
            if terminal.app.is_running:
                terminal.app.exit()
            await asyncio.wait_for(app, 5)
            if login is not None:
                await asyncio.wait_for(login, 5)
            client.close()

    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        asyncio.run(exercise(pipe))
