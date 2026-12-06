import json

import pytest
from penhin_code.agent.session import open_session
from penhin_code.cli.commands import session as commands
from tests.helpers import call, text


def test_default_start_and_explicit_resume(tmp_path):
    first, second = open_session(tmp_path), open_session(tmp_path)
    assert first.id != second.id
    assert open_session(tmp_path, first.id[:12]).id == first.id
    with pytest.raises(ValueError, match="missing or ambiguous"):
        open_session(tmp_path, "missing")


def test_legacy_files_are_untouched_and_not_imported(tmp_path):
    legacy = tmp_path / ".penhin" / "sessions" / "session_old.jsonl"
    legacy.parent.mkdir(parents=True)
    legacy.write_text("old data\n")
    core = open_session(tmp_path)
    assert core.store.list() == [core.id]
    assert legacy.read_text() == "old data\n"


def test_fork_restore_rename_and_snip_use_core_checkpoints(make_runner):
    runner, provider = make_runner(
        text("first answer"), text("second answer"), text("third answer")
    )
    runner.run("first")
    revision = runner.session.revision
    runner.run("second")
    parent_id = runner.session.core.id
    commands.handle_fork_command([str(revision)], runner.session)
    assert runner.session.core.id != parent_id
    assert len(runner.session.messages) == 2
    commands.handle_rename_command(["alternate"], runner.session)
    assert runner.session.core.state.metadata["name"] == "alternate"
    runner.run("third")
    runner.session.force_snip_turns([1])
    assert runner.session.messages[0]["_meta"]["snipped"]
    commands.handle_tree_command(["0"], runner.session)
    assert len(runner.session.messages) == 2
    assert (
        runner.session.core.store.load(parent_id).messages[-1]["content"][0]["text"]
        == "second answer"
    )


@pytest.mark.parametrize(
    "switch_history", [commands.handle_tree_command, commands.handle_fork_command],
    ids=["tree", "fork"],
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
    checkpoint = runner.session.revision
    checkpoint_messages = runner.session.core.state.messages

    assert runner.run("read the file").status == "complete"
    original_result = json.loads(provider.requests[-1].messages[-1]["content"][0]["content"])
    assert original_result["value"]["message"] == contents
    runner.model.continuation = {"response_id": "abandoned-branch"}

    switch_history([str(checkpoint)], runner.session)
    assert runner.session.core.state.messages == checkpoint_messages
    assert runner.run("read the file again").status == "complete"

    assert provider.requests[-2].continuation is None
    result = json.loads(provider.requests[-1].messages[-1]["content"][0]["content"])
    assert result["value"]["message"] == contents
    assert result["value"]["data"]["covered_range"] == {"start": 1, "end": 100}
    assert result["value"]["data"]["snapshot_id"]


@pytest.mark.parametrize(
    "switch_history", [commands.handle_tree_command, commands.handle_fork_command],
    ids=["tree", "fork"],
)
def test_history_switch_immediately_selects_matching_report_and_context(
    make_runner, switch_history,
):
    runner, _ = make_runner(text("checkpoint"), text("later answer"))
    assert runner.run("first task").status == "complete"
    checkpoint = runner.session.revision
    checkpoint_usage = runner.refresh_context_usage()
    checkpoint_report = runner.session.core.state.metadata["coding_report"]

    assert runner.run("later-task-context " * 600).status == "complete"
    assert runner.context_usage["estimated_input_tokens"] > checkpoint_usage["estimated_input_tokens"]
    assert runner.report.path.stem != checkpoint_report

    switch_history([str(checkpoint)], runner.session)

    assert runner.session.core.state.metadata["coding_report"] == checkpoint_report
    assert runner.report.path.parent.name == runner.session.core.id
    assert runner.report.path.stem == checkpoint_report
    # Either clear the estimate or recompute it, but never show the abandoned task.
    assert not runner.context_usage or (
        runner.context_usage["estimated_input_tokens"]
        == checkpoint_usage["estimated_input_tokens"]
    )


@pytest.mark.parametrize(
    "switch_history", [commands.handle_tree_command, commands.handle_fork_command],
    ids=["tree", "fork"],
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
    active_state = runner.session.core.state
    report_path = runner.report.path
    report = runner.report.summary()
    usage = dict(runner.context_usage)
    events.clear()
    errors = []
    monkeypatch.setattr(commands.ui, "print_error", errors.append)

    switch_history([str(runner.session.revision + 1000)], runner.session)

    assert len(errors) == 1
    assert runner.session.core.state == active_state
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
    checkpoint = runner.session.revision

    if fork:
        runner.fork_session()
    else:
        runner.restore_session(checkpoint)

    result = runner.run("repeat the command")

    assert result.status == ("waiting" if fork else "complete")
    if fork:
        assert runner.input_request.kind == "tool_approval"
