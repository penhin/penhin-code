import json

import pytest

from penhin_code.agent.session import PlanningState
from penhin_code.cli.commands.session import handle_plan_command
from tests.helpers import call, text
from tests.test_runner import results


def test_plan_gate_survives_permission_changes_until_final_approval(
    tmp_path, make_runner
):
    (tmp_path / "note.txt").write_text("before")
    runner, provider = make_runner(
        call("edit", {"path": "note.txt", "old": "before", "new": "wrong"}),
        text(json.dumps({"content": "Change note; verify its contents."})),
        call("edit", {"path": "note.txt", "old": "before", "new": "after"}, "edit-2"),
        text(),
        mode="full-access",
    )
    handle_plan_command([], runner.session)
    assert runner.run("plan a change").status == "waiting"
    assert runner.input_request.kind == "plan_review"
    assert (tmp_path / "note.txt").read_text() == "before"
    assert results(runner.session)[0]["error"] == "permission_denied"
    assert runner.resume(runner.input_request.id, "1").status == "complete"
    assert (tmp_path / "note.txt").read_text() == "after"
    assert runner.session.planning.approved
    assert "user approved" in provider.requests[-1].system.lower()


def test_plan_approval_does_not_approve_edit(tmp_path, make_runner):
    (tmp_path / "note.txt").write_text("before")
    runner, _ = make_runner(
        text('{"content":"Update the note"}'),
        call("edit", {"path": "note.txt", "old": "before", "new": "after"}),
        text(),
    )
    handle_plan_command([], runner.session)
    runner.run("plan")
    assert runner.resume(runner.input_request.id, "1").status == "waiting"
    assert runner.input_request.kind == "tool_approval"
    assert (tmp_path / "note.txt").read_text() == "before"
    runner.resume(runner.input_request.id, "1")
    assert (tmp_path / "note.txt").read_text() == "after"


def test_planning_feedback_and_review_survive_restart(make_runner):
    runner, _ = make_runner(text('{"content":"First plan"}'))
    handle_plan_command([], runner.session)
    runner.run("plan")
    runner.resume(runner.input_request.id, "2")
    identifier = runner.session.core.id
    runner.close()
    restored, provider = make_runner(
        text('{"content":"Revised plan"}'), session_id=identifier
    )
    assert restored.input_request.kind == "text"
    restored.resume(restored.input_request.id, "Keep the public API")
    assert restored.input_request.kind == "plan_review"
    assert restored.session.planning.feedback == ["Keep the public API"]
    assert not restored.session.planning.approved
    assert "Keep the public API" in provider.requests[0].system


def test_clarification_other_and_multiple_answers_are_durable(make_runner):
    questions = [
        {"question": "Target?", "options": ["A", "B", "C"]},
        {"question": "Scope?", "options": ["D", "E", "F"]},
    ]
    runner, _ = make_runner(call("ask_user", {"questions": questions}))
    runner.run("clarify")
    old_request = runner.input_request
    runner.resume(old_request.id, "4")
    with pytest.raises(ValueError, match="stale"):
        runner.resume(old_request.id, "old reply")
    identifier = runner.session.core.id
    runner.close()
    restored, _ = make_runner(text(), session_id=identifier)
    assert restored.input_request.kind == "text"
    restored.resume(restored.input_request.id, "2")
    assert restored.input_request.kind == "question"
    restored.resume(restored.input_request.id, "1")
    result = results(restored.session)[0]["value"]
    assert [item["answer"] for item in result["data"]["answers"]] == ["2", "D"]
    assert not restored.session.planning.approved
    assert not restored.session.approval.approved


def test_invalid_questions_are_a_tool_error_and_do_not_pause(make_runner):
    runner, _ = make_runner(
        call(
            "ask_user",
            {"questions": [{"question": "Target?", "options": ["A", "a", "C"]}]},
        ),
        text(),
    )
    assert runner.run("ask").status == "complete"
    assert results(runner.session)[0]["error"]
    assert runner.input_request is None


def test_new_user_turn_clears_old_plan_approval(make_runner):
    runner, provider = make_runner(text())
    runner.session.save_planning(
        PlanningState(approved=True, content="Old task")
    )
    runner.run("new task")
    assert not runner.session.planning.approved
    assert "Old task" not in provider.requests[0].system


