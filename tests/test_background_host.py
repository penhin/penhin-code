"""Background process evidence and permissions follow the existing coding host."""

import json

import pytest

from penhin import ModelClient
from penhin_code import core_host
from penhin_code.cli import i18n, outputs
from penhin_code.permissions import ApprovalFlow
from penhin_code.tools.shell import task_output, task_stop
from tests.helpers import Provider, call, text


def command_record(state="running"):
    return {
        "task_id": "background-1",
        "call_id": "launch-1",
        "command": "serve",
        "state": state,
        "returncode": None if state == "running" else 0,
        "timeout": False,
        "cancelled": False,
        "duration_seconds": 0,
        "outputs": [],
    }


def test_background_completion_updates_original_report_after_new_task(make_runner):
    runner, _ = make_runner(text("started"), text("another task"))
    runner.run("start service")
    original = runner.report
    record = runner.workspace.on_command
    record(command_record())
    running_snapshot = original.summary()

    runner.run("inspect something else")
    record(command_record("completed"))

    assert runner.report is not original
    assert runner.report.summary()["commands"] == []
    assert original.summary()["commands"] == [command_record("completed")]
    assert json.loads(original.path.read_text())["commands"] == [
        command_record("completed")
    ]
    assert running_snapshot["commands"] == [command_record()]


def test_command_reports_do_not_merge_unrelated_foreground_commands(make_runner):
    runner, _ = make_runner(text())
    runner.run("inspect")
    command = command_record("completed")
    command.pop("task_id")
    runner.workspace.on_command(command)
    runner.workspace.on_command(command)
    assert runner.report.summary()["commands"] == [command, command]


def test_restored_report_and_background_completion_share_current_evidence(make_runner):
    runner, _ = make_runner(text("started"), text("another task"))
    runner.run("start service")
    revision = runner.session.revision
    record = runner.workspace.on_command
    record(command_record())
    original = runner.report

    runner.run("another task")
    runner.restore_session(revision)
    runner.report.record("outputs", {"output": "saved-after-restore"})
    record(command_record("completed"))

    assert runner.report is original
    saved = json.loads(original.path.read_text())
    assert saved["commands"] == [command_record("completed")]
    assert saved["outputs"] == [{"output": "saved-after-restore"}]


@pytest.mark.parametrize("mode", ["default", "auto-review", "full-access"])
def test_background_output_is_readonly_but_planning_still_blocks_it(mode):
    policy = ApprovalFlow()
    arguments = {"task_id": "background-1"}
    kwargs = {"mode": mode, "runtime": None, "workspace": None}
    assert policy.permission(
        task_output, arguments, planning_active=False, **kwargs
    ).kind == "allow"
    assert policy.permission(
        task_output, arguments, planning_active=True, **kwargs
    ).kind == "deny"
    assert policy.permission(
        task_stop, arguments, planning_active=True, **kwargs
    ).kind == "deny"
    assert policy.permission(
        task_stop, arguments, planning_active=False, **kwargs
    ).kind == ("wait" if mode == "default" else "allow")


def test_runner_closes_workspace_even_when_plugin_shutdown_fails(
    make_runner, monkeypatch
):
    runner, _ = make_runner()
    closed = []
    close_workspace = runner.workspace.close

    async def fail_plugins():
        raise RuntimeError("plugin shutdown failed")

    def close_commands():
        closed.append("workspace")
        close_workspace()

    monkeypatch.setattr(runner.plugins, "close", fail_plugins)
    monkeypatch.setattr(runner.workspace, "close", close_commands)
    with pytest.raises(RuntimeError, match="plugin shutdown failed"):
        runner.close()
    runner.close()
    assert closed == ["workspace"]
    with pytest.raises(RuntimeError, match="closed"):
        runner.run("new work")


@pytest.mark.parametrize("language, label", [("en", "running"), ("zh", "运行中")])
def test_report_shows_running_command_without_a_fake_exit_code(
    monkeypatch, language, label
):
    monkeypatch.setattr(i18n, "get_language", lambda: language)
    rendered = outputs.report_text({"status": "complete", "commands": [command_record()]})
    assert f"[{label}]" in rendered
    assert "None" not in rendered


def test_json_exit_returns_stopped_background_command_and_persists_it(tmp_path, capsys):
    command = "python3 -c 'import time; time.sleep(60)'"
    provider = Provider(call(
        "bash", {"command": command, "run_in_background": True}, "launch-1"
    ))
    base = ["--workspace", str(tmp_path), "--model", "offline"]
    core_host.main(
        [*base, "start service"],
        connect=lambda *_: ModelClient(provider, "offline"),
    )
    waiting = json.loads(capsys.readouterr().out)
    assert waiting["status"] == "waiting"

    def see_running_task(request):
        result = json.loads(request.messages[-1]["content"][0]["content"])
        assert result["value"]["data"]["state"] == "running"
        return text("Service started")

    provider = Provider(see_running_task)
    core_host.main(
        [*base, "--session", waiting["session"],
         "--reply", waiting["waiting"]["id"], "--approve"],
        connect=lambda *_: ModelClient(provider, "offline"),
    )
    finished = json.loads(capsys.readouterr().out)
    assert finished["status"] == "complete"
    assert len(finished["report"]["commands"]) == 1
    command = finished["report"]["commands"][0]
    assert command["state"] == "stopped"
    assert command["returncode"] is not None

    core_host.main(["--workspace", str(tmp_path), "--session", waiting["session"], "--status"])
    restored = json.loads(capsys.readouterr().out)
    assert restored["report"]["commands"] == [command]
