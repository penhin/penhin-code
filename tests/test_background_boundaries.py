"""Ownership handoff and resource limits for managed shell commands."""

import asyncio
import os
import threading

import pytest

from penhin import CancellationToken
from penhin_code.cli import main
from penhin_code.tools import processes
from penhin_code.tools.shell import run_bash, run_task_output, run_task_stop
from penhin_code.tools.workspace import Workspace, using_workspace
from tests.helpers import call, text


PYTHON = "python" if os.name == "nt" else "python3"
SLEEP = f'{PYTHON} -c "import time; time.sleep(30)"'


@pytest.fixture
def workspace(tmp_path):
    workspace = Workspace(tmp_path)
    with using_workspace(workspace):
        try:
            yield workspace
        finally:
            workspace.close()


def test_cancel_before_background_handle_returns_reaps_the_process(workspace, monkeypatch):
    token = CancellationToken()
    start = workspace.processes.start

    def cancel_during_start(*args, **kwargs):
        task = start(*args, **kwargs)
        token.cancel()
        return task

    monkeypatch.setattr(workspace.processes, "start", cancel_during_start)
    with pytest.raises(asyncio.CancelledError):
        run_bash(SLEEP, run_in_background=True, cancellation=token)
    task, = workspace.processes.commands.values()
    assert task.done.is_set()
    assert task.process.poll() is not None


def test_supervisor_start_failure_closes_pipes_and_records_failure(workspace, monkeypatch):
    started, records = [], []
    popen, thread_start = processes.subprocess.Popen, threading.Thread.start

    def capture_process(*args, **kwargs):
        process = popen(*args, **kwargs)
        started.append(process)
        return process

    def fail_supervisor(thread):
        if thread._target.__name__ == "_supervise":
            raise RuntimeError("cannot start supervisor")
        return thread_start(thread)

    workspace.on_command = records.append
    monkeypatch.setattr(processes.subprocess, "Popen", capture_process)
    monkeypatch.setattr(threading.Thread, "start", fail_supervisor)
    result = run_bash(SLEEP, run_in_background=True)
    assert not result.ok
    assert "cannot start supervisor" in result.error
    assert run_task_output().data["tasks"] == []
    assert records[-1]["state"] == "failed"
    assert records[-1]["returncode"] is not None
    assert started[0].poll() is not None
    assert started[0].stdout.closed and started[0].stderr.closed


def test_task_limit_keeps_live_commands_and_evicts_only_finished_handles(workspace, monkeypatch):
    monkeypatch.setattr(processes, "MAX_BACKGROUND_TASKS", 2)
    first = run_bash(SLEEP, run_in_background=True)
    second = run_bash(SLEEP, run_in_background=True)
    refused = run_bash("echo should-not-run > unexpected", run_in_background=True)
    assert not refused.ok
    assert not (workspace.root / "unexpected").exists()

    stopped = run_task_stop(first.data["task_id"])
    third = run_bash("echo newest", run_in_background=True)
    assert third.ok
    assert not run_task_output(first.data["task_id"]).ok
    assert run_task_output(second.data["task_id"]).data["state"] == "running"
    assert workspace.outputs.read(stopped.data["stdout_output"]["output"]).ok


def test_background_logs_are_redacted_without_late_terminal_events(workspace):
    from penhin.auth.secrets import register_secret

    secret = "background-secret-sentinel"
    register_secret(secret)
    events = []
    workspace.on_output = lambda **data: events.append(data)
    started = run_bash(f"echo {secret}", run_in_background=True)
    result = run_task_output(started.data["task_id"], timeout_seconds=5)
    saved = workspace.outputs.read(result.data["stdout_output"]["output"])
    assert "<redacted>" in saved.message
    assert secret not in result.to_json()
    assert events == []


def test_once_stops_background_work_and_tells_the_user(
    tmp_path, make_runner, monkeypatch,
):
    runner, _ = make_runner(
        call("bash", {"command": SLEEP, "run_in_background": True}),
        text("started"), mode="full-access",
    )
    monkeypatch.setattr(main.runtime_manager, "initialize", lambda **_: None)
    monkeypatch.setattr(main.runtime_manager, "available", lambda: False)
    monkeypatch.setattr(main.runtime_manager, "close", lambda: None)
    monkeypatch.setattr(main, "_session_for_args", lambda _: runner.session)
    monkeypatch.setattr(main, "AgentRunner", lambda *_args, **_kwargs: runner)
    notices = []
    monkeypatch.setattr(main.ui, "print_info", notices.append)

    main.main(["--workspace", str(tmp_path), "--once", "start a service"])
    assert runner.report.summary()["commands"][0]["state"] == "stopped"
    assert any("Background commands stopped" in notice or "停止后台命令" in notice for notice in notices)
