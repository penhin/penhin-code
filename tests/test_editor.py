"""Compare real terminal results with the transport-safe editor contract."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from penhin_code import editor
from penhin_code.agent.history import session_store
from penhin_code.cli import commands, completions
from penhin_code.coordinator.project import ProjectState
from penhin_code.tools.workspace import Workspace
from prompt_toolkit.document import Document


def terminal_hints(workspace, before, after="", names=()):
    specs = tuple(commands.CommandSpec(key, key, lambda *_: pytest.fail("executed")) for key in names)
    router = commands.CommandRouter(specs)
    context = SimpleNamespace(workspace=workspace)
    completer = commands.LocalCommandCompleter(router, context)
    return list(completer.get_completions(Document(before + after, len(before)), None))


def create_skill(root, name="review"):
    skill = root / "skills" / name / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text(f"---\nname: {name}\ndescription: Read changes\n---\nprivate instructions\n", encoding="utf-8")


def test_editor_commands_and_skills_match_the_terminal_in_the_selected_workspace(tmp_path):
    root = tmp_path / "selected"
    create_skill(root)
    create_skill(tmp_path, "other")
    workspace = Workspace(root)
    names = ["/h-e-l-p", "/help", "/helper", "/plan"]
    for text in ("/HLP", "/help", "/skrv", "🙋 /skill:re", "explain /he", "code `/he", "/unknown", "see /hlp"):
        rows = editor.editor_hints(workspace, text, commands=names)
        items = terminal_hints(workspace, text, names=names)
        assert [row["text"] for row in rows] == [item.text for item in items]
        assert [row["replace"] for row in rows] == [text[item.start_position:] for item in items]
    assert editor.editor_hints(workspace, "🙋 /skill:re", "。", commands=names) == [{
        "kind": "skill", "replace": "/skill:re", "text": "/skill:review",
        "label": "/skill:review", "detail": "Read changes",
    }]
    assert not (root / ".penhin").exists()


def test_issue_suggestions_match_the_terminal_without_network_or_git_credentials(tmp_path, monkeypatch):
    def origin(args):
        assert args == ["config", "--local", "--get", "remote.origin.url"]
        return SimpleNamespace(stdout="https://user:secret@github.com/org/repo.git")

    monkeypatch.setattr(editor, "run_git", origin)
    monkeypatch.setattr(completions, "run_git", origin)
    monkeypatch.setattr(editor.subprocess, "run", lambda *_a, **_k: pytest.fail("remote lookup"))
    workspace = Workspace(tmp_path)
    item, = terminal_hints(workspace, "see #123")
    assert editor.editor_hints(workspace, "… #123") == [{
        "kind": "issue", "replace": "#123", "text": item.text, "label": "#123", "detail": "org/repo",
    }]
    assert item.text == "https://github.com/org/repo/issues/123"


def test_issue_resolution_requires_the_selected_origin_and_an_unrestricted_workspace(tmp_path, monkeypatch):
    workspace = Workspace(tmp_path)
    calls = []
    monkeypatch.setattr(editor, "run_git", lambda args: SimpleNamespace(stdout="git@github.com:org/repo.git"))
    monkeypatch.setattr(editor, "fetch_issue", lambda repo, number: calls.append((repo, number)) or "issue details")
    for repository, token in (("org/other", "#12"), ("org/repo", "#12 --help"), ("org/repo", "#0")):
        with pytest.raises(ValueError):
            editor.resolve_issue(workspace, repository, token)
    assert not calls
    assert editor.resolve_issue(workspace, "org/repo", "#12") == "issue details"
    state = ProjectState.open_local(tmp_path, session_store(tmp_path).directory)
    with state.edit() as settings:
        settings.private_inputs = {"notes": "owner"}
    with pytest.raises(ValueError):
        editor.resolve_issue(workspace, "org/repo", "#12")
    assert calls == [("org/repo", "12")]


@pytest.mark.parametrize("shell", ["bash", "pwsh.exe", "cmd.exe"])
def test_editor_paths_use_the_same_shell_quoting_and_scope_as_the_terminal(tmp_path, shell, monkeypatch):
    monkeypatch.setattr(editor, "SHELL_PATH", Path(shell))
    monkeypatch.setattr(completions, "SHELL_PATH", Path(shell))
    workspace = Workspace(tmp_path)
    directory = tmp_path / "two words"
    directory.mkdir()
    (directory / "file & more.txt").touch()
    (directory / ".env").touch()
    (tmp_path / ".env.local").touch()
    for command in ('! cat "./two words/fi', "$ cat ./", "$ cat ../", "! echo ./two", "! cat ./.env"):
        items = terminal_hints(workspace, command)
        rows = editor.editor_hints(workspace, command)
        assert [row["text"] for row in rows] == [item.text for item in items]
        assert [row["replace"] for row in rows] == [command[item.start_position:] for item in items]
    assert len(editor.editor_hints(workspace, '! "./two words/fi')) == 1


def test_fresh_editor_cannot_disclose_reserved_files_before_workspace_refresh(tmp_path, monkeypatch):
    root = tmp_path / "project"
    create_skill(root)
    state = ProjectState.open_local(root, session_store(root).directory)
    with state.edit() as settings:
        settings.private_inputs = {"reserved.txt": "owner"}
    workspace = Workspace(root)
    monkeypatch.setattr(editor, "run_git", lambda *_: pytest.fail("inspected private workspace"))
    monkeypatch.setattr(editor, "path_hints", lambda *_: pytest.fail("listed private directory"))
    monkeypatch.setattr(editor.load_skill, "list_skills", lambda: pytest.fail("disclosed skill"))
    for prefix in ("! cat ./", "$ cat ./", "/skill:re", "#12"):
        assert editor.editor_hints(workspace, prefix) == []
    assert editor.editor_hints(workspace, "/hlp", commands=["/help"])[0]["text"] == "/help"


def test_local_editor_rejects_redirected_state_and_outside_files(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "visible").touch()
    external = tmp_path / "external"
    external.mkdir()
    try:
        (root / "outside").symlink_to(external, target_is_directory=True)
    except OSError:
        pytest.skip("directory symlinks unavailable")
    workspace = Workspace(root)
    assert [row["label"] for row in editor.editor_hints(workspace, "! cat ./")] == ["visible"]
    (root / ".penhin").symlink_to(external, target_is_directory=True)
    assert not editor.editor_hints(workspace, "! cat ./")
    assert not list(external.iterdir())


def test_desktop_hints_are_bounded_and_skip_partial_tokens(tmp_path):
    workspace = Workspace(tmp_path)
    names = [f"/help{n}" for n in range(30)]
    assert len(editor.editor_hints(workspace, "/hlp", commands=names)) == 20
    assert not editor.editor_hints(workspace, "explain /he", "l", commands=names)
    assert not editor.editor_hints(workspace, "x" * 2048 + " /he", commands=names)
    assert not editor.editor_hints(workspace, "/hlp", commands=names * 4)


def test_spelling_uses_the_same_prose_ranges_as_the_terminal_without_model_or_git_calls(monkeypatch):
    from penhin_code.cli import spelling

    pytest.importorskip("spellchecker")
    assert spelling.dictionary is editor.dictionary and spelling.misspellings is editor.misspellings
    monkeypatch.setattr(editor, "run_git", lambda *_: pytest.fail("git lookup"))
    monkeypatch.setattr("penhin.ModelClient.connect", lambda *_a, **_k: pytest.fail("model call"))
    draft = "🙂 Check Speling and speling /tmp/speling `speling` --speling fooBar"
    result = editor.check_spelling(draft)
    assert result["available"]
    assert [item["correction"] for item in result["mistakes"]] == ["Spelling", "spelling"]
    assert [(m["start"], m["end"]) for m in result["mistakes"]] == list(
        spelling.misspellings(draft, spelling.dictionary())
    )
    for row in result["mistakes"]:
        assert draft[row["start"]:row["end"]] == row["word"]
    assert len(editor.check_spelling("speling " * 100)["mistakes"]) == 12
    for command in ("/help speling", "! echo speling", "$ cat speling"):
        assert not editor.check_spelling(command)["mistakes"]


def test_optional_spelling_reports_an_unavailable_dictionary_and_bounds_checks(monkeypatch):
    def unavailable():
        raise ImportError("optional dependency unavailable")

    monkeypatch.setattr(editor, "dictionary", unavailable)
    assert editor.check_spelling("speling") == {"available": False, "mistakes": []}
    with pytest.raises(ValueError):
        editor.check_spelling("a" * 16_385)
