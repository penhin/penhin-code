"""Exercise project conversations through the host, using offline model providers."""

import json
import os
import subprocess
from queue import Queue

import pytest
from penhin import ModelClient

from tests.helpers import Provider, call, delivered, submission, text


@pytest.mark.parametrize("problem", ["missing", "failed", "masked", "declined", "stale", "overwritten"])
def test_required_check_waits_for_the_owner_to_verify_current_edits(
    open_project, monkeypatch, tmp_path, problem,
):
    finished = Queue()
    command = ("python" if os.name == "nt" else "python3") + " check.py"
    (tmp_path / "check.py").write_text(
        "from pathlib import Path\n"
        "raise SystemExit(0 if Path('status.txt').read_text() == 'ready' else 7)\n"
    )
    status = tmp_path / "status.txt"

    def claim_success(_):
        if problem == "overwritten":
            # Another writer lands between the real check and the owner's final reply.
            status.write_text("draft")
        return submission("Check passed")

    initial = "ready" if problem in {"stale", "overwritten"} else "draft"
    actions = [call("edit", {"creates": [{"path": status.name, "content": initial}]}, "write")]
    if problem != "missing":
        attempted = command + " | echo ok" if problem == "masked" else command
        actions.append(call("bash", {"command": attempted}, "first"))
    if problem == "stale":
        actions.append(call("edit", {"path": status.name, "old": "ready", "new": "draft"}, "revise"))
    worker = Provider(
        *actions, claim_success, text("Check passed"),
        call("edit", {"path": status.name, "old": "draft", "new": "ready"}, "fix"),
        call("bash", {"command": command}, "fixed"), *delivered("Check passed", "recheck"),
        text("Used status"),
    )
    primary = Provider(call("delegate_plan", {"tasks": [
        {"title": "Owner", "task": "Prepare status", "required_edits": [status.name], "required_check": command},
        {"title": "Consumer", "task": "Use status", "depends_on": ["Owner"]},
    ]}), text("Started"))
    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(worker, model, provider_id=provider)
    ))
    session = open_project(provider=primary, notify=finished.put)
    idle = session.status().session_id
    session.switch_mode("coordinator")
    session.run("Prepare and use status")
    project = session.project
    consumer = next(t for t in project.sessions() if t.name == "Consumer")

    def decide(reject=False):
        approval = finished.get(timeout=5)
        assert approval.name == "Owner" and approval.status == "waiting"
        project.reply(approval.id, approval.request_id, "permission.reject" if reject else "permission.allow_once")

    for action in actions:
        decide(problem == "declined" and action[0]["name"] == "bash")
    failed = finished.get(timeout=5)
    assert failed.name == "Owner" and failed.status == "failed"
    assert failed.evidence["edited_files"] == 1
    assert failed.evidence["nonzero_exits"] == int(problem == "failed")
    assert project.thread(failed.id).summary == failed.summary
    assert project.thread(consumer.id).status == "blocked" and not project.conversation(consumer.id)
    with project.worker_reports([failed]):
        with pytest.raises(ValueError, match="original session"):
            project.delegate("Skip ahead", session_id=idle)
        if problem == "declined":
            with pytest.raises(ValueError, match="declined"):
                project.delegate("Retry", session_id=failed.id)
        else:
            project.delegate("Fix status and rerun the check", session_id=failed.id)

    if problem == "declined":
        project.delegate("User requested a correction and recheck", session_id=failed.id)
    decide()
    decide()
    results = [finished.get(timeout=5), finished.get(timeout=5)]
    assert {item.id: item.status for item in results} == {failed.id: "complete", consumer.id: "complete"}
    assert status.read_text() == "ready"
    assert sum(r.messages[-1]["content"] == "Use status" for r in worker.requests) == 1


