"""Optional suggestions use local history or one metered, tool-free request."""

import json
import subprocess
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from penhin import AuthService
from penhin.models import LLMUsage

from penhin_code import interaction, suggestions
from penhin_code.cli.suggestions import SuggestionPolicy, Suggestions, opening_prompt
from penhin_code.tools.workspace import Workspace
from tests.helpers import Provider, text


def test_opening_reads_only_the_most_recent_local_commit_for_this_workspace(tmp_path):
    assert opening_prompt is interaction.opening_prompt
    root = tmp_path / "project"
    root.mkdir()
    workspace = Workspace(root)
    assert not opening_prompt(workspace)

    def git(*args):
        return subprocess.run(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.org",
             "-c", "commit.gpgsign=false", *args],
            check=True, capture_output=True, cwd=tmp_path, text=True,
        ).stdout.strip()

    git("init", "-q")
    assert not opening_prompt(workspace)
    (root / "new").write_text("a")
    git("add", "project")
    git("commit", "-qm", "Preserve old names", "-m", "private body")
    commit = git("rev-parse", "--short", "HEAD")
    (tmp_path / "other").write_text("b")
    git("add", "other")
    git("commit", "-qm", "Outside workspace")
    prompt = opening_prompt(workspace, "zh")
    assert commit in prompt and "Preserve old names" in prompt and "提交" in prompt
    assert "private body" not in prompt and "Outside" not in prompt and "example.org" not in prompt
    assert interaction.opening_prompt(workspace) == f"Check recent commit {commit} “Preserve old names” for regressions."
    workspace.set_inputs({"new": "someone-else"}, "current")
    assert not opening_prompt(workspace)


@pytest.mark.parametrize("owner", ["current", "someone-else"])
def test_restricted_opening_does_not_even_query_git(tmp_path, monkeypatch, owner):
    workspace = Workspace(tmp_path)
    workspace.set_inputs({"private": owner}, "current")
    git = Mock(side_effect=AssertionError("Git history should not be read"))
    monkeypatch.setattr(interaction, "run_git", git)
    assert not interaction.opening_prompt(workspace)
    git.assert_not_called()


@pytest.mark.parametrize("subject", ["unsafe\x1b[2J", "ab\u202e", "sensitive-token", "a" * 200])
def test_unsafe_git_subject_falls_back_to_a_local_commit_reference(tmp_path, monkeypatch, subject):
    monkeypatch.setenv("TEST_API_KEY", "sensitive-token")
    monkeypatch.setattr(interaction, "run_git", lambda _: SimpleNamespace(stdout=f"abc1234\t{subject}\n"))
    prompt = opening_prompt(Workspace(tmp_path))
    assert "abc1234" in prompt and subject not in prompt and prompt.isprintable()


def session_with_answer(reply):
    status = SimpleNamespace(
        session_id="project", revision=1, has_messages=True, status="complete",
        estimated_input_tokens=100, context_window=10000,
    )
    def request(*args, **kwargs):
        return SimpleNamespace(revision=status.revision, answer=Mock(return_value=reply))
    return SimpleNamespace(model=object(), status=lambda: status, side_question=Mock(side_effect=request))


def test_both_features_share_a_bounded_request_without_changing_history(make_runner, monkeypatch):
    policy = SuggestionPolicy()
    session, primary = make_runner(text("Only the empty file case remains."))
    session.run("Check file importing")
    session.model.auth = AuthService(environment={"OPENAI_API_KEY": "offline-key"})
    session.model.provider_id = "openai"
    before = session.core.state
    response = Suggestions("Can you check an empty file?", "No Windows test ran.")
    provider = Provider(text(json.dumps(vars(response))))
    create = provider.create_message
    provider.create_message = lambda request: replace(create(request), usage=LLMUsage(400, 28))
    monkeypatch.setattr("penhin.models.client.create_provider", lambda *args, **kwargs: provider)

    assert policy.prepare(session) is None
    job = policy.prepare(session, follow_up=True, reminders=True, usage={"cache_read_input_tokens": 100})
    assert not provider.requests and job() == response
    request, = provider.requests
    assert request.max_tokens == policy.OUTPUT_TOKENS and not request.tools
    data = json.loads(request.messages[0]["content"])
    assert "empty file" in data["transcript"]
    assert '"prompt"' in data["question"] and '"reminder"' in data["question"]
    assert policy.prepare(session, follow_up=True) is None
    assert session.core.state == before and len(primary.requests) == 1
    assert (policy.calls, policy.metered, policy.input_tokens, policy.output_tokens) == (1, 1, 400, 28)
    assert policy.acceptances == 0
    policy.accepted()
    assert policy.acceptances == 1


