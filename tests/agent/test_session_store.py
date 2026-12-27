import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest
from penhin import SessionConflict
from penhin_code.agent.history import Conversation, workspace_conversations
from penhin_code.agent.session import WORKER_REPORT_PREFIX, Session, open_session, session_store
from penhin_code.cli import commands as commands
from tests.helpers import call, text


def test_default_start_and_explicit_resume(tmp_path):
    first, second = open_session(tmp_path), open_session(tmp_path)
    assert first.id != second.id
    assert open_session(tmp_path, first.id[:12]).id == first.id
    with pytest.raises(ValueError, match="missing or ambiguous"):
        open_session(tmp_path, "missing")


def test_next_action_is_local_and_readable_during_execution_and_shutdown(make_runner, tmp_path):
    runner, provider = make_runner(call("write", {"path": "note", "content": "hello"}))
    assert runner.next_action().can_start_task
    runner.run("write")
    before = runner.core.state
    report = runner.report.path.read_bytes()
    action = runner.next_action()
    assert (action.session_id, action.revision) == (before.id, before.revision)
    assert action.status == "waiting" and action.request == runner.input_request
    assert action.request.id != before.waiting.id
    assert not action.can_start_task and not action.can_continue
    with runner.core.exclusive():
        # The core can still expose the old wait while its owner is resuming it.
        running = runner.next_action()
        assert running.status == "running" and running.request is None
        assert not running.can_start_task and not running.can_continue
    runner.cancel(closing=True)
    assert runner.next_action() == action
    assert open_session(tmp_path, before.id).state == before
    assert runner.report.path.read_bytes() == report
    assert len(provider.requests) == 1 and not (tmp_path / "note").exists()


def test_legacy_checkpoint_reads_are_bounded_when_a_writer_keeps_committing(make_runner, monkeypatch):
    # Exercise the two-read fallback even when developing with Session.snapshot().
    from penhin_code.agent._legacy_store import local_checkpoint

    monkeypatch.setattr("penhin_code.agent.history.local_checkpoint", local_checkpoint)
    monkeypatch.setattr("penhin_code.agent.session.local_checkpoint", local_checkpoint)
    runner, _ = make_runner(call("write", {"path": "note", "content": "hello"}))
    runner.run("write")
    original = runner.input_request
    core = runner.core
    inspect = core.inspect

    with ThreadPoolExecutor(1) as writer:
        def racing_inspect():
            nonlocal reads
            reads += 1
            assert reads <= 2, "the UI must not spin waiting for a stable revision"
            # Force a real commit on each side of the view, without relying on timing.
            writer.submit(core.update_metadata, name="before").result(timeout=3)
            view = inspect()
            writer.submit(core.update_metadata, name="after").result(timeout=3)
            return view

        with monkeypatch.context() as patch:
            patch.setattr(core, "inspect", racing_inspect)
            for read in (runner.status, runner.conversation):
                reads = 0
                assert read().status == "running"
            reads = 0
            busy = runner.next_action()
            assert busy.status == "running" and busy.request is None
            assert not busy.can_start_task and not busy.can_continue

        def one_commit():
            view = inspect()
            if view.revision == last_revision:
                writer.submit(core.update_metadata, name="stable").result(timeout=3)
            return view

        last_revision = core.revision
        with monkeypatch.context() as patch:
            patch.setattr(core, "inspect", one_commit)
            caught_up = runner.next_action()
    ready = runner.next_action()
    assert caught_up == ready
    assert ready.revision == core.revision and ready.request.id != original.id
    assert ready.status == "waiting" and ready.request == runner.input_request


def test_workspace_history_is_read_only_and_distinguishes_solo_from_managed(tmp_path):
    other = tmp_path / "other"
    store = session_store(tmp_path, tmp_path / "store")
    first = open_session(tmp_path, state_dir=store.directory)
    first.update_metadata(name="  Previous\n task  ", archived=True)
    worker = open_session(tmp_path, state_dir=store.directory)
    worker.update_metadata(coordinator_id="owner")
    open_session(other, state_dir=store.directory)
    before = {key: store.history(key) for key in store.list()}
    saved = {item.id: item for item in workspace_conversations(store, tmp_path)}
    assert set(saved) == {first.id, worker.id}
    assert saved[first.id].title == "Previous task"
    assert saved[first.id].solo and saved[first.id].archived
    assert not saved[worker.id].solo and not saved[worker.id].archived
    assert {key: store.history(key) for key in store.list()} == before


