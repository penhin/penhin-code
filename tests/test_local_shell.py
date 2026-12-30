"""Host-side checks must be repeated after a local command is previewed."""

import asyncio
import json
from queue import Queue
from threading import Event

import pytest
from penhin import CancellationToken, ModelClient, SessionConflict
from penhin_code.agent.session import open_session
from penhin_code.coordinator.project import ProjectState
from penhin_code.local_shell import prepare_local_command, run_confirmed_command

from tests.helpers import Provider, call, text


@pytest.mark.parametrize("prefix", ["!", "$"])
def test_local_preview_cannot_run_or_persist_until_confirmed(make_runner, tmp_path, monkeypatch, prefix):
    monkeypatch.setenv("TEST_API_KEY", "example-only-token")
    session, provider = make_runner(with_model=False)
    before = session.revision
    prepared = prepare_local_command(session, f"{prefix} echo example-only-token && echo ran > marker", language="zh")
    assert prepared.root == tmp_path.resolve() and prepared.revision == before
    assert not (tmp_path / "marker").exists()
    result = run_confirmed_command(session, prepared, CancellationToken())
    assert "退出码 0" in result.display and "<redacted>" in result.display
    assert "example-only-token" not in str(result)
    assert (tmp_path / "marker").read_text().strip() == "ran"
    assert not provider.requests and not session.messages and session.revision == before
    if prefix == "!":
        assert result.evidence is None
    else:
        label, quoted = result.evidence.splitlines()
        assert "不可信" in label
        assert json.loads(quoted)["stdout"].strip() == "<redacted>"


@pytest.mark.parametrize("source", ["", "$", "! ", "echo visible", "! sudo hello", "! echo abc\nexit", "$ cat .env"])
def test_desktop_preview_refuses_raw_interactive_or_restricted_commands(make_runner, source):
    session, _ = make_runner(with_model=False)
    with pytest.raises(ValueError):
        prepare_local_command(session, source)


def test_confirm_rejects_a_stale_durable_checkpoint_or_changed_chat(make_runner, tmp_path):
    session, _ = make_runner(with_model=False)
    prepared = prepare_local_command(session, "! echo ran > marker")
    other, _ = make_runner(with_model=False)
    with pytest.raises(ValueError):
        run_confirmed_command(other, prepared, CancellationToken())
    # Another adapter wrote after the preview. The in-process revision is still old.
    open_session(tmp_path, prepared.session_id).update_metadata(name="Changed outside")
    assert session.revision == prepared.revision
    with pytest.raises(SessionConflict):
        run_confirmed_command(session, prepared, CancellationToken())
    assert not (tmp_path / "marker").exists()


def test_confirm_rechecks_active_permission_and_planning_without_model_input(make_runner, tmp_path):
    session, provider = make_runner(call("write", {"path": "note", "content": "ok"}))
    command = "! echo ran > marker"
    prepared = prepare_local_command(session, command)
    session.run("create file")
    request = session.input_request
    assert request.kind == "tool_approval"
    with pytest.raises(ValueError):
        prepare_local_command(session, command)
    with pytest.raises(ValueError):
        run_confirmed_command(session, prepared, CancellationToken())
    assert len(provider.requests) == 1 and session.input_request == request
    planning, _ = make_runner(with_model=False)
    planning.start_planning()
    with pytest.raises(ValueError):
        prepare_local_command(planning, command)
    assert not (tmp_path / "marker").exists()


def test_a_new_private_input_blocks_even_a_solo_preview_and_confirmation(make_runner, tmp_path):
    session, _ = make_runner(with_model=False)
    command = "$ echo ran > marker"
    prepared = prepare_local_command(session, command)
    state = ProjectState.open_local(tmp_path, tmp_path / ".penhin" / "core-sessions")
    state.restrict("sensitive.txt")
    with pytest.raises(ValueError, match="restricted"):
        run_confirmed_command(session, prepared, CancellationToken())
    with pytest.raises(ValueError, match="restricted"):
        prepare_local_command(session, command)
    assert not (tmp_path / "marker").exists()


def test_worker_execution_and_its_later_approval_both_block_local_commands(open_project, monkeypatch, tmp_path):
    entered, release, finished = Event(), Event(), Queue()

    def run(_):
        entered.set()
        assert release.wait(5)
        return call("write", {"path": "note", "content": "ok"})

    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(Provider(run), model, provider_id=provider)
    ))
    session = open_project(provider=Provider(), notify=finished.put)
    session.switch_mode("coordinator")
    command = "! echo ran > marker"
    prepared = prepare_local_command(session, command)
    try:
        session.project.delegate("write note")
        assert entered.wait(5)
        with pytest.raises(ValueError, match="Wait"):
            run_confirmed_command(session, prepared, CancellationToken())
    finally:
        release.set()
    assert finished.get(timeout=5).status == "waiting"
    assert session.project.active_count == 0
    with pytest.raises(ValueError, match="Wait"):
        prepare_local_command(session, command)
    assert not (tmp_path / "marker").exists()


def test_cancelled_confirmation_does_not_launch_or_write_history(make_runner, tmp_path):
    session, provider = make_runner(text("unused"))
    prepared = prepare_local_command(session, "! echo ran > marker")
    token = CancellationToken()
    token.cancel()
    with pytest.raises(asyncio.CancelledError):
        run_confirmed_command(session, prepared, token)
    assert not (tmp_path / "marker").exists()
    assert not provider.requests and not session.messages
