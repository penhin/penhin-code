import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from penhin_code.agent.session import CODING_TOOLS
from penhin_code.tools.workspace import Workspace, current_workspace, using_workspace
from penhin_code.tools.files import run_edit, run_read
from penhin_code.tools.shell import command_is_dangerous, command_preflight, command_references_ignored_path, run_bash

from penhin_code.tools.workspace import workspace_info


def test_list_ignores_internal_files() -> None:
    output = run_read(".").message
    paths = output.splitlines()

    assert not any(path == ".venv" or path.startswith(".venv/") for path in paths)
    assert not any(path == ".git" or path.startswith(".git/") for path in paths)
    assert not any("__pycache__" in Path(path).parts for path in paths)
    assert ".penhin_todos.json" not in paths
    assert not any(path == ".tasks" or path.startswith(".tasks/") for path in paths)
    assert ".env" not in paths


def test_environment_files_are_blocked_from_file_and_shell_tools() -> None:
    assert run_read(".env").ok is False
    assert command_references_ignored_path("cat .env")
    assert command_references_ignored_path("cat .env.production")
    assert command_references_ignored_path("python -c 'import keyring; keyring.get_password(\"penhin-code\", \"openai\")'")
    assert command_references_ignored_path("secret-tool lookup service penhin-code")


def test_shell_redacts_registered_secret_from_all_result_fields() -> None:
    from penhin.auth.secrets import register_secret
    register_secret("tool-secret-sentinel")
    result = run_bash("echo tool-secret-sentinel; echo tool-secret-sentinel >&2")
    assert result.message == "<redacted>\n"
    assert result.error == "<redacted>\n"
    assert "tool-secret-sentinel" not in result.data["command"]


def test_read_output_is_bounded_and_can_continue_by_offset() -> None:
    path = Path(".large-output-budget-test.txt")
    try:
        path.write_text("\n".join(f"line-{index}" for index in range(2500)), encoding="utf-8")
        first = run_read(str(path), limit=2500, line_numbers=False)

        assert first.meta["truncated"] is True
        assert len(first.message.splitlines()) == 2000
        assert first.data["next_offset"] == 2001
        assert first.data["covered_range"] == {"start": 1, "end": 2000}
        assert first.data["omitted_ranges"] == [{"start": 2001, "end": 2500}]
        second = run_read(str(path), limit=500, line_numbers=False, offset=first.data["next_offset"], snapshot_id=first.data["snapshot_id"])
        assert second.message.startswith("line-2000")
        assert second.data["next_offset"] is None
    finally:
        current_workspace().cache.clear()
        path.unlink(missing_ok=True)


def test_read_continuation_uses_original_snapshot_after_file_changes() -> None:
    path = Path(".snapshot-read-test.txt")
    try:
        path.write_text("before-1\nbefore-2\nbefore-3", encoding="utf-8")
        first = run_read(str(path), limit=1, line_numbers=False)
        path.write_text("after-1\nafter-2", encoding="utf-8")

        continued = run_read(str(path), limit=2, line_numbers=False, offset=2, snapshot_id=first.data["snapshot_id"])
        fresh = run_read(str(path), limit=2, line_numbers=False)

        assert continued.message == "before-2\nbefore-3"
        assert continued.data["snapshot_id"] == first.data["snapshot_id"]
        assert continued.data["evidence_ref"].startswith(f"read:{first.data['snapshot_id']}:")
        assert fresh.message == "after-1\nafter-2"
        assert fresh.data["snapshot_id"] != first.data["snapshot_id"]
    finally:
        current_workspace().cache.clear()
        path.unlink(missing_ok=True)


