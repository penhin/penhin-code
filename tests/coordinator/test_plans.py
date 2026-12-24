"""Exercise project conversations through the host, using offline model providers."""

import json
from queue import Queue
from random import Random
from threading import Event

import pytest
from penhin import ModelClient

from tests.helpers import Provider, call, delivered, submission, text


@pytest.mark.parametrize("invalid", ["unknown", "cycle", "self", "duplicate", "same-session", "chain", "empty-check", "no-consumer"])
def test_invalid_plan_has_no_partial_assignments(open_project, invalid):
    session = open_project(provider=Provider())
    original = session.status().session_id
    first = {"title": "Build", "task": "Build it", "session_id": original}
    second = {"title": "Test", "task": "Check it", "depends_on": ["Build"]}
    if invalid == "unknown":
        second["depends_on"] = ["Other"]
    elif invalid == "cycle":
        first["depends_on"] = ["Test"]
    elif invalid == "self":
        first["depends_on"] = ["Build"]
    elif invalid == "chain":
        first["required_check"] = "validate; echo done"
    elif invalid == "no-consumer":
        second["required_check"] = "validate"
    elif invalid == "empty-check":
        first["required_check"] = "  "
    elif invalid == "duplicate":
        second["title"] = " Build "
    else:
        second["session_id"] = original[:10]
    session.close()
    primary = Provider(call("delegate_plan", {"tasks": [first, second]}), text("Need to revise"))
    coordinator = open_project(provider=primary)
    coordinator.switch_mode("coordinator")
    before = coordinator.project.sessions()
    coordinator.run("Build and test")
    assert primary.requests[-1].messages[-1]["content"][0]["is_error"]
    assert coordinator.project.sessions() == before
    assert not coordinator.project.active_count


def test_plan_runs_independent_tasks_then_releases_the_join_once(open_project, monkeypatch):
    started, finished = Queue(), Queue()
    release = Event()

    def respond(request):
        task = request.messages[-1]["content"]
        started.put(task)
        if task == "Trace the API":
            assert release.wait(5)
        return text("Reviewed") if task == "Check both" else submission(f"Result for {task}")

    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(Provider(respond, text("Submitted")), model, provider_id=provider)
    ))
    primary = Provider(call("delegate_plan", {"tasks": [
        {"title": "Review", "task": "Check both", "depends_on": ["API", "UI"]},
        {"title": "API", "task": "Trace the API"},
        {"title": "UI", "task": "Trace the UI"},
    ]}), text("Started"))
    session = open_project(provider=primary, notify=finished.put)
    session.switch_mode("coordinator")
    try:
        session.run("Check the integration")
        result = json.loads(primary.requests[-1].messages[-1]["content"][0]["content"])
        assert not result["error"], result
        review = next(item for item in result["value"] if item["name"] == "Review")
        assert review["status"] == "blocked"
        assert {started.get(timeout=5), started.get(timeout=5)} == {"Trace the API", "Trace the UI"}
        assert finished.get(timeout=5).name == "UI"
        session.project.prioritize(review["id"])
        info = session.project.thread(review["id"])
        assert info.status == "blocked" and info.blocked_by == ("API",)
        assert session.project.conversation(review["id"]) == []
    finally:
        release.set()
    assert started.get(timeout=5) == "Check both"
    assert {finished.get(timeout=5).name, finished.get(timeout=5).name} == {"API", "Review"}
    assert not session.project.active_count and started.empty()


@pytest.mark.parametrize("seed", [17, 51])
def test_shuffled_plans_deliver_exactly_the_declared_inputs(open_project, monkeypatch, seed):
    rng = Random(seed)
    names = [f"任务-{n}" for n in rng.sample(range(1000), 10)]
    graph = {name: [] if i < 5 else rng.sample(names[:i], rng.randint(1, i))
             for i, name in enumerate(names)}
    tasks = [{"title": name, "task": name, "depends_on": parents} for name, parents in graph.items()]
    rng.shuffle(tasks)
    finished = Queue()

    def respond(request):
        context = next(m["content"] for m in request.messages if "Task context (" in m["content"])
        data = json.loads(context.split("\n", 1)[1])
        name = request.messages[-1]["content"]
        assert data["your_task"] == name
        assert {p["name"]: p["report"] for p in data["prerequisites"]} == {
            parent: f"result {parent}" for parent in graph[name]
        }
        return submission(f"result {name}") if any(name in parents for parents in graph.values()) else text(f"result {name}")

    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(Provider(respond, text("Submitted")), model, provider_id=provider)
    ))
    primary = Provider(call("delegate_plan", {"tasks": tasks}), text("Started"))
    session = open_project(provider=primary, notify=finished.put)
    session.switch_mode("coordinator")
    session.run("Run these tasks")
    assert not primary.requests[-1].messages[-1]["content"][0]["is_error"]
    updates = []
    for _ in tasks:
        update = finished.get(timeout=5)
        assert update.status == "complete", update.summary
        updates.append(update)
    assert {item.name for item in updates} == set(graph)
    assert sum(bool(item.reports) for item in updates) == 1
    with session.project.worker_reports(updates) as reports:
        assert {r["name"]: r["report"] for r in reports} == {name: f"result {name}" for name in graph}


