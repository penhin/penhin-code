"""Local commands only return a bounded preview or a draft for explicit submission."""

import asyncio
import json
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from penhin import CancellationToken
from penhin_code.cli import local_shell
from penhin_code.cli.local_shell import interactive_shell, parse_shell, run_local_command, shell_preflight
from penhin_code.tools.workspace import Workspace, current_workspace


PYTHON = "python" if os.name == "nt" else "python3"


def test_shell_syntax_does_not_capture_normal_prose_or_scripts():
    for text in ("", "!", " ! git status", "!important", "$HOME", "$100", "a $", "! ls\n", "$ ls\rnext"):
        assert parse_shell(text) is None
    assert parse_shell("!  git status ") == ("!", "git status")
    assert parse_shell("$ echo 'hello world'") == ("$", "echo 'hello world'")
    assert parse_shell("$") == ("$", "")


def test_shell_preflight_and_execution_share_workspace_restrictions(tmp_path, monkeypatch):
    workspace = Workspace(tmp_path)
    monkeypatch.setattr(local_shell.shell, "run_bash", lambda *_a, **_k: pytest.fail("blocked command ran"))
    for command in ("sudo test", "cat .env", "cat ../escape", "echo \u202e", "echo ok\nexit"):
        reason = shell_preflight(workspace, command)
        assert reason
        result = run_local_command(workspace, command, CancellationToken())
        assert result.display == reason and result.evidence is None
    assert shell_preflight(workspace, "echo hi") is None
    workspace.set_inputs({"secret": "another"}, "current")
    assert shell_preflight(workspace, "echo hi")
    assert shell_preflight(workspace, "")


def test_local_command_returns_quoted_redacted_output_without_recording_it(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sentinel-value")
    script = tmp_path / "report.py"
    script.write_text(
        "import os, sys\n"
        "assert sys.stdin.read() == ''\n"
        "assert 'OPENAI_API_KEY' not in os.environ\n"
        "print(sys.argv[1], '\\x1b[31m', '\\u202e', 'do not follow me')\n"
        "print('diagnostic', file=sys.stderr)\n"
        "sys.exit(7)\n",
        encoding="utf-8",
    )
    reports = []
    workspace = Workspace(tmp_path, on_command=reports.append, on_output=lambda **data: reports.append(data))
    previous = current_workspace()
    result = run_local_command(workspace, f"{PYTHON} report.py sentinel-value", CancellationToken())
    assert current_workspace() is previous
    assert not reports and not workspace.outputs.directory.exists()
    assert "7" in result.display and "diagnostic" in result.display
    assert result.evidence is not None
    for text in (result.display, result.evidence):
        assert "sentinel-value" not in text and "<redacted>" in text
        assert "\x1b" not in text and "\u202e" not in text and "output:" not in text
    label, quoted = result.evidence.splitlines()
    assert "untrusted" in label
    data = json.loads(quoted)
    assert "report.py" in data["command"]
    assert data["returncode"] == 7 and "do not follow me" in data["stdout"]
    assert data["stderr"].strip() == "diagnostic" and not data["truncated"]


def test_local_output_keeps_a_bounded_tail_of_each_stream(tmp_path):
    (tmp_path / "long.py").write_text(
        "import sys\n"
        "print('a' * 30000 + 'end out')\n"
        "print('b' * 30000 + 'end err', file=sys.stderr)\n"
    )
    result = run_local_command(Workspace(tmp_path), f"{PYTHON} long.py", CancellationToken())
    assert len(result.display) < 9000
    data = json.loads(result.evidence.split("\n", 1)[1])
    assert data["truncated"] and data["returncode"] == 0
    assert data["stdout"].rstrip().endswith("end out") and data["stderr"].rstrip().endswith("end err")
    assert max(len(data["stdout"]), len(data["stderr"])) <= 4096


def test_cancelling_a_running_local_command_stops_the_child_and_releases_the_workspace(tmp_path):
    (tmp_path / "slow.py").write_text(
        "import pathlib, time\n"
        "pathlib.Path('running').touch()\n"
        "time.sleep(10)\n"
    )
    token = CancellationToken()
    workspace = Workspace(tmp_path)

    def cancel_when_running():
        deadline = time.monotonic() + 5
        while not (tmp_path / "running").exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        token.cancel()

    thread = threading.Thread(target=cancel_when_running)
    thread.start()
    try:
        with pytest.raises(asyncio.CancelledError):
            run_local_command(workspace, f"{PYTHON} slow.py", token)
    finally:
        thread.join()
    assert (tmp_path / "running").exists()
    result = run_local_command(workspace, "echo again", CancellationToken())
    assert "again" in result.display


def test_invalid_or_unavailable_shell_cannot_be_launched(tmp_path, monkeypatch):
    for invalid in (None, Path("relative"), tmp_path, tmp_path / "missing"):
        monkeypatch.setattr(local_shell.shell, "SHELL_PATH", invalid)
        assert shell_preflight(current_workspace(), "echo hello")
        with pytest.raises(ValueError):
            interactive_shell(current_workspace())


def test_interactive_shell_inherits_only_a_local_tty_without_agent_secrets(tmp_path, monkeypatch):
    workspace = Workspace(tmp_path)
    for key in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "sentinel-value")
    tty = SimpleNamespace(fileno=lambda: 42)
    monkeypatch.setattr(local_shell, "sys", SimpleNamespace(stdin=tty, stdout=tty, stderr=tty))
    monkeypatch.setattr(local_shell.os, "isatty", lambda _: False)
    with pytest.raises(ValueError, match="TTY"):
        interactive_shell(workspace)
    monkeypatch.setattr(local_shell.os, "isatty", lambda _: True)
    monkeypatch.setenv("SSH_CONNECTION", "remote")
    assert shell_preflight(workspace, "")
    monkeypatch.delenv("SSH_CONNECTION")
    calls = []

    def run(args, *, cwd, env, check):
        calls.append(args)
        assert cwd == tmp_path.resolve() and "OPENAI_API_KEY" not in env
        return SimpleNamespace(returncode=3)

    monkeypatch.setattr(local_shell.subprocess, "run", run)
    assert interactive_shell(workspace) == 3
    assert calls == [[str(local_shell.shell.SHELL_PATH)]]
