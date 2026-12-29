"""Exercise the installed host and real file tools across fresh Python processes."""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


OFFLINE_PROVIDER = """
import json
import os
import sys
from penhin import ModelClient
from penhin.models import LLMResponse, LLMUsage

class Provider:
    retry_errors = ()
    def create_message(self, request):
        last = request.messages[-1]["content"]
        if last == "Clarify":
            content = [{"type": "tool_use", "id": "question-1", "name": "ask_user", "input": {
                "questions": [{"question": "Which target?", "options": ["A", "B", "C"]}]}}]
        elif isinstance(last, str):
            content = [{"type": "tool_use", "id": "read-1", "name": "read", "input": {"path": "note.txt"}}]
        elif last[0]["tool_name"] == "read":
            result = json.loads(last[0]["content"])["value"]
            content = [{"type": "tool_use", "id": "edit-1", "name": "edit", "input": {
                "path": "note.txt", "snapshot_id": result["data"]["snapshot_id"], "old": "before", "new": "after"}}]
        else:
            result = json.loads(last[0]["content"])
            content = [{"type": "text", "text": result["error"] or "edited"}]
        return LLMResponse(content, "tool_use" if content[0]["type"] == "tool_use" else "end_turn", LLMUsage())
    def stream_message(self, request, callback):
        result = self.create_message(request)
        for block in result.content:
            if block["type"] == "text":
                callback(block["text"])
        return result
"""

PROGRAM = OFFLINE_PROVIDER + """
from penhin_code import core_host

if os.environ.get("PENHIN_TEST_FAIL_COMMIT"):
    from penhin import FileSessionStore
    save = FileSessionStore.save
    def fail_result_commit(self, state, *, expected_revision):
        if any(isinstance(message["content"], list) and any(
            block.get("tool_name") == "edit" for block in message["content"]
        ) for message in state.messages):
            raise OSError("simulated result save failure")
        return save(self, state, expected_revision=expected_revision)
    FileSessionStore.save = fail_result_commit

raise SystemExit(core_host.main(sys.argv[1:], connect=lambda *args: ModelClient(Provider(), "offline")))
"""


def invoke(workspace, *args, fail_commit=False, expected=0):
    environment = {**os.environ}
    environment.pop("PENHIN_TEST_FAIL_COMMIT", None)
    if fail_commit:
        environment["PENHIN_TEST_FAIL_COMMIT"] = "1"
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            PROGRAM,
            "--workspace",
            str(workspace),
            "--model",
            "offline",
            *args,
        ],
        cwd=workspace,
        env=environment,
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )
    assert completed.returncode == expected, completed.stderr
    return json.loads(completed.stdout) if completed.stdout else completed.stderr


def test_same_approval_can_be_inspected_across_entry_points_without_executing(tmp_path):
    desktop = Path(__file__).resolve().parents[1] / "clients/desktop/host.py"
    note = tmp_path / "note.txt"
    note.write_text("before")
    waiting = invoke(tmp_path, "Update the note")
    identifier = waiting["session"]
    env = dict(os.environ, HOME=str(tmp_path), USERPROFILE=str(tmp_path), NO_COLOR="1", COLUMNS="500")

    def inspect(*args, request=None):
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-X", "utf8", *args],
            input=json.dumps(request) + "\n" if request else "", cwd=tmp_path, env=env,
            encoding="utf-8", capture_output=True, check=True, timeout=15,
        )
        return json.loads(result.stdout)

    command = {"op": "read", "session": identifier}
    saved = inspect(desktop, request=command)
    terminal = inspect("-m", "penhin_code.cli.main", "--inspect-session", identifier, "--events", "0")
    assert saved["status"] == terminal["status"] == waiting["status"] == "waiting"
    assert saved["request"]["id"] == terminal["waiting"]["id"] == waiting["waiting"]["id"]
    assert "arguments" not in saved["request"]
    assert note.read_text() == "before"
    assert invoke(tmp_path, "--session", identifier, "--status")["revision"] == waiting["revision"]

    result = invoke(tmp_path, "--session", identifier, "--reply", saved["request"]["id"], "--approve")
    finished = inspect(desktop, request=command)
    assert finished["status"] == result["status"] == "complete" and finished["request"] is None
    assert finished["turns"][0]["files"] == [["note.txt", 1, 1]]
    assert note.read_text() == "after"