def test_dependent_work_needs_an_explicit_handoff_not_a_plain_reply(open_project, monkeypatch):
    finished = Queue()
    worker = Provider(
        text("I could not change the rehearsal call. It is still 11:00."),
        submission("Provisional call"),
        call("report_blocker", {"reason": "No venue"}, "blocked"), text("Not ready"),
        text("It is still 11:00"),
        call("submit_report", {"summary": "The call is now 14:00"}),
        text("Submitted"),
        text("Noted the 14:00 call"),
    )
    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(worker, model, provider_id=provider)
    ))
    primary = Provider(call("delegate_plan", {"tasks": [
        {"title": "Scheduler", "task": "Change the rehearsal call in time.txt"},
        {"title": "Check", "task": "Check the rehearsal call", "depends_on": ["Scheduler"]},
    ]}), text("Started"))
    session = open_project(provider=primary, notify=finished.put)
    session.switch_mode("coordinator")
    session.run("Move the rehearsal to 14:00 and check it")
    project = session.project
    first = finished.get(timeout=5)
    assert first.name == "Scheduler" and first.status == "failed"
    assert first.delivery == project.thread(first.id).delivery == "incomplete"
    assert "No result was submitted" in first.summary
    assert "I could not change the rehearsal call" in project.thread(first.id).summary
    check = next(item for item in project.sessions() if item.name == "Check")
    assert check.status == "blocked" and check.blocked_by == ("Scheduler",)
    assert project.conversation(check.id) == []
    project.delegate("Confirm the slot", session_id=first.id)
    blocked = finished.get(timeout=5)
    assert blocked.status == "failed" and "No venue" in blocked.summary

    # A mere claim to have finished is still not a submitted result.
    project.delegate("Report the new call time", session_id=first.id)
    assert finished.get(timeout=5).status == "failed"
    assert project.thread(check.id).status == "blocked"

    # Submitting the result is what releases the dependent work.
    project.delegate("Submit the result", session_id=first.id)
    results = {item.name: item.status for item in (finished.get(timeout=5), finished.get(timeout=5))}
    assert results == {"Scheduler": "complete", "Check": "complete"}
    assert project.thread(first.id).delivery == "delivered"
    assert "The call is now 14:00" in str(worker.requests[-1].messages)


def test_delivery_registers_all_owners_before_any_work_can_finish(open_project, monkeypatch, tmp_path):
    from penhin_code.coordinator.tasks import TaskPlan

    finished = Queue()

    def respond(request):
        task = request.messages[-1]["content"]
        if task == "Sort records":
            return call("edit", {"creates": [{"path": "notes", "content": "sorted"}]})
        if task == "Change setting":
            return text("Cannot change the file")
        return text("Finished")

    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(Provider(respond, text("Sorted")), model, provider_id=provider)
    ))
    primary = Provider(call("delegate_delivery", {
        "producer": {"title": "Config", "task": "Change setting", "required_edits": ["settings"]},
        "check": "python verify.py",
        "delivery": {"title": "Release", "task": "Write manifest", "required_edits": ["manifest"]},
        "parallel": [{"title": "Notes", "task": "Sort records", "required_edits": ["notes"]}],
    }), text("Started"))
    session = open_project(provider=primary, notify=finished.put)
    session.switch_mode("coordinator")
    session.run("Change the setting. Have release write the manifest once verified. Sort records independently.")
    result = json.loads(primary.requests[-1].messages[-1]["content"][0]["content"])
    assert not result["error"], result
    ids = {item["name"]: item["id"] for item in result["value"]}
    assert set(ids) == {"Config", "Release", "Notes"} and len(set(ids.values())) == 3
    project = session.project
    release = project.thread(ids["Release"])
    assert release.status == "blocked" and release.blocked_by == ("Config",)
    core = project._load(release.id)
    plan = TaskPlan.load(project.store.directory, core.state.metadata["task_plan"])
    assert core.state.metadata["queued_task"] == "Write manifest"
    assert plan.tasks["Config"].required_check == "python verify.py"
    assert plan.tasks["Release"].required_edits == ["manifest"]
    assert not plan.tasks["Notes"].depends_on
    notices = [finished.get(timeout=5), finished.get(timeout=5)]
    waiting = next(n for n in notices if n.status == "waiting")
    assert waiting.id == ids["Notes"]
    project.reply(waiting.id, waiting.request_id, "permission.allow_once")
    assert finished.get(timeout=5).delivery == "delivered"
    assert (tmp_path / "notes").read_text() == "sorted"
    assert project.thread(release.id).status == "blocked" and not project.conversation(release.id)