def test_edit_batch_applies_related_snapshot_validated_changes_atomically() -> None:
    first, second = Path(".batch-first.txt"), Path(".batch-second.txt")
    try:
        first.write_text("one", encoding="utf-8")
        second.write_text("two", encoding="utf-8")
        first_read, second_read = run_read(str(first)), run_read(str(second))

        result = run_edit(edits=[
            {"path": str(first), "snapshot_id": first_read.data["snapshot_id"], "old": "one", "new": "ONE"},
            {"path": str(second), "snapshot_id": second_read.data["snapshot_id"], "old": "two", "new": "TWO"},
        ])

        assert result.ok
        assert first.read_text() == "ONE"
        assert second.read_text() == "TWO"
        assert len(result.data["base_snapshots"]) == 2
    finally:
        current_workspace().cache.clear()
        first.unlink(missing_ok=True)
        second.unlink(missing_ok=True)


def test_edit_batch_rejects_a_stale_snapshot_without_changing_any_target() -> None:
    first, second = Path(".batch-stale-first.txt"), Path(".batch-stale-second.txt")
    try:
        first.write_text("one", encoding="utf-8")
        second.write_text("two", encoding="utf-8")
        first_read, second_read = run_read(str(first)), run_read(str(second))
        second.write_text("changed", encoding="utf-8")

        result = run_edit(edits=[
            {"path": str(first), "snapshot_id": first_read.data["snapshot_id"], "old": "one", "new": "ONE"},
            {"path": str(second), "snapshot_id": second_read.data["snapshot_id"], "old": "two", "new": "TWO"},
        ])

        assert not result.ok
        assert first.read_text() == "one"
        assert second.read_text() == "changed"
        assert result.meta["code"] == "edit_batch_conflict"
    finally:
        current_workspace().cache.clear()
        first.unlink(missing_ok=True)
        second.unlink(missing_ok=True)


@pytest.mark.parametrize("newline", [b"\n", b"\r\n"])
@pytest.mark.parametrize("batch", [False, True])
def test_edits_match_read_lines_and_keep_original_endings(tmp_path, newline, batch):
    path = tmp_path / "note.txt"
    path.write_bytes(newline.join([b"unchanged", b"before", b"end", b""]))
    with using_workspace(Workspace(tmp_path)):
        args = dict(path="note.txt", old="before\nend\n", new="after\nend\n")
        if batch:
            snapshot = run_read("note.txt").data["snapshot_id"]
            result = run_edit(edits=[dict(args, snapshot_id=snapshot)])
        else:
            result = run_edit(**args)
        assert result.ok
        change = result.data["change_set"][0] if batch else result.data
        assert change["snapshot_id"] == run_read("note.txt").data["snapshot_id"]
    assert path.read_bytes() == newline.join([b"unchanged", b"after", b"end", b""])


def test_bash_preserves_tail_without_duplicating_output_in_data(tmp_path) -> None:
    (tmp_path / "many.py").write_text('print("x\\n" * 30000)')
    with using_workspace(Workspace(tmp_path)):
        result = run_bash("python many.py" if os.name == "nt" else "python3 many.py")

    assert result.ok
    assert result.meta["truncated"] is True
    assert result.meta["tail_preserved"] is True
    assert "stdout" not in result.data
    assert len(result.message.encode("utf-8")) <= 50_000


def test_large_cached_read_preserves_content_evidence_and_continuation(tmp_path) -> None:
    (tmp_path / "large.txt").write_text("x" * 5000 + "\nlast line", encoding="utf-8")
    with using_workspace(Workspace(tmp_path)):
        first = run_read("large.txt", limit=1, line_numbers=False)
        cached = run_read("large.txt", limit=1, line_numbers=False)

        assert first.ok and cached.ok
        assert cached.message == first.message == "x" * 5000
        assert cached.data == first.data
        assert cached.data["evidence_ref"].startswith(f"read:{first.data['snapshot_id']}:")
        assert cached.meta == {**first.meta, "cached": True, "cache_hit": True}
        assert cached.meta["truncated"] is True

        continued = run_read(
            "large.txt", line_numbers=False, offset=cached.data["next_offset"],
            snapshot_id=cached.data["snapshot_id"],
        )
        assert continued.message == "last line"
        assert continued.data["complete"] is True


