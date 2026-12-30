"""Offline interactive adapters share the same report and worker decision loop."""

import json
from queue import Queue
from threading import Event
from uuid import uuid4

import pytest
from penhin import ModelClient
from penhin.cancellation import current_cancellation
from penhin_code.agent.context import WORKER_REPORT_PREFIX
from penhin_code.agent.session import open_session
from penhin_code.application import open_interactive
from penhin_code.config import set_credential_backend
from penhin_code.coordinator.scheduler import Coordinator
from penhin_code.models import ModelManager

from tests.helpers import Provider, call, text
from tests.terminal import run_project, until


@pytest.fixture
def interactive(tmp_path, monkeypatch):
    set_credential_backend("file")
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("MODEL_ID", "offline")
    opened = []

    def start(primary, worker, notify):
        providers = iter([primary])

        def connect(provider, model, **options):
            return ModelClient(next(providers, worker), model, provider_id=provider)

        monkeypatch.setattr(ModelClient, "connect", staticmethod(connect))
        project = Coordinator.open_local(tmp_path, notify=notify)
        session = open_interactive(project, ModelManager(), mode="coordinator",
                                   permission_mode="default", initialize=True)
        opened.append(session)
        return session

    yield start
    for session in opened:
        session.close()


def test_member_questions_permissions_and_final_handoff_share_one_runtime(interactive, tmp_path):
    done = Queue()
    primary = Provider(call("delegate", {"title": "Notes", "task": "Write a note"}),
                       text("Started"), text("Please choose the file"), text("Checked"))
    worker = Provider(call("ask_user", {"questions": [{"question": "Which file?"}]}),
                      call("write", {"path": "note", "content": "ok"}, "write"), text("Saved"))
    session = interactive(primary, worker, done.put)
    project = session.project
    assert session.run("Make a note").text == "Started"
    waiting = done.get(timeout=5)
    member = waiting.id
    assert [info.id for info in project.members()] == [member]
    assert project.can_report(session)
    assert project.process_reports(session).text == "Please choose the file"
    question = project.member_action(member).request
    assert question.id == waiting.request_id and question.message == "Which file?"
    assert not project.has_reports and project.process_reports(session) is None
    for key in (member[:8], session.status().session_id, open_session(tmp_path).id):
        with pytest.raises(ValueError):
            project.reply_member(key, question.id, text="note")
    with pytest.raises(ValueError):
        project.reply_member(member, question.id, approved=True)
    project.reply_member(member, question.id, text="note")
    assert done.get(timeout=5).status == "waiting"
    approval = project.member_action(member).request
    assert approval.kind == "tool_approval" and approval.id != question.id
    # The approval must be presented to the user, never offered to the model.
    assert project.process_reports(session) is None and not project.has_reports
    assert len(primary.requests) == 3
    for key, arguments in (
        (question.id, {"approved": True}), (approval.id, {"text": "1"}),
        (approval.id, {"approved": True, "feedback": "deny"}), (approval.id, {"approved": 1}),
    ):
        with pytest.raises(ValueError):
            project.reply_member(member, key, **arguments)
    assert not (tmp_path / "note").exists()
    project.reply_member(member, approval.id, approved=True)
    with pytest.raises(ValueError):
        project.reply_member(member, approval.id, approved=True)
    assert done.get(timeout=5).status == "complete"
    assert (tmp_path / "note").read_text() == "ok"
    assert project.process_reports(session).text == "Checked"
    assert not project.has_reports and not project.active_count
    report, = json.loads(primary.requests[-1].messages[-1]["content"].removeprefix(WORKER_REPORT_PREFIX))
    assert report["session"] == member and report["report"] == "Saved"
    assert report["evidence"]["changed_files"] == 1


def test_final_report_visible_before_slow_notification_and_held_while_in_solo(interactive):
    entered, release = Event(), Event()

    def notify(info):
        entered.set()
        release.wait(5)

    primary = Provider(text("Received"))
    session = interactive(primary, Provider(text("Ready")), notify)
    project = session.project
    try:
        project.delegate("Report")
        assert entered.wait(5)
        assert project.active_count == 0 and project.has_reports
        session.switch_mode("solo")
        assert not project.can_report(session) and project.process_reports(session) is None
        assert project.has_reports and not primary.requests
        session.switch_mode("coordinator")
        assert project.process_reports(session).text == "Received"
        assert not project.has_reports
    finally:
        release.set()