@pytest.mark.parametrize("invalid", ["missing delivery", "no target", "masked check", "same owner"])
def test_invalid_delivery_starts_nothing(open_project, invalid):
    args = {
        "producer": {"title": "Data", "task": "Update", "required_edits": ["data"]},
        "check": "check",
        "delivery": {"title": "Release", "task": "Publish", "required_edits": ["manifest"]},
    }
    if invalid == "missing delivery":
        del args["delivery"]
    elif invalid == "no target":
        del args["producer"]["required_edits"]
    elif invalid == "masked check":
        args["check"] = "check; echo ok"
    else:
        args["delivery"]["title"] = "Data"
    primary = Provider(call("delegate_delivery", args), text("Revising"))
    session = open_project(provider=primary)
    session.switch_mode("coordinator")
    before = session.project.sessions()
    session.run("Update then publish")
    assert primary.requests[-1].messages[-1]["content"][0]["is_error"]
    assert session.project.sessions() == before


@pytest.mark.parametrize("pause", [None, "before", "after"])
def test_only_waiting_dependents_follow_their_owner_across_restart(open_project, monkeypatch, pause):
    done = Queue()
    worker = Provider(
        call("report_blocker", {"reason": "Slot unavailable"}), text("Waiting for another slot"),
        *delivered("10:35 approved"), text("Doors at 10:20"),
    )
    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(worker, model, provider_id=provider)
    ))
    primary = Provider(call("delegate_plan", {"tasks": [
        {"title": "Schedule", "task": "Book 09:10"},
        {"title": "Doors", "task": "Print a slip 15 minutes earlier", "depends_on": ["Schedule"]},
    ]}), text("Started"))
    setup = open_project(provider=primary, notify=done.put)
    setup.switch_mode("coordinator")
    setup.run("Prepare the rehearsal")
    failed = done.get(timeout=5)
    doors = next(t for t in setup.project.sessions() if t.name == "Doors")
    if pause == "before":
        setup.project.stop(doors.id)
        assert done.get(timeout=5).status == "paused"
    setup.close()

    restored = open_project(provider=Provider(), notify=done.put)
    project = restored.project
    assert project.thread(doors.id).status == ("paused" if pause == "before" else "blocked")
    assert not project.active_count and len(worker.requests) == 2 and done.empty()
    if pause == "after":
        project.stop(doors.id)
        assert done.get(timeout=5).status == "paused"
    project.delegate("Use 10:35", session_id=failed.id)
    assert done.get(timeout=5).id == failed.id
    if pause:
        assert project.thread(doors.id).status == "paused" and project.conversation(doors.id) == []
        project.resume(doors.id)
    final = done.get(timeout=5)
    assert (final.id, final.delivery, final.summary) == (doors.id, "delivered", "Doors at 10:20")
    assert sum(r.messages[-1]["content"] == "Print a slip 15 minutes earlier" for r in worker.requests) == 1
    restored.close()
    again = open_project(provider=Provider(), notify=done.put)
    assert again.project.thread(doors.id).delivery == "delivered" and done.empty()


