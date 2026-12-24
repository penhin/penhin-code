import json
import os
import subprocess
import pytest

from penhin import Plugin, ToolResult, tool

from penhin_code.agent.session import Session, open_session
from tests.helpers import call, text


@pytest.mark.parametrize("use_git", [True, False])
def test_report_tracks_external_edits_at_each_pause(tmp_path, use_git):
    from penhin_code.agent.report import CodingReport
    from penhin_code.tools.workspace import Workspace, using_workspace

    folder = tmp_path / "项目"
    folder.mkdir()
    note = folder / "a b.txt"
    note.write_text("before")
    stamp = note.stat()
    if use_git:
        subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
        subprocess.run(["git", "add", "-f", "."], cwd=tmp_path, check=True)
    with using_workspace(Workspace(tmp_path)):
        report = CodingReport(tmp_path, "trial")
        report.start()
        assert report.finish("waiting")["changes"] == []
        note.write_text("edited")
        os.utime(note, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        (folder / ".env.local").write_text("ignored")
        (folder / "new.txt").write_text("new")
        (folder / "__pycache__").mkdir()
        (folder / "__pycache__" / "file").touch()
        changes = report.finish("waiting")["changes"]
        assert [(item["path"], item["operation"]) for item in changes] == [
            (str(note.relative_to(tmp_path)), "modified"),
            (str((folder / "new.txt").relative_to(tmp_path)), "created"),
        ]
        if use_git:
            assert [item["preexisting_change"] for item in changes] == [True, False]
        note.write_text("before")
        (folder / "new.txt").unlink()
        assert report.finish("complete")["changes"] == []


def test_report_rechecks_symlinked_directories_between_scans(tmp_path):
    from penhin_code.agent.report import CodingReport
    from penhin_code.tools.workspace import Workspace, using_workspace

    root, outside = tmp_path / "root", tmp_path / "outside"
    folder = root / "sub"
    folder.mkdir(parents=True)
    (folder / "note").write_text("tracked")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "-f", "."], cwd=root, check=True)
    with using_workspace(Workspace(root)):
        report = CodingReport(root, "trial")
        report.start()
        folder.rename(outside)
        folder.symlink_to(outside, target_is_directory=True)
        (root / "link").symlink_to(outside / "note")
        changes = report.finish("waiting")["changes"]
        assert [(item["path"], item["operation"]) for item in changes] == [
            (str((folder / "note").relative_to(root)), "deleted")
        ]


@pytest.mark.parametrize("state,code", [("failed", 7), ("timed_out", 0), ("cancelled", 0)])
def test_verification_tracks_only_the_last_direct_run_in_this_turn(tmp_path, state, code):
    from penhin_code.agent.report import CodingReport
    from penhin_code.tools.workspace import Workspace, using_workspace

    with using_workspace(Workspace(tmp_path)):
        report = CodingReport(tmp_path, "owner")
        report.start(required_check="validate")
        passed = {"command": "validate", "state": "completed", "returncode": 0}
        report.record("commands", passed)
        report.finish("waiting")
        report = CodingReport(tmp_path, "owner")
        assert report.required_check_passed("validate")
        assert not report.required_check_passed("another")
        report.record("commands", {**passed, "state": state, "returncode": code})
        report.record("commands", {**passed, "command": "diagnose"})
        assert not report.required_check_passed("validate")
        report.record("commands", passed)
        assert report.required_check_passed("validate")
        report.start(required_check="validate")
        assert not report.required_check_passed("validate")


def test_edit_approval_has_diff_and_rejects_stale_snapshot(tmp_path, make_runner):
    (tmp_path / "note.txt").write_text("before\n")

    def edit_from_read(request):
        snapshot = json.loads(request.messages[-1]["content"][0]["content"])["value"][
            "data"
        ]["snapshot_id"]
        return call(
            "edit",
            {
                "path": "note.txt",
                "snapshot_id": snapshot,
                "old": "before\n",
                "new": "after\n",
            },
            "edit-1",
        )

    runner, _ = make_runner(call("read", {"path": "note.txt"}), edit_from_read, text())
    assert runner.run("update it").status == "waiting"
    request = runner.input_request
    assert "1 file(s), +1 / -1" in request.message
    assert "-before" in request.message and "+after" in request.message
    (tmp_path / "note.txt").write_text("user wrote this")
    assert runner.resume(request.id, "1").status == "complete"
    assert (tmp_path / "note.txt").read_text() == "user wrote this"
    assert runner.report.summary()["failures"][0]["tool"] == "edit"


def test_large_plugin_result_is_saved_and_remains_an_error(make_runner):
    content = "证据" * 50_000

    @tool
    def large():
        return ToolResult(value=content, error="needs_attention")

    runner, provider = make_runner(call("logs__large", {}), text(), mode="full-access")
    runner.control(
        lambda: runner._loop.run(
            runner.plugins.activate(Plugin("logs", "1", tools=(large,)))
        )
    )
    assert runner.run("inspect").status == "complete"
    block = provider.requests[-1].messages[-1]["content"][0]
    result = json.loads(block["content"])
    assert result["error"] == "needs_attention" and block["is_error"]
    assert len(block["content"].encode()) <= 64 * 1024
    reference, offset, parts = result["value"]["output"], 0, []
    while True:
        page = runner.workspace.outputs.read(reference, offset=offset)
        parts.append(page.message)
        offset = page.data["next_offset"]
        if offset is None:
            break
    assert json.loads("".join(parts))["value"] == content