def test_conversation_keeps_pending_results_and_the_permission_id_across_restart(make_runner, tmp_path):
    runner, _ = make_runner([
        {"type": "reasoning", "text": "private reasoning"},
        *call("read", {"path": "."}, "read-first"),
        *call("write", {"path": "note", "content": "hello"}, "write-second"),
    ])
    assert runner.run("Inspect and write").status == "waiting"
    reopened = open_session(tmp_path, runner.core.id)
    saved = Conversation(reopened)
    assert saved.title == "Inspect and write" and saved.status == "waiting"
    assert saved.permission.id == runner.snapshot()["waiting"]["id"]
    assert saved.pending_call.tool_use_id == "write-second"
    messages = list(saved.messages())
    assert "private reasoning" not in str(messages)
    assert messages[-1]["content"][0]["tool_use_id"] == "read-first"
    assert list(saved.messages()) == messages
    assert not (tmp_path / "note").exists()


def test_archived_conversation_cannot_be_deleted_after_another_owner_restores_it(make_runner, tmp_path):
    session, _ = make_runner(text("saved"))
    session.run("keep this")
    session.set_archived(True)
    other = open_session(tmp_path, session.core.id)
    other.update_metadata(archived=False)
    with pytest.raises(SessionConflict):
        session.delete_archived()
    assert open_session(tmp_path, other.id).state == other.state
    assert session.report.path.exists()


@pytest.mark.parametrize("case", ["unexpected", "linked_report", "linked_image", "linked_checkpoint"])
def test_rejected_archive_deletion_keeps_the_whole_conversation(make_runner, tmp_path, case):
    session, _ = make_runner(text("saved"))
    session.run("keep the report and attachments")
    session.set_archived(True)
    directory = session.conversation().directory
    image = directory / ("a" * 32 + ".images")
    image.write_text("saved image")
    report = session.report.path
    if case == "unexpected":
        (directory / "unknown").write_text("other data")
    else:
        (tmp_path / "outside").hardlink_to({
            "linked_report": report, "linked_image": image, "linked_checkpoint": directory / "0.json",
        }[case])

    with pytest.raises(ValueError):
        session.delete_archived()

    assert report.exists() and image.read_text() == "saved image"
    assert open_session(tmp_path, session.core.id).state == session.core.state


@pytest.mark.parametrize("case", ["managed", "custom_store", "unexpected_report", "linked_lock"])
def test_delete_leaves_unowned_files_and_checkpoints_untouched(tmp_path, case):
    state_dir = tmp_path / "elsewhere" if case == "custom_store" else None
    core = open_session(tmp_path, state_dir=state_dir)
    core.update_metadata(archived=True, coordinator_id="owner" if case == "managed" else None)
    with closing(Session(core)) as session:
        keep = tmp_path / "keep"
        if case == "unexpected_report":
            keep = session.report.path.with_name("notes.txt")
            keep.parent.mkdir(parents=True, exist_ok=True)
        keep.write_text("original")
        if case == "linked_lock":
            lock = core.store.directory / core.id / ".lock"
            lock.unlink(missing_ok=True)
            lock.hardlink_to(keep)
        with pytest.raises(ValueError):
            session.delete_archived()
        assert keep.read_text() == "original"
        assert open_session(tmp_path, core.id, state_dir).state == core.state


def test_archive_and_delete_require_an_idle_solo_session(make_runner, tmp_path):
    session, _ = make_runner(call("write", {"path": "note", "content": "hello"}))
    with pytest.raises(ValueError):
        session.delete_archived()
    assert session.run("write this").status == "waiting"
    with pytest.raises(ValueError):
        session.set_archived(True)
    session.update_metadata(archived=True)
    with pytest.raises(ValueError):
        session.delete_archived()
    assert open_session(tmp_path, session.core.id).state.waiting
    assert not (tmp_path / "note").exists()