def test_short_correction_finds_an_older_plan_without_reopening_other_work(open_project, monkeypatch):
    from penhin_code.coordinator.tasks import PlanTask

    done = Queue()
    monkeypatch.setattr("penhin_code.coordinator.scheduler.MAX_RECENT_THREADS", 2)

    def respond(request):
        prompt = request.messages[-1]["content"]
        if isinstance(prompt, str) and prompt.startswith("Investigate"):
            return call("report_blocker", {"reason": "Missing decision on " + prompt.split()[-1]})
        if prompt == "Use the old cookie policy":
            return submission("Cookie fixed")
        if prompt == "Write login report":
            assert "Cookie fixed" in str(request.messages)
            return text("Filed")
        return text("Unrelated details stay private")

    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(Provider(respond, text("Acknowledged")), model, provider_id=provider)
    ))
    setup = open_project(provider=Provider(), notify=done.put)
    setup.switch_mode("coordinator")
    groups = {}
    for area in ("login", "inventory", "billing"):
        groups[area] = setup.project.delegate_plan([
            PlanTask(title=area, task="Investigate " + area),
            PlanTask(title="Report", task=f"Write {area} report", depends_on=[area]),
        ])
        assert done.get(timeout=5).delivery == "incomplete"
    setup.project.delegate("Inspect the favicon")
    assert done.get(timeout=5).status == "complete"
    setup.close()

    def route(request):
        data = str(request.messages)
        assert "Missing decision on login" in data and groups["login"][0]["id"] in data
        assert "Unrelated details stay private" not in data
        return call("delegate", {"session_id": groups["login"][0]["id"], "task": "Use the old cookie policy"})

    restored = open_project(provider=Provider(route, text("Continuing login")), notify=done.put)
    restored.run("Continue the previous login fix with the old cookie policy")
    results = [done.get(timeout=5), done.get(timeout=5)]
    assert {info.id for info in results} == {item["id"] for item in groups["login"]}
    for area in ("inventory", "billing"):
        producer, delivery = groups[area]
        assert restored.project.thread(producer["id"]).delivery == "incomplete"
        assert restored.project.thread(delivery["id"]).status == "blocked"
        assert not restored.project.conversation(delivery["id"])


def test_file_delivery_only_offers_the_agreed_check_and_keeps_tool_approval(open_project, monkeypatch):
    done = Queue()
    command = "printf verified"
    worker = Provider(
        call("write", {"path": "source", "content": "ready"}, "write"),
        call("run_required_check", {"command": command + "; echo ok"}, "masked"),
        call("run_required_check", {}, "verify"),
        text("It passed"),
        submission("Verified source"), text("Done"),
        call("edit", {"creates": [{"path": "manifest", "content": "early"},
                                  {"path": "unassigned", "content": "wrong"}]}, "mixed"),
        call("write", {"path": "unassigned", "content": "wrong"}, "outside"),
        call("write", {"path": "manifest", "content": "sent"}, "send"),
        text("Sent"),
    )
    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(worker, model, provider_id=provider)
    ))
    primary = Provider(call("delegate_delivery", {
        "producer": {"title": "Change", "task": "Change it", "required_edits": ["source"]},
        "delivery": {"title": "Ship", "task": "Write manifest", "required_edits": ["manifest"]},
        "check": command,
    }), text("Started"))
    session = open_project(provider=primary, notify=done.put)
    session.switch_mode("coordinator")
    session.run("Make the change and then ship after checking")
    project = session.project

    def approve(title):
        info = done.get(timeout=5)
        assert (info.name, info.status) == (title, "waiting"), info
        project.reply(info.id, info.request_id, "permission.allow_once")

    approve("Change")
    available = {item["name"] for item in worker.requests[0].tools}
    assert "run_required_check" in available and "bash" not in available
    assert "write" in available
    waiting = done.get(timeout=5)
    with project.review(waiting.id) as owner:
        assert owner.snapshot()["waiting"]["payload"]["arguments"]["command"] == command
    project.reply(waiting.id, waiting.request_id, "permission.allow_once")
    delivered = done.get(timeout=5)
    assert delivered.delivery == "delivered" and delivered.evidence["commands"] == 1
    assert {tool["name"] for tool in worker.requests[4].tools} == {"submit_report", "report_blocker"}
    approve("Ship")
    sent = done.get(timeout=5)
    assert (sent.summary, sent.delivery) == ("Sent", "delivered")
    assert sent.evidence["tool_failures"] == 2
    assert sent.evidence["edited_files"] == 1
    assert (project.root / "manifest").read_text() == "sent" and not (project.root / "unassigned").exists()
    assert {"bash", "run_required_check"}.isdisjoint(tool["name"] for tool in worker.requests[-1].tools)
    assert "producer alone owns" in worker.requests[-1].system
    assert "use required_check verbatim" not in worker.requests[-1].system