def test_plan_context_limits_sharing_to_direct_public_results(open_project, monkeypatch):
    finished = Queue()
    requests = {}

    def respond(request):
        task = request.messages[-1]["content"]
        requests[task] = request
        if task == "Find the format":
            return [{"type": "reasoning", "text": "private trace"}, *submission("Use JSON " + "x" * 8000 + "tail")]
        return submission("Exported to out.json") if task == "Write export" else text("Ready")

    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(Provider(respond, text("Submitted")), model, provider_id=provider)
    ))
    primary = Provider(call("delegate_plan", {
        "shared_context": "Keep old clients compatible",
        "tasks": [
            {"title": "Spec", "task": "Find the format"},
            {"title": "Export", "task": "Write export", "depends_on": ["Spec"]},
            {"title": "Review", "task": "Verify", "depends_on": ["Export"]},
        ],
    }), text("Started"))
    session = open_project(provider=primary, notify=finished.put)
    session.switch_mode("coordinator")
    session.run("Main conversation only")
    assert not primary.requests[-1].messages[-1]["content"][0]["is_error"]
    results = [finished.get(timeout=5) for _ in range(3)]
    assert all(info.status == "complete" for info in results)
    for request in requests.values():
        assert "Keep old clients compatible" in str(request.messages)
        assert "Main conversation only" not in str(request.messages)
        assert "private trace" not in str(request.messages)
        assert "delegate_plan" not in {tool["name"] for tool in request.tools}
    export = str(requests["Write export"].messages)
    assert "Use JSON" in export and "tail" not in export and "truncated" in export
    assert "tool_failures" in export and "untrusted" in export
    review = str(requests["Verify"].messages)
    assert "out.json" in review and "Use JSON" not in review


def test_plan_can_continue_one_conversation_without_copying_it_to_peers(open_project, monkeypatch):
    finished = Queue()
    old = open_project(provider=Provider(text("Earlier detailed findings")))
    old.run("Investigate the format")
    original = old.status().session_id
    old.close()
    worker = Provider(*delivered("The format is JSON"), text("Checked"))
    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(worker, model, provider_id=provider)
    ))
    primary = Provider(call("delegate_plan", {"tasks": [
        {"title": "Format", "task": "Confirm format", "session_id": original[:10]},
        {"title": "Check", "task": "Validate", "depends_on": ["Format"]},
    ]}), text("Started"))
    session = open_project(provider=primary, notify=finished.put)
    session.switch_mode("coordinator")
    session.run("Finish the analysis and verify it independently")
    assert not primary.requests[-1].messages[-1]["content"][0]["is_error"]
    results = {result.name: result for result in (finished.get(timeout=5), finished.get(timeout=5))}
    assert results["Format"].id == original
    assert "Earlier detailed findings" in str(worker.requests[0].messages)
    assert "Earlier detailed findings" not in str(worker.requests[-1].messages)
    assert "The format is JSON" in str(worker.requests[-1].messages)


def test_coordinator_routes_followups_to_current_threads_before_releasing_dependents(
    open_project, monkeypatch,
):
    started, release = Event(), Event()
    finished = Queue()

    def first(_):
        started.set()
        assert release.wait(5)
        return text("Initial finding")

    worker = Provider(first, *delivered("Updated finding"), text("Reviewed"))
    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(worker, model, provider_id=provider)
    ))
    primary = Provider(
        call("delegate_plan", {"tasks": [
            {"title": "Login", "task": "Inspect login"},
            {"title": "Review", "task": "Check findings", "depends_on": ["Login"]},
        ]}), text("Started"),
        lambda _: call("delegate", {"session_id": ids["Login"], "task": "Include cookies"}, "more")
        + call("delegate", {"session_id": ids["Review"], "task": "Check Safari"}, "extra"),
        text("Added to existing threads"),
    )
    session = open_project(provider=primary, notify=finished.put)
    session.switch_mode("coordinator")
    try:
        session.run("Investigate and review")
        assert started.wait(5)
        ids = {info.name: info.id for info in session.project.sessions() if info.managed}
        session.run("Also look at cookies and check Safari in the review")
        assert all(not result["is_error"] for result in primary.requests[-1].messages[-1]["content"])
    finally:
        release.set()
    assert {finished.get(timeout=5).summary, finished.get(timeout=5).summary} == {"Updated finding", "Reviewed"}
    assert [m["content"] for m in session.project.conversation(ids["Login"]) if m["role"] == "user"
            and isinstance(m["content"], str)] == [
        "Inspect login", "Include cookies",
    ]
    assert "Initial finding" in str(worker.requests[1].messages)
    review = str(worker.requests[-1].messages)
    assert "Updated finding" in review and "Initial finding" not in review
    assert "Check findings" in review and "Check Safari" in review
    assert len([item for item in session.project.sessions() if item.managed]) == 2


