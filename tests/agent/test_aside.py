"""A side question reads one checkpoint and has no access to the agent loop."""

import json
from unittest.mock import Mock

import pytest
from penhin import AuthenticationRequired, AuthService, ModelClient, ResourceBudget, TextGenerationError
from penhin.models import LLMUsage
from penhin.session import SessionState

from penhin_code.agent.context import ASIDE_INPUT_TOKENS, prepare_aside
from tests.helpers import Provider, call, text


def offline_transport(monkeypatch, response):
    side = Provider(response)
    side.client = Mock()
    create = Mock(return_value=side)
    monkeypatch.setattr("penhin.models.client.create_provider", create)
    monkeypatch.setattr("penhin_code.models.auth_service", lambda: pytest.fail("lost runtime auth"))
    return side, create


def test_aside_only_sends_visible_committed_evidence_from_one_checkpoint(make_runner, tmp_path, monkeypatch):
    side, connect = offline_transport(monkeypatch, text("A column is missing"))
    (tmp_path / "log").write_text("missing column 7")
    runner, primary = make_runner(
        text("hidden reply"),
        text("Reviewed logs") + [{"type": "reasoning", "text": "private reasoning"}]
        + call("read", {"path": "log"}, "read-log")
        + call("write", {"path": "output", "content": "unapproved draft"}, "write-output"),
    )
    runner.run("hidden question")
    runner.force_snip_turns([1])
    assert runner.run("Check latest failure").status == "waiting"
    before = runner.core.state
    assert before.pending.results
    state = runner.core.state
    state.messages[-1]["provider_data"] = {"opaque": "provider replay"}
    state.messages[-1]["content"][0]["_meta"] = {"note": "block metadata"}
    model = runner.model
    model.provider_id = "openai"
    model.provider_options = {"base_url": "https://gateway.example/v1"}
    model.auth = AuthService(environment={"OPENAI_API_KEY": "offline-key"})
    model.thinking_level = "high"
    model.continuation = "main continuation"
    question = "Why?\n  保留缩进"
    snapshot = prepare_aside(state, model, question)
    assert snapshot.revision == before.revision and not snapshot.truncated
    connect.assert_not_called()

    state.messages.append({"role": "user", "content": "later evidence"})
    model.provider_options.clear()
    model.thinking_level = "low"
    model.close()
    assert snapshot.answer() == "A column is missing"
    assert connect.call_args.args[0] == "openai"
    assert connect.call_args.kwargs["base_url"] == "https://gateway.example/v1"
    request, = side.requests
    assert request.thinking_level == "high" and request.model == "offline"
    assert not request.tools and request.continuation is None
    evidence = json.loads(request.messages[0]["content"])
    assert evidence["question"] == question and evidence["revision"] == before.revision
    transcript = evidence["transcript"]
    for visible in ("Check latest failure", "Reviewed logs", "missing column 7"):
        assert visible in transcript
    for hidden in ("hidden", "private reasoning", "unapproved draft", "provider replay",
                   "block metadata", "later evidence", "evidence_ref"):
        assert hidden not in transcript
    assert runner.core.state == before and len(primary.requests) == 2
    assert model.continuation == "main continuation"
    side.client.close.assert_called_once()


@pytest.mark.parametrize("window", [1200, 128000])
def test_aside_bounds_the_escaped_tail_but_preserves_the_question(window, monkeypatch):
    side, _ = offline_transport(monkeypatch, text("ok"))
    model = ModelClient(Provider(), "offline", provider_id="openai", context_window=window, max_tokens=64)
    state = SessionState(messages=[
        {"role": "user", "content": "oldest"},
        {"role": "assistant", "content": text('汉字"\n' * 10000 + "newest")},
    ])
    snapshot = prepare_aside(state, model, "Which one?", auth=AuthService(environment={"OPENAI_API_KEY": "offline-key"}))
    assert snapshot.truncated
    assert snapshot.answer() == "ok"
    request, = side.requests
    ResourceBudget(context_tokens=ASIDE_INPUT_TOKENS + request.max_tokens).check_request(
        request.system, request.messages, [], context_window=window, max_tokens=request.max_tokens,
    )
    evidence = json.loads(request.messages[0]["content"])
    assert evidence["question"] == "Which one?" and evidence["truncated"]
    assert "oldest" not in evidence["transcript"] and evidence["transcript"].endswith("newest")


def test_aside_rejects_tool_responses_even_in_full_access(make_runner, tmp_path, monkeypatch):
    side, _ = offline_transport(monkeypatch, call("write", {"path": "out", "content": "unsafe"}))
    runner, primary = make_runner(mode="full-access")
    runner.model.provider_id = "openai"
    runner.model.auth = AuthService(environment={"OPENAI_API_KEY": "offline-key"})
    before = runner.core.state
    usage = []
    with pytest.raises(TextGenerationError) as error:
        runner.side_question("What failed?", on_usage=usage.append).answer()
    assert error.value.reason == "tool_use"
    assert len(side.requests) == 1 and not side.requests[0].tools
    side.client.close.assert_called_once()
    assert not (tmp_path / "out").exists()
    assert not primary.requests and runner.core.state == before
    assert usage == [LLMUsage()]


@pytest.mark.parametrize("limit,expected", [(512, 512), (2048, 1024)])
def test_background_limits_apply_to_the_detached_client_only(monkeypatch, limit, expected):
    side, _ = offline_transport(monkeypatch, text("Short answer"))
    model = ModelClient(
        Provider(), "deepseek-v4-pro", provider_id="deepseek", max_tokens=1024, thinking_level="high",
        auth=AuthService(environment={"DEEPSEEK_API_KEY": "offline-key"}),
    )
    state = SessionState(messages=[{"role": "user", "content": "large transcript " * 2000}])
    usage = []
    snapshot = prepare_aside(state, model, "Question?", input_tokens=600, output_tokens=limit, on_usage=usage.append)
    assert snapshot.truncated and snapshot.answer() == "Short answer"
    request, = side.requests
    assert request.max_tokens == expected and request.thinking_level == "off"
    ResourceBudget(context_tokens=600 + expected).check_request(
        request.system, request.messages, [], context_window=model.context_window, max_tokens=expected,
    )
    assert usage == [LLMUsage()] and not request.tools
    assert model.max_tokens == 1024 and model.thinking_level == "high"
    ordinary, _ = offline_transport(monkeypatch, text("Full answer"))
    assert prepare_aside(state, model, "Ordinary question").answer() == "Full answer"
    normal, = ordinary.requests
    assert normal.max_tokens == 1024 and normal.thinking_level == "high"


def test_invalid_asides_do_not_open_a_connection(monkeypatch):
    _, connect = offline_transport(monkeypatch, text())
    with pytest.raises(AuthenticationRequired):
        prepare_aside(SessionState(), None, "Question")
    for question in ("   ", "太长" * ASIDE_INPUT_TOKENS):
        with pytest.raises(ValueError):
            prepare_aside(SessionState(), ModelClient(Provider(), "offline"), question)
    connect.assert_not_called()