def test_steering_followups_stay_on_the_original_task_timeline(tmp_path, make_runner):
    from clients.desktop.tests.test_host import invoke as desktop
    from penhin_code.agent.session import Steering
    from tests.helpers import call, text

    updates = Steering()

    def on_event(kind, **data):
        if kind == "tool_finished" and data["call"].tool_use_id == "write-1":
            updates.submit("Leave the database alone")
            updates.submit("Only review the CLI")

    runner, _ = make_runner(
        call("write", {"path": "note.txt", "content": "initial"}, "write-1"),
        call("bash", {"command": "echo checked"}, "check-1"),
        text("Done"), text("Separate"), mode="full-access", on_event=on_event,
    )
    with runner.steering(updates):
        assert runner.run("Review the project").status == "complete"
    assert "Leave the database alone" not in runner.report.path.read_text(encoding="utf-8")
    assert "steering" not in runner.report.summary()
    # A separate task can have exactly the same text as the last update.
    assert runner.run("Only review the CLI").text == "Separate"

    saved = desktop(tmp_path, "read", session=runner.core.id)[-1]
    first, second = saved["turns"]
    assert first["question"] == "Review the project"
    assert [block["type"] for block in first["blocks"]] == ["step", "steering", "steering", "step", "text"]
    write, one, two, check, _ = first["blocks"]
    assert write["text"] == "note.txt"
    assert [one["text"], two["text"]] == ["Leave the database alone", "Only review the CLI"]
    assert one["id"] != two["id"]
    assert check["command"] == {"number": 1, "exit_code": 0, "comparison": "same"}
    assert first["task"]["status"] == "complete"
    assert first["task"]["changes"][0]["path"] == "note.txt"
    assert first["task"]["changes"][0]["operation"] == "created"
    assert second["question"] == "Only review the CLI"
    assert second["task"]["status"] == "complete" and second["task"]["changes"] == []


def test_one_saved_report_keeps_command_order_across_entry_points(tmp_path, make_runner):
    from clients.desktop.tests.test_host import invoke as desktop
    from penhin_code.cli.outputs import report_text
    from tests.helpers import call, text

    def change_after_check(_):
        (tmp_path / "note.txt").write_text("external")
        return call("bash", {"command": "exit 7"}, "last")

    runner, _ = make_runner(
        call("bash", {"command": "echo earlier"}, "first"),
        call("write", {"path": "note.txt", "content": "initial"}, "write"),
        call("bash", {"command": "echo checked"}, "check"),
        change_after_check, text(), mode="full-access",
    )
    assert runner.run("inspect").status == "complete"
    saved = runner.report.path.read_bytes()
    session = runner.core.id
    # Later disk contents must not change the comparison for any command.
    (tmp_path / "note.txt").write_text("later")
    snapshot = invoke(tmp_path, "--session", session, "--status")
    summary = snapshot["report"]
    assert summary == runner.report.summary()
    assert snapshot["revision"] == runner.revision
    assert summary["commands_before_last_edit"] == 1
    assert [(row["call_id"], row["returncode"], row.get("edited_files")) for row in summary["commands"]] == [
        ("first", 0, None), ("check", 0, "changed"), ("last", 7, "same"),
    ]
    assert all(len(row["outputs"]) == 2 for row in summary["commands"])
    assert report_text(summary).splitlines() == [
        "Turn ended", "created: note.txt", "Commands: 3 recorded, 2 exited with code 0",
        "2 ran after the last built-in edit (1 exited with code 0)",
        "Edited files changed after #2.", "Earlier tool failures: 1",
    ]
    turn, = desktop(tmp_path, "read", session=session)[-1]["turns"]
    assert turn["task"]["changes"] == summary["changes"]
    assert [block["command"] for block in turn["blocks"] if "command" in block] == [
        {"number": 1, "exit_code": 0, "comparison": "before_edit"},
        {"number": 2, "exit_code": 0, "comparison": "changed"},
        {"number": 3, "exit_code": 7, "comparison": "same"},
    ]
    assert runner.report.path.read_bytes() == saved


