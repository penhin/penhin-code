"""Held-out cases for the pinned source tree. Use its public interfaces."""

import json
import os
from pathlib import Path, PureWindowsPath
import subprocess
import time

import pytest


def test_paths():
    from penhin_code.result import Result

    path = PureWindowsPath("reports/夜班.csv")
    data = [({"file": path},)]
    result = Result.failure("failed", code="bad_path", data=data, output=Path("logs") / "notes")
    wire = json.loads(result.to_json())
    assert wire["data"] == [[{"file": str(path)}]]
    assert wire["meta"]["output"] == str(Path("logs") / "notes")
    assert result.to_tool_result().value == wire
    assert result.to_tool_result().error == "bad_path" and result.data[0][0]["file"] is path


@pytest.fixture
def prefs(tmp_path, monkeypatch):
    from penhin_code import config

    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "config.json")
    return config


@pytest.fixture
def files(tmp_path):
    from penhin_code.tools import files
    from penhin_code.tools.workspace import Workspace, using_workspace

    with using_workspace(Workspace(tmp_path)):
        yield files


def test_preferences(prefs):
    path = prefs.CONFIG_FILE
    data = '{"language":"zh","extra":{"keep":7}}'.encode("utf-8-sig")
    path.write_bytes(data)
    assert prefs.load_config()["extra"] == {"keep": 7} and prefs.get_language() == "zh"
    assert path.read_bytes() == data
    for bad in (b"\xff\x80", b"[]", b"null"):
        path.write_bytes(bad)
        prefs.load_config()["language"] = "changed"
        assert prefs.get_language() == "en" and path.read_bytes() == bad


def test_queries(files, tmp_path):
    (tmp_path / "note").write_bytes(b"foo.\nfoox\nfoo.bar\nbar\n")
    result = files.run_read("note", query=["bar", "foo.", "bar"], limit=2)
    assert result.message.splitlines() == ["note:1:foo.", "note:3:foo.bar"]
    assert result.meta["count"] == 2
    assert files.run_read("note", query="bar").message.endswith("note:4:bar")
    schema = files.read.descriptor()["input_schema"]["properties"]["query"]
    assert '"array"' in json.dumps(schema)
    for query in ([], ["foo", ""]):
        assert files.run_read("note", query=query).meta["code"] == "invalid_tool_input"


def test_lineends(files, tmp_path):
    for sep in (b"\r\n", b"\n"):
        path = tmp_path / "source"
        path.write_bytes(sep.join([b"left", b"from", b"here", b"right"]))
        edit = dict(path="source", old="from\nhere", new="to\nthere\nnow",
                    snapshot_id=files.run_read("source").data["snapshot_id"])
        diff = files.edit_preview(edit)
        assert "+to" in diff and "-here" in diff
        assert files.run_edit_batch([edit]).ok
        assert path.read_bytes() == sep.join([b"left", b"to", b"there", b"now", b"right"])
        assert not files.run_edit_batch([dict(edit, old="now")]).ok


def test_reedit(files, tmp_path):
    created = files.run_edit_batch([], creates=[{"path": "memo", "content": "once"}])
    first = created.data["change_set"][0]["snapshot_id"]
    edit = dict(path="memo", snapshot_id=first, old="once", new="twice")
    second = files.run_edit_batch([edit]).data["change_set"][0]["snapshot_id"]
    assert second != first
    (tmp_path / "memo").write_text("twice manually")
    assert files.run_read("memo", snapshot_id=second, line_numbers=False).message == "twice"
    assert not files.run_edit_batch([dict(edit, snapshot_id=second, old="twice")]).ok


def test_searchbase(files, tmp_path):
    path = tmp_path / "note"
    path.write_text("one line")
    assert not files.run_read(".", query="one").data.get("snapshot_id")
    assert not files.run_read("note", query="missing").data.get("snapshot_id")
    version = files.run_read("note", query="one").data["snapshot_id"]
    assert files.run_edit_batch([dict(path="note", old="one", new="first", snapshot_id=version)]).ok
    assert files.run_read("note", snapshot_id=version, line_numbers=False).message == "one line"
    assert files.run_read("note", query="one").meta["count"] == 0
    assert not files.run_edit_batch([dict(path="note", old="line", new="item", snapshot_id=version)]).ok


def test_cache():
    from penhin_code.result import Result
    from penhin_code.tools.workspace import ToolResultCache

    cache = ToolResultCache()
    item = Result.success("ok", {"entries": [1]}, flags={"enabled": True})
    valid = True
    cache.set(("page",), item, lambda: valid)
    item.data["entries"].append(2)
    first = cache.get(("page",))
    assert first.data == {"entries": [1]} and first.meta["cached"]
    first.meta["flags"]["enabled"] = False
    first.data.clear()
    second = cache.get(("page",))
    assert second.data == {"entries": [1]} and second.meta["flags"]["enabled"]
    valid = False
    assert cache.get(("page",)) is None


