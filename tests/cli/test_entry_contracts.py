"""Public command streams and exit codes, without a terminal or user credentials."""

import json
import os
import subprocess
import sys

import pytest

from tests.test_core_host import PROGRAM


CLI = "penhin_code.cli.main"
CORE = "penhin_code.core_host"


@pytest.fixture
def invoke(tmp_path):
    home = tmp_path / "home"
    (home / ".penhin").mkdir(parents=True)
    (home / ".penhin/config.json").write_text('{"credential_backend":"file"}', encoding="utf-8")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    environment = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT") if k in os.environ}
    environment.update(HOME=str(home), USERPROFILE=str(home), NO_COLOR="1", COLUMNS="200")
    environment.update(TMPDIR=str(tmp_path), TMP=str(tmp_path), TEMP=str(tmp_path))

    def run(*args, expected=0):
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-X", "utf8", *args],
            cwd=workspace, env=environment, stdin=subprocess.DEVNULL,
            encoding="utf-8", capture_output=True, timeout=15,
        )
        assert result.returncode == expected, result.stderr
        return result

    return run


@pytest.mark.parametrize(("module", "args", "code", "message"), [
    (CLI, ["help"], 0, "--once"),
    (CLI, ["--sessions"], 0, "No conversations in this workspace."),
    (CLI, ["--once", "/help"], 0, "/help List commands"),
    (CLI, ["--once", "/unregistered"], 0, "Unknown command: /unregistered"),
    (CLI, ["--inspect-session", "missing"], 1, "Session inspect failed"),
    (CLI, ["--once", "q", "--mode", "coordinator"], 2, "Coordinator requires an interactive terminal"),
    (CORE, ["--status"], 2, "require --session"),
    (CORE, ["hello"], 2, "--model is required"),
    (CORE, ["--session", "missing", "--status"], 1, "ValueError: Session ID is missing"),
])
def test_offline_command_streams(invoke, module, args, code, message):
    result = invoke("-m", module, *args, expected=code)
    if code:
        assert result.stdout == ""
        assert message in result.stderr
    else:
        assert message in result.stdout
        assert result.stderr == ""


def test_both_entry_points_list_capabilities_as_json(invoke):
    cli, core = (invoke("-m", module, "--list-capabilities") for module in (CLI, CORE))
    assert cli.stderr == core.stderr == ""
    capabilities = json.loads(core.stdout)["capabilities"]
    assert isinstance(capabilities, list)
    assert json.loads(cli.stdout) == {"capabilities": capabilities}


def test_once_joins_plain_text_before_reporting_a_missing_connection(invoke):
    result = invoke("-m", CLI, "--once", "hello", "there", expected=1)
    assert "hello there" in result.stdout
    assert "AuthenticationRequired" in result.stderr


def test_json_execution_keeps_progress_on_stderr_and_status_is_quiet(tmp_path, invoke):
    note = tmp_path / "workspace" / "note.txt"
    note.write_text("before", encoding="utf-8")
    offline = ("-c", PROGRAM, "--model", "offline")
    started = invoke(*offline, "Update the note")
    waiting = json.loads(started.stdout)
    assert waiting["status"] == "waiting"
    assert started.stderr == f"Session: {waiting['session']}\n"

    session = ("--session", waiting["session"])
    finished = invoke(*offline, *session, "--reply", waiting["waiting"]["id"], "--deny")
    result = json.loads(finished.stdout)
    assert result["status"] == "complete" and result["text"] == "permission_denied"
    assert finished.stderr == started.stderr + result["text"]

    status = invoke("-m", CORE, *session, "--status")
    assert status.stderr == ""
    snapshot = json.loads(status.stdout)
    assert snapshot["text"] == ""
    assert isinstance(snapshot["context"], dict)
    for field in ("session", "revision", "status", "waiting", "executing", "report", "recovery", "request"):
        assert snapshot[field] == result[field]
    assert note.read_text(encoding="utf-8") == "before"