def once(workspace, *args):
    program = OFFLINE_PROVIDER + """
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import DummyInput
from prompt_toolkit.output import DummyOutput
from penhin_code import models
from penhin_code.cli.main import run_cli

models.auth_service = lambda: None
def connect(provider, model, **options):
    return ModelClient(Provider(), model, provider_id=provider)
ModelClient.connect = staticmethod(connect)
# EOF at the approval prompt leaves the decision for another client.
with create_app_session(input=DummyInput(), output=DummyOutput()):
    raise SystemExit(run_cli())
"""
    env = dict(os.environ, HOME=str(workspace), USERPROFILE=str(workspace),
               LLM_PROVIDER="openai", MODEL_ID="offline", NO_COLOR="1", COLUMNS="500")
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-X", "utf8", "-c", program, "--once", *args],
        cwd=workspace, env=env, stdin=subprocess.DEVNULL, encoding="utf-8",
        capture_output=True, timeout=15,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


@pytest.mark.parametrize("origin", ["once", "desktop"])
def test_file_approval_can_be_answered_in_the_other_client(tmp_path, origin):
    from clients.desktop.tests.test_host import invoke as desktop

    note = tmp_path / "note.txt"
    note.write_text("before")
    if origin == "once":
        assert "note.txt" in once(tmp_path, "replace")
        item, = desktop(tmp_path, "list")[-1]["sessions"]
        waiting = desktop(tmp_path, "read", session=item["id"])[-1]
    else:
        waiting = desktop(tmp_path, "run", text="replace")[-1]
    session = waiting["session"]
    pending = invoke(tmp_path, "--session", session, "--status")
    assert pending["status"] == waiting["status"] == "waiting"
    assert pending["waiting"]["id"] == waiting["request"]["id"]
    assert note.read_text() == "before"

    if origin == "once":
        result = desktop(tmp_path, "reply", session=session,
                         request=pending["waiting"]["id"], decision="approve")[-1]
        assert result["status"] == "complete"
    else:
        # --once consumes this as the pending reply, without starting a new turn.
        assert "permission_denied" in once(tmp_path, "4", "--resume", session)

    saved = desktop(tmp_path, "read", session=session)[-1]
    status = invoke(tmp_path, "--session", session, "--status")
    turn, = saved["turns"]
    assert turn["question"] == "replace"
    assert saved["status"] == status["status"] == status["report"]["status"] == "complete"
    assert saved["request"] is status["waiting"] is None
    assert turn["task"]["changes"] == status["report"]["changes"]
    if origin == "once":
        assert note.read_text() == "after"
        assert turn["files"] == [["note.txt", 1, 1]]
        assert turn["task"]["changes"][0]["operation"] == "modified"
    else:
        assert note.read_text() == "before"
        assert turn["files"] == turn["task"]["changes"] == []
        failure, = status["report"]["failures"]
        assert failure["error"] == "permission_denied"


@pytest.mark.parametrize("decision", ["approve", "deny", "stale"])
def test_file_edit_approval_survives_process_restart(tmp_path, decision):
    document = tmp_path / "note.txt"
    document.write_text("before", encoding="utf-8")
    waiting = invoke(tmp_path, "Update the note")
    assert waiting["status"] == "waiting"
    assert waiting["waiting"]["payload"]["arguments"]["new"] == "after"
    assert document.read_text() == "before"
    status = invoke(tmp_path, "--session", waiting["session"], "--status")
    assert status["waiting"] == waiting["waiting"]
    if decision == "stale":
        document.write_text("changed externally", encoding="utf-8")
    result = invoke(
        tmp_path,
        "--session",
        waiting["session"],
        "--reply",
        waiting["waiting"]["id"],
        "--deny" if decision == "deny" else "--approve",
    )
    assert result["status"] == "complete"
    assert (
        document.read_text()
        == {"approve": "after", "deny": "before", "stale": "changed externally"}[
            decision
        ]
    )
    assert (
        result["text"]
        == {
            "approve": "edited",
            "deny": "permission_denied",
            "stale": "invalid_edit",
        }[decision]
    )
    if decision == "stale":
        failure, = result["report"]["failures"]
        assert failure["error"] == "permission_denied"
        assert failure["detail"]["meta"]["origin"] == "edit_preflight"
    # Reopening a finished conversation must not assign later user edits to it.
    (tmp_path / "personal.txt").write_text("created later")
    session = ("--session", waiting["session"])
    before = invoke(tmp_path, *session, "--status")
    reopened = invoke(tmp_path, *session)
    assert reopened["text"] == result["text"]
    for snapshot in (before, reopened, invoke(tmp_path, *session, "--status")):
        assert snapshot["status"] == "complete"
        assert snapshot["revision"] == result["revision"]
        assert snapshot["report"] == result["report"]


