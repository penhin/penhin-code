"""Real-process checks for the host-owned background command lifecycle."""

import asyncio
import json
import os
import socket
import threading
import time

import pytest

from penhin import CancellationToken
from penhin_code.cli.commands.session import handle_plan_command
from penhin_code.tools.shell import run_bash, run_task_output, run_task_stop
from penhin_code.tools.workspace import Workspace, using_workspace
from tests.helpers import call, text
from tests.test_runner import results


PYTHON = "python" if os.name == "nt" else "python3"


@pytest.fixture
def workspace(tmp_path):
    workspace = Workspace(tmp_path)
    try:
        with using_workspace(workspace):
            yield workspace
    finally:
        workspace.processes.close()


def wait_until(predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    assert predicate(), "process did not reach the expected state"


def server_script(root):
    (root / "server.py").write_text(
        """from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'background service reached')

server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
Path('port.txt').write_text(str(server.server_port))
print('service ready ' + '.' * 200, flush=True)
server.serve_forever()
""",
        encoding="utf-8",
    )
    return f"{PYTHON} server.py"


def server_port(root):
    path = root / "port.txt"
    wait_until(lambda: path.exists() and path.read_text().isdigit())
    return int(path.read_text())


def port_closed(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.2):
            return False
    except OSError:
        return True


def sleeper_script(root):
    (root / "sleep.py").write_text(
        "import time\nprint('running ' + '.' * 200, flush=True)\ntime.sleep(30)\n",
        encoding="utf-8",
    )
    return f"{PYTHON} sleep.py"


def test_background_server_can_be_used_by_later_command_and_stopped(workspace):
    started = run_bash(server_script(workspace.root), run_in_background=True)
    assert started.ok
    task_id = started.data["task_id"]
    assert started.data["state"] == "running"
    port = server_port(workspace.root)
    (workspace.root / "client.py").write_text(
        "from urllib.request import urlopen\n"
        f"print(urlopen('http://127.0.0.1:{port}/', timeout=3).read().decode())\n",
        encoding="utf-8",
    )

    response = run_bash(f"{PYTHON} client.py", timeout_seconds=5)
    assert response.ok and "background service reached" in response.message
    assert run_task_output(task_id).data["state"] == "running"
    assert task_id in {item["task_id"] for item in run_task_output().data["tasks"]}

    stopped = run_task_stop(task_id)
    assert stopped.ok and stopped.data["state"] == "stopped"
    assert stopped.data["returncode"] is not None
    output = workspace.outputs.read(stopped.data["stdout_output"]["output"])
    assert output.ok and "service ready" in output.message
    wait_until(lambda: port_closed(port))
    assert run_task_stop(task_id).data["state"] == "stopped"


@pytest.mark.parametrize("exit_code", [0, 7])
def test_background_completion_preserves_exit_code_and_logs(workspace, exit_code):
    (workspace.root / "finish.py").write_text(
        "import sys\nprint('stdout evidence')\n"
        "print('stderr evidence', file=sys.stderr)\n"
        f"sys.exit({exit_code})\n",
        encoding="utf-8",
    )
    started = run_bash(f"{PYTHON} finish.py", run_in_background=True)
    result = run_task_output(started.data["task_id"], timeout_seconds=5)

    assert result.ok is (exit_code == 0)
    assert result.data["state"] == ("completed" if exit_code == 0 else "failed")
    assert result.data["returncode"] == exit_code
    assert "stdout evidence" in result.message
    for channel in ("stdout", "stderr"):
        saved = workspace.outputs.read(result.data[f"{channel}_output"]["output"])
        assert f"{channel} evidence" in saved.message
    assert run_task_output(started.data["task_id"]).data["returncode"] == exit_code


def test_background_timeout_is_enforced_without_stopping_the_host(workspace):
    started = run_bash(
        sleeper_script(workspace.root), timeout_seconds=0.3, run_in_background=True,
    )
    result = run_task_output(started.data["task_id"], timeout_seconds=5)
    assert not result.ok and result.data["state"] == "timed_out"
    assert result.data["returncode"] is not None
    # The host remains usable after its background command reaches its deadline.
    assert run_bash("echo still available").ok


def test_cancelling_start_token_or_output_wait_does_not_stop_returned_task(workspace):
    start_token = CancellationToken()
    started = run_bash(
        sleeper_script(workspace.root), run_in_background=True,
        cancellation=start_token,
    )
    task_id = started.data["task_id"]
    start_token.cancel()
    assert run_task_output(task_id).data["state"] == "running"
    waiting, entered, failures = CancellationToken(), threading.Event(), []

    def wait_for_output():
        try:
            with using_workspace(workspace):
                entered.set()
                run_task_output(task_id, timeout_seconds=30, cancellation=waiting)
        except BaseException as error:
            failures.append(error)

    thread = threading.Thread(target=wait_for_output)
    thread.start()
    try:
        assert entered.wait(3)
    finally:
        waiting.cancel()
        thread.join(3)
    assert not thread.is_alive()
    assert len(failures) == 1 and isinstance(failures[0], asyncio.CancelledError)
    assert run_task_output(task_id).data["state"] == "running"
    assert run_task_stop(task_id).data["state"] == "stopped"


def test_task_handles_are_owned_by_one_workspace_instance(workspace):
    started = run_bash(sleeper_script(workspace.root), run_in_background=True)
    task_id = started.data["task_id"]
    other = Workspace(workspace.root)
    try:
        with using_workspace(other):
            assert not run_task_output(task_id).ok
            assert not run_task_stop(task_id).ok
            assert run_task_output().data["tasks"] == []
        assert run_task_output(task_id).data["state"] == "running"
        workspace.processes.close()
        with using_workspace(other):
            assert not run_task_output(task_id).ok
    finally:
        other.processes.close()


def test_runner_close_stops_background_server_and_is_idempotent(tmp_path, make_runner):
    runner, _ = make_runner(
        call("bash", {"command": server_script(tmp_path), "run_in_background": True}),
        text(), mode="full-access",
    )
    assert runner.run("start the server").status == "complete"
    port = server_port(tmp_path)
    assert not port_closed(port)
    runner.close()
    runner.close()
    wait_until(lambda: port_closed(port))


def test_background_completion_updates_its_original_report(tmp_path, make_runner):
    runner, _ = make_runner(
        call(
            "bash", {"command": sleeper_script(tmp_path), "run_in_background": True},
            "background-start",
        ),
        text("server started"), text("unrelated next answer"), mode="full-access",
    )
    runner.run("start the server")
    original = runner.report
    initial_commands = original.summary()["commands"]
    assert len(initial_commands) == 1
    task_id = initial_commands[0]["task_id"]
    assert initial_commands[0]["state"] == "running"
    assert initial_commands[0]["returncode"] is None

    runner.run("answer another question")
    assert runner.report is not original
    runner.control(lambda: run_task_stop(task_id))
    assert runner.report.summary()["commands"] == []
    final_commands = json.loads(original.path.read_text())["commands"]
    assert len(final_commands) == 1
    assert final_commands[0]["task_id"] == task_id
    assert final_commands[0]["call_id"] == "background-start"
    assert final_commands[0]["state"] == "stopped"


def test_background_start_requires_approval_before_spawning(tmp_path, make_runner):
    runner, _ = make_runner(
        call("bash", {"command": server_script(tmp_path), "run_in_background": True}),
        text(),
    )
    assert runner.run("start the server").status == "waiting"
    assert runner.input_request.kind == "tool_approval"
    assert runner.control(run_task_output).data["tasks"] == []
    assert runner.resume(runner.input_request.id, "4").status == "complete"
    assert runner.control(run_task_output).data["tasks"] == []
    assert not (tmp_path / "port.txt").exists()


def test_planning_denies_background_start_even_with_full_access(tmp_path, make_runner):
    runner, _ = make_runner(
        call("bash", {"command": server_script(tmp_path), "run_in_background": True}),
        text('{"content":"Describe the server changes before implementation."}'),
        mode="full-access",
    )
    handle_plan_command([], runner.session)
    assert runner.run("plan the change").status == "waiting"
    assert runner.input_request.kind == "plan_review"
    assert results(runner.session)[0]["error"] == "permission_denied"
    assert runner.control(run_task_output).data["tasks"] == []
    assert not (tmp_path / "port.txt").exists()


def test_output_is_readonly_but_stopping_still_requires_approval(tmp_path, make_runner):
    task_ids = []
    runner, _ = make_runner(
        lambda _: call("task_output", {"task_id": task_ids[0]}, "inspect-task"),
        text("still running"),
        lambda _: call("task_stop", {"task_id": task_ids[0]}, "stop-task"),
        text("stopped"),
    )
    started = runner.control(
        lambda: run_bash(sleeper_script(tmp_path), run_in_background=True)
    )
    task_ids.append(started.data["task_id"])
    assert runner.run("check the task").status == "complete"
    assert results(runner.session)[0]["value"]["data"]["state"] == "running"
    assert runner.run("stop the task").status == "waiting"
    assert runner.input_request.kind == "tool_approval"
    assert runner.control(lambda: run_task_output(task_ids[0])).data["state"] == "running"
    assert runner.resume(runner.input_request.id, "1").status == "complete"
    assert runner.control(lambda: run_task_output(task_ids[0])).data["state"] == "stopped"