def test_edit_invalidates_read_cache() -> None:
    path = Path(".cache-write-test.txt")
    try:
        current_workspace().cache.clear()
        path.write_text("before", encoding="utf-8")
        assert run_read(str(path), line_numbers=False).message == "before"
        assert run_read(str(path), line_numbers=False).meta["cached"] is True

        result = run_edit(str(path), "before", "after")

        assert result.ok is True
        reread = run_read(str(path), line_numbers=False)
        assert reread.message == "after"
        assert "cached" not in reread.meta
    finally:
        current_workspace().cache.clear()
        path.unlink(missing_ok=True)


def test_post_edit_snapshots_cover_creates_and_still_reject_external_changes(tmp_path):
    from penhin_code.tools.files import run_edit_batch

    with using_workspace(Workspace(tmp_path)):
        (tmp_path / "a").write_text("one two")
        old = run_read("a").data["snapshot_id"]
        result = run_edit_batch([
            dict(path="a", snapshot_id=old, old="one", new="1"),
            dict(path="a", snapshot_id=old, old="two", new="2"),
        ], creates=[dict(path="b", content="你好\n")])
        a, b = result.data["change_set"]
        assert a["replacements"] == 2 and a["snapshot_id"] != old
        assert b["snapshot_id"] == run_read("b").data["snapshot_id"]
        (tmp_path / "a").write_text("external 1 2")
        assert run_read("a", snapshot_id=a["snapshot_id"], line_numbers=False).message == "1 2"
        assert not run_edit_batch([dict(path="a", snapshot_id=a["snapshot_id"], old="1", new="3")]).ok
        assert (tmp_path / "a").read_text() == "external 1 2"


def test_large_cached_search_preserves_matches_and_result_metadata(tmp_path) -> None:
    (tmp_path / "alpha.txt").write_text("needle " + "x" * 5000 + "\n", encoding="utf-8")
    with using_workspace(Workspace(tmp_path)):
        first = run_read(".", query="needle")
        cached = run_read(".", query="needle")

        assert first.ok and cached.ok
        assert len(first.message) > 4000
        assert cached.message == first.message
        assert cached.data == first.data
        assert cached.meta == {**first.meta, "cached": True, "cache_hit": True}


def test_bash_blocks_dangerous_commands() -> None:
    assert command_is_dangerous("echo ok") is None
    assert command_is_dangerous("git status") is None
    assert command_is_dangerous("rm -rf ./tmp") is None
    assert command_is_dangerous("sudo ls") == "sudo"
    assert command_is_dangerous("echo ok && reboot") == "reboot"
    assert command_is_dangerous("shutdown now") == "shutdown"
    assert command_is_dangerous("rm -rf /") == "rm"
    assert command_is_dangerous("rm -fr / ") == "rm"


def test_bash_blocks_paths_outside_assigned_worktree() -> None:
    assert command_preflight("git status") is None
    assert command_preflight("python3 -m unittest -q") is None
    assert command_preflight("cd .. && printf unsafe").meta["code"] == "workspace_escape"
    assert command_preflight("git -C /tmp status").meta["code"] == "workspace_escape"


def test_workspace_tool() -> None:
    data = workspace_info([tool.name for tool in CODING_TOOLS])
    assert data["cwd"] == str(Path.cwd())
    assert data["has_agents_md"] is (Path.cwd() / "AGENTS.md").exists()
    assert data["tools"] == ["read", "edit", "bash", "ask_user"]


def test_workspace_suggests_only_an_existing_local_interpreter(tmp_path):
    (tmp_path / "pyproject.toml").touch()
    with using_workspace(Workspace(tmp_path)):
        assert workspace_info()["test_command_hint"] in {"python -m pytest -q", "python3 -m pytest -q"}
        interpreter = ".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python"
        (tmp_path / interpreter).parent.mkdir(parents=True)
        (tmp_path / interpreter).touch()
        assert workspace_info()["test_command_hint"] == f"{interpreter} -m pytest -q"