def test_no_request_for_idle_empty_waiting_cold_or_expensive_context():
    policy = SuggestionPolicy()
    session = session_with_answer("{}")
    status = session.status()
    assert policy.prepare(session) is None
    status.has_messages = False
    assert policy.prepare(session, follow_up=True) is None
    status.has_messages = True
    status.status = "waiting"
    assert policy.prepare(session, reminders=True) is None
    status.status = "complete"
    assert policy.prepare(session, follow_up=True, usage={"cache_read_input_tokens": 0}) is None
    status.revision += 1
    assert policy.prepare(session, reminders=True, usage={"context_tokens": 9900}) is None
    status.revision += 1
    status.estimated_input_tokens = 9000
    assert policy.prepare(session, follow_up=True) is None
    session.side_question.assert_not_called()
    assert policy.calls == 0


def test_cooldown_and_request_budget_apply_even_when_generation_is_empty(monkeypatch):
    now = 0
    monkeypatch.setattr(suggestions, "monotonic", lambda: now)
    policy = SuggestionPolicy()
    session = session_with_answer("{}")
    assert policy.prepare(session, follow_up=True)() == Suggestions()
    session.status().revision += 1
    assert policy.prepare(session, reminders=True) is None
    for _ in range(policy.MAX_CALLS - 1):
        session.status().revision += 1
        now += policy.COOLDOWN
        assert policy.prepare(session, reminders=True)() == Suggestions()
    session.status().revision += 1
    now += policy.COOLDOWN
    assert policy.prepare(session, follow_up=True) is None
    assert policy.calls == session.side_question.call_count == policy.MAX_CALLS


def test_ignore_backoff_recovers_on_acceptance_without_silencing_separate_reminders(monkeypatch):
    policy = SuggestionPolicy()
    session = session_with_answer('{"prompt": "Check cancellation?", "reminder": "No timeout test."}')
    monkeypatch.setattr(suggestions, "monotonic", lambda: session.status().revision * policy.COOLDOWN)

    def turn(**kwargs):
        session.status().revision += 1
        job = policy.prepare(session, follow_up=True, **kwargs)
        return job() if job else None

    for _ in range(2):
        assert turn() == Suggestions(prompt="Check cancellation?")
        policy.ignored()
    assert turn() is None
    assert turn().prompt
    policy.ignored()
    assert turn(reminders=True) == Suggestions(reminder="No timeout test.")
    assert '"prompt"' not in session.side_question.call_args.args[0]
    assert turn() is None and turn() is None
    assert turn().prompt
    policy.accepted()
    assert turn().prompt and policy.acceptances == 1


def test_only_known_feedback_persists_and_removes_repeat_after_restart():
    policy = SuggestionPolicy()
    reminder = "No check on Windows."
    assert not policy.feedback(reminder, "dismiss") and not policy.known
    quote = policy.feedback(reminder, "quote", "zh")
    assert reminder in quote and "依据" in quote and not policy.known
    assert not policy.feedback(reminder, "known")
    assert len(policy.known) == 1 and "Windows" not in str(policy.known)
    restarted = SuggestionPolicy(known=[*policy.known, *policy.known, "not a hash"])
    assert restarted.known == policy.known and restarted.calls == 0
    session = session_with_answer('{"prompt":"Unrequested", "reminder":"No   check on WINDOWS!"}')
    assert restarted.prepare(session, reminders=True)() == Suggestions()
    assert reminder not in session.side_question.call_args.args[0]


@pytest.mark.parametrize("reply", [
    "plain answer", "[]", "{}", '{"prompt":true}', '{"prompt":" /mode solo"}', '{"prompt":"q"}',
    '{"prompt":"a\\n/help"}', '{"prompt":"secret-value"}', json.dumps({"prompt": "x" * 161}),
])
def test_unusable_suggestions_stay_silent(reply, monkeypatch):
    monkeypatch.setenv("TEST_API_KEY", "secret-value")
    policy = SuggestionPolicy()
    session = session_with_answer(reply)
    assert policy.prepare(session, follow_up=True)() == Suggestions()
