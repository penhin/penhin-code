import json

import pytest

from penhin_code.agent.planning import PlanningState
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
    runner.session.save_dialogue(
        "planning", PlanningState(approved=True, content="Old task")
    )
    runner.run("new task")
    assert not runner.session.planning.approved
    assert "Old task" not in provider.requests[0].system


def test_recorded_final_answer_recovers_without_an_extra_question(make_runner):
    from penhin_code.agent import clarification

    runner, _ = make_runner(
        call(
            "ask_user",
            {"questions": [{"question": "Target?", "options": ["A", "B", "C"]}]},
        )
    )
    runner.run("ask")
    clarification.accept_reply(runner.session, "2")  # Crash before the core resume.
    identifier = runner.session.core.id
    runner.close()
    restored, _ = make_runner(text(), session_id=identifier)
    assert restored.input_request is None
    assert restored.run().status == "complete"
    assert results(restored.session)[0]["value"]["data"]["answers"][0]["answer"] == "B"


def test_recorded_plan_approval_recovers_without_losing_followup(make_runner):
    from penhin_code.agent import planning

    runner, _ = make_runner(text('{"content":"Read the workspace"}'))
    handle_plan_command([], runner.session)
    runner.run("plan")
    planning.accept_reply(runner.session, "1")  # Crash before submitting feedback.
    identifier = runner.session.core.id
    runner.close()
    restored, provider = make_runner(text(), session_id=identifier)
    assert restored.run().status == "complete"
    assert "User approved" in provider.requests[0].messages[-1]["content"]
    assert restored.session.core.state.metadata["planning_submission"] is None
    assert restored.session.planning.approved
