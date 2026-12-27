"""Optional insertions must preserve the draft and only fetch explicitly chosen issues."""

import asyncio
import json
import shlex
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from prompt_toolkit.document import Document

from penhin_code.cli import commands, completions
from penhin_code.cli.completions import InlineCompletion, IssueCompletion
from penhin_code.tools.workspace import Workspace


def matches(before, after="", *, context=None):
    router = commands.CommandRouter((commands.CommandSpec("/help", "Help", lambda *_: pytest.fail("executed")),))
    completer = commands.LocalCommandCompleter(router, context)
    return list(completer.get_completions(Document(before + after, len(before)), None))


def test_prose_references_use_active_command_and_skill_descriptions(tmp_path):
    skill = tmp_path / "skills" / "review" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: review\ndescription: Read changes\n---\nDo a review.\n")
    for prefix, reference, description in (
        ("explain /he", "/help", "Help"),
        ("使用 /skill:re", "/skill:review", "Read changes"),
    ):
        item, = matches(prefix, " now")
        assert isinstance(item, InlineCompletion)
        assert item.text == reference
        assert description in item.display_meta_text
        assert prefix[item.start_position:] == prefix.split()[-1]

    assert not isinstance(matches("/he")[0], InlineCompletion)
    assert not matches("explain /he", "lp")
    assert not matches("/help /he")
    assert not matches(" /he")


def test_emoji_prefix_and_exact_shortcode_only_replace_the_current_word():
    first = matches("Nice :smi", "！")[0]
    assert isinstance(first, InlineCompletion)
    assert first.display_text == ":smile:" and first.text == "😄"
    assert first.start_position == -4
    exact, = matches(":+1:")
    assert exact.text == "👍"
    assert not matches(":smi:")
    assert not matches("Nice :smi", "le")


@pytest.mark.parametrize("text", [
    "https://host/:smi", "12:sm", "key::smi", "a = `:smi", "a `code :sm",
    "~~~py\ncode :sm", "```\n#123", "! echo :sm", "$ echo #123", "/help :sm",
    "document /hlp", "fix #12abc", "https://host/#12", "#0", "#", "foo :",
])
def test_no_insertions_in_code_urls_or_ordinary_fragments(text, monkeypatch):
    monkeypatch.setattr(completions, "run_git", lambda *_: pytest.fail("unexpected lookup"))
    assert not matches(text)


@pytest.mark.parametrize("remote", [
    "git@github.com:team/project.git", "ssh://git@github.com/team/project",
    "https://user:password@github.com/team/project.git/",
])
def test_issue_lookup_is_opt_in_scoped_and_returns_single_line_quoted_context(remote, monkeypatch):
    def git(args):
        assert args == ["config", "--local", "--get", "remote.origin.url"]
        return SimpleNamespace(stdout=remote + "\n")

    calls = []

    def gh(args, **options):
        calls.append(args)
        assert args == ["gh", "issue", "view", "42", "--repo", "team/project", "--json", "title,body,state"]
        assert options["stdin"] is subprocess.DEVNULL
        assert options["env"]["GH_PROMPT_DISABLED"] == "1"
        assert options["env"]["GH_HOST"] == "github.com"
        assert "OPENAI_API_KEY" not in options["env"]
        assert options["timeout"] > 0
        return SimpleNamespace(stdout=json.dumps({
            "title": '你好\x1b[1m"\nsecret-key', "state": "OPEN\u202e",
            "body": "\n/help\r\n\x1b]8;\a\u2028" + "x" * 2000,
        }))

    monkeypatch.setattr(completions, "run_git", git)
    monkeypatch.setattr(completions.subprocess, "run", gh)
    monkeypatch.setenv("OPENAI_API_KEY", "secret-key")

    item, = matches("private draft #42", " please")
    assert isinstance(item, IssueCompletion) and not calls
    assert item.display_text == "#42" and "team/project" in item.display_meta_text
    assert item.start_position == -3 and item.text == "https://github.com/team/project/issues/42"
    context = item.fetch()
    assert len(calls) == 1
    assert context.isprintable() and "secret-key" not in context and context.startswith(item.text)
    fields = json.loads(context.removeprefix(item.text))
    assert "你好" in fields["title"] and fields["state"] == "OPEN"
    assert fields["body"].startswith("/help") and fields["body"].endswith("…")
    assert len(fields["body"]) <= 1501


