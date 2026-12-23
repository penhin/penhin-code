import asyncio
import http.client
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from uuid import uuid4

import pytest

from penhin import CancellationToken, ToolResult
from penhin_code.tools.shell import run_bash
from penhin_code.tools.workspace import Workspace, using_workspace
from tests.helpers import call, text


PYTHON = "python" if os.name == "nt" else "python3"


@pytest.mark.parametrize("code", [0, 7])
def test_foreground_exit_and_both_logs_survive_restart(tmp_path, make_runner, code):
    (tmp_path / "finish.py").write_text(
        "import sys\nprint('out')\nprint('err', file=sys.stderr)\n"
        f"sys.exit({code})\n"
    )
    runner, _ = make_runner(call("bash", {"command": f"{PYTHON} finish.py"}), text())
    assert runner.run("check").status == "waiting"
    assert runner.snapshot()["report"]["commands"] == []
    assert runner.resume(runner.input_request.id, "1").status == "complete"
    runner.close()

    restored, _ = make_runner(session_id=runner.core.id)
    record, = restored.snapshot()["report"]["commands"]
    assert record["returncode"] == code
    assert record["state"] == ("completed" if code == 0 else "failed")
    assert [restored.workspace.outputs.read(ref["output"]).message.strip()
            for ref in record["outputs"]] == ["out", "err"]


def test_foreground_timeout_preserves_output_and_releases_workspace(tmp_path):
    (tmp_path / "slow.py").write_text(
        "import time\nprint('ready', flush=True)\ntime.sleep(15)\n"
    )
    with using_workspace(Workspace(tmp_path)):
        result = run_bash(f"{PYTHON} slow.py", timeout_seconds=2)
        assert not result.ok and result.meta["code"] == "timeout"
        assert "ready" in result.message and result.data["returncode"] is not None
        assert run_bash("echo next").ok


def test_python_output_survives_a_non_utf8_locale(tmp_path, monkeypatch):
    monkeypatch.delenv("PYTHONIOENCODING", raising=False)
    monkeypatch.setenv("PYTHONUTF8", "0")
    monkeypatch.setenv("LC_ALL", "C")
    (tmp_path / "show.py").write_text("print('服务已就绪')", encoding="utf-8")
    with using_workspace(Workspace(tmp_path)) as workspace:
        result = run_bash(f"{PYTHON} show.py")
        assert result.ok, result.error
        assert result.message.strip() == "服务已就绪"
        log = workspace.outputs.read(result.data["stdout_output"]["output"])
        assert log.message.strip() == "服务已就绪"


def run_in_fresh_host(tmp_path, command, *, shell_path=None, **environment):
    home = tmp_path / "home"
    if shell_path is not None:
        settings = home / ".penhin" / "config.json"
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text(json.dumps({"shell_path": str(shell_path)}), encoding="utf-8")
    check = """
import json, sys
from penhin_code.tools.shell import bash, run_bash
result = run_bash(sys.argv[1], timeout_seconds=8)
print(json.dumps([bash.description, result.ok, result.message, result.error]))
"""
    return json.loads(subprocess.check_output(
        [sys.executable, "-c", check, command], cwd=tmp_path, timeout=15,
        env={**os.environ, "HOME": str(home), "USERPROFILE": str(home), **environment},
    ))


def test_configured_shell_takes_priority_over_discovery(tmp_path):
    if os.name == "nt":
        shell = os.environ["COMSPEC"]
        command = "echo %COMSPEC%"
    else:
        shell = tmp_path / "custom shell"
        shell.symlink_to("/bin/sh")
        command = 'echo "$0"'
    description, ok, output, error = run_in_fresh_host(tmp_path, command, shell_path=shell)
    assert ok, error
    assert output.strip() == str(shell)
    assert os.path.basename(shell) in description


def test_invalid_shell_path_does_not_fall_back_to_another_interpreter(tmp_path):
    _, ok, _, error = run_in_fresh_host(
        tmp_path, "echo unexpected > marker", shell_path=tmp_path / "missing shell"
    )
    assert not ok and "shell_path" in error
    assert not (tmp_path / "marker").exists()