def test_failed_delivery_check_cannot_substitute_a_different_value(open_project, monkeypatch, tmp_path):
    done = Queue()
    worker = Provider(
        call("edit", {"creates": [{"path": "source", "content": "420"}]}, "write"),
        call("run_required_check", {}, "validate"),
        call("edit", {"path": "source", "old": "420", "new": "320"}, "substitute"),
        call("run_required_check", {}, "retry"),
        *delivered("I chose a different value"),
    )
    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(worker, model, provider_id=provider)
    ))
    primary = Provider(call("delegate_delivery", {
        "producer": {"title": "Change", "task": "Use 420", "required_edits": ["source"]},
        "delivery": {"title": "Ship", "task": "Write manifest", "required_edits": ["manifest"]},
        "check": "exit 7",
    }), text("Started"))
    session = open_project(provider=primary, notify=done.put)
    session.switch_mode("coordinator")
    session.run("Use 420. Validate before shipping.")
    project = session.project
    for _ in range(2):
        info = done.get(timeout=5)
        project.reply(info.id, info.request_id, "permission.allow_once")
    failed = done.get(timeout=5)
    assert failed.delivery == "incomplete" and failed.evidence["commands"] == 1
    blocked = {tool["name"] for tool in worker.requests[2].tools}
    assert {"ask_user", "report_blocker"} <= blocked
    assert blocked.isdisjoint({"edit", "write", "run_required_check", "submit_report"})
    assert (tmp_path / "source").read_text() == "420"
    with project.worker_reports([failed]):
        with pytest.raises(ValueError, match="user"):
            project.delegate("Use 320 instead", session_id=failed.id)
    assert next(t.status for t in project.sessions() if t.name == "Ship") == "blocked"


def test_restored_join_updates_remaining_owners_before_starting_once(open_project, monkeypatch):
    from penhin_code.coordinator.tasks import PlanTask

    done = Queue()

    def respond(request):
        prompt = request.messages[-1]["content"]
        if prompt in ("Check A", "Check B"):
            return call("report_blocker", {"reason": "Needs input"})
        if prompt in ("Fix A", "Fix B"):
            return submission(prompt + " complete")
        if prompt == "Combine":
            assert all(f"Fix {key} complete" in str(request.messages) for key in ("A", "B"))
            return text("Combined")
        return text()

    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(Provider(respond, text()), model, provider_id=provider)
    ))
    session = open_project(provider=Provider(), notify=done.put)
    session.switch_mode("coordinator")
    first, second, join = session.project.delegate_plan([
        PlanTask(title="A", task="Check A"), PlanTask(title="B", task="Check B"),
        PlanTask(title="Join", task="Combine", depends_on=["A", "B"]),
    ])
    for _ in range(2):
        assert done.get(timeout=5).delivery == "incomplete"
    session.close()
    restored = open_project(provider=Provider(), notify=done.put)
    project = restored.project
    project.delegate("Fix A", session_id=first["id"])
    assert done.get(timeout=5).id == first["id"]
    status = next(t for t in project.recent_threads() if t["id"] == join["id"])
    assert status["blocked_by"] == ("B",) and not project.conversation(join["id"])
    project.delegate("Fix B", session_id=second["id"])
    assert {done.get(timeout=5).id, done.get(timeout=5).id} == {second["id"], join["id"]}
    assert not project.settings.pending_plans and done.empty()