def test_approval_resume_recovers_context_budget_without_repeating_command(
    tmp_path, make_runner
):
    runner, provider = make_runner(
        text("a" * 8000),
        text("b" * 8000),
        text("c" * 8000),
        call("bash", {"command": "echo once >> count.txt"}),
        text("short summary"),
        text("done"),
    )
    for index in range(3):
        runner.run(f"task {index}")
    assert runner.run("execute").status == "waiting"
    runner.model.context_window = 8000
    runner.model.max_tokens = 1000
    assert runner.resume(runner.input_request.id, "1").status == "complete"
    assert (tmp_path / "count.txt").read_text().splitlines() == ["once"]
    assert len(provider.requests) == 6
    assert runner.report.summary()["compactions"]


def test_report_distinguishes_existing_changes_and_survives_restart(
    tmp_path, make_runner
):
    def git(*args):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, check=True, capture_output=True
        )

    git("init")
    (tmp_path / "note.txt").write_text("original")
    (tmp_path / "unrelated.txt").write_text("original")
    git("add", ".")
    git(
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.com",
        "commit",
        "-m",
        "baseline",
    )
    (tmp_path / "note.txt").write_text("user change")
    (tmp_path / "unrelated.txt").write_text("keep this")
    runner, _ = make_runner(
        call("edit", {"path": "note.txt", "old": "user change", "new": "finished"}),
        text(),
        mode="full-access",
    )
    runner.run("update note")
    summary = runner.report.summary()
    assert summary["changes"] == [
        {"path": "note.txt", "operation": "modified", "preexisting_change": True}
    ]
    resumed, _ = make_runner(session_id=runner.core.id)
    assert resumed.report.summary() == summary


def test_snipping_is_host_metadata_and_does_not_rewrite_execution_history(
    make_runner, tmp_path
):
    runner, _ = make_runner(text("answer"), text("answer"), text("last"))
    runner.run("same")
    runner.run("same")
    original = runner.core.state.messages
    runner.force_snip_turns([1])
    assert runner.core.state.messages == original
    restored = Session(open_session(tmp_path, runner.core.id))
    assert restored.messages[0]["_meta"]["snipped"]
    assert not restored.messages[2].get("_meta", {}).get("snipped")
    runner.run("continue")


def test_stale_owner_cannot_replace_active_task_report(make_runner, tmp_path):
    from penhin import SessionConflict

    owner, _ = make_runner(call("bash", {"command": "printf hello > new.txt"}), text())
    stale, _ = make_runner(text(), session_id=owner.core.id)
    owner.run("write a file")
    reference = owner.core.state.metadata["coding_report"]
    with pytest.raises(SessionConflict):
        stale.run("another task")
    assert (
        open_session(tmp_path, owner.core.id).state.metadata["coding_report"]
        == reference
    )
    assert owner.resume(owner.input_request.id, "1").status == "complete"


def test_compaction_omits_snipped_turns_without_revealing_them_again(make_runner):
    runner, provider = make_runner(
        text("a" * 8000), text("b" * 8000), text("c" * 8000), text("summary")
    )
    for query in ("hide this", "keep this", "latest"):
        runner.run(query)
    runner.force_snip_turns([1])
    runner.compact()
    assert not any("hide this" in str(message) for message in runner.messages)
    assert runner.core.state.metadata["snipped_turns"] == []
    # Manual compaction summarizes the visible completed turns, including the latest.
    assert len(provider.requests) == 4
    assert "hide this" not in provider.requests[-1].messages[0]["content"]
    assert "summary" in runner.messages[0]["content"]


def test_preview_represents_newline_only_changes(tmp_path, make_runner):
    (tmp_path / "note.txt").write_text("hello")
    runner, _ = make_runner(
        call("edit", {"path": "note.txt", "old": "hello", "new": "hello\n"})
    )
    runner.run("add newline")
    assert "No newline at end of file" in runner.input_request.message
    assert "+1 / -1" in runner.input_request.message


def test_observer_errors_do_not_turn_completion_into_failure(make_runner):
    def fail(*args, **kwargs):
        raise RuntimeError("display closed")

    runner, _ = make_runner(text(), on_event=fail)
    assert runner.run("hello").status == "complete"


def test_streaming_tool_card_remains_bounded():
    from penhin_code.cli.ui import Transcript

    transcript = Transcript()
    card = transcript.add_tool_call("bash", {"command": "build"})
    transcript.append_tool_output(card, "old" * 10_000 + "\x1b[31mfinal")
    assert card.content == "command: build"
    assert card.output_truncated
    assert len(card.output) <= 8000
    assert card.output.endswith("final")
    assert "\x1b" not in card.output
