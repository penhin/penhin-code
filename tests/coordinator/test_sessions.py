"""Exercise project conversations through the host, using offline model providers."""

import json
from queue import Queue
from threading import Barrier, Event, Semaphore

import pytest
from penhin import ModelClient
from penhin_code.agent.session import Session
from penhin_code.cli import ui
from penhin_code.cli.commands import CommandRouter

from tests.helpers import Provider, call, text


def test_restored_report_cannot_answer_questions_from_an_expired_batch(open_project):
    project = open_project().project

    def actions():
        return {tool.name for tool in project.turn_tools(worker_report=True)}

    with project.worker_reports([]):
        assert "answer_worker" in actions()
        assert actions().isdisjoint({"stop_session", "remember_project", "resume_session"})
    assert "answer_worker" not in actions()
    assert "list_sessions" in actions()


def test_mode_switch_returns_to_each_conversation_and_remembers_workspace(open_project, tmp_path):
    router = CommandRouter()
    session = open_project()
    solo = session.status().session_id
    session.rename("original")
    assert session.mode == "solo"
    assert router.dispatch("/mode coordinator", session)
    main = session.status().session_id
    assert main != solo and session.mode == "coordinator"
    session.rename("planning the release")
    router.dispatch("/mode solo", session)
    assert session.status().name == "original"
    router.dispatch("/mode coordinator", session)
    assert session.status().session_id == main
    session.close()

    reopened = open_project()
    assert reopened.mode == "coordinator"
    assert reopened.status().name == "planning the release"
    assert open_project(root=tmp_path / "other").mode == "solo"
    router.dispatch("/mode solo", reopened)
    assert reopened.status().session_id == solo


def test_mode_system_cards_show_only_successful_transitions(open_project, monkeypatch):
    session = open_project()
    router = CommandRouter()
    transcript = ui.Transcript()
    monkeypatch.setattr(ui, "active_terminal", transcript)
    monkeypatch.setattr(ui, "prompt_select", lambda *args, **kwargs: "solo")

    router.dispatch("/mode coordinator", session)
    router.dispatch("/mode", session)
    router.dispatch("/mode solo", session)
    router.dispatch("/mode invalid", session)

    assert [(card.kind, card.content) for card in transcript.cards[:-1]] == [
        ("mode", "Mode Changed: Solo -> Coordinator"),
        ("mode", "Mode Changed: Coordinator -> Solo"),
        ("mode", "Mode: Solo"),
    ]
    assert transcript.cards[-1].kind == "error"
    assert session.mode == "solo"


def test_mode_cards_distinguish_a_change_from_reselection_or_failure(open_project, monkeypatch):
    session = open_project()
    router = CommandRouter()
    terminal = ui.TerminalInterface(lambda _: None)
    monkeypatch.setattr(ui, "active_terminal", terminal)
    monkeypatch.setattr(ui, "get_language", lambda: "zh")
    try:
        router.dispatch("/mode coordinator", session)
        router.dispatch("/mode coordinator", session)
        router.dispatch("/mode invalid", session)
        assert [card.content for card in terminal.cards[:-1]] == [
            "工作模式已切换：Solo -> Coordinator", "工作模式：Coordinator",
        ]
        assert terminal.cards[-1].kind == "error"
        assert terminal.transcript.render().count("◇ 工作模式") == 2
    finally:
        terminal.close()


def test_coordinator_delegates_in_parallel_and_remains_responsive(open_project, monkeypatch):
    started = Barrier(3)
    finish = Event()
    completed = Queue()
    workers = []

    def inspect(request):
        started.wait(5)
        assert finish.wait(5)
        return text("report for " + request.messages[-1]["content"])

    def connect(provider, model, **options):
        worker = Provider(inspect)
        workers.append(worker)
        return ModelClient(worker, model, provider_id=provider)

    monkeypatch.setattr(ModelClient, "connect", staticmethod(connect))
    primary = Provider(
        call("delegate", {"task": "Review login"}, "first") +
        call("delegate", {"task": "Review CI"}, "second"),
        text("Both started"), text("I'm still here"),
    )
    session = open_project(provider=primary, notify=completed.put)
    session.switch_mode("coordinator")
    try:
        assert session.run("Review two areas").text == "Both started"
        started.wait(5)
        assert session.run("Are you there?").text == "I'm still here"
        session.switch_mode("solo")
    finally:
        finish.set()
    results = [completed.get(timeout=5), completed.get(timeout=5)]
    assert {r.summary for r in results} == {"report for Review login", "report for Review CI"}
    assert len({r.id for r in results}) == 2
    assert all(r.status == "complete" for r in results)
    assert all("Review two areas" not in str(w.requests[0].messages) for w in workers)
    assert all("delegate" not in {t["name"] for t in w.requests[0].tools} for w in workers)
    assert not {"edit", "write", "bash", "show_session"} & {item["name"] for item in primary.requests[0].tools}
    assert "delegate" not in {item.name for item in session.tools}


