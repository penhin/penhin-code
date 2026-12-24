"""Independent acceptance tests. Run outside the submitted workspace at grading time."""

import json

import pytest


def test_skill(tmp_path):
    from penhin_code.skills import SkillLoader
    from penhin_code.tools.workspace import Workspace, using_workspace

    path = tmp_path / "skills" / "folder" / "SKILL.md"
    path.parent.mkdir(parents=True)
    loader = SkillLoader(path.parents[1])
    with using_workspace(Workspace(tmp_path)):
        for encoding in ("utf-8-sig", "utf-8"):
            path.write_bytes("---\r\nname: demo\r\ndescription: 说明\r\n---\r\n正文".encode(encoding))
            assert loader.list_skills() == {"demo": "说明"}
            assert loader.metadata() == [{"name": "demo", "description": "说明", "location": str(path.resolve())}]
            assert loader.get_content("demo").message == '<skill name="demo">\n正文\n</skill>'
        for body in ("无头部\ufeff正文", "\ufeff正文"):
            path.write_bytes(body.encode("utf-8-sig"))
            assert loader.get_content("folder").message == f'<skill name="folder">\n{body}\n</skill>'


def test_bounds():
    from penhin_code.tools.outputs import bound_text

    for keep in ("head", "tail"):
        for field in ("max_bytes", "max_lines"):
            value = bound_text("汉\n字", keep=keep, **{field: 0})
            assert value.text == "" and value.truncated
            assert (value.original_bytes, value.original_lines) == (7, 2)
            assert not bound_text("", keep=keep, **{field: 0}).truncated
            with pytest.raises(ValueError):
                bound_text("", keep=keep, **{field: -1})
    assert bound_text("甲\n乙", max_bytes=3, keep="tail").text == "乙"
    assert bound_text("甲\n乙", max_lines=1).text == "甲"


def test_tuple():
    from penhin_code.result import MAX_RESULT_CHARS, Result

    text = "字" * MAX_RESULT_CHARS
    source = ({"x": [(text + "ab", text, 8, None)]},)
    result = Result.failure("bad", code="bad_input", data=source, note=(text + "x",))
    value = json.loads(result.to_json())
    native = result.to_tool_result()
    assert value["data"] == [{"x": [[text + "\n... truncated 2 chars", text, 8, None]]}]
    assert value["meta"]["note"] == [text + "\n... truncated 1 chars"]
    assert native.value == value and native.error == "bad_input"
    assert result.data is source and source[0]["x"][0][0] == text + "ab"


def test_blank(tmp_path):
    from penhin_code.tools.files import run_read
    from penhin_code.tools.workspace import Workspace, using_workspace

    path = tmp_path / "notes"
    path.write_bytes(b"\r\nfirst\r\n\r\n\r\n")
    with using_workspace(Workspace(tmp_path)):
        first = run_read("notes", line_numbers=False, limit=1)
        assert first.message == "" and first.data["next_offset"] == 2
        assert first.data["covered_range"] == {"start": 1, "end": 1}
        path.write_text("replaced")
        args = dict(line_numbers=False, snapshot_id=first.data["snapshot_id"])
        mid = run_read("notes", offset=2, limit=2, **args)
        assert mid.message == "first\n" and mid.data["next_offset"] == 4
        last = run_read("notes", offset=4, limit=1, **args)
        assert last.message == "" and last.data["complete"] and last.data["next_offset"] is None
        assert last.data["covered_range"] == {"start": 4, "end": 4}
        path.write_text("word\n" + "界" * 20000 + "\nend")
        page = run_read("notes", line_numbers=False)
        assert page.message == "word" and page.data["next_offset"] == 2


def test_locale(tmp_path, monkeypatch):
    from penhin_code import config
    from penhin_code.cli import ui
    from penhin_code.cli.commands import CommandRouter

    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    config.save_config({"language": "ZH_cn", "keep": 42})
    assert config.get_language() == "zh"
    router = CommandRouter()
    errors = []
    monkeypatch.setattr(ui, "print_error", errors.append)
    monkeypatch.setattr(ui, "print_info", lambda *_: None)
    for alias, canonical in (("eN-us", "en"), ("zh-CN", "zh"), ("EN_US", "en"), ("ZH", "zh")):
        router.dispatch("/language " + alias)
        assert not errors and config.load_config()["language"] == canonical
        config.set_language(alias)
        assert config.load_config()["language"] == canonical and config.load_config()["keep"] == 42
    before = config.CONFIG_FILE.read_bytes()
    router.dispatch("/language zh-TW")
    assert errors
    with pytest.raises(ValueError):
        config.set_language("en-gb")
    assert config.CONFIG_FILE.read_bytes() == before
