"""The same application operations serve adapters without importing a presenter."""

import json
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from penhin import SessionConflict
from penhin_code.agent.session import NextAction, Steering, open_session, session_store
from penhin_code.cli.commands import CommandRouter
from penhin_code.cli.main import _PromptQueue
from penhin_code.cli.providers import build_status_lines
from penhin_code.coordinator.project import ProjectState
from penhin_code.coordinator.tasks import Assignment, TaskPlan
from penhin_code.interaction import InputRequest
from penhin_code.skills import load_skill, skill_request_text

from tests.helpers import call, results, text


def test_queue_routes_only_plain_updates_to_the_active_task():
    queue = _PromptQueue()
    steering = queue.start_task()
    for command in ("/help", "/skill:review now", "/local-plugin args"):
        assert not Steering.accepts(command)
        assert queue.submit(command) == "queued"
    assert not Steering.accepts("   ")
    assert Steering.accepts("quote\n/status")
    assert queue.submit("quote\n/status", urgent=True) == "urgent"
    assert queue.submit("next", follow_up=True) == "queued"
    assert steering.take() == ["quote\n/status"]


@pytest.mark.parametrize(("result", "status", "expected"), [
    ("complete", "complete", "follow_up"),
    ("waiting", "waiting", "reply"),
    ("cancelled", "waiting", "restore"),
    ("complete", "waiting", "restore"),
    ("complete", "interrupted", "restore"),
    ("complete", "pending", "restore"),
    ("limit", "pending", "restore"),
    ("failed", "complete", "restore"),
    ("unknown", "complete", "restore"),
])
def test_queue_disposition_requires_a_matching_final_result_and_checkpoint(result, status, expected):
    request = InputRequest("pending", "question", "which?") if status == "waiting" else None
    action = NextAction("chat", 42, status, request, "call" if status == "interrupted" else None)
    assert Steering.disposition(result, action) == expected
    assert Steering.disposition("waiting", NextAction("chat", 42, "waiting", None, None)) == "restore"


def test_pending_update_neither_answers_an_approval_nor_returns_as_a_second_task(tmp_path, make_runner):
    session, provider = make_runner(call("write", {"path": "note", "content": "no"}), text())
    queue = _PromptQueue()
    with session.steering(queue.start_task()):
        result = session.run("draft a note")
        queue.submit("1")
        queue.submit("next task", follow_up=True)
        assert Steering.disposition(result.status, session.next_action()) == "reply"
        assert not (tmp_path / "note").exists()
        result = session.reply_permission(session.conversation().permission.id, approved=False)
        assert Steering.disposition(result.status, session.next_action()) == "follow_up"
    assert not (tmp_path / "note").exists()
    assert provider.requests[-1].messages[-1]["content"] == "1"
    assert queue.finish_task(completed=True) == []
    assert queue.size == 1
    assert queue.next() == "next task" and queue.snapshot() == []


def test_explicit_skill_prompt_is_shared_and_resolved_in_the_session_workspace(tmp_path, make_runner):
    skill = tmp_path / "skills" / "review" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: review\ndescription: Check code\n---\nCheck tests.\n")
    session, provider = make_runner(text())
    router = CommandRouter()
    prompt = "/skill:review inspect changes\nKeep the existing tests."
    expanded = session.control(lambda: load_skill.prompt(prompt))
    assert expanded == router.skill_prompt(prompt, session)
    assert expanded.ok and expanded.message == (
        f'Use the following skill for this request.\n\n{prompt}\n\n<skill name="review">\nCheck tests.\n</skill>'
    )
    assert skill_request_text(expanded.message) == prompt
    unmatched = expanded.message.replace('name="review"', 'name="other"')
    assert skill_request_text(unmatched) == unmatched
    assert load_skill.prompt("quote /skill:review") is None
    assert load_skill.prompt("/skill:../bad").meta["code"] == "invalid_skill_name"
    skill.unlink()
    assert load_skill.prompt(prompt).meta["code"] == "unknown_skill"
    assert provider.requests == [] and not session.messages
    session.run(expanded.message)
    assert session.conversation().title == " ".join(prompt.split())
    assert next(session.conversation().messages())["content"] == expanded.message