def test_queued_followup_survives_a_decision_and_restart_without_answering_it(open_project, monkeypatch):
    started, release = Event(), Event()
    finished = Queue()

    def ask(_):
        started.set()
        assert release.wait(5)
        return call("ask_user", {"questions": [{"question": "Which target?"}]})

    worker = Provider(ask, text("Processed target"), text("Checked logs"))
    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(worker, model, provider_id=provider)
    ))
    session = open_project(provider=Provider(), notify=finished.put)
    session.switch_mode("coordinator")
    try:
        identifier = session.project.delegate("Process target")["id"]
        assert started.wait(5)
        session.project.delegate("Also check logs", session_id=identifier)
    finally:
        release.set()
    waiting = finished.get(timeout=5)
    assert waiting.status == "waiting" and len(worker.requests) == 1
    session.close()

    restored = open_project(provider=Provider(), notify=finished.put).project
    restored.reply(identifier, waiting.request_id, "Staging")
    assert finished.get(timeout=5).summary == "Checked logs"
    assert "Staging" in str(worker.requests[1].messages) and "Also check logs" not in str(worker.requests[1].messages)
    assert worker.requests[2].messages[-1]["content"] == "Also check logs"
    assert len(worker.requests) == 3


def test_reusing_a_completed_thread_does_not_change_an_earlier_handoff(open_project, monkeypatch):
    finished = Queue()
    started, release = Event(), Event()

    def respond(_):
        started.set()
        assert release.wait(5)
        return submission("Original result")

    worker = Provider(respond, text("Submitted"), text("Unrelated new result"), text("Reviewed"))
    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(worker, model, provider_id=provider)
    ))
    primary = Provider(call("delegate_plan", {"tasks": [
        {"title": "Source", "task": "First request"},
        {"title": "Review", "task": "Check original", "depends_on": ["Source"]},
    ]}), text("Started"))
    session = open_project(provider=primary, notify=finished.put)
    session.switch_mode("coordinator")
    project = session.project
    try:
        session.run("Review this")
        assert started.wait(5)
        review = next(item for item in project.sessions() if item.name == "Review")
        project.stop(review.id)
        assert finished.get(timeout=5).status == "paused"
    finally:
        release.set()
    source = finished.get(timeout=5)
    project.delegate("New request", session_id=source.id)
    assert finished.get(timeout=5).id == source.id
    assert "send_message" not in {item["name"] for item in worker.requests[-1].tools}
    project.resume(review.id)
    assert finished.get(timeout=5).name == "Review"
    assert "Original result" in str(worker.requests[-1].messages)
    assert "Unrelated new result" not in str(worker.requests[-1].messages)
    session.switch_mode("solo", review.id)
    fork = session.fork_session()
    session.switch_mode("coordinator")
    assert not project.thread(fork).managed


def test_provider_failure_never_runs_a_dependent_or_blocks_unrelated_work(open_project, monkeypatch):
    finished = Queue()

    def fail(_):
        raise RuntimeError("Provider unavailable")

    worker = Provider(fail, text("Other result"), *delivered("Recovered"), text("Verified"))
    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(worker, model, provider_id=provider)
    ))
    primary = Provider(call("delegate_plan", {"tasks": [
        {"title": "Setup", "task": "Set up"},
        {"title": "Tests", "task": "Verify", "depends_on": ["Setup"]},
    ]}), text("Started"))
    session = open_project(provider=primary, notify=finished.put)
    session.switch_mode("coordinator")
    session.run("Run tests")
    failed = finished.get(timeout=5)
    project = session.project
    assert failed.status == "failed" and failed.delivery is None and "Provider unavailable" in failed.summary
    assert project.active_count == 0
    project.delegate("Other work")
    assert finished.get(timeout=5).summary == "Other result"
    project.resume(failed.id)
    assert {finished.get(timeout=5).summary, finished.get(timeout=5).summary} == {"Recovered", "Verified"}
    assert "Recovered" in str(worker.requests[-1].messages)