@pytest.mark.parametrize("clarification", [True, False], ids=["question", "approval"])
def test_new_user_turn_may_answer_a_restored_question_but_never_an_approval(
    open_project, monkeypatch, tmp_path, clarification,
):
    done = Queue()
    pending = (call("ask_user", {"questions": [{"question": "Which batch?", "options": ["320", "180"]}]})
               if clarification else call("edit", {"creates": [{"path": "file", "content": "no"}]}))
    worker = Provider(pending, *delivered("Accepted 280"), text("Delivered"))
    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(worker, model, provider_id=provider)
    ))
    primary = Provider(call("delegate_plan", {"tasks": [
        {"title": "Batch", "task": "Choose batch"},
        {"title": "Manifest", "task": "Create manifest", "depends_on": ["Batch"]},
    ]}), text("Started"))
    setup = open_project(provider=primary, notify=done.put)
    setup.switch_mode("coordinator")
    setup.run("Set a batch and write its manifest")
    wait = done.get(timeout=5)
    assert wait.status == "waiting"
    setup.close()

    def answer(request):
        assert (wait.request_id in str(request.messages)) == clarification
        assert "Which batch?" not in str(request.messages)
        return call("answer_worker", {"request_id": wait.request_id,
                                      "answer": "280" if clarification else "permission.allow_once"}, "reply")

    primary = Provider(answer, text("Acknowledged"))
    reopened = open_project(provider=primary, notify=done.put)
    reopened.run("那就改成 280 吧。")
    if clarification:
        assert {done.get(timeout=5).delivery, done.get(timeout=5).delivery} == {"delivered"}
        assert "280" in str(worker.requests[1].messages[-1])
        assert not reopened.project.settings.pending_plans
    else:
        assert primary.requests[-1].messages[-1]["content"][0]["is_error"]
        assert reopened.project.input_request(wait.id).id == wait.request_id
        assert not (tmp_path / "file").exists() and done.empty()


def commit_check(root):
    for args in [["init", "-q"], ["add", "verify.py"],
                 ["-c", "user.name=T", "-c", "user.email=t@example.invalid", "commit", "-qm", "base"]]:
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


@pytest.mark.parametrize("finish", ["unchecked", "verified", "clarify"])
def test_worktree_owner_can_correct_an_error_but_must_verify_before_handoff(
    open_project, monkeypatch, tmp_path, finish,
):
    done = Queue()
    (tmp_path / "verify.py").write_text("from calc import add\nassert add(3, 4) == 7\n")
    commit_check(tmp_path)
    command = ("python" if os.name == "nt" else "python3") + " -B verify.py"
    actions = [
        call("edit", {"creates": [{"path": "calc.py", "content": "def add(a,b): return a-b"}]}, "write"),
        call("run_required_check", {}, "first"),
        call("edit", {"path": "verify.py", "old": "7", "new": "-1"}, "outside"),
        call("edit", {"path": "calc.py", "old": "a-b", "new": "a+b"}, "fix"),
    ]
    if finish != "unchecked":
        actions.append(call("run_required_check", {}, "verify"))
    if finish == "clarify":
        actions.append(call("ask_user", {"questions": [{"question": "Which report language?"}]}, "lang"))
    worker = Provider(*actions, *delivered("Implemented addition"), text("Used addition"))
    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(worker, model, provider_id=provider)
    ))
    primary = Provider(call("delegate_plan", {"tasks": [
        {"title": "Add", "task": "Implement addition", "worktree": True,
         "required_edits": ["calc.py"], "required_check": command},
        {"title": "Use", "task": "Use addition", "depends_on": ["Add"]},
    ]}), text("Started"))
    session = open_project(provider=primary, notify=done.put)
    session.switch_mode("coordinator")
    session.run("Implement and use addition")
    project = session.project
    consumer = next(t for t in project.sessions() if t.name == "Use")
    output = tmp_path / "calc.py"
    for _ in range(3 if finish == "unchecked" else 4):
        waiting = done.get(timeout=5)
        assert waiting.name == "Add" and waiting.status == "waiting", waiting
        assert project.input_request(waiting.id).kind == "tool_approval"
        assert not output.exists() and project.thread(consumer.id).status == "blocked"
        project.reply(waiting.id, waiting.request_id, "permission.allow_once")
    if finish == "clarify":
        question = done.get(timeout=5)
        assert project.input_request(question.id).kind == "text"
        project.reply(question.id, question.request_id, "English")
    owner = done.get(timeout=5)
    assert owner.evidence["nonzero_exits"] == 1
    if finish != "unchecked":
        assert owner.delivery == "delivered" and owner.evidence["commands"] == 2
        assert output.read_text() == "def add(a,b): return a+b"
        assert done.get(timeout=5).id == consumer.id
    else:
        assert owner.delivery == "incomplete" and not output.exists()
        assert project.thread(consumer.id).status == "blocked"


