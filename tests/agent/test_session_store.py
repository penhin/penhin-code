import json

import pytest
from penhin_code.agent.session import WORKER_REPORT_PREFIX, open_session
from penhin_code.cli import commands as commands
from tests.helpers import call, text


def test_default_start_and_explicit_resume(tmp_path):
    first, second = open_session(tmp_path), open_session(tmp_path)
    assert first.id != second.id
    assert open_session(tmp_path, first.id[:12]).id == first.id
    with pytest.raises(ValueError, match="missing or ambiguous"):
        open_session(tmp_path, "missing")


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