def test_ignored_or_redirected_skill_does_not_expose_content_or_descriptions(tmp_path):
    directory = tmp_path / "skills"
    hidden = directory / ".penhin" / "private" / "SKILL.md"
    hidden.parent.mkdir(parents=True)
    hidden.write_text("---\nname: hidden\ndescription: secret\n---\nSecret")
    linked = directory / "link" / "SKILL.md"
    linked.parent.mkdir()
    try:
        linked.symlink_to(hidden)
    except OSError:
        pytest.skip("file links unavailable")
    assert not load_skill.list_skills()
    assert not load_skill.metadata()
    assert not load_skill.prompt("/skill:hidden").ok


def test_status_exposes_only_known_counts_and_planning_without_model_work(make_runner):
    session, provider = make_runner(with_model=False)
    session.start_planning()
    session.report.state.update(
        usage=[{"input_tokens": 7, "output_tokens": 0, "raw": "private"}],
        compactions=[{"before_tokens": 33, "after_tokens": 11, "text": "private"}],
    )
    status = session.status()
    assert status.planning
    assert status.latest_usage == {"input_tokens": 7, "output_tokens": 0}
    assert status.latest_compaction == {"before_tokens": 33, "after_tokens": 11}
    with ThreadPoolExecutor(1) as pool, session.report.lock:
        live = pool.submit(session.status).result(timeout=3)
        assert live.planning and live.latest_usage is None and live.latest_compaction is None
    session.report.state["usage"].append({"input_tokens": True, "output_tokens": 0})
    session.report.state["compactions"] = "invalid"
    assert session.status().latest_usage is None
    assert session.status().latest_compaction is None
    assert provider.requests == []


def test_reopened_status_tracks_compaction_and_old_report_counts(make_runner):
    session, provider = make_runner(text("a long answer " * 1000), text("summary"))
    assert not session.conversation().compacted
    session.run("summarize")
    session.compact()
    status = session.status()
    assert status.latest_compaction["before_tokens"] > status.latest_compaction["after_tokens"]
    assert status.latest_usage == {"input_tokens": 0, "output_tokens": 0}
    reopened, _ = make_runner(session_id=status.session_id, with_model=False)
    assert reopened.conversation().compacted
    assert not list(reopened.conversation().messages())
    assert reopened.status().latest_compaction == status.latest_compaction
    assert reopened.status().latest_usage == status.latest_usage
    assert len(provider.requests) == 2

    report = session.report.path
    report.write_text(json.dumps({
        "baseline": {}, "usage": [{"input_tokens": 112, "output_tokens": 18, "details": "private"}],
        "compactions": [{"before_tokens": 1, "after_tokens": -1}],
    }))
    original = report.read_bytes()
    older, _ = make_runner(session_id=status.session_id, with_model=False)
    assert older.status().latest_usage == {"input_tokens": 112, "output_tokens": 18}
    assert older.status().latest_compaction is None
    lines = "\n".join(build_status_lines(older))
    assert "112" in lines and "18" in lines and "private" not in lines
    assert older.revision == status.revision and report.read_bytes() == original


def test_permission_feedback_only_denies_the_matching_durable_request(tmp_path, make_runner):
    session, _ = make_runner(call("write", {"path": "secret", "content": "x"}))
    session.run("create a file")
    request = session.conversation().permission.id
    other, provider = make_runner(text(), session_id=session.status().session_id)
    for identifier, approved, feedback in (
        (request, True, "no"), (request, False, " "), (request, False, 1),
        (other.input_request.id, False, "not the persisted ID"),
    ):
        with pytest.raises(ValueError):
            other.reply_permission(identifier, approved=approved, feedback=feedback)
        assert other.revision == session.revision and not provider.requests
    other.reply_permission(request, approved=False, feedback="permission.allow_once")
    result, = results(other)
    assert result["error"] == "permission_denied"
    assert result["value"]["user_feedback"] == "permission.allow_once"
    assert not (tmp_path / "secret").exists()


