"""Regression cases from the real-agent UX probes, through actual host seams."""

import json
import os

import pytest

from penhin_code.tools.shell import ALLOW, ASK_USER, review_bash
from penhin_code.tools.shell import run_bash
from penhin_code.tools.workspace import using_workspace
from tests.helpers import call, text
from tests.test_runner import results


@pytest.mark.parametrize("command", [
    "ls; wc -l README.md; head -5 README.md",
    "find . -type f -not -path '*/.git/*' -not -path '*/.venv/*' | head -50",
    "rg -n '/api/orders' . | head -20",
    ".venv/bin/python -m pytest -q && git diff --stat",
    ".venv/Scripts/python.exe -m pytest -q",
    "cat orders.csv; echo ---; python3 --version",
    "cd src && ls -la",
])
def test_routine_compound_checks_do_not_require_review(command):
    assert review_bash(command).decision == ALLOW


@pytest.mark.parametrize("command", [
    "sed -i 's/a/b/' note.txt", "sed -n '1w out.txt' note.txt",
    "find . -delete", "find . -exec touch surprise ';'",
    "rg --pre './run' word .", "git diff --output=out.txt",
    "git diff --ext-diff", "git status; touch surprise",
    "ls > out.txt", "cat $(touch surprise)", "ls $UNTRUSTED",
    "cat ~root/.bashrc", "printf -v result hi",
])
def test_mutating_flags_and_uncertain_shell_are_not_statically_allowed(command):
    assert review_bash(command).decision == ASK_USER


def test_report_counts_permission_prompts_once_through_restart_and_reply(make_runner):
    command = "echo approved > result.txt"
    session, _ = make_runner(
        call("bash", {"command": "git status --short"}, "routine"),
        call("bash", {"command": "cat .env"}, "blocked"),
        call("bash", {"command": command}, "requested"),
        mode="auto-review",
    )
    assert session.run("check").status == "waiting"
    first = session.snapshot()
    assert first["waiting"]["payload"]["reason"] == "bash.compound_or_unsupported"
    assert first["report"]["approval_reasons"] == {"bash.compound_or_unsupported": 1}
    session.close()

    resumed, _ = make_runner(
        call("bash", {"command": command}, "granted"),
        call("edit", {"creates": [{"path": "note.txt", "content": "new"}]}, "write"),
        text(), mode="auto-review", session_id=session.core.id,
    )
    assert resumed.run().status == "waiting"
    assert resumed.resume(first["request"]["id"], "2").status == "waiting"
    assert resumed.snapshot()["waiting"]["payload"]["reason"] == "edit"
    assert resumed.resume(resumed.input_request.id, "4").status == "complete"
    assert resumed.snapshot()["report"]["approval_reasons"] == {
        "bash.compound_or_unsupported": 1, "edit": 1,
    }


def test_preflight_blocks_before_asking_and_matches_execution(make_runner):
    runner, _ = make_runner(
        call("bash", {"command": "cat /etc/passwd"}), text(),
        mode="auto-review",
    )
    assert runner.run("inspect").status == "complete"
    result = results(runner)[0]
    assert result["error"] == "permission_denied"
    assert result["value"]["meta"]["code"] == "workspace_escape"
    assert result["value"]["meta"]["subject"] == "/etc/passwd"
    assert result["value"]["meta"]["next_step"]
    with using_workspace(runner.workspace):
        assert run_bash("cat /etc/passwd").meta == result["value"]["meta"]


def test_exclusion_patterns_code_and_null_device_are_not_paths(tmp_path, make_runner):
    (tmp_path / "note.txt").write_text("/api/orders\n")
    runner, _ = make_runner()
    with using_workspace(runner.workspace):
        assert run_bash("find . -type f -not -path '*/.git/*' | head -5").ok
        assert run_bash("grep '/api/orders' note.txt > /dev/null").ok
        python = "python" if os.name == "nt" else "python3"
        assert run_bash(f"{python} - <<'PY'\n# cancelled / unknown\nprint(10 / 2)\nPY").ok
        assert run_bash("grep '.env' note.txt").meta.get("code") != "ignored_path"
        assert run_bash("cat .env").meta["code"] == "ignored_path"
        assert run_bash("grep 'keyring.get_password' note.txt").meta.get("code") != "ignored_path"


def test_auto_review_batches_updates_and_creation_in_one_diff(tmp_path, make_runner):
    (tmp_path / "note.txt").write_text("before")

    def change(request):
        snapshot = json.loads(request.messages[-1]["content"][0]["content"])["value"]["data"]["snapshot_id"]
        return call("edit", {
            "edits": [{"path": "note.txt", "snapshot_id": snapshot, "old": "before", "new": "after"}],
            "creates": [{"path": "docs/new.txt", "content": "new file\n"}],
        }, "edit-1")

    runner, _ = make_runner(call("read", {"path": "note.txt"}), change, text(), mode="auto-review")
    assert runner.run("update").status == "waiting"
    assert "2 file(s)" in runner.input_request.message
    assert "--- /dev/null" in runner.input_request.message
    assert runner.resume(runner.input_request.id, "1").status == "complete"
    assert (tmp_path / "note.txt").read_text() == "after"
    assert (tmp_path / "docs/new.txt").read_text() == "new file\n"


def test_create_rechecks_nonexistence_after_approval(tmp_path, make_runner):
    runner, _ = make_runner(call("edit", {"creates": [{"path": "new.txt", "content": "agent"}]}), text(), mode="auto-review")
    assert runner.run("create").status == "waiting"
    (tmp_path / "new.txt").write_text("user")
    assert runner.resume(runner.input_request.id, "1").status == "complete"
    assert results(runner)[0]["value"]["meta"]["code"] == "invalid_edit"
    assert (tmp_path / "new.txt").read_text() == "user"


def test_existing_empty_file_can_be_filled_using_its_snapshot(tmp_path, make_runner):
    (tmp_path / "empty.py").touch()

    def fill(request):
        snapshot = json.loads(request.messages[-1]["content"][0]["content"])["value"]["data"]["snapshot_id"]
        return call("edit", {"path": "empty.py", "snapshot_id": snapshot, "old": "", "new": "value = 1\n"}, "edit-empty")

    runner, _ = make_runner(call("read", {"path": "empty.py"}), fill, text(), mode="auto-review")
    assert runner.run("fill empty file").status == "waiting"
    assert "+value = 1" in runner.input_request.message
    assert runner.resume(runner.input_request.id, "1").status == "complete"
    assert (tmp_path / "empty.py").read_text() == "value = 1\n"


def test_exclusive_creation_preserves_a_racing_file_and_rolls_back_batch(tmp_path, make_runner, monkeypatch):
    from penhin_code import atomic_io
    from penhin_code.tools.files import run_edit_batch, run_read

    runner, _ = make_runner()
    original = tmp_path / "note.txt"
    original.write_text("before")
    link = atomic_io.os.link

    def race(source, destination):
        destination.write_text("external")
        link(source, destination)

    monkeypatch.setattr(atomic_io.os, "link", race)
    with using_workspace(runner.workspace):
        snapshot = run_read("note.txt").data["snapshot_id"]
        result = run_edit_batch(
            [{"path": "note.txt", "snapshot_id": snapshot, "old": "before", "new": "after"}],
            creates=[{"path": "new.txt", "content": "agent"}],
        )
    assert not result.ok
    assert original.read_text() == "before"
    assert (tmp_path / "new.txt").read_text() == "external"
    assert not list(tmp_path.glob("*.tmp"))