def test_powershell_as_configured_shell_preserves_unicode(tmp_path):
    powershell = shutil.which("powershell.exe") if os.name == "nt" else shutil.which("pwsh")
    if not powershell:
        pytest.skip("PowerShell is not installed")
    description, ok, output, error = run_in_fresh_host(
        tmp_path, "Write-Output '服务已就绪'", shell_path=powershell
    )
    assert ok and output.strip() == "服务已就绪", (output, error)
    assert "powershell" in description.lower() or "pwsh" in description.lower()


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell")
def test_powershell_as_configured_shell_cannot_prompt_for_input(tmp_path):
    powershell = shutil.which("powershell.exe")
    if not powershell:
        pytest.skip("PowerShell is not installed")
    _, ok, output, error = run_in_fresh_host(
        tmp_path, "try { Read-Host -ErrorAction Stop } catch { 'noninteractive' }",
        shell_path=powershell,
    )
    assert ok and output.strip() == "noninteractive", (output, error)


def test_default_bash_works_without_git_on_path(tmp_path):
    if os.name == "nt":
        bash = Path(os.environ["ProgramFiles"]) / "Git" / "bin" / "bash.exe"
    else:
        bash = Path("/bin/bash")
    if not bash.is_file():
        pytest.skip("no Bash at the standard installation path")
    description, ok, output, error = run_in_fresh_host(
        tmp_path, 'echo "$BASH_VERSION"', PATH=str(tmp_path)
    )
    assert ok and output.strip()[0:1].isdigit(), (output, error)
    assert "bash" in description.lower()


def windows_without_git(tmp_path):
    # Windows rebuilds ProgramFiles from ProgramW6432 when launching a 64-bit process.
    return {name: str(tmp_path) for name in ("PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432", "LOCALAPPDATA")}


@pytest.mark.skipif(os.name != "nt", reason="Windows Bash discovery")
def test_windows_prefers_native_bash_on_path_over_wsl_launcher(tmp_path):
    bash = Path(os.environ["ProgramFiles"]) / "Git" / "usr" / "bin" / "bash.exe"
    if not bash.is_file():
        pytest.skip("requires a native Bash executable")
    system = Path(os.environ["SystemRoot"]) / "System32"
    _, ok, output, error = run_in_fresh_host(
        tmp_path, 'echo "$BASH_VERSION"', PATH=f"{system};{bash.parent}", **windows_without_git(tmp_path)
    )
    assert ok and output.strip()[0:1].isdigit(), (output, error)


@pytest.mark.skipif(os.name != "nt", reason="Windows without Git Bash")
def test_windows_without_git_bash_still_runs_commands(tmp_path):
    description, ok, output, error = run_in_fresh_host(
        tmp_path, "echo %COMSPEC%", PATH=os.path.join(os.environ["SystemRoot"], "System32"),
        **windows_without_git(tmp_path),
    )
    assert "cmd.exe" in description
    assert ok and output.strip().lower().endswith("cmd.exe"), error


def test_external_service_can_be_probed_across_calls(tmp_path):
    # Serve just one request and self-expire even if a test assertion fails.
    root = tmp_path / "项目 with spaces"
    root.mkdir()
    (root / "server.py").write_text(
        "from http.server import HTTPServer, SimpleHTTPRequestHandler\n"
        "from pathlib import Path\n"
        "with HTTPServer(('127.0.0.1', 0), SimpleHTTPRequestHandler) as httpd:\n"
        "    httpd.timeout = 10\n"
        "    Path('port.tmp').write_text(str(httpd.server_port))\n"
        "    Path('port.tmp').rename('port')\n"
        "    httpd.handle_request()\n"
        "Path('done').touch()\n"
    )
    (root / "health").write_text("ready")
    if os.name == "nt" and shutil.which("powershell.exe"):
        launch = (
            'powershell.exe -NoProfile -NonInteractive -Command "Start-Process '
            '-WindowStyle Hidden -FilePath python -ArgumentList server.py '
            '-RedirectStandardOutput log.txt -RedirectStandardError errors.txt"'
        )
    elif shutil.which("tmux"):
        launch = f"tmux -L penhin-{uuid4().hex} new-session -d 'python3 server.py'"
    else:
        pytest.skip("no external process manager available")

    def wait_for(name):
        deadline = time.monotonic() + 5
        while not (root / name).exists():
            assert time.monotonic() < deadline, name
            time.sleep(.02)

    with using_workspace(Workspace(root)):
        launched = run_bash(launch, timeout_seconds=8)
        assert launched.ok, launched.error
        wait_for("port")
        assert run_bash("echo still-available").ok
        port = int((root / "port").read_text())
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        try:
            conn.request("GET", "/health")
            assert conn.getresponse().read() == b"ready"
        finally:
            conn.close()
        wait_for("done")
        with socket.socket() as check:
            check.settimeout(1)
            assert check.connect_ex(("127.0.0.1", port)) != 0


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