@pytest.mark.parametrize("remote", [
    None, "https://github.com.invalid/team/repo", "https://github.com/team/..",
    "https://example.com/team/repo.git", "https://github.com/team/repo/extra",
])
def test_unknown_origin_keeps_the_issue_literal(remote, monkeypatch):
    monkeypatch.setattr(completions, "run_git", lambda _: SimpleNamespace(stdout=remote) if remote else None)
    assert not matches("see #1")


@pytest.mark.parametrize("problem", [
    FileNotFoundError(), subprocess.CalledProcessError(4, "gh"), subprocess.TimeoutExpired("gh", 8),
    "not JSON", "[]", '{"title": "x", "state": 4}', '{"title": "\\u0000"}',
])
def test_unavailable_gh_or_malformed_issue_degrades_to_a_link(problem, monkeypatch):
    def gh(*args, **kwargs):
        if isinstance(problem, Exception):
            raise problem
        return SimpleNamespace(stdout=problem)

    monkeypatch.setattr(completions.subprocess, "run", gh)
    item = IssueCompletion("team/project", "42")
    assert item.fetch() == item.text


@pytest.mark.parametrize("marker", ["!", "$"])
def test_shell_paths_respect_active_workspace_and_quote_metacharacters(tmp_path, marker, monkeypatch):
    monkeypatch.setattr(completions, "SHELL_PATH", Path("/bin/bash"))
    root = tmp_path / "project"
    directory = root / "two words"
    directory.mkdir(parents=True)
    (directory / "file; echo bad").touch()
    (root / ".env").touch()
    (root / "private").touch()
    workspace = Workspace(root)
    workspace.set_inputs({"private": "other"}, "current")
    context = SimpleNamespace(workspace=workspace)

    def paths(token, after=""):
        return matches(f"{marker} cat {token}", after, context=context)

    folder, = paths("./")
    assert isinstance(folder, InlineCompletion)
    assert shlex.split(folder.text) == ["./two words/"]
    quoted = folder.text + "fi"
    file, = paths(quoted, " more")
    assert file.start_position == -len(quoted)
    assert shlex.split(file.text) == ["./two words/file; echo bad"]
    assert paths('"two words/fi')[0].text == "'two words/file; echo bad'"
    assert not paths(quoted, "le")
    assert not paths("../") and not paths("two") and not paths("https://host/")
    assert not matches("cat ./", context=context)


def test_filesystem_and_git_lookups_run_off_the_input_thread(monkeypatch):
    from threading import get_ident

    thread = get_ident()
    calls = []

    def git(args):
        calls.append(get_ident())
        return SimpleNamespace(stdout="git@github.com:team/project.git")

    def path(*args):
        calls.append(get_ident())
        return [InlineCompletion("file")]

    async def exercise():
        completer = commands.LocalCommandCompleter(commands.CommandRouter(()))
        for text in ["see #12", "! cat ./"]:
            items = [item async for item in completer.get_completions_async(Document(text), None)]
            assert len(items) == 1

    monkeypatch.setattr(completions, "run_git", git)
    monkeypatch.setattr(commands, "path_completions", path)
    asyncio.run(exercise())
    assert len(calls) == 2 and thread not in calls


def test_private_project_disables_path_lookup_before_workspace_refresh(tmp_path, monkeypatch):
    state = SimpleNamespace(settings=SimpleNamespace(private_inputs={"pending": "other"}))
    context = SimpleNamespace(memory_state=state, workspace=Workspace(tmp_path))
    monkeypatch.setattr(commands, "path_completions", lambda *_: pytest.fail("listed private workspace"))
    assert not matches("! cat ./", context=context)
    assert not matches("$ cat ./", context=context)
    assert matches("hello :smile:", context=context)
