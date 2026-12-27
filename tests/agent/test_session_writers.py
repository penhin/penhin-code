"""Competing host operations on real checkpoints, reports and command output."""

import multiprocessing
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from threading import Event

import pytest
from penhin import ModelClient, SessionConflict, ToolResult

from penhin_code.agent.session import Session, open_session
from tests.helpers import Provider, call, text


def append():
    return call("bash", {"command": "printf X >> example.txt"}, "append")


def reply(session, approved):
    request = session.core.inspect().waiting
    try:
        return session.reply_permission(request.id, approved=approved).status
    except SessionConflict:
        return "conflict"


def receive(pipe):
    assert pipe.poll(15), "timed out waiting for the other host"
    return pipe.recv()


def competing_host(root, identifier, pipe):
    def pause(_):
        pipe.send("in model")
        receive(pipe)
        return text()

    core = open_session(root, identifier)
    provider = Provider(text() if core.inspect().waiting else pause)
    with pipe, ModelClient(provider, "offline") as model, closing(Session(core, model)) as session:
        pipe.send(session.revision)
        decision = receive(pipe)
        if decision is None:
            session.run()
        else:
            pipe.send((reply(session, decision), len(provider.requests)))


@contextmanager
def competitor(root, session, *, crash=False):
    context = multiprocessing.get_context("spawn")
    parent, child = context.Pipe()
    process = context.Process(target=competing_host, args=(root, session.core.id, child))
    process.start()
    child.close()
    try:
        with parent:
            assert receive(parent) == session.revision
            yield parent
            if crash:
                process.kill()
            process.join(10)
            assert process.exitcode is not None
            assert (process.exitcode != 0) == crash
    finally:
        if process.is_alive():
            process.kill()
            process.join(10)
        process.close()


@pytest.mark.parametrize(("here", "there"), [(True, True), (True, False), (False, False)])
def test_processes_answer_the_same_approval_once(tmp_path, make_runner, here, there):
    session, provider = make_runner(append(), text())
    assert session.run("append").status == "waiting"
    with competitor(tmp_path, session) as other:
        # Both processes have loaded the same wait before either can answer.
        other.send(there)
        local = reply(session, here)
        remote, requests = receive(other)
    assert sorted([local, remote]) == ["complete", "conflict"]
    assert len(provider.requests) + requests == 2
    saved, _ = make_runner(session_id=session.core.id, with_model=False)
    report = saved.snapshot()["report"]
    assert saved.conversation().status == report["status"] == "complete"
    path = tmp_path / "example.txt"
    approved = here if local == "complete" else there
    if approved:
        assert path.read_text() == "X"
        command, = report["commands"]
        assert command["call_id"] == "append" and command["returncode"] == 0
        assert report["failures"] == []
    else:
        assert not path.exists() and report["commands"] == []
        failure, = report["failures"]
        assert failure["error"] == "permission_denied"


def test_live_continuation_excludes_only_its_session_and_survives_process_death(tmp_path, make_runner):
    session, provider = make_runner(append(), text(), mode="full-access")
    session.agent.max_turns = 1
    assert session.run("append").status == "limit"
    before = session.report.path.read_bytes()
    with competitor(tmp_path, session, crash=True) as other:
        other.send(None)
        assert receive(other) == "in model"
        # No new revision yet. Reads and an independent conversation still work.
        reader, _ = make_runner(session_id=session.core.id, with_model=False)
        assert reader.snapshot()["status"] == "pending"
        independent, _ = make_runner(text())
        assert independent.run("hello").status == "complete"
        with pytest.raises(SessionConflict):
            session.run()
        assert len(provider.requests) == 1 and session.report.path.read_bytes() == before
    # Killing the process during generation must release ownership without replaying the tool.
    assert session.run().status == "complete"
    assert (tmp_path / "example.txt").read_text() == "X"
    assert len(session.report.summary()["commands"]) == 1


@pytest.mark.parametrize("event", ["tool_started", "model_usage"])
def test_another_owner_cannot_publish_between_checkpoint_and_report(tmp_path, make_runner, event):
    paused, release = Event(), Event()

    def observe(kind, **_):
        if kind == event:
            paused.set()
            release.wait(10)

    owner, _ = make_runner(append(), text())
    assert owner.run("append").status == "waiting"
    owner.on_event = observe
    with ThreadPoolExecutor(1) as pool:
        result = pool.submit(owner.resume, owner.input_request.id, "1")
        try:
            assert paused.wait(10)
            other, _ = make_runner(text(), session_id=owner.core.id)
            # Renaming during a tool side effect would invalidate its result commit.
            # Even a complete checkpoint is still owned until report publication.
            with pytest.raises(SessionConflict):
                if event == "tool_started":
                    other.rename("mid-command")
                else:
                    other.set_archived(True)
            with pytest.raises(SessionConflict):
                if event == "tool_started":
                    other.resolve("append", ToolResult(value="premature"))
                else:
                    other.run()
        finally:
            release.set()
        assert result.result(timeout=10).status == "complete"
    assert (tmp_path / "example.txt").read_text() == "X"
    if event == "model_usage":
        # Loaded after the final commit, before finish. Same revision, older report.
        before = owner.report.path.read_bytes()
        (tmp_path / "unrelated").touch()
        assert other.run().status == "complete"
        assert other.snapshot()["report"] == owner.snapshot()["report"]
        assert other.report.path.read_bytes() == before


