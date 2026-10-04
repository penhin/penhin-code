import sys
import subprocess
from pathlib import Path
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from penhin.tools import CHILD_TOOLS, PARENT_TOOLS, TOOL_SPECS, ToolCategory
from penhin.tools.builtin.cache import tool_result_cache
from penhin.tools.builtin.files import run_edit, run_read
from penhin.tools.builtin.shell import command_escapes_workspace, command_is_dangerous, command_references_ignored_path, run_bash

from penhin.tools.builtin.workspace import workspace_info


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
    completed = subprocess.CompletedProcess("echo", 0, "tool-secret-sentinel\n", "tool-secret-sentinel\n")
    with patch("penhin.tools.builtin.shell.write_is_allowed", return_value=True), patch("penhin.tools.builtin.shell.subprocess.run", return_value=completed):
        result = run_bash("echo tool-secret-sentinel")
    assert result.message == "<redacted>\n"
    assert result.error == "<redacted>\n"
    assert result.data["command"] == "echo <redacted>"


def test_read_output_is_bounded_and_can_continue_by_offset() -> None:
    path = Path(".large-output-budget-test.txt")
    try:
        path.write_text("\n".join(f"line-{index}" for index in range(2500)), encoding="utf-8")
        first = run_read(str(path), line_numbers=False)

        assert first.meta["truncated"] is True
        assert len(first.message.splitlines()) == 2000
        assert first.data["next_offset"] == 2001
        assert first.data["covered_range"] == {"start": 1, "end": 2000}
        assert first.data["omitted_ranges"] == [{"start": 2001, "end": 2500}]
        second = run_read(str(path), line_numbers=False, offset=first.data["next_offset"], snapshot_id=first.data["snapshot_id"])
        assert second.message.startswith("line-2000")
        assert second.data["next_offset"] is None
    finally:
        tool_result_cache.clear()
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
        tool_result_cache.clear()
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
        tool_result_cache.clear()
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
        tool_result_cache.clear()
        first.unlink(missing_ok=True)
        second.unlink(missing_ok=True)


def test_bash_preserves_tail_without_duplicating_output_in_data() -> None:
    completed = subprocess.CompletedProcess("command", 0, "x\n" * 30000, "")
    with patch("penhin.tools.builtin.shell.write_is_allowed", return_value=True), patch(
        "penhin.tools.builtin.shell.subprocess.run", return_value=completed
    ):
        result = run_bash("command")

    assert result.meta["truncated"] is True
    assert result.meta["tail_preserved"] is True
    assert "stdout" not in result.data
    assert len(result.message.encode("utf-8")) <= 50_000


def test_read_cache_returns_placeholder_for_large_hit() -> None:
    path = Path(".cache-read-test.txt")
    try:
        tool_result_cache.clear()
        path.write_text("x" * 5000, encoding="utf-8")

        first = run_read(str(path), line_numbers=False)
        second = run_read(str(path), line_numbers=False)

        assert first.ok is True
        assert first.message == "x" * 5000
        assert second.ok is True
        assert second.meta["cached"] is True
        assert second.data["cache_hit"] is True
        assert "previous full result" in second.message
    finally:
        tool_result_cache.clear()
        path.unlink(missing_ok=True)


def test_edit_invalidates_read_cache() -> None:
    path = Path(".cache-write-test.txt")
    try:
        tool_result_cache.clear()
        path.write_text("before", encoding="utf-8")
        assert run_read(str(path), line_numbers=False).message == "before"
        assert run_read(str(path), line_numbers=False).meta["cached"] is True

        result = run_edit(str(path), "before", "after")

        assert result.ok is True
        reread = run_read(str(path), line_numbers=False)
        assert reread.message == "after"
        assert "cached" not in reread.meta
    finally:
        tool_result_cache.clear()
        path.unlink(missing_ok=True)


def test_read_search_cache_hits() -> None:
    root = Path(".cache-tools-test")
    try:
        tool_result_cache.clear()
        root.mkdir(exist_ok=True)
        (root / "alpha.txt").write_text("needle\n", encoding="utf-8")

        assert "cached" not in run_read(str(root), query="needle").meta
        assert run_read(str(root), query="needle").meta["cached"] is True
    finally:
        tool_result_cache.clear()
        for child in root.glob("*"):
            child.unlink()
        root.rmdir()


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
    assert command_escapes_workspace("git status") is None
    assert command_escapes_workspace("python3 -m unittest -q") is None
    assert command_escapes_workspace("cd .. && printf unsafe") == "parent traversal"
    assert command_escapes_workspace("git -C /tmp status") == "absolute path outside workspace"


def test_workspace_tool() -> None:
    data = workspace_info([tool["name"] for tool in PARENT_TOOLS])
    assert data["cwd"] == str(Path.cwd())
    assert data["has_agents_md"] is (Path.cwd() / "AGENTS.md").exists()
    assert data["tools"] == ["read", "edit", "bash", "ask_user"]


def test_tool_schemas_match_handlers() -> None:
    child_tool_names = {tool["name"] for tool in CHILD_TOOLS}
    parent_tool_names = {tool["name"] for tool in PARENT_TOOLS}
    handler_names = {
        name for name, spec in TOOL_SPECS.items()
        if spec.handler is not None
    }
    spec_names = set(TOOL_SPECS)
    approval_tool_names = {
        name for name, spec in TOOL_SPECS.items()
        if spec.approval.requires_approval
    }

    assert child_tool_names <= spec_names
    assert child_tool_names == {name for name, spec in TOOL_SPECS.items() if spec.available_to_child}
    assert parent_tool_names == {name for name, spec in TOOL_SPECS.items() if spec.available_to_parent}
    assert child_tool_names | parent_tool_names == spec_names
    assert approval_tool_names == {"edit", "bash"}
    assert handler_names == {"read", "edit", "bash", "ask_user"}


def test_tool_specs_have_one_category() -> None:
    for spec in TOOL_SPECS.values():
        assert isinstance(spec.category, ToolCategory)


def test_tool_specs_declare_parallel_safety() -> None:
    parallel_safe = {
        name for name, spec in TOOL_SPECS.items()
        if spec.parallel_safe
    }

    assert parallel_safe == {"read"}
    assert all(isinstance(spec.parallel_safe, bool) for spec in TOOL_SPECS.values())
    assert all("parallel_safe" in tool for tool in PARENT_TOOLS)
    assert all("parallel_safe" in tool for tool in CHILD_TOOLS)
