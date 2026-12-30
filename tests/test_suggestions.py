"""Explicit, metered follow-ups share terminal policy and preserve the durable checkpoint."""

import json
from dataclasses import replace

import pytest
from penhin import AuthService, SessionConflict
from penhin.models import LLMUsage
from penhin_code import config, suggestions
from penhin_code.cli import suggestions as terminal
from penhin_code.suggestions import EditorHints, SuggestionPolicy, Suggestions
from penhin_code.tools.workspace import Workspace

from tests.helpers import Provider, text


def completed(make_runner, monkeypatch, *, reply=None):
    session, primary = make_runner(text("One setup step remains."))
    session.run("Check the setup")
    session.model.auth = AuthService(environment={"OPENAI_API_KEY": "offline-key"})
    session.model.provider_id = "openai"
    payload = reply or {"prompt": "What remains?", "reminder": "Windows was not checked."}
    provider = Provider(text(json.dumps(payload)))
    create = provider.create_message
    provider.create_message = lambda request: replace(create(request), usage=LLMUsage(120, 25))
    monkeypatch.setattr("penhin.models.client.create_provider", lambda *_a, **_k: provider)
    hints = EditorHints()
    hints.start(session.workspace)
    return hints, session, primary, provider


def test_paid_options_are_explicit_and_the_terminal_uses_the_shared_policy(make_runner, monkeypatch):
    hints, session, primary, provider = completed(make_runner, monkeypatch)
    assert terminal.SuggestionPolicy is SuggestionPolicy
    assert terminal.Suggestions is Suggestions
    assert isinstance(terminal.EditorHints(), EditorHints)
    before = session.core.state
    assert not provider.requests
    config.set_editor_option("suggestions", True)
    for fields in ({}, {"follow_up": False}, {"follow_up": 1}, {"reminders": "true"}):
        with pytest.raises(ValueError):
            hints.generate_once(session, expected_revision=session.revision, **fields)
    assert not provider.requests
    usage = []
    result = hints.generate_once(
        session, expected_revision=session.revision, follow_up=True, reminders=True, language="zh",
        on_usage=usage.append,
    )
    assert result == {
        "prompt": "What remains?", "reminder": "Windows was not checked.",
        "quote": "请说明这条提醒的依据和影响：「Windows was not checked.」",
        "requested": True, "calls": 1, "metered": 1, "tokens": 145,
    }
    assert usage == [LLMUsage(120, 25)]
    request, = provider.requests
    assert request.max_tokens == SuggestionPolicy.OUTPUT_TOKENS and not request.tools
    assert "One setup step remains" in json.loads(request.messages[0]["content"])["transcript"]
    assert session.core.state == before and len(primary.requests) == 1
    assert config.editor_options()["suggestions"] and not config.editor_options()["reminders"]


def test_paid_request_does_not_run_for_stale_or_wrong_workspace(make_runner, monkeypatch, tmp_path):
    hints, session, _, provider = completed(make_runner, monkeypatch)
    with pytest.raises(SessionConflict):
        hints.generate_once(session, expected_revision=session.revision - 1, reminders=True)
    hints.start(Workspace(tmp_path / "other"))
    with pytest.raises(ValueError):
        hints.generate_once(session, expected_revision=session.revision, reminders=True)
    assert not provider.requests and not hints.policy.calls


def test_metered_completion_does_not_trust_unselected_or_unsafe_text(make_runner, monkeypatch):
    hints, session, _, provider = completed(
        make_runner, monkeypatch, reply={"prompt": "! danger", "reminder": "Unrequested reminder."},
    )
    result = hints.generate_once(session, expected_revision=session.revision, follow_up=True)
    assert result["requested"] and not result["prompt"] and not result["reminder"] and not result["quote"]
    assert len(provider.requests) == 1 and not config.editor_options()["suggestions"]


def test_revisiting_an_old_checkpoint_cannot_charge_twice(make_runner, monkeypatch):
    now = 0
    monkeypatch.setattr(suggestions, "monotonic", lambda: now)
    hints, session, _, _ = completed(make_runner, monkeypatch)
    first = hints.generate_once(session, expected_revision=session.revision, follow_up=True)
    assert first["requested"]
    _, second, _, provider = completed(make_runner, monkeypatch)
    assert not hints.generate_once(second, expected_revision=second.revision, reminders=True)["requested"]
    now += SuggestionPolicy.COOLDOWN
    assert hints.generate_once(second, expected_revision=second.revision, reminders=True)["requested"]
    now += SuggestionPolicy.COOLDOWN
    result = hints.generate_once(session, expected_revision=session.revision, follow_up=True)
    assert not result["requested"] and result["calls"] == 2 and len(provider.requests) == 1
