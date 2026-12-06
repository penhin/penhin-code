import pytest

from penhin_code.agent.session import Question, parse_response
from tests.helpers import call, text
from tests.test_runner import results


@pytest.mark.parametrize("options,reply,expected", [
    ([], "4", "4"),
    (["staging", "production"], "2", "production"),
    (["A", "B", "C"], "3", "C"),
])
def test_question_count_and_saved_resume(make_runner, options, reply, expected):
    runner, _ = make_runner(call("ask_user", {"questions": [{"question": "Which environment?", "options": options}]}), text())
    assert runner.run("clarify").status == "waiting"
    request = runner.input_request
    assert request.kind == ("question" if options else "text")
    assert request.message == "Which environment?"
    assert len(request.options) == (len(options) + 1 if options else 0)
    resumed, _ = make_runner(text(), session_id=runner.session.core.id)
    assert resumed.input_request == request
    assert resumed.resume(request.id, reply).status == "complete"
    assert results(resumed.session)[0]["value"]["data"]["answers"][0]["answer"] == expected


def test_other_follows_actual_number_of_options(make_runner):
    runner, _ = make_runner(call("ask_user", {"questions": [{"question": "Target?", "options": ["staging", "production"]}]}), text())
    runner.run("clarify")
    assert runner.input_request.options[-1] == ("3", "其它")
    assert runner.resume(runner.input_request.id, "3").status == "waiting"
    assert runner.input_request.kind == "text"
    assert runner.input_request.message == "Target?"
    runner.resume(runner.input_request.id, "2")
    assert results(runner.session)[0]["value"]["data"]["answers"][0]["answer"] == "2"


def test_free_text_question_can_omit_options():
    assert Question(question="What is the target?").options == []


@pytest.mark.parametrize("options", [[], ["one"], ["one", "two"], ["one", "two", "three"]])
def test_planning_uses_same_question_contract(options):
    import json
    questions, _ = parse_response([{"type": "text", "text": json.dumps({"questions": [{"question": "Target?", "options": options}]})}])
    assert questions[0]["options"] == options