def test_context_preview_of_oversized_history_cannot_republish_a_stale_report(make_runner, monkeypatch):
    from penhin_code.agent import context

    owner, _ = make_runner(call("read", {"path": "."}, "read"), append(), text())
    owner.run("inspect and append")
    stale, _ = make_runner(session_id=owner.core.id)
    assert owner.resume(owner.input_request.id, "1").status == "complete"
    before = owner.report.path.read_bytes()
    # Emulate a saved result larger than the current model projection permits.
    monkeypatch.setattr(context, "MAX_TOOL_RESULT_BYTES", 100)
    stale.refresh_context_usage()
    assert owner.report.path.read_bytes() == before
    # A real request must still store the result and supply a readable reference.
    active, _ = make_runner(text(), session_id=owner.core.id)
    active.refresh_context_usage()
    assert active.run("follow up").status == "complete"
    output = active.report.summary()["outputs"][0]
    assert active.workspace.outputs.read(output["output"]).ok


@pytest.mark.parametrize("outcome", ["failed", "cancelled"])
def test_stale_reply_preserves_the_attempt_while_the_checkpoint_is_pending(tmp_path, make_runner, outcome):
    def fail(_):
        raise RuntimeError("offline provider failed")

    responses = [fail, text()] if outcome == "failed" else [text()]
    owner, _ = make_runner(append(), *responses)
    assert owner.run("append").status == "waiting"
    stale, _ = make_runner(session_id=owner.core.id)
    request = owner.core.inspect().waiting.id
    if outcome == "failed":
        with pytest.raises(RuntimeError, match="offline provider failed"):
            owner.reply_permission(request, approved=True)
    else:
        owner.on_event = lambda kind, **_: owner.cancel() if kind == "tool_finished" else None
        assert owner.reply_permission(request, approved=True).status == "cancelled"
    before = owner.report.path.read_bytes()
    with pytest.raises(SessionConflict):
        stale.reply_permission(request, approved=False)
    reopened, _ = make_runner(session_id=owner.core.id, with_model=False)
    assert reopened.report.path.read_bytes() == before
    state = reopened.snapshot()
    assert state["status"] == "pending" and state["report"]["status"] == outcome
    assert owner.run().status == "complete"
    assert (tmp_path / "example.txt").read_text() == "X"
    assert len(owner.report.summary()["commands"]) == 1


def test_core_conflict_during_generation_skips_local_finish(tmp_path, make_runner):
    def concurrent_commit(_):
        # A writer that uses only the core does not participate in the host lock.
        open_session(tmp_path, session.core.id).update_metadata(name="concurrent")
        saved.append(session.report.path.read_bytes())
        return text()

    saved = []
    session, _ = make_runner(append(), concurrent_commit, mode="full-access")
    with pytest.raises(SessionConflict):
        session.run("append")
    assert (tmp_path / "example.txt").read_text() == "X"
    assert saved == [session.report.path.read_bytes()]
    reopened, _ = make_runner(text(), session_id=session.core.id)
    assert reopened.snapshot()["status"] == "pending"
    assert len(reopened.report.summary()["commands"]) == 1
    assert reopened.run().status == "complete"
    assert (tmp_path / "example.txt").read_text() == "X"


def test_failed_report_publication_keeps_local_commands_on_continue(tmp_path, make_runner, monkeypatch):
    from penhin_code.agent import report

    def unavailable(*args, **kwargs):
        raise OSError("report unavailable")

    owner, _ = make_runner(append(), text(), mode="full-access")
    owner.agent.max_turns = 1
    with monkeypatch.context() as patch:
        patch.setattr(report, "atomic_write_text", unavailable)
        assert owner.run("append").status == "limit"
    assert owner.report.summary()["save_error"] == "report unavailable"
    assert owner.run().status == "complete"
    assert (tmp_path / "example.txt").read_text() == "X"
    assert len(owner.report.summary()["commands"]) == 1
    saved = owner.conversation()
    assert saved.task_result(saved.report_id) == {"id": saved.report_id}