def test_recorded_final_answer_recovers_without_an_extra_question(make_runner):
    runner, _ = make_runner(
        call(
            "ask_user",
            {"questions": [{"question": "Target?", "options": ["A", "B", "C"]}]},
        )
    )
    runner.run("ask")
    runner.session.accept_clarification_reply("2")  # Crash before the core resume.
    identifier = runner.session.core.id
    runner.close()
    restored, _ = make_runner(text(), session_id=identifier)
    assert restored.input_request is None
    assert restored.run().status == "complete"
    assert results(restored.session)[0]["value"]["data"]["answers"][0]["answer"] == "B"


def test_recorded_plan_approval_recovers_without_losing_followup(make_runner):
    runner, _ = make_runner(text('{"content":"Read the workspace"}'))
    handle_plan_command([], runner.session)
    runner.run("plan")
    runner.session.accept_planning_reply("1")  # Crash before submitting feedback.
    identifier = runner.session.core.id
    runner.close()
    restored, provider = make_runner(text(), session_id=identifier)
    assert restored.run().status == "complete"
    assert "User approved" in provider.requests[0].messages[-1]["content"]
    assert restored.session.core.state.metadata["planning_submission"] is None
    assert restored.session.planning.approved


def test_pending_plan_reply_rejects_new_task_without_replacing_report(
    make_runner, tmp_path,
):
    note = tmp_path / "note.txt"
    note.write_text("original task baseline")
    runner, _ = make_runner(text('{"content":"Append once to the execution log"}'))
    handle_plan_command([], runner.session)
    assert runner.run("plan the change").status == "waiting"
    report_id = runner.session.core.state.metadata["coding_report"]
    report_path = runner.report.path
    baseline = json.loads(report_path.read_text())["baseline"]
    note.write_text("changed while awaiting approval")

    runner.session.accept_planning_reply("1")  # Crash before submitting the reply.
    submission = runner.session.core.state.metadata["planning_submission"]
    identifier = runner.session.core.id
    runner.close()
    restored, provider = make_runner(
        call("bash", {"command": "echo once >> executions.txt"}),
        text(),
        mode="full-access",
        session_id=identifier,
    )

    with pytest.raises(ValueError, match="Continue the pending planning reply"):
        restored.run("unrelated new task")
    assert restored.session.core.state.metadata["coding_report"] == report_id
    assert restored.report.path == report_path
    assert json.loads(report_path.read_text())["baseline"] == baseline
    assert restored.session.core.state.metadata["planning_submission"] == submission
    assert provider.requests == []

    assert restored.run().status == "complete"
    assert restored.run().status == "complete"
    assert (tmp_path / "executions.txt").read_text().splitlines() == ["once"]
    assert len(provider.requests) == 2
    assert sum(
        message.get("content") == submission["query"]
        for message in restored.session.messages
    ) == 1
    assert not any(
        message.get("content") == "unrelated new task"
        for message in restored.session.messages
    )
    assert restored.session.core.state.metadata["planning_submission"] is None
    assert restored.session.core.state.metadata["coding_report"] == report_id
    assert restored.report.path == report_path
    assert json.loads(report_path.read_text())["baseline"] == baseline


def test_completed_planning_response_recovers_after_metadata_save_failure(
    make_runner, monkeypatch,
):
    plan = "Keep the public API and verify the change"
    runner, provider = make_runner(text(json.dumps({"content": plan})))
    handle_plan_command([], runner.session)
    save = runner.session.core.store.save

    def fail_planning_review(candidate, *, expected_revision):
        if candidate.metadata.get("planning", {}).get("awaiting") == "approval":
            raise OSError("planning metadata save failed")
        return save(candidate, expected_revision=expected_revision)

    monkeypatch.setattr(runner.session.core.store, "save", fail_planning_review)
    with pytest.raises(OSError, match="planning metadata save failed"):
        runner.run("plan the change")
    assert runner.session.core.inspect().status == "complete"
    assert len(provider.requests) == 1
    messages = runner.session.core.state.messages
    identifier = runner.session.core.id
    runner.close()

    restored, resumed_provider = make_runner(session_id=identifier)
    assert restored.session.core.inspect().status == "complete"
    assert restored.input_request is None
    assert restored.run().status == "waiting"
    assert restored.input_request.kind == "plan_review"
    assert restored.input_request.message == plan
    assert restored.session.core.state.messages == messages
    assert resumed_provider.requests == []
    restored.close()

    reopened, _ = make_runner(session_id=identifier)
    assert reopened.input_request.kind == "plan_review"
    assert reopened.input_request.message == plan
