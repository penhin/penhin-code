"""Exercise managed local commands through the host's actual router and runner."""

import asyncio
import threading

import pytest
from prompt_toolkit.document import Document

from penhin import Command, Plugin, PluginRuntime, Session as CoreSession
from penhin.capabilities import DraftEditor, InvocationExpired
from penhin_code.agent.runner import AgentRunner
from penhin_code.agent.session import Session
from penhin_code.cli.commands.router import CommandRouter, LocalCommandCompleter
from penhin_code.tools.workspace import Workspace


def make_host(tmp_path, monkeypatch, *, capabilities=()):
    router = CommandRouter()
    runtime = PluginRuntime(
        supported_capabilities=capabilities, contribution_handlers={Command: router},
    )
    session = Session(CoreSession())
    runner = AgentRunner(session, None, plugins=runtime, workspace=Workspace(tmp_path))

    def activate(plugin):
        monkeypatch.setattr("penhin_code.agent.runner.load_plugin", lambda _: plugin)
        runner.activate_plugin("fixture")

    return router, runtime, session, runner, activate


def test_command_snapshot_activation_quote_parsing_and_stale_instance(tmp_path, monkeypatch):
    router, runtime, session, runner, activate = make_host(tmp_path, monkeypatch)
    received = []

    async def echo(ctx):
        received.append(ctx.args)
        return "local: " + "|".join(ctx.args)

    plugin = Plugin("echo", "1", contributions=(Command("say", "Echo text", echo),))
    before = list(session.messages)
    try:
        activate(plugin)
        invocation = router.capture_plugin('/echo:say "two words" tail')
        assert invocation.args == ("two words", "tail")
        assert "/echo:say" in router.command_descriptions()
        assert "/echo:say" in [
            item.text for item in LocalCommandCompleter(router).get_completions(Document("/echo:"), None)
        ]
        with pytest.raises(ValueError):
            router.capture_plugin('/echo:say "unfinished')
        assert runner.invoke_command(invocation.command, args=invocation.args) == "local: two words|tail"
        assert received == [("two words", "tail")]
        assert session.messages == before
        runner.deactivate_plugin("echo")
        assert "/echo:say" not in router.command_descriptions()
        activate(plugin)
        with pytest.raises(InvocationExpired):
            runner.invoke_command(invocation.command)
        assert received == [("two words", "tail")]
    finally:
        runner.close()


def test_no_draft_host_rejects_required_capability_before_startup(tmp_path, monkeypatch):
    router, _, _, runner, activate = make_host(tmp_path, monkeypatch)
    started = []
    try:
        with pytest.raises(ValueError, match="DraftEditor"):
            activate(Plugin(
                "draft", "1", requires=(DraftEditor,), startup=lambda: started.append(True),
                contributions=(Command("insert", "Insert", lambda ctx: None),),
            ))
        assert started == []
        assert "/draft:insert" not in router.command_descriptions()
    finally:
        runner.close()


def test_command_cancel_drains_sync_work_and_runner_remains_usable(tmp_path, monkeypatch):
    router, runtime, session, runner, activate = make_host(tmp_path, monkeypatch)
    started, release = threading.Event(), threading.Event()
    errors, stopped = [], []

    def work(ctx):
        started.set()
        assert release.wait(5)
        return "late result"

    activate(Plugin("work", "1", contributions=(Command("wait", "Wait", work),), shutdown=lambda: stopped.append(True)))
    invocation = router.capture_plugin("/work:wait")

    def execute():
        try:
            runner.invoke_command(invocation.command)
        except BaseException as error:
            errors.append(error)

    worker = threading.Thread(target=execute)
    worker.start()
    try:
        assert started.wait(5)
        assert runner.busy and runtime.busy
        runner.cancel()
        assert worker.is_alive() and runtime.busy
        assert stopped == []
    finally:
        release.set()
        worker.join(5)
    try:
        assert not worker.is_alive()
        assert len(errors) == 1 and isinstance(errors[0], asyncio.CancelledError)
        assert not runner.busy and not runtime.busy
        assert session.messages == []
        runner.deactivate_plugin("work")
        activate(Plugin("next", "1", contributions=(Command("go", "Go", lambda ctx: "ready"),)))
        assert runner.invoke_command(router.capture_plugin("/next:go").command) == "ready"
    finally:
        runner.close()
    assert stopped == [True]