@pytest.mark.parametrize("isolated", [False, True])
def test_decision_after_a_failed_check_reopens_only_the_requested_revision(open_project, monkeypatch, tmp_path, isolated):
    done = Queue()
    (tmp_path / "verify.py").write_text(
        "from pathlib import Path\nraise SystemExit(int(Path('time').read_text() != '10:35'))"
    )
    command = ("python" if os.name == "nt" else "python3") + " verify.py"
    if isolated:
        commit_check(tmp_path)
    worker = Provider(
        call("edit", {"creates": [{"path": "time", "content": "09:10"}]}, "write"),
        call("run_required_check", {}, "first"),
        call("ask_user", {"questions": [{"question": "Slot unavailable. New time?"}]}, "slot"),
        call("edit", {"path": "time", "old": "09:10", "new": "10:35"}, "correct"),
        call("run_required_check", {}, "check"),
        *delivered("10:35 validated"),
        call("edit", {"creates": [{"path": "doors", "content": "10:20"}]}, "ship"),
        text("Done"),
    )
    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(worker, model, provider_id=provider)
    ))
    producer = {"title": "Schedule", "task": "Use 09:10", "required_edits": ["time"]}
    delivery = {"title": "Doors", "task": "Prepare slip", "required_edits": ["doors"]}
    if isolated:
        group = call("delegate_plan", {"tasks": [
            dict(producer, worktree=True, required_check=command),
            dict(delivery, depends_on=["Schedule"]),
        ]})
    else:
        group = call("delegate_delivery", {"producer": producer, "check": command, "delivery": delivery})
    primary = Provider(group, text("Started"))
    session = open_project(provider=primary, notify=done.put)
    session.switch_mode("coordinator")
    session.run("Schedule and prepare slip")

    def approve(project, name):
        info = done.get(timeout=5)
        assert (info.status, info.name) == ("waiting", name)
        assert project.input_request(info.id).kind == "tool_approval"
        project.reply(info.id, info.request_id, "permission.allow_once")

    approve(session.project, "Schedule")
    approve(session.project, "Schedule")
    waiting = done.get(timeout=5)
    assert session.project.input_request(waiting.id).kind == "text"
    with session.project.worker_reports([waiting]), pytest.raises(ValueError, match="user"):
        session.project.reply(waiting.id, waiting.request_id, "10:35")
    if isolated:
        assert not (tmp_path / "time").exists()
    session.close()
    primary = Provider(call("answer_worker", {"request_id": waiting.request_id, "answer": "10:35"}, "answer"),
                       text("Revising"))
    reopened = open_project(provider=primary, notify=done.put)
    reopened.run("Use 10:35")
    approve(reopened.project, "Schedule")
    approve(reopened.project, "Schedule")
    first, second = done.get(timeout=5), done.get(timeout=5)
    owner, shipment = sorted((first, second), key=lambda item: item.id != waiting.id)
    assert owner.delivery == "delivered" and owner.evidence["commands"] == 2
    assert {"edit", "write", "run_required_check"} <= {tool["name"] for tool in worker.requests[3].tools}
    assert owner.evidence["nonzero_exits"] == 1 and shipment.name == "Doors"
    assert (tmp_path / "time").read_text() == "10:35"
    reopened.project.reply(shipment.id, shipment.request_id, "permission.allow_once")
    assert done.get(timeout=5).delivery == "delivered"
    assert (tmp_path / "doors").read_text() == "10:20"