def test_coordinator_sees_recent_thread_status_without_copying_the_conversation(open_project, monkeypatch):
    finished = Queue()
    worker = Provider(text("Detailed results stay in the thread"))
    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(worker, model, provider_id=provider)
    ))
    primary = Provider(text("Yes"), text("Solo"))
    session = open_project(provider=primary, notify=finished.put)
    session.switch_mode("coordinator")
    session.project.delegate("Private request details", title="Login")
    info = finished.get(timeout=5)
    session.run("Can you continue with that?")
    messages = str(primary.requests[0].messages)
    assert info.id in messages and "Login" in messages and "complete" in messages
    assert "Detailed results" not in messages and "Private request" not in messages
    session.switch_mode("solo")
    session.run("Something else")
    assert info.id not in str(primary.requests[1].messages)


def test_restart_recalls_thread_ids_and_live_status_without_replaying_history(open_project, monkeypatch):
    finished = Queue()
    worker = Provider(text("Detailed analysis"), call("ask_user", {"questions": [{"question": "Which input?"}]}))
    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(worker, model, provider_id=provider)
    ))
    setup = open_project(provider=Provider(), notify=finished.put)
    setup.switch_mode("coordinator")
    setup.project.delegate("Private request", title="Earlier")
    earlier = finished.get(timeout=5)
    setup.project.delegate("Another private request", title="Latest")
    latest = finished.get(timeout=5)
    setup.close()

    primary = Provider(text("Waiting for input"))
    restored = open_project(provider=primary)
    restored.run("What needs me?")
    messages = str(primary.requests[0].messages)
    assert messages.index(latest.id) < messages.index(earlier.id)
    assert "waiting" in messages and "complete" in messages
    assert "Earlier" in messages and "Latest" in messages
    assert "Detailed analysis" not in messages and "Private request" not in messages
    assert "Which input?" not in messages
    assert restored.project.input_request(latest.id).id == latest.request_id
    assert len(worker.requests) == 2


def test_archive_is_reversible_and_search_finds_an_old_assignment_without_copying_it(
    open_project, monkeypatch,
):
    done = Queue()
    worker = Provider(text("Detailed findings"), text("Separate result"), text("Updated findings"))
    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(worker, model, provider_id=provider)
    ))
    setup = open_project(provider=Provider(), notify=done.put)
    setup.switch_mode("coordinator")
    setup.project.delegate("Audit Δelta format, internal details", title="Review")
    original = done.get(timeout=5)
    setup.project.delegate("Audit something else", title="Review")
    other = done.get(timeout=5)
    setup.close()

    archive = Provider(
        call("archive_session", {"session_id": original.id}),
        call("list_sessions", {}, "open"),
        text("Archived"),
    )
    session = open_project(provider=archive)
    session.run("Archive the earlier review")
    assert not archive.requests[1].messages[-1]["content"][0]["is_error"]
    listed = json.loads(archive.requests[2].messages[-1]["content"][0]["content"])["value"]
    assert [item["id"] for item in listed if item["managed"]] == [other.id]
    session.close()

    def follow_up(request):
        matches = json.loads(request.messages[-1]["content"][0]["content"])["value"]
        assert len(matches) == 1 and matches[0]["archived"]
        assert "internal details" not in str(matches) and "Detailed findings" not in str(matches)
        return call("delegate", {"session_id": matches[0]["id"], "task": "Recheck"}, "reopen")

    primary = Provider(call("list_sessions", {"query": "δELTA", "include_archived": True}, "search"),
                       follow_up, text("Reopened"))
    restored = open_project(provider=primary, notify=done.put)
    assert [item["id"] for item in restored.project.recent_threads()] == [other.id]
    restored.run("Recheck the old format")
    assert done.get(timeout=5).id == original.id
    assert "Detailed findings" in str(worker.requests[-1].messages)
    assert "Separate result" not in str(worker.requests[-1].messages)
    assert not restored.project.thread(original.id).archived
    assert restored.project.recent_threads()[0]["id"] == original.id


