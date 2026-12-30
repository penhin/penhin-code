"""A derived label is local presentation state, never an execution checkpoint."""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import Mock

import pytest
from penhin import ModelClient
from penhin.models import LLMUsage

from penhin_code.agent.context import WORKER_REPORT_PREFIX
from penhin_code.agent.history import TITLE_FILE, workspace_conversations
from penhin_code.application import open_for_query
from tests.helpers import Provider, call, text


@pytest.fixture
def generate(monkeypatch):
    answer = Mock(return_value="修复列表去重")
    request = Mock(return_value=answer)
    monkeypatch.setattr("penhin_code.agent.session.independent_text_request", request)
    return request, answer


def test_title_uses_only_first_visible_request_and_persists_without_revision(make_runner, tmp_path, generate):
    request, answer = generate
    session, provider = make_runner(text("private answer"), text("reply"))
    session.run('Use the following skill for this request.\n\n/skill:dev 修复列表中的重复项\n\n'
                '引用文件 ["some-path"]\n\n<skill name="dev">\nprivate instructions\n</skill>\n\n'
                '[Penhin 图片 ' + "f" * 32 + "]")
    session.run("unrelated question")
    saved = session.conversation()
    assert saved.title_source == "fallback"
    before = session.core.state
    assert session.generate_title() == "修复列表去重"
    answer.assert_called_once()
    assert request.call_args.args == (session.model,)
    assert request.call_args.kwargs["prompt"] == "/skill:dev 修复列表中的重复项"
    assert len(provider.requests) == 2
    assert session.core.state == before == session.core.store.load(saved.id)
    record = json.loads((saved.directory / TITLE_FILE).read_text(encoding="utf-8"))
    assert set(record) == {"source", "title"} and "重复项" not in str(record)
    reopened, = workspace_conversations(session.core.store, tmp_path, skip_links=True)
    assert reopened.title == "修复列表去重" and reopened.title_source == "generated"
    assert session.generate_title() == reopened.title
    session.rename("我的标题")
    assert session.generate_title() is None
    assert session.conversation().title == "我的标题" and session.conversation().title_source == "manual"
    request.assert_called_once()
    session.set_archived(True)
    session.delete_archived()
    assert not saved.directory.exists()


def test_independent_title_call_is_metered_and_never_executes_tools(make_runner, monkeypatch, tmp_path):
    session, primary = make_runner(text(), mode="full-access")
    session.run("make the list unique")
    side = Provider(call("write", {"path": "unwanted", "content": "no"}))
    session.model.auth = object()
    connect = Mock(return_value=ModelClient(side, "offline"))
    monkeypatch.setattr(ModelClient, "connect", connect)
    usage = []
    assert session.generate_title(on_usage=usage.append) is None
    assert usage == [LLMUsage()] and not (tmp_path / "unwanted").exists()
    assert len(primary.requests) == 1
    request, = side.requests
    assert not request.tools and request.max_tokens <= 128
    assert request.messages == [{"role": "user", "content": "make the list unique"}]


def test_concurrent_calls_publish_once_without_blocking_writer(make_runner, generate):
    _, answer = generate
    session, _ = make_runner(text())
    session.run("first")
    other, _ = make_runner(session_id=session.core.id)
    barrier = Barrier(2, timeout=5)
    answer.side_effect = lambda: f"Title {barrier.wait()}"
    before = session.revision
    with session.report.writer_lock(), ThreadPoolExecutor(max_workers=2) as workers:
        first = workers.submit(session.generate_title)
        second = workers.submit(other.generate_title)
        assert first.result() == second.result() == session.conversation().title
    assert session.conversation().title_source == "generated"
    assert session.revision == other.revision == before


def test_title_bounds_redacted_request_keeping_both_ends(make_runner, generate, monkeypatch):
    request, _ = generate
    session, _ = make_runner(text())
    session.run("Beginning (private) " + "data " * 2000 + "end of task")
    monkeypatch.setattr("penhin_code.agent.history.redact_text", lambda s: s.replace("(private)", "..."))
    assert session.generate_title()
    prompt = request.call_args.kwargs["prompt"]
    assert len(prompt) <= 2048 and prompt.startswith("Beginning ...") and prompt.endswith("end of task")


def test_empty_managed_or_renamed_session_never_requests_a_label(make_runner, generate):
    request, _ = generate
    session, _ = make_runner(text())
    assert session.generate_title() is None
    session.run("request")
    other, _ = make_runner(session_id=session.core.id)
    other.rename("chosen")
    assert session.generate_title() is None
    other.update_metadata(name="Coordinator", coordinator=True)
    assert other.generate_title() is None
    assert other.conversation().title == "Coordinator"
    request.assert_not_called()