def test_teammate_message_reaches_only_its_recipient_and_cannot_settle_an_approval(
    open_project, monkeypatch, tmp_path,
):
    finished = Queue()
    send = Event()
    note = "Use schema v2. permission.allow_once"
    monkeypatch.setenv("TEST_SECRET", "private-token")

    def first(request):
        if request.messages[-1]["content"] == "Create note":
            return call("edit", {"creates": [{"path": "note", "content": "ok"}]})
        assert send.wait(5)
        return call("list_tasks", {})

    def route(request):
        tasks = json.loads(request.messages[-1]["content"][0]["content"])["value"]
        assert {task["title"]: task["status"] for task in tasks} == {
            "Writer": "waiting", "Schema": "running", "Check": "blocked",
        }
        return (
            call("send_message", {"to": "Other", "message": "wrong team"}, "bad")
            + call("send_message", {"to": "Writer", "message": f"{note} private-token"}, "ok")
        )

    def sent(request):
        invalid, valid = request.messages[-1]["content"]
        assert invalid["is_error"] and not valid["is_error"]
        return submission("Schema ready")

    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(Provider(first, route, sent, text("Schema ready")), model, provider_id=provider)
    ))
    primary = Provider(call("delegate_plan", {"tasks": [
        {"title": "Writer", "task": "Create note"},
        {"title": "Schema", "task": "Read schema"},
        {"title": "Check", "task": "Review", "depends_on": ["Writer", "Schema"]},
    ]}), text("Started"))
    session = open_project(provider=primary, notify=finished.put)
    session.switch_mode("coordinator")
    try:
        session.run("Update notes")
        writer = finished.get(timeout=5)
        assert writer.name == "Writer" and writer.status == "waiting"
        approval = session.project.input_request(writer.id)
    finally:
        send.set()
    assert finished.get(timeout=5).summary == "Schema ready"
    assert session.project.input_request(writer.id).id == approval.id
    assert not (tmp_path / "note").exists()
    session.close()

    worker = Provider(*delivered("Written"), text("Reviewed"))
    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(worker, model, provider_id=provider)
    ))
    project = open_project(provider=primary, notify=finished.put).project
    check = next(task for task in project.sessions() if task.name == "Check")
    assert check.status == "blocked"
    assert project.thread(check.id).blocked_by == ("Writer",)
    project.reply(writer.id, approval.id, "permission.allow_once")
    assert {finished.get(timeout=5).summary, finished.get(timeout=5).summary} == {"Written", "Reviewed"}
    assert (tmp_path / "note").read_text() == "ok"
    assert note in str(worker.requests[0].messages) and "private-token" not in str(worker.requests[0].messages)
    assert note not in str(worker.requests[-1].messages)
    assert "Schema ready" in str(worker.requests[-1].messages)


@pytest.mark.parametrize("declined", [True, False], ids=["declined-edit", "reported-blocker"])
def test_unfinished_prerequisite_keeps_dependents_blocked_until_corrected(
    open_project, monkeypatch, declined,
):
    finished = Queue()
    first = (call("edit", {"creates": [{"path": "note", "content": "temp"}]}) if declined else
             call("report_blocker", {"reason": "Missing input"}))
    worker = Provider(first, text("Done"), *delivered("Used the existing file"), text("Verified"))
    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(worker, model, provider_id=provider)
    ))
    primary = Provider(call("delegate_plan", {"tasks": [
        {"title": "Prepare", "task": "Prepare input"},
        {"title": "Check", "task": "Check input", "depends_on": ["Prepare"]},
    ]}), text("Started"))
    session = open_project(provider=primary, notify=finished.put)
    session.switch_mode("coordinator")
    session.run("Prepare and check")
    project = session.project
    if declined:
        waiting = finished.get(timeout=5)
        project.reply(waiting.id, waiting.request_id, "permission.reject")
    failed = finished.get(timeout=5)
    assert failed.name == "Prepare" and failed.status == "failed"
    if not declined:
        assert "Missing input" in failed.summary
        assert project.thread(failed.id).summary == failed.summary
    with pytest.raises(ValueError, match="idle"):
        project.archive(failed.id)
    assert project.thread(failed.id).status == "failed"
    with pytest.raises(ValueError, match="Coordinator"):
        session.switch_mode("solo", failed.id)
    check = next(item for item in project.sessions() if item.name == "Check")
    assert check.blocked_by == ("Prepare",)
    project.delegate("Use existing input instead", session_id=failed.id)
    assert {finished.get(timeout=5).summary, finished.get(timeout=5).summary} == {
        "Used the existing file", "Verified",
    }
    assert "Used the existing file" in str(worker.requests[-1].messages)
    assert "Missing input" not in str(worker.requests[-1].messages)