def test_completed_edit_with_failed_save_requires_manual_reconciliation(tmp_path):
    document = tmp_path / "note.txt"
    document.write_text("before", encoding="utf-8")
    waiting = invoke(tmp_path, "Update the note")
    failure = invoke(
        tmp_path,
        "--session",
        waiting["session"],
        "--reply",
        waiting["waiting"]["id"],
        "--approve",
        fail_commit=True,
        expected=1,
    )
    assert "simulated result save failure" in failure
    assert document.read_text() == "after"
    status = invoke(tmp_path, "--session", waiting["session"], "--status")
    assert status["status"] == "interrupted" and status["executing"] == "edit-1"
    assert status["request"] is None and status["recovery"]["call_id"] == "edit-1"
    failure = invoke(tmp_path, "--session", waiting["session"], "--resolve",
                     waiting["waiting"]["id"], "--result", '{"value":"wrong id"}', expected=1)
    assert "interrupted call" in failure
    assert invoke(tmp_path, "--session", waiting["session"], "--status") == status
    failure = invoke(tmp_path, "--session", waiting["session"], expected=1)
    assert "InterruptedTool" in failure
    recorded = invoke(
        tmp_path,
        "--session",
        waiting["session"],
        "--resolve",
        "edit-1",
        "--result",
        '{"value":"verified file contains after"}',
    )
    assert recorded["status"] == "pending"
    assert invoke(tmp_path, "--session", waiting["session"])["text"] == "edited"
    assert document.read_text() == "after"