@pytest.mark.parametrize("fork", [False, True])
def test_checked_history_switch_uses_a_completed_turn_and_preserves_the_workspace(tmp_path, make_runner, fork):
    session, provider = make_runner(text("a"), text("b"))
    session.run("first")
    revision = session.revision
    session.run("second")
    original = session.status()
    path = tmp_path / "example"
    path.write_text("work since first")
    assert session.previous_turns(solo_only=True) == ([(revision, "first")], None)
    switched = session.switch_checkpoint(revision, expected_revision=original.revision, fork=fork)
    assert switched == session.status().session_id and (switched != original.session_id) == fork
    assert session.messages[-1]["content"] == text("a")
    assert path.read_text() == "work since first" and len(provider.requests) == 2
    if fork:
        source, _ = make_runner(session_id=original.session_id, with_model=False)
        assert source.messages[-1]["content"] == text("b")


@pytest.mark.parametrize("fork", [False, True])
def test_checked_switch_rejects_stale_selection_unsafe_history_and_waiting_session(make_runner, fork):
    session, _ = make_runner(text(), text(), call("write", {"path": "file", "content": "x"}))
    session.run("first")
    first = session.revision
    for key, value in (("coordinator_id", "owner"), ("archived", True), ("workspace", "/other")):
        original = session.core.state.metadata.get(key)
        session.update_metadata(**{key: value})
        invalid = session.revision
        session.update_metadata(**{key: original})
        with pytest.raises(ValueError):
            session.switch_checkpoint(invalid, expected_revision=session.revision, fork=fork)
    session.run("second")
    with pytest.raises(SessionConflict):
        session.switch_checkpoint(first, expected_revision=first + 1, fork=fork)
    stale, _ = make_runner(session_id=session.status().session_id, with_model=False)
    session.run("write")
    with pytest.raises(SessionConflict):
        stale.switch_checkpoint(first, expected_revision=stale.revision, fork=fork)
    with pytest.raises(ValueError):
        session.switch_checkpoint(first, expected_revision=session.revision, fork=fork)
    assert session.conversation().permission
    assert session.core.store.list() == [session.status().session_id]


def test_hidden_or_incomplete_turn_is_neither_listed_nor_selectable(make_runner):
    session, _ = make_runner(text(), call("write", {"path": "file", "content": "x"}), text(), text())
    session.run("private")
    hidden = session.revision
    session.force_snip_turns([1])
    session.run("write")
    pending = session.revision
    session.reply_permission(session.conversation().permission.id, approved=False)
    visible = session.revision
    session.run("last")
    assert session.previous_turns(solo_only=True) == ([(visible, "write")], None)
    for target in (0, hidden, pending, True, -1):
        with pytest.raises(ValueError):
            session.switch_checkpoint(target, expected_revision=session.revision)


def test_paging_does_not_offer_the_next_reports_metadata_as_an_extra_turn(make_runner):
    session, _ = make_runner(text(), text())
    session.run("first")
    first = session.revision
    session.run("next")
    turns, cursor = [], None
    while True:
        batch, cursor = session.previous_turns(before=cursor, limit=1, solo_only=True)
        turns.extend(batch)
        if cursor is None:
            break
    assert turns == [(first, "first")]
    with pytest.raises(ValueError):
        session.switch_checkpoint(first + 1, expected_revision=session.revision)


def test_checked_fork_refuses_to_drop_image_sidecars(make_runner):
    session, _ = make_runner(text())
    session.run("image\n\n[Penhin 图片 " + "a" * 32 + "]")
    with pytest.raises(ValueError, match="image"):
        session.switch_checkpoint(session.revision, expected_revision=session.revision, fork=True)
    assert session.core.store.list() == [session.status().session_id]


def test_worker_model_is_a_shared_offline_preference_and_preserves_mode(tmp_path, open_project, monkeypatch):
    session = open_project()
    state = ProjectState.open_local(tmp_path, session_store(tmp_path).directory)
    previous = session.project.settings

    def unexpected(*args, **kwargs):
        pytest.fail("Setting the worker model must not initialize a connection or plugin")

    monkeypatch.setattr("penhin.ModelClient.connect", unexpected)
    monkeypatch.setattr("penhin.PluginRuntime.activate", unexpected)
    choice = ("deepseek", "deepseek-v4-pro", "max")
    state.set_worker_model(choice)
    assert session.project.settings.worker_model == choice
    for invalid in (("unsupported", "model", None), ("openai", " ", None), (*choice[:2], "invalid")):
        with pytest.raises(ValueError):
            state.set_worker_model(invalid)
    assert session.project.settings.worker_model == choice
    router = CommandRouter()
    router.dispatch("/model worker default", session)
    assert state.settings == previous
    router.dispatch("/model worker deepseek/deepseek-v4-pro:max", session)
    assert state.settings.worker_model == choice
    state.set_worker_model(None)
    assert session.project.settings == previous