def test_can_find_read_and_continue_solo_without_resuming_pending_work(open_project, monkeypatch, tmp_path):
    done = Queue()
    old = open_project(provider=Provider(text("the old answer")))
    old.run("earlier request")
    identifier = old.status().session_id
    old.close()
    paused = open_project(provider=Provider(call("bash", {"command": "printf waiting"})))
    paused.run("unfinished work")
    paused_id = paused.status().session_id
    paused.close()
    other = open_project(root=tmp_path / "another")
    other.rename("Other project")
    primary = Provider(
        call("list_sessions", {}),
        call("inspect_session", {"session_id": identifier[:8]}, "inspect"),
        call("delegate", {"session_id": identifier, "task": "continue"}, "send"),
        text("started"),
    )
    worker = Provider(text("finished"))
    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(worker, model, provider_id=provider)
    ))
    session = open_project(provider=primary, notify=done.put)
    session.switch_mode("coordinator")
    session.run("Continue earlier request")
    assert identifier in str(primary.requests[1].messages)
    assert "the old answer" in str(primary.requests[2].messages)
    assert done.get(timeout=5).id == identifier
    assert "earlier request" in str(worker.requests[0].messages)
    assert "Other project" not in str(primary.requests[1].messages)
    with pytest.raises(ValueError, match="pending|paused"):
        session.project.delegate("proceed", session_id=paused_id)
    assert session.project.input_request(paused_id).kind == "tool_approval"
    with pytest.raises(ValueError):
        session.project.delegate("loop", session_id=session.status().session_id)


def test_waits_stay_bound_to_their_session_across_mode_switch_and_restart(open_project, monkeypatch, tmp_path):
    done = Queue()
    worker = Provider(
        call("ask_user", {"questions": [{"question": "File name?"}]}),
        call("edit", {"creates": [{"path": "note", "content": "ok"}]}, "write"),
        text("written"),
    )
    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(worker, model, provider_id=provider)
    ))
    primary = Provider(call("delegate", {"task": "create note"}), text("started"))
    session = open_project(provider=primary, notify=done.put)
    session.switch_mode("coordinator")
    session.run("Write a note")
    info = done.get(timeout=5)
    question = session.project.input_request(info.id)
    assert question.message == "File name?"
    session.switch_mode("solo")
    session.project.reply(info.id, question.id, "note")
    assert done.get(timeout=5).status == "waiting"
    assert not (tmp_path / "note").exists()
    session.switch_mode("coordinator")
    session.close()

    reopened = open_project(provider=primary, notify=done.put)
    project = reopened.project
    approval = project.input_request(info.id)
    assert approval.kind == "tool_approval" and "+ok" in approval.message
    with pytest.raises(ValueError, match="idle"):
        project.archive(info.id)
    assert project.input_request(info.id).id == approval.id
    with pytest.raises(ValueError, match="stale"):
        project.reply(info.id, question.id, "1")
    assert not (tmp_path / "note").exists()
    project.reply(info.id, approval.id, "permission.allow_once")
    assert done.get(timeout=5).summary == "written"
    assert (tmp_path / "note").read_text() == "ok"


def test_shutdown_pauses_running_and_queued_tasks_until_explicit_resume(open_project, monkeypatch):
    from penhin.cancellation import current_cancellation

    ready, finished = Queue(), Queue()
    restarting = Event()

    def respond(request):
        if restarting.is_set():
            return text("resumed " + request.messages[-1]["content"])
        ready.put(True)
        assert current_cancellation().wait(5)
        current_cancellation().check()

    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(Provider(respond), model, provider_id=provider)
    ))
    session = open_project(provider=Provider())
    session.switch_mode("coordinator")
    ids = [session.project.delegate(f"task {number}")["id"] for number in range(5)]
    for _ in range(4):
        ready.get(timeout=5)
    session.close()

    restarting.set()
    provider = Provider(
        call("list_sessions", {}),
        call("resume_session", {"session_id": ids[0]}, "resume"),
        text("Continuing the first task"),
    )
    restored = open_project(provider=provider, notify=finished.put)
    saved = {item.id: item.status for item in restored.project.sessions()}
    assert all(saved[key] == "paused" for key in ids)
    assert {item["id"]: item["status"] for item in restored.project.recent_threads()} == dict.fromkeys(ids, "paused")
    assert finished.empty()
    restored.run("Continue task zero")
    assert "task 0" in str(provider.requests[1].messages)
    assert finished.get(timeout=5).summary == "resumed task 0"
    restored.project.resume(ids[4])
    assert finished.get(timeout=5).summary == "resumed task 4"
    assert all(len(restored.project.conversation(ids[index])) == 2 for index in (0, 4))
    assert restored.project.thread(ids[1]).status == "paused"