def test_session_cannot_be_resumed_in_another_workspace(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    (first / "note.txt").write_text("before", encoding="utf-8")
    waiting = invoke(first, "Update the note")
    failure = invoke(
        second,
        "--session",
        waiting["session"],
        "--status",
        "--state-dir",
        str(first / ".penhin" / "core-sessions"),
        expected=1,
    )
    assert "another workspace" in failure


def test_json_clarification_can_be_answered_across_processes(tmp_path, monkeypatch):
    # Redirected stdout can use a legacy Windows code page even for bilingual prompts.
    monkeypatch.setenv("PYTHONIOENCODING", "cp1252")
    waiting = invoke(tmp_path, "Clarify")
    assert waiting["request"]["kind"] == "question"
    status = invoke(tmp_path, "--session", waiting["session"], "--status")
    assert status["request"] == waiting["request"]
    free_text = invoke(
        tmp_path,
        "--session",
        waiting["session"],
        "--reply",
        waiting["request"]["id"],
        "--answer",
        "4",
    )
    assert free_text["status"] == "waiting" and free_text["request"]["kind"] == "text"
    completed = invoke(
        tmp_path,
        "--session",
        waiting["session"],
        "--reply",
        free_text["request"]["id"],
        "--answer",
        "Custom target",
    )
    assert completed["status"] == "complete"
    assert completed["request"] is None


@pytest.mark.parametrize("kind", ["question", "plan_review"])
def test_saved_reply_needs_one_explicit_continuation_across_clients(tmp_path, make_runner, monkeypatch, kind):
    from clients.desktop.tests.test_host import invoke as desktop
    from penhin_code.cli import main as cli
    from tests.helpers import call, text

    plan = kind == "plan_review"
    response = text('{"content":"Inspect the workspace"}') if plan else call(
        "ask_user", {"questions": [{"question": "Which target?", "options": ["A", "B"]}]},
    )
    runner, provider = make_runner(response)
    if plan:
        runner.start_planning()
    runner.run("inspect")
    session = runner.core.id
    request = runner.input_request
    assert request.kind == kind and not runner.can_start_task
    assert runner.unfinished == (not plan)
    waiting = invoke(tmp_path, "--session", session, "--status")
    saved = desktop(tmp_path, "read", session=session)[-1]
    assert waiting["status"] == saved["status"] == "waiting"
    assert waiting["request"] == saved["request"] and saved["request"]["id"] == request.id
    assert desktop(tmp_path, "continue", session=session)[-1]["type"] == "error"

    # Simulate exiting between the durable answer and the next core step.
    if plan:
        runner.accept_planning_reply("1")
    else:
        runner.accept_clarification_reply("1")
    assert runner.input_request is None and runner.unfinished and not runner.can_start_task
    revision = runner.revision
    report = runner.report.path.read_bytes()
    terminal = []
    monkeypatch.setattr(cli.ui, "print_json", terminal.append)
    cli.print_session_inspect(session, workspace=tmp_path, event_limit=0)
    pending = invoke(tmp_path, "--session", session, "--status")
    saved = desktop(tmp_path, "read", session=session)[-1]
    assert terminal[0]["status"] == pending["status"] == saved["status"] == "pending"
    assert terminal[0]["waiting"] == pending["waiting"] == waiting["waiting"]
    assert pending["request"] is saved["request"] is None
    assert desktop(tmp_path, "run", session=session, text="new")[-1]["type"] == "error"
    assert desktop(tmp_path, "archive", session=session)[-1]["type"] == "error"
    monkeypatch.setattr(cli, "_continue_task", lambda: False)
    assert cli.drive_session(runner) is None
    assert len(provider.requests) == 1 and pending["revision"] == revision
    assert runner.report.path.read_bytes() == report

    resumed = desktop(tmp_path, "continue", session=session)[-1]
    assert resumed["status"] == "complete" and resumed["request"] is None
    assert resumed["turns"][0]["task"]["id"] == runner.report.path.stem
    assert desktop(tmp_path, "continue", session=session)[-1]["type"] == "error"
    assert invoke(tmp_path, "--session", session, "--status")["status"] == "complete"


def test_approval_ids_and_new_queries_cannot_answer_the_wrong_request(tmp_path):
    from clients.desktop.tests.test_host import invoke as desktop

    note = tmp_path / "note.txt"
    note.write_text("before")
    waiting = invoke(tmp_path, "Update the note")
    session = waiting["session"]
    request = waiting["request"]["id"]
    permission = waiting["waiting"]["id"]
    assert permission != request
    assert "pending permission" in invoke(tmp_path, "--session", session, "--reply", request,
                                          "--approve", expected=1)
    assert "pending host question" in invoke(tmp_path, "--session", session, "--reply", request,
                                             "--answer", "1", expected=1)
    assert desktop(tmp_path, "reply", session=session, request=request, decision="approve")[-1]["type"] == "error"
    report, = (tmp_path / ".penhin/reports" / session).glob("*.json")
    original = report.read_bytes()
    (tmp_path / "outside-change").touch()
    assert invoke(tmp_path, "--session", session, "1")["request"] == waiting["request"]
    assert report.read_bytes() == original
    assert invoke(tmp_path, "--session", session, "--status")["revision"] == waiting["revision"]
    assert note.read_text() == "before"


@pytest.mark.parametrize("outcome", ["cancelled", "limit"])
def test_paused_attempt_and_resumable_checkpoint_have_distinct_status(tmp_path, make_runner, outcome):
    from clients.desktop.tests.test_host import invoke as desktop
    from tests.helpers import call

    runner, _ = make_runner(call("read", {"path": "."}))
    runner.agent.max_turns = 1
    if outcome == "cancelled":
        runner.on_event = lambda kind, **_: runner.cancel() if kind == "tool_finished" else None
    attempt = runner.run("inspect")
    assert runner.snapshot(attempt)["status"] == outcome
    session = runner.core.id
    checkpoint = invoke(tmp_path, "--session", session, "--status")
    row, = desktop(tmp_path, "list")[-1]["sessions"]
    assert checkpoint["status"] == row["status"] == "pending"
    assert checkpoint["report"]["status"] == row["outcome"] == outcome
    original = runner.report.path.read_bytes()
    (tmp_path / "outside-change").touch()
    failure = invoke(tmp_path, "--session", session, "another task", expected=1)
    assert "pending turn" in failure
    assert runner.report.path.read_bytes() == original
    assert invoke(tmp_path, "--session", session, "--status")["revision"] == checkpoint["revision"]
    assert desktop(tmp_path, "archive", session=session)[-1]["type"] == "error"


def test_archived_solo_requires_desktop_restore_but_accepts_new_json_task(tmp_path):
    from clients.desktop.tests.test_host import invoke as desktop

    session = desktop(tmp_path, "run", text="original")[-1]["session"]
    desktop(tmp_path, "archive", session=session)
    assert desktop(tmp_path, "run", session=session, text="new")[-1]["type"] == "error"
    assert invoke(tmp_path, "--session", session, "--status")["status"] == "complete"
    assert desktop(tmp_path, "list")[-1]["archived"][0]["id"] == session
    assert invoke(tmp_path, "--session", session, "Clarify")["status"] == "waiting"
    catalog = desktop(tmp_path, "list")[-1]
    assert catalog["archived"] == [] and catalog["sessions"][0]["id"] == session


def test_another_process_can_invalidate_an_action_before_run_or_reply(tmp_path, make_runner):
    from penhin import SessionConflict
    from clients.desktop.tests.test_host import invoke as desktop

    idle, first = make_runner()
    start = idle.next_action()
    assert start.can_start_task
    session = start.session_id
    waiting = desktop(tmp_path, "run", session=session, text="shell only")[-1]
    stale, second = make_runner(session_id=session)
    approval = stale.next_action()
    assert approval.request.kind == "tool_approval" and approval.revision > start.revision
    before = stale.report.path.read_bytes()
    with pytest.raises(SessionConflict):
        idle.run("bypass the wait")
    assert stale.report.path.read_bytes() == before

    permission = waiting["request"]["id"]
    finished = desktop(tmp_path, "reply", session=session, request=permission, decision="approve")[-1]
    assert finished["status"] == "complete"
    published = stale.report.path.read_bytes()
    output = tmp_path / "from-shell.txt"
    written = output.read_bytes()
    assert written.strip() == b"private-argument"
    saved = invoke(tmp_path, "--session", session, "--status")
    assert saved["revision"] > approval.revision and len(saved["report"]["commands"]) == 1
    with pytest.raises(SessionConflict):
        stale.resume(approval.request.id, "1")
    with pytest.raises(SessionConflict):
        stale.reply_permission(permission, approved=False)
    assert first.requests == second.requests == []
    assert output.read_bytes() == written
    assert stale.report.path.read_bytes() == published
    assert invoke(tmp_path, "--session", session, "--status") == saved


def test_durable_permission_cannot_be_answered_as_a_stale_plan(tmp_path):
    from clients.desktop.tests.test_host import invoke as desktop
    from penhin_code.agent.session import open_session

    note = tmp_path / "note.txt"
    note.write_text("before")
    waiting = invoke(tmp_path, "Update the note")
    session = waiting["session"]
    core = open_session(tmp_path, session)
    core.update_metadata(planning={"awaiting": "approval", "content": "old plan"})
    status = invoke(tmp_path, "--session", session, "--status")
    saved = desktop(tmp_path, "read", session=session)[-1]
    assert status["request"]["kind"] == saved["request"]["kind"] == "tool_approval"
    assert saved["request"]["id"] == waiting["waiting"]["id"]
    assert "pending host question" in invoke(
        tmp_path, "--session", session, "--reply", status["request"]["id"], "--answer", "1", expected=1,
    )
    assert note.read_text() == "before"
    assert invoke(tmp_path, "--session", session, "--status")["revision"] == core.revision