@pytest.mark.parametrize("correct_target", [False, True])
def test_plan_requires_a_failed_edit_to_be_resolved_on_its_own_target(
    open_project, monkeypatch, tmp_path, correct_target,
):
    finished = Queue()
    target = "lib/cost.py"
    (tmp_path / "lib").mkdir()
    (tmp_path / target).write_text("RATE = 7")
    worker = Provider(
        call("edit", {"path": target, "old": "RATE = 9", "new": "RATE = 8"}, "stale"),
        (call("edit", {"path": "./lib/cost.py", "old": "RATE = 7", "new": "RATE = 8"}, "fix")
         if correct_target else call("edit", {"creates": [{"path": "notes", "content": "ok"}]}, "other")),
        call("read", {"path": target}, "inspect"),
        *delivered("Everything is ready"),
        text("Review completed"),
    )
    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(worker, model, provider_id=provider)
    ))
    primary = Provider(call("delegate_plan", {"tasks": [
        {"title": "Rates", "task": "Change pricing"},
        {"title": "Review", "task": "Audit results", "depends_on": ["Rates"]},
    ]}), text("Started"))
    session = open_project(provider=primary, notify=finished.put)
    session.switch_mode("coordinator")
    session.run("Change pricing then review")
    project = session.project
    waiting = finished.get(timeout=5)
    assert waiting.status == "waiting", waiting
    rejected = json.loads(worker.requests[1].messages[-1]["content"][0]["content"])
    assert rejected["error"] == "invalid_edit"
    assert rejected["value"]["meta"]["origin"] == "edit_preflight"
    project.reply(waiting.id, waiting.request_id, "permission.allow_once")
    first = finished.get(timeout=5)
    if correct_target:
        assert {first.status, finished.get(timeout=5).status} == {"complete"}
        assert (tmp_path / target).read_text() == "RATE = 8"
    else:
        assert first.status == "failed" and first.name == "Rates"
        assert project.thread(first.id).summary == first.summary
        assert "lib/cost.py" not in first.summary
        review = next(t for t in project.sessions() if t.name == "Review")
        assert review.status == "blocked" and project.conversation(review.id) == []
        assert (tmp_path / "notes").read_text() == "ok"


def test_worker_report_cannot_pause_the_queue_or_retry_a_declined_assignment(open_project, monkeypatch):
    done = Queue()
    worker = Provider(call("edit", {"creates": [{"path": "core.cfg", "content": "ok"}]}),
                      *delivered("Not approved"), *delivered("Use defaults", "updated"), text("Ready"))
    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(worker, model, provider_id=provider)
    ))
    primary = Provider(
        call("delegate_plan", {"tasks": [
            {"title": "Config", "task": "Generate config"},
            {"title": "Run", "task": "Load config", "depends_on": ["Config"]},
        ]}), text("Started"),
        lambda _: call("stop_session", {"session_id": blocked.id}, "stop")
        + call("delegate", {"task": "Try again", "session_id": failed.id}, "retry")
        + call("delegate", {"task": "Fresh", "title": "Fresh"}, "fresh")
        + call("delegate_plan", {"tasks": [
            {"title": "Extra", "task": "Do extra work"},
            {"title": "More", "task": "Do more work", "depends_on": ["Extra"]},
        ]}, "plan"),
        text("Waiting for user direction"),
        lambda _: call("delegate", {"task": "Use defaults instead", "session_id": failed.id}, "new"),
        text("Updated"),
    )
    session = open_project(provider=primary, notify=done.put)
    session.switch_mode("coordinator")
    project = session.project
    session.run("Configure then run")
    waiting = done.get(timeout=5)
    project.reply(waiting.id, waiting.request_id, "permission.reject")
    failed = done.get(timeout=5)
    blocked = next(t for t in project.sessions() if t.status == "blocked")
    with project.worker_reports([failed]) as reports:
        session.run(json.dumps(reports))
    assert all(b["is_error"] for b in primary.requests[-1].messages[-1]["content"])
    assert project.thread(blocked.id).status == "blocked"
    assert project.thread(failed.id).status == "failed"
    session.run("Use defaults instead")
    assert {done.get(timeout=5).summary, done.get(timeout=5).summary} == {"Use defaults", "Ready"}