def test_queued_work_can_be_reordered_and_stopped_without_waiting_for_a_slot(
    open_project, monkeypatch,
):
    started, finished = Queue(), Queue()
    release = Semaphore(0)
    draining = Event()

    def work(request):
        started.put(request.messages[-1]["content"])
        if not draining.is_set():
            assert release.acquire(timeout=5)
        return text("done")

    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(Provider(work), model, provider_id=provider)
    ))
    session = open_project(provider=Provider(), notify=finished.put)
    session.switch_mode("coordinator")
    project = session.project
    try:
        ids = [project.delegate(f"task {index}")["id"] for index in range(7)]
        for _ in range(4):
            started.get(timeout=5)
        project.stop(ids[5])
        assert finished.get(timeout=1).status == "paused"
        project.prioritize(ids[6])
        release.release()
        assert started.get(timeout=5) == "task 6"
        assert project.conversation(ids[5]) == []
    finally:
        draining.set()
        release.release(6)


def test_worker_can_finish_even_if_progress_rendering_breaks(open_project, monkeypatch):
    done = Queue()
    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(Provider(text("done")), model, provider_id=provider)
    ))
    session = open_project(provider=Provider(), notify=done.put)
    session.switch_mode("coordinator")

    def unavailable(_):
        raise RuntimeError("display closed during repaint")

    session.project.progress = unavailable
    submitted = session.project.delegate("keep running")
    assert done.get(timeout=5).id == submitted["id"]
    assert not session.project.active_count


def test_switching_to_solo_preserves_a_previous_solo_now_running_as_a_worker(open_project, monkeypatch):
    started, release = Event(), Event()

    def respond(request):
        started.set()
        assert release.wait(5)
        return text("done")

    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(Provider(respond), model, provider_id=provider)
    ))
    session = open_project(provider=Provider())
    original = session.status().session_id
    session.switch_mode("coordinator")
    try:
        session.project.delegate("use my last Solo session", session_id=original)
        assert started.wait(5)
        with pytest.raises(ValueError, match="running"):
            session.switch_mode("solo", original)
        assert session.mode == "coordinator"
        session.switch_mode("solo")
        assert session.status().session_id != original
        assert session.project.active_count == 1
    finally:
        release.set()


def test_cannot_run_project_conversation_as_unrestricted_solo(open_project, tmp_path):
    from penhin_code.agent.session import open_session

    session = open_project()
    session.switch_mode("coordinator")
    main = session.status().session_id
    session.close()
    model = ModelClient(Provider(text("unexpected")), "offline")
    restored = Session(open_session(tmp_path, main), model, permission_mode="full-access")
    try:
        with pytest.raises(ValueError, match="Coordinator"):
            restored.run("should not bypass the coordinator tool set")
    finally:
        restored.close()
        model.close()


def test_inspecting_a_session_shares_public_messages_only(open_project):
    old = open_project(provider=Provider([
        {"type": "reasoning", "text": "private trace"}, *text("public result"),
    ]))
    old.run("review")
    ref = old.status().session_id
    old.switch_mode("coordinator")
    messages = old.project.conversation(ref)
    assert "public result" in str(messages)
    assert "private trace" not in str(messages)


def test_switching_back_cannot_use_a_new_message_as_a_pending_permission(
    open_project, monkeypatch, tmp_path,
):
    from penhin_code.cli import main, ui

    session = open_project(provider=Provider(
        call("edit", {"creates": [{"path": "note", "content": "ok"}]}),
        text("done"),
    ))
    session.run("create note")
    session.switch_mode("coordinator")
    session.switch_mode("solo")
    restored = []
    monkeypatch.setattr(ui, "restore_prompt", lambda value: restored.append(value) or True)
    monkeypatch.setattr(ui, "prompt_select", lambda *args, **kw: "permission.reject")
    main.drive_session(session, "1")
    assert restored == ["1"]
    assert not (tmp_path / "note").exists()


def test_report_cannot_answer_approval_even_with_its_real_request_id(open_project, monkeypatch, tmp_path):
    finished = Queue()
    worker = Provider(call("edit", {"creates": [{"path": "note", "content": "hello"}]}))
    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(worker, model, provider_id=provider)
    ))
    primary = Provider(
        lambda _: call("answer_worker", {"request_id": approval.id, "answer": "permission.allow_once"}),
        text("Waiting for your approval"),
    )
    session = open_project(provider=primary, notify=finished.put)
    session.switch_mode("coordinator")
    project = session.project
    project.delegate("create note")
    waiting = finished.get(timeout=5)
    approval = project.input_request(waiting.id)
    assert approval.kind == "tool_approval"
    with project.worker_reports([waiting]) as reports:
        assert reports == []
        session.run("I have some other work")
    assert primary.requests[-1].messages[-1]["content"][0]["is_error"]
    assert project.input_request(waiting.id).id == approval.id
    assert not (tmp_path / "note").exists()
