import asyncio
import os
import signal
import threading
import time

import pytest

from penhin import CancellationToken, ToolResult
from penhin_code.tools.builtin.shell import run_bash
from penhin_code.tools.workspace import Workspace, using_workspace
from tests.helpers import call, text


@pytest.mark.skipif(os.name != "posix", reason="POSIX process group contract")
def test_timeout_reaps_descendants_and_preserves_partial_output(tmp_path):
    with using_workspace(Workspace(tmp_path)) as _:
        result = run_bash(
            "echo started; (sleep 1; touch escaped.txt) & wait", timeout_seconds=0.1
        )
        assert not result.ok and result.meta["code"] == "timeout"
        assert "started" in result.message
        assert result.data["stdout_output"]["output"].startswith("output:")
        time.sleep(1.1)
        assert not (tmp_path / "escaped.txt").exists()


def test_shell_streams_before_completion_and_obeys_cancellation(tmp_path):
    token, arrived = CancellationToken(), threading.Event()
    events, errors = [], []
    workspace = Workspace(tmp_path)
    workspace.on_output = lambda **data: (events.append(data["text"]), arrived.set())

    def execute():
        try:
            with using_workspace(workspace):
                run_bash(
                    "printf 'streaming output before command finishes................................'; sleep 20",
                    cancellation=token,
                )
        except BaseException as error:
            errors.append(error)

    thread = threading.Thread(target=execute)
    thread.start()
    try:
        assert arrived.wait(3)
        assert thread.is_alive()
    finally:
        token.cancel()
        thread.join(3)
    assert not thread.is_alive()
    assert len(errors) == 1 and isinstance(errors[0], asyncio.CancelledError)
    assert "streaming output" in "".join(events)


def test_cancelled_command_is_reconciled_without_replaying(make_runner, tmp_path):
    arrived, outcomes = threading.Event(), []
    runner, _ = make_runner(
        call(
            "bash",
            {
                "command": "echo once >> count.txt; echo waiting....................................; sleep 20"
            },
            "command-1",
        ),
        text(),
        mode="full-access",
        on_event=lambda kind, **_: arrived.set() if kind == "tool_output" else None,
    )
    thread = threading.Thread(target=lambda: outcomes.append(runner.run("run it")))
    thread.start()
    try:
        assert arrived.wait(3)
    finally:
        runner.cancel()
        thread.join(3)
    assert not thread.is_alive()
    assert outcomes[0].status == "cancelled"
    assert runner.recovery_info()["tool"] == "bash"
    assert runner.recovery_info()["commands"][0]["cancelled"]
    runner.resolve("command-1", ToolResult(value="Observed one write; process stopped"))
    assert runner.run().status == "complete"
    assert (tmp_path / "count.txt").read_text().splitlines() == ["once"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX detached descendants")
def test_detached_descendant_cannot_hold_output_reader_open_after_timeout(tmp_path):
    command = """python3 -c 'import subprocess,time; p=subprocess.Popen(["sleep","20"], start_new_session=True); open("detached.pid","w").write(str(p.pid)); time.sleep(20)' """
    started = time.monotonic()
    try:
        with using_workspace(Workspace(tmp_path)):
            result = run_bash(command, timeout_seconds=0.3)
        assert result.meta["code"] == "timeout"
        assert time.monotonic() - started < 3
    finally:
        if (tmp_path / "detached.pid").exists():
            pid = int((tmp_path / "detached.pid").read_text())
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