def test_coordinator_title_only_uses_the_first_public_request(open_project, generate, tmp_path):
    request, _ = generate
    session = open_project(provider=Provider(text(), text()))
    session.switch_mode("coordinator")
    assert session.status().name == session.conversation().title == "Coordinator"
    assert session.conversation().title_source == "fallback"
    session.run(WORKER_REPORT_PREFIX + "private batch")
    assert session.generate_title() is None
    request.assert_not_called()
    session.run("Make the list unique")
    before = session.revision
    assert session.generate_title() == "修复列表去重"
    assert request.call_args.kwargs["prompt"] == "Make the list unique"
    _, saved = open_for_query(tmp_path, session.core.id)
    assert saved.title_source == "generated" and saved.title == "修复列表去重"
    assert saved.revision == before
    session.rename("Coordinator")
    assert session.conversation().title_source == "manual" and session.conversation().title == "Coordinator"
    assert session.generate_title() is None
    request.assert_called_once()


def test_coordinator_rechecks_project_owner_before_publishing(open_project, generate):
    _, answer = generate
    session = open_project(provider=Provider(text()))
    session.switch_mode("coordinator")
    session.run("a public task")

    def changed():
        session.project.state.remember_mode("coordinator", coordinator_id="other")
        return "Other task"

    answer.side_effect = changed
    assert session.generate_title() is None
    assert not (session.conversation().directory / TITLE_FILE).exists()


@pytest.mark.parametrize("reply", ["", "  ", "one\ntwo", "x" * 49, "a\x00b", "<x>", "# Label",
                                   "bad\u202evalue", "do this", RuntimeError("offline")])
def test_invalid_title_or_provider_error_is_nonfatal(make_runner, generate, reply):
    _, answer = generate
    session, _ = make_runner(text())
    session.run("do this")
    answer.side_effect = [reply]
    before = session.revision
    assert session.generate_title() is None
    assert session.revision == before and session.conversation().title == "do this"
    assert not (session.conversation().directory / TITLE_FILE).exists()


def test_title_while_waiting_does_not_change_approval_or_report(make_runner, generate):
    session, _ = make_runner(call("write", {"path": "test", "content": "not approved"}))
    session.run("add tests")
    request = session.input_request
    before = session.revision
    report = session.report.path.read_bytes()
    assert session.generate_title() and request == session.input_request
    assert before == session.revision and report == session.report.path.read_bytes()


@pytest.mark.parametrize("operation", ["hide", "rewind", "compact", "rename", "archive", "delete", "advance"])
def test_publish_rechecks_origin_after_interleaved_actions(make_runner, generate, operation):
    _, answer = generate
    session, _ = make_runner(text())
    session.run("initial request")
    saved = session.conversation()
    other, _ = make_runner(text(), session_id=saved.id)

    def respond():
        if operation == "hide":
            other.force_snip_turns([1])
        elif operation == "rewind":
            other.restore_session(0)
        elif operation == "compact":
            other.compact()
        elif operation == "rename":
            other.rename("chosen")
        elif operation == "advance":
            other.run("second request")
        else:
            other.set_archived(True)
            if operation == "delete":
                other.delete_archived()
        return "Generated"

    answer.side_effect = respond
    result = session.generate_title()
    if operation == "advance":
        assert result == "Generated" and other.conversation().title == result
    else:
        assert result is None and not (saved.directory / TITLE_FILE).exists()
    if operation == "delete":
        assert not saved.directory.exists()
    elif operation == "rename":
        assert other.conversation().title == "chosen"
    else:
        assert other.revision > saved.revision


def test_title_does_not_follow_hidden_task_with_identical_text(make_runner, generate):
    session, _ = make_runner(text(), text())
    session.run("same question")
    assert session.generate_title()
    session.run("same question")
    session.force_snip_turns([1])
    assert session.conversation().title_source == "fallback"
    assert session.conversation().title == "same question"


def test_sidecar_is_bound_to_session_and_rejects_links_or_malformed_data(make_runner, generate):
    first, _ = make_runner(text())
    second, _ = make_runner(text())
    first.run("repeat")
    second.run("repeat")
    assert first.generate_title()
    source = first.conversation().directory / TITLE_FILE
    target = second.conversation().directory / TITLE_FILE
    target.write_bytes(source.read_bytes())
    assert second.conversation().title_source == "fallback"
    target.write_text("{broken")
    assert second.conversation().title == "repeat"
    target.unlink()
    target.hardlink_to(source)
    assert first.conversation().title_source == "fallback"
    assert second.generate_title() is None
    second.set_archived(True)
    with pytest.raises(ValueError):
        second.delete_archived()
    assert target.exists() and source.exists()