def test_discovery(tmp_path, files, monkeypatch):
    from penhin_code.skills import SkillLoader

    path = tmp_path / "skills" / "demo" / "SKILL.md"
    path.parent.mkdir(parents=True)
    loader = SkillLoader(path.parents[1])
    opened = []
    original = Path.open

    def track(self, *args, **kwargs):
        if self == path:
            opened.append(self)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", track)
    for name in ("before", "after"):
        path.write_text(f"---\nname: {name}\ndescription: v\n---\ntext")
        opened.clear()
        assert loader.list_skills() == {name: "v"}
        assert len(opened) <= 1
        opened.clear()
        assert [x["name"] for x in loader.metadata()] == [name]
        assert len(opened) <= 1


def test_dirty(tmp_path, files):
    from penhin_code.tools.workspace import git_dirty_files_count, workspace_info

    assert git_dirty_files_count() is None
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / ".gitignore").write_text("*.bak\n")
    folder = tmp_path / "new folder"
    folder.mkdir()
    for name in ("a", "b", "skip.bak", "c d" if os.name == "nt" else "c\nd"):
        (folder / name).touch()
    assert git_dirty_files_count() == 4
    assert workspace_info()["dirty_files_count"] == 4


def test_choices():
    from penhin_code.interaction import Choice, InputRequest

    def request(options):
        return InputRequest.create("s", 1, "text", "hi", options)

    choices = [Choice("1", "One", "go", zh="一"), Choice("2", "Two")]
    values = [request(options) for options in (choices, tuple(choices), iter(choices))]
    choices.clear()
    for value in values:
        assert value.options == (("1", "One"), ("2", "Two"))
        assert value.id == "dcc54e5738dc888919476ac9"
        assert value.display_options("zh")[0] == ("go", "一") and value.resolve("go") == "1"
    for other in (Choice("1", "Other"), Choice("2", "Other", "go")):
        with pytest.raises(ValueError):
            request([Choice("1", "One", "go"), other])
    assert len(request([Choice("a", "A"), Choice("b", "B")]).options) == 2


def test_hints(tmp_path, files):
    from penhin_code.tools.workspace import workspace_info

    assert workspace_info()["test_command_hint"] == "-"
    (tmp_path / "pytest.ini").touch()
    for name in ("python", ".venv/bin/python", ".venv/Scripts/python.exe"):
        if name != "python":
            path = tmp_path / name
            path.parent.mkdir(parents=True)
            path.touch()
        assert workspace_info()["test_command_hint"] == name + " -m pytest -q"


def test_preview():
    from penhin_code.cli.tool_preview import tool_preview, MAX_TOOL_CARD_LINES, MAX_TOOL_CARD_CHARS

    lines = "\n".join(str(i) for i in range(MAX_TOOL_CARD_LINES))
    chars = "界" * MAX_TOOL_CARD_CHARS
    assert tool_preview(lines) == lines and tool_preview(chars) == chars
    for text in (lines + "\nnext", chars + "X"):
        value = tool_preview(text)
        assert value.endswith("…") and len(value.splitlines()) <= MAX_TOOL_CARD_LINES
        assert len(value) <= MAX_TOOL_CARD_CHARS
    assert "do-not-display" not in tool_preview({"api_key": "do-not-display"})


def test_summary(prefs):
    from penhin_code.cli.outputs import report_text

    commands = [{"command": "HIDDEN", "returncode": 0, **extra} for extra in (
        {}, {"state": "completed"}, {"state": "running"}, {"state": "failed"},
        {"test_pipeline": True}, {"cancelled": True}, {"timeout": True}, {"returncode": False},
    )]
    for lang, expected in (("en", "8 recorded, 2 exited with code 0"), ("zh", "共 8 条记录，2 条退出码为 0")):
        prefs.set_language(lang)
        text = report_text({"status": "complete", "commands": commands})
        assert expected in text and "HIDDEN" not in text and "1" in text


def test_reset(prefs, monkeypatch):
    saved = []
    write = prefs.save_config

    def observe(data):
        saved.append(data)
        write(data)

    monkeypatch.setattr(prefs, "save_config", observe)
    for levels in ({"unused": "high", "keep": "low"}, "legacy"):
        write({"active_provider": "unused", "provider_models": {"unused": "old", "keep": "new"},
               "provider_thinking_levels": levels, "custom": [2]})
        saved.clear()
        assert prefs.forget_model_selection("unused") is True
        data = prefs.load_config()
        assert data["provider_models"] == {"keep": "new"}
        assert data["provider_thinking_levels"] == ({"keep": "low"} if isinstance(levels, dict) else levels)
        assert data["active_provider"] == "unused" and data["custom"] == [2] and len(saved) == 1
        before = prefs.CONFIG_FILE.read_bytes()
        assert prefs.forget_model_selection("unused") is False
        assert prefs.CONFIG_FILE.read_bytes() == before and len(saved) == 1


def test_order(tmp_path, files, monkeypatch):
    # Early paths respond last. Sorting just the first completed futures loses matches.
    (tmp_path / "z").write_text("hit\n" * 8)
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "early").write_text("\nhit\n" + "\n" * 7 + "hit\n")
    original = Path.open

    def delayed(self, *args, **kwargs):
        if self.name == "early":
            time.sleep(0.15)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", delayed)
    lines = files.run_read(".", query="hit", limit=2).message.replace("\\", "/").splitlines()
    assert lines == ["a/early:2:hit", "a/early:10:hit"]