def test_saved_workers_share_status_without_opening_a_runtime_or_disclosing_task_inputs(
    tmp_path, open_project, monkeypatch,
):
    from penhin_code.coordinator.scheduler import saved_workers

    assert saved_workers(tmp_path) == []
    assert not (tmp_path / ".penhin").exists()
    session = open_project()
    session.switch_mode("coordinator")
    owner = session.status().session_id
    session.switch_mode("solo")
    project = session.project
    original = project.settings
    directory = project.store.directory
    plan_id = uuid4().hex
    tasks = {}
    for name in ("build", "test"):
        core = open_session(tmp_path)
        core.update_metadata(coordinator_id=owner, task_plan=plan_id, queued_task="secret task")
        tasks[name] = Assignment(session_id=core.id, depends_on=["build"] if name == "test" else [])
    TaskPlan(tasks=tasks, shared_context="private").save(directory, plan_id)
    for metadata in (
        {"coordinator_id": owner[:10]}, {"coordinator_id": owner, "archived": True},
        {"coordinator_id": owner, "workspace": "/other"}, {"coordinator_id": uuid4().hex},
    ):
        open_session(tmp_path).update_metadata(name="unrelated", **metadata)
    expected = [project.thread(item.session_id).brief() for item in tasks.values()]
    before = {key: project.store.history(key) for key in project.store.list()}

    def unexpected(*args, **kwargs):
        pytest.fail("Saved worker listing must not start a session, scheduler or plugin")

    monkeypatch.setattr("penhin_code.coordinator.scheduler.Coordinator.__init__", unexpected)
    monkeypatch.setattr("penhin.ModelClient.connect", unexpected)
    monkeypatch.setattr("penhin.PluginRuntime.activate", unexpected)
    workers = sorted(saved_workers(tmp_path), key=lambda row: row["name"])
    assert workers == expected
    assert workers[1]["blocked_by"] == ("build",)
    assert "secret" not in str(workers) and "private" not in str(workers)
    assert project.settings == original and session.mode == "solo"
    assert before == {key: project.store.history(key) for key in project.store.list()}


@pytest.mark.parametrize("kind", ["worker", "coordinator", "plan", "plan_lock", "project", "project_lock"])
def test_saved_workers_never_follow_linked_state(tmp_path, open_project, kind):
    from penhin_code.atomic_io import UnsafeStatePath
    from penhin_code.coordinator.scheduler import saved_workers

    session = open_project()
    session.switch_mode("coordinator")
    owner = session.status().session_id
    directory = session.project.store.directory
    plan_id = uuid4().hex
    worker = open_session(tmp_path)
    worker.update_metadata(coordinator_id=owner, task_plan=plan_id, queued_task="private")
    plan = TaskPlan(tasks={"work": Assignment(session_id=worker.id, depends_on=[])})
    plan.save(directory, plan_id)
    assert len(saved_workers(tmp_path)) == 1
    plan_path = plan.path(directory, plan_id)
    project = session.project.state.path
    source = {
        "worker": directory / worker.id / "0.json",
        "coordinator": directory / owner / "0.json",
        "plan": plan_path, "plan_lock": plan_path.with_suffix(".lock"),
        "project": project, "project_lock": project.with_suffix(".lock"),
    }[kind]
    target = tmp_path / "redirected"
    source.rename(target)
    original = target.read_bytes()
    try:
        source.symlink_to(target)
    except OSError:
        pytest.skip("file links unavailable")
    if kind.startswith("project"):
        with pytest.raises(UnsafeStatePath):
            saved_workers(tmp_path)
    else:
        assert saved_workers(tmp_path) == []
    assert target.read_bytes() == original