def test_member_pause_and_restart_require_a_current_checkpoint(interactive):
    entered, finished = Event(), Queue()

    def wait_for_stop(_):
        entered.set()
        assert current_cancellation().wait(5)
        current_cancellation().check()

    session = interactive(Provider(text("Checked")), Provider(wait_for_stop, text("Finished")), finished.put)
    project = session.project
    member = project.delegate("Check")["id"]
    assert entered.wait(5)
    running = project.member_action(member)
    assert running.status == "running" and running.request is None
    with pytest.raises(ValueError):
        project.pause_member(member, expected_revision=running.revision + 1)
    project.pause_member(member, expected_revision=running.revision)
    assert finished.get(timeout=5).status == "paused"
    paused = project.member_action(member)
    assert paused.status == "paused" and not project.has_reports
    with pytest.raises(ValueError):
        project.resume_member(member, expected_revision=paused.revision + 1)
    project.resume_member(member, expected_revision=paused.revision)
    assert finished.get(timeout=5).status == "complete"
    assert project.process_reports(session).text == "Checked"


def test_real_cli_delivers_user_input_before_a_ready_worker_report(tmp_path, monkeypatch):
    release, ready = Event(), Event()
    consumed = []
    process = Coordinator.process_reports

    def observe(project, session, **options):
        if project.can_report(session):
            consumed.append(session.status().session_id)
        return process(project, session, **options)

    def hold(_):
        ready.set()
        assert release.wait(5)
        return text("Started")

    monkeypatch.setattr(Coordinator, "process_reports", observe)
    primary = Provider(call("delegate", {"task": "Check"}), hold, text("User first"), text("Received"))

    async def scenario(terminal, pipe):
        pipe.send_text("Start\r")
        try:
            await until(ready.is_set)
            pipe.send_text("Confirm\x1b\r")
            await until(lambda: terminal._prompt_queue.size == 1 and "Worker ready" in terminal.transcript.render())
        finally:
            release.set()
        await until(lambda: "Received" in terminal.transcript.render())
        assert len(consumed) == 1
        assert primary.requests[2].messages[-1]["content"] == "Confirm"
        assert primary.requests[3].messages[-1]["content"].startswith(WORKER_REPORT_PREFIX)

    run_project(tmp_path, monkeypatch, primary, Provider(text("Worker ready")), scenario)


def test_session_permission_applies_to_only_the_offered_commands(make_runner):
    session, _ = make_runner(
        call("bash", {"command": "printf checked"}, "first"),
        call("bash", {"command": "printf checked"}, "again"),
        call("bash", {"command": "printf changed"}, "other"), text(),
    )
    assert session.run("verify").status == "waiting"
    identifier = session.conversation().permission.id
    for decision in (dict(approved=False, for_session=True), dict(approved=True, for_session=1)):
        with pytest.raises(ValueError):
            session.reply_permission(identifier, **decision)
    assert session.reply_permission(identifier, approved=True, for_session=True).status == "waiting"
    assert session.conversation().permission.payload["arguments"]["command"] == "printf changed"
    assert len(session.report.summary()["commands"]) == 2
    assert session.reply_permission(session.conversation().permission.id, approved=False).status == "complete"


def test_once_only_permission_cannot_be_upgraded(make_runner, tmp_path):
    session, _ = make_runner(call("write", {"path": ".gitmodules", "content": "x"}),
                             text("ASK_USER"), text(), mode="auto-review")
    assert session.run("Create a project file").status == "waiting"
    permission = session.conversation().permission
    assert permission.payload["once_only"] is True
    with pytest.raises(ValueError):
        session.reply_permission(permission.id, approved=True, for_session=True)
    assert session.conversation().permission.id == permission.id
    assert not (tmp_path / ".gitmodules").exists()


@pytest.mark.parametrize("kind", ["project", "project_lock", "owner", "owner_lock", "plan", "plan_lock"])
def test_local_runtime_rejects_redirected_project_state(tmp_path, kind):
    project = Coordinator(tmp_path)
    core = project.open(mode="coordinator")
    directory = project.store.directory
    project.close()
    plan = directory / f".tasks-{uuid4().hex}.json"
    path = {
        "project": project.state.path, "project_lock": project.state.path.with_suffix(".lock"),
        "owner": directory / core.id / "0.json", "owner_lock": directory / core.id / ".lock",
        "plan": plan, "plan_lock": plan.with_suffix(".lock"),
    }[kind]
    target = tmp_path / "outside"
    if path.exists():
        path.rename(target)
    else:
        target.write_text("unchanged")
    original = target.read_bytes()
    try:
        path.symlink_to(target)
    except OSError:
        pytest.skip("File links are unavailable")
    with pytest.raises((ValueError, OSError)):
        Coordinator.open_local(tmp_path)
    assert target.read_bytes() == original
