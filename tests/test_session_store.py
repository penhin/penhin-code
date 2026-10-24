import pytest
from penhin_code.agent.session_store import open_session
from penhin_code.cli.commands import session as commands
from tests.helpers import text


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
    commands.handle_force_snip_command(["1"], runner.session)
    assert runner.session.messages[0]["_meta"]["snipped"]
    commands.handle_tree_command(["0"], runner.session)
    assert len(runner.session.messages) == 2
    assert (
        runner.session.core.store.load(parent_id).messages[-1]["content"][0]["text"]
        == "second answer"
    )