def test_chat_history_separates_prompts_from_checkpoints_and_keeps_revision_lookup_read_only(
    make_runner, monkeypatch, tmp_path,
):
    (tmp_path / "one.txt").write_text("data")
    runner, _ = make_runner(call("read", {"path": "one.txt"}), text(), text())
    runner.run("inspect one")
    runner.run("second")
    runner.rename("a name")
    revision = runner.revision
    recorded = runner.core.store.history(runner.core.id)
    assert len(recorded) > 2
    shown = []
    monkeypatch.setattr(commands.ui, "print_info", shown.append)
    router = commands.CommandRouter()
    assert router.dispatch("/chat history", runner)
    assert "User prompts 2" in shown[-1] and f"Current revision {revision}" in shown[-1]
    assert f"Checkpoints {len(recorded)}" in shown[-1] and "/chat history all" in shown[-1]
    assert router.dispatch("/chat history all", runner)
    assert "  ".join(map(str, recorded)) in shown[-1]
    assert runner.revision == revision and runner.core.store.history(runner.core.id) == recorded
    runner.force_snip_turns([1])
    assert runner.history()["prompts"] == 1


def test_chat_history_distinguishes_automatic_reports_in_coordinator_only(make_runner):
    runner, _ = make_runner(text(), text())
    runner.run("inspect")
    runner.run(WORKER_REPORT_PREFIX + "[]")
    assert runner.history()["prompts"] == 2
    runner.update_metadata(coordinator=True)
    summary = runner.history()
    assert summary["prompts"] == 1 and summary["report_batches"] == 1


def test_legacy_files_are_untouched_and_not_imported(tmp_path):
    legacy = tmp_path / ".penhin" / "sessions" / "session_old.jsonl"
    legacy.parent.mkdir(parents=True)
    legacy.write_text("old data\n")
    core = open_session(tmp_path)
    assert core.store.list() == [core.id]
    assert legacy.read_text() == "old data\n"


def test_chat_menu_restores_a_completed_turn_by_request_after_confirmation(make_runner, monkeypatch):
    runner, provider = make_runner(
        call("read", {"path": "."}), text("first answer"), text("second answer")
    )
    runner.run("Review the setup")
    first = runner.status().revision
    runner.run("Check the tests")
    latest = runner.status().revision
    router = commands.CommandRouter()
    prompts = []

    def choose(title, options, **kwargs):
        prompts.append(title)
        if "restore" in dict(options):
            return "restore"
        assert len(options) == 1
        assert "Review the setup" in options[0][1]
        assert options[0][0] == str(first)
        return options[0][0]

    monkeypatch.setattr(commands.ui, "prompt_select", choose)
    confirmations = iter((False, True))
    monkeypatch.setattr(commands.ui, "prompt_confirm", lambda message, default: next(confirmations))
    assert router.dispatch("/chat", runner)
    assert len(prompts) == 2
    assert runner.status().revision == latest
    assert router.dispatch("/chat restore", runner)
    assert runner.messages[-1]["content"] == text("first answer")
    assert len(provider.requests) == 3


def test_fork_restore_rename_and_snip_use_core_checkpoints(make_runner):
    runner, provider = make_runner(
        text("first answer"), text("second answer"), text("third answer")
    )
    runner.run("first")
    revision = runner.revision
    runner.run("second")
    parent_id = runner.core.id
    commands.handle_fork_command([str(revision)], runner)
    assert runner.core.id != parent_id
    assert len(runner.messages) == 2
    commands.handle_rename_command(["alternate"], runner)
    assert runner.core.state.metadata["name"] == "alternate"
    runner.run("third")
    runner.force_snip_turns([1])
    assert runner.messages[0]["_meta"]["snipped"]
    commands.handle_restore_command(["0"], runner)
    assert len(runner.messages) == 2
    assert (
        runner.core.store.load(parent_id).messages[-1]["content"][0]["text"]
        == "second answer"
    )


