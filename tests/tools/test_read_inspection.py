"""Workspace inspection through the model's public read invocation."""
from pathlib import Path

import pytest

from penhin_code.tools.files import run_read


@pytest.fixture
def inspect():
    return run_read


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


def test_multiple_literals_match_each_line_once_and_keep_string_queries_literal(tmp_path, inspect):
    (tmp_path / "app.py").write_text("alpha\nbeta and alpha\nbeta\nalpha|beta\n")
    (tmp_path / ".env").write_text("alpha secret")
    terms = ["alpha", "beta"]
    result = inspect(path=".", query=terms)
    assert result.meta["count"] == 4 and "secret" not in result.message
    assert result.message.count("app.py:2:") == 1
    assert inspect(path="app.py", query="alpha|beta").message == "app.py:4:alpha|beta"
    assert inspect(path=".", query=terms).meta["cached"]
    assert not inspect(path=".", query=["alpha", ""]).ok
    assert not inspect(path=".", query=[]).ok


def test_targeted_search_skips_non_utf8_files(tmp_path, inspect):
    (tmp_path / "data.bin").write_bytes(b"match\xff")
    result = inspect(path="data.bin", query="match")
    assert result.ok and result.meta["count"] == 0
    assert "snapshot_id" not in result.data


def test_scoped_search_shares_directory_visibility_and_validates_filtered_cache(tmp_path, inspect):
    from penhin_code.tools.workspace import current_workspace

    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "impl.fn").write_text("old()\nreplacement()")
    (lib / "notes").write_text("old()")
    (lib / ".env.private.fn").write_text("old()")
    (lib / "private.fn").write_text("old()")
    (lib / "binary.fn").write_bytes(b"old()\xff")
    (tmp_path / "outside.fn").write_text("old()")
    (lib / "link.fn").symlink_to(tmp_path / "outside.fn")
    current_workspace().set_inputs({"lib/private.fn": "other"}, "self")
    terms = ["old()", "replacement()"]
    scope = dict(path="lib", query=terms, pattern="**/*.fn")
    result = inspect(**scope)
    impl = Path("lib", "impl.fn")
    assert result.ok and result.message.splitlines() == [f"{impl}:1:old()", f"{impl}:2:replacement()"]
    assert result.data["pattern"] == scope["pattern"] and inspect(**scope).meta["cached"]
    assert inspect(path="lib", query=terms, pattern="notes").message == f"{Path('lib', 'notes')}:1:old()"
    assert inspect(path="lib", query=terms, pattern="*.none").meta["count"] == 0
    assert inspect(**scope, limit=1).data["narrow_query_to_continue"]
    (lib / "nested").mkdir()
    (lib / "nested" / "added.fn").write_text("old()")
    assert f"{Path('lib', 'nested', 'added.fn')}:1:old()" in inspect(**scope).message.splitlines()
    assert not inspect(path="lib/impl.fn", query=terms, pattern="*.fn").ok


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
    {"query": ""}, {"pattern": ""}, {"query": "hello", "pattern": ""},
    {"query": "hello", "pattern": "../*.py"}, {"pattern": "/**/*.py"},
    {"query": "hello", "offset": 2}, {"query": "hello", "snapshot_id": "old"},
    {"snapshot_id": "old"}, {"offset": 0}, {"limit": -1}, {"limit": 0},
])
def test_invalid_inspection_arguments_fail_explicitly(inspect, arguments):
    assert not inspect(path=".", **arguments).ok


def test_read_rejects_zero_limit_instead_of_returning_the_same_offset(tmp_path, inspect):
    (tmp_path / "notes").write_text("line")
    assert not inspect(path="notes", limit=0).ok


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


def test_default_page_can_resume_after_restart_only_for_matching_bytes(tmp_path):
    from penhin_code.tools.workspace import Workspace, using_workspace

    source = tmp_path / "example.py"
    source.write_text("example\n" * 201)
    with using_workspace(Workspace(tmp_path)):
        first = run_read("example.py")
        assert first.data["next_offset"] == 201 and first.meta["truncated"]
        assert len(first.message.splitlines()) == 200
        page = {"offset": first.data["next_offset"], "snapshot_id": first.data["snapshot_id"]}

    with using_workspace(Workspace(tmp_path)):
        assert run_read("example.py", **page).message == "201: example"
        (tmp_path / "other.py").write_bytes(source.read_bytes())
        assert not run_read("other.py", **page).ok

    source.write_text("modified\n" * 201)
    with using_workspace(Workspace(tmp_path)):
        failed = run_read("example.py", **page)
        assert not failed.ok and "without snapshot_id" in failed.error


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


def test_long_numbered_line_continues_across_restarts_without_repeating_its_prefix(tmp_path, inspect):
    from penhin_code.tools.workspace import Workspace, using_workspace

    body = "界😀" * 16_000 + "END"
    source = tmp_path / "notes"
    source.write_text(f"first\n{body}\nlast", encoding="utf-8")
    first = inspect(path="notes", offset=2)
    snapshot = first.data["snapshot_id"]
    cursor = first.data["next_offset"]
    assert first.message.startswith("2: ") and first.meta["truncated"]
    assert not first.data["complete"]
    assert cursor == f"2:{len(first.message.removeprefix('2: ')) + 1}"
    assert not inspect(path="notes", offset=cursor).ok
    with using_workspace(Workspace(tmp_path)):
        middle = inspect(path="notes", offset=cursor, snapshot_id=snapshot)
        last = inspect(path="notes", offset=middle.data["next_offset"], snapshot_id=snapshot)
        assert first.message + middle.message + last.message == f"2: {body}\n3: last"
        assert last.data["complete"] and not last.meta["truncated"]
        assert len({r.data["evidence_ref"] for r in (first, middle, last)}) == 3
    source.write_text("replaced")
    with using_workspace(Workspace(tmp_path)):
        assert not inspect(path="notes", offset=cursor, snapshot_id=snapshot).ok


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
