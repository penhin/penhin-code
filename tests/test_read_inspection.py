from penhin_code.tools.workspace import current_workspace
"""Workspace inspection through the model's public read invocation."""
import pytest

from penhin_code.tools.files import run_read


@pytest.fixture
def inspect(tmp_path, monkeypatch):
    for module in ("files", "workspace"):
        monkeypatch.setattr(current_workspace(), "root", tmp_path)

    def invoke(**arguments):
        return run_read(**arguments)

    return invoke


def test_directory_pages_are_sorted_and_discover_new_files(tmp_path, inspect):
    for name in ("c.py", "a.py", "b.txt"):
        (tmp_path / name).write_text(name)
    first = inspect(path=".", limit=2)
    assert first.ok
    assert first.data["paths"] == ["a.py", "b.txt"]
    assert first.data["next_offset"] == 3
    assert not first.data["complete"]
    second = inspect(path=".", limit=2, offset=first.data["next_offset"])
    assert second.data["paths"] == ["c.py"]
    assert second.data["complete"]
    assert second.data["next_offset"] is None
    matched = inspect(path=".", pattern="**/*.py", limit=1)
    assert matched.data["paths"] == ["a.py"]
    assert inspect(path=".", pattern="**/*.py", offset=matched.data["next_offset"]).data["paths"] == ["c.py"]
    (tmp_path / "d.py").write_text("new")
    assert inspect(path=".", pattern="**/*.py").data["paths"] == ["a.py", "c.py", "d.py"]


def test_search_is_literal_bounded_and_excludes_ignored_files(tmp_path, inspect):
    (tmp_path / "app.py").write_text("first needle.*\nsecond needle.*\nnot a match\n")
    (tmp_path / ".env").write_text("needle.* secret\n")
    result = inspect(path=".", query="needle.*", limit=1)
    assert result.ok
    assert result.message == "app.py:1:first needle.*"
    assert result.meta["truncated"]
    assert result.data["narrow_query_to_continue"]
    assert inspect(path="app.py", query="second").message == "app.py:2:second needle.*"
    assert inspect(path=".", query="secret").message == ""


@pytest.mark.parametrize("mode", [{}, {"pattern": "**/*"}, {"query": "secret"}])
@pytest.mark.parametrize("path", [".env", "../outside.py", "external.py"])
def test_inspection_cannot_escape_workspace_or_read_ignored_paths(tmp_path, inspect, path, mode):
    (tmp_path / ".env").write_text("secret")
    outside = tmp_path.parent / "outside.py"
    outside.write_text("secret")
    (tmp_path / "external.py").symlink_to(outside)
    result = inspect(path=path, **mode)
    assert not result.ok
    assert "secret" not in result.message


@pytest.mark.parametrize("arguments", [
    {"query": ""}, {"pattern": ""}, {"query": "hello", "pattern": "*.py"},
    {"query": "hello", "offset": 2}, {"query": "hello", "snapshot_id": "old"},
    {"snapshot_id": "old"}, {"offset": 0}, {"limit": -1},
])
def test_invalid_inspection_arguments_fail_explicitly(inspect, arguments):
    assert not inspect(path=".", **arguments).ok


def test_file_reads_keep_snapshot_continuation(tmp_path, inspect):
    file = tmp_path / "app.py"
    file.write_text("first\nsecond\n")
    first = inspect(path="app.py", limit=1)
    file.write_text("changed\n")
    continuation = inspect(path="app.py", offset=first.data["next_offset"], snapshot_id=first.data["snapshot_id"])
    assert continuation.ok
    assert continuation.message == "2: second"
    assert continuation.data["complete"]
    assert inspect(path="app.py").message == "1: changed"


def test_plain_pages_advance_across_blank_lines_on_the_same_snapshot(tmp_path, inspect):
    path = tmp_path / "notes.txt"
    path.write_bytes(b"\r\nfirst\r\n\r\n\r\n")
    args = {"path": path.name, "line_numbers": False}
    first = inspect(**args, limit=1)
    assert first.message == ""
    assert first.data["covered_range"] == {"start": 1, "end": 1}
    assert first.data["next_offset"] == 2
    path.write_text("overwritten")
    args["snapshot_id"] = first.data["snapshot_id"]
    middle = inspect(**args, offset=2, limit=2)
    assert middle.message == "first\n"
    assert middle.data["next_offset"] == 4
    last = inspect(**args, offset=4)
    assert last.message == "" and last.data["complete"]
    assert last.data["covered_range"] == {"start": 4, "end": 4}
    assert last.data["next_offset"] is None


@pytest.mark.parametrize(("prefix", "next_offset"), [("word", 2), ("word\n", 3), ("", 2)])
def test_plain_page_stops_before_a_byte_truncated_line(tmp_path, inspect, prefix, next_offset):
    (tmp_path / "notes.txt").write_text(prefix + "\n" + "界" * 20_000 + "\nend", encoding="utf-8")
    page = inspect(path="notes.txt", line_numbers=False)
    assert page.message == prefix
    assert page.data["next_offset"] == next_offset


@pytest.mark.parametrize("pattern", [None, "**/*.py"])
def test_large_directory_continuation_never_returns_cache_placeholders(tmp_path, inspect, pattern):
    names = [f"module_{index:04}.py" for index in range(350)]
    for name in names:
        (tmp_path / name).write_text("")
    arguments = {"path": ".", "limit": 10}
    if pattern is not None:
        arguments["pattern"] = pattern
    first = inspect(**arguments)
    second = inspect(**arguments, offset=first.data["next_offset"])
    assert second.ok, second.error
    assert second.data["paths"] == names[10:20]
    assert inspect(**arguments).data["paths"] == names[:10]


def test_directory_byte_limit_keeps_complete_paths_and_continuation(tmp_path, inspect):
    from penhin_code.tools.outputs import MAX_TOOL_OUTPUT_BYTES

    names = ["文" * 70 + f"_{index:03}.py" for index in range(250)]
    for name in names:
        (tmp_path / name).write_text("")
    first = inspect(path=".")
    assert first.ok
    assert len(first.message.encode("utf-8")) <= MAX_TOOL_OUTPUT_BYTES
    assert first.meta["truncated"]
    assert first.message.splitlines() == first.data["paths"]
    second = inspect(path=".", offset=first.data["next_offset"])
    assert second.ok
    assert first.data["paths"] + second.data["paths"] == names
    assert second.data["complete"]