@pytest.mark.parametrize(
    "switch_history", [commands.handle_restore_command, commands.handle_fork_command],
    ids=["restore", "fork"],
)
def test_history_switch_rereads_content_missing_from_selected_checkpoint(
    tmp_path, make_runner, switch_history,
):
    contents = "\n".join(
        f"Evidence line {index}: this unchanged file must be visible to the model."
        for index in range(100)
    )
    (tmp_path / "evidence.txt").write_text(contents)
    read_arguments = {"path": "evidence.txt", "line_numbers": False}
    runner, provider = make_runner(
        text("checkpoint"),
        call("read", read_arguments, "read-before-switch"), text("inspected"),
        call("read", read_arguments, "read-after-switch"), text("inspected again"),
    )
    assert runner.run("start").status == "complete"
    checkpoint = runner.revision
    checkpoint_messages = runner.core.state.messages

    assert runner.run("read the file").status == "complete"
    original_result = json.loads(provider.requests[-1].messages[-1]["content"][0]["content"])
    assert original_result["value"]["message"] == contents
    runner.model.continuation = {"response_id": "abandoned-branch"}

    switch_history([str(checkpoint)], runner)
    assert runner.core.state.messages == checkpoint_messages
    assert runner.run("read the file again").status == "complete"

    assert provider.requests[-2].continuation is None
    result = json.loads(provider.requests[-1].messages[-1]["content"][0]["content"])
    assert result["value"]["message"] == contents
    assert result["value"]["data"]["covered_range"] == {"start": 1, "end": 100}
    assert result["value"]["data"]["snapshot_id"]


@pytest.mark.parametrize(
    "switch_history", [commands.handle_restore_command, commands.handle_fork_command],
    ids=["restore", "fork"],
)
def test_history_switch_immediately_selects_matching_report_and_context(
    make_runner, switch_history,
):
    runner, _ = make_runner(text("checkpoint"), text("later answer"))
    assert runner.run("first task").status == "complete"
    checkpoint = runner.revision
    checkpoint_usage = runner.refresh_context_usage()
    checkpoint_report = runner.core.state.metadata["coding_report"]

    assert runner.run("later-task-context " * 600).status == "complete"
    assert runner.context_usage["estimated_input_tokens"] > checkpoint_usage["estimated_input_tokens"]
    assert runner.report.path.stem != checkpoint_report

    switch_history([str(checkpoint)], runner)

    assert runner.core.state.metadata["coding_report"] == checkpoint_report
    assert runner.report.path.parent.name == runner.core.id
    assert runner.report.path.stem == checkpoint_report
    # Either clear the estimate or recompute it, but never show the abandoned task.
    assert not runner.context_usage or (
        runner.context_usage["estimated_input_tokens"]
        == checkpoint_usage["estimated_input_tokens"]
    )


@pytest.mark.parametrize(
    "switch_history", [commands.handle_restore_command, commands.handle_fork_command],
    ids=["restore", "fork"],
)
def test_invalid_history_switch_preserves_active_state(
    make_runner, monkeypatch, switch_history,
):
    events = []
    runner, provider = make_runner(
        text("current answer"),
        on_event=lambda kind, **payload: events.append((kind, payload)),
    )
    assert runner.run("current task").status == "complete"
    runner.model.continuation = {"response_id": "current-branch"}
    active_state = runner.core.state
    report_path = runner.report.path
    report = runner.report.summary()
    usage = dict(runner.context_usage)
    events.clear()
    errors = []
    monkeypatch.setattr(commands.ui, "print_error", errors.append)

    switch_history([str(runner.revision + 1000)], runner)

    assert len(errors) == 1
    assert runner.core.state == active_state
    assert runner.report.path == report_path
    assert runner.report.summary() == report
    assert runner.context_usage == usage
    assert runner.model.continuation == {"response_id": "current-branch"}
    assert len(provider.requests) == 1
    assert events == []


@pytest.mark.parametrize("fork", [False, True], ids=["restore", "fork"])
def test_history_switch_scopes_session_tool_grants(make_runner, fork):
    arguments = {"command": "printf approved"}
    runner, _ = make_runner(
        call("bash", arguments, "first-command"), text("approved command finished"),
        call("bash", arguments, "second-command"), text("repeated command finished"),
    )
    assert runner.run("run the command").status == "waiting"
    assert runner.resume(runner.input_request.id, "2").status == "complete"
    checkpoint = runner.revision

    if fork:
        runner.fork_session()
    else:
        runner.restore_session(checkpoint)

    result = runner.run("repeat the command")

    assert result.status == ("waiting" if fork else "complete")
    if fork:
        assert runner.input_request.kind == "tool_approval"
