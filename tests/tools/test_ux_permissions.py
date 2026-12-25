"""Regression cases from the real-agent UX probes, through actual host seams."""

import json
import os
import subprocess

import pytest

from penhin_code.tools.shell import approval_parts, run_bash
from penhin_code.tools.workspace import using_workspace
from tests.helpers import call, results, text


@pytest.mark.parametrize("command", [
    "ls; wc -l README.md; head -5 README.md",
    "rg -n '/api/orders' . | head -20",
    "cat orders.csv; echo ---; git diff --stat",
    "git status",
    "git diff --stat",
    "git status && git diff --stat",
    "git branch --show-current",
    "git diff && git log --oneline -n 5",
    "find . -maxdepth 2 -type f",
    "find . -type f -not -path '*/.git/*' | head -50",
    "ls -la && find . -path ./.git -prune -o -type f -print",
])
def test_routine_compound_checks_do_not_require_review(command):
    assert approval_parts(command) == ()


@pytest.mark.parametrize("query", [
    "find src -iname '*.py' -type f", "rg -n -g '*.py' text src", "git log -n 5 --oneline",
    "od -An -tx1 README.md", "od -c data.txt", "python --version", "node --version",
    "git log -n5 -p", "git ls-files -- src", "stat src", "du -sh src", "diff -u a b",
    "grep -in pattern README.md", "sed -n '2,6p' README.md", "cat README.md 2>&1",
    "sort -r < README.md", "git diff --stat > /dev/null",
])
def test_read_only_composition_depends_on_every_operation(query):
    pipeline = f"{query} | sort | uniq -c | head -n 10"
    assert approval_parts(pipeline) == ()
    assert approval_parts(f"pwd && {pipeline} || echo empty") == ()
    for command in (f"{pipeline} > out", f"{pipeline} | unknown", f"touch file && {pipeline}"):
        assert approval_parts(command) != ()


@pytest.mark.parametrize("command", [
    "cat a | sort -o out.txt", "sort --output=out.txt", "uniq in out",
    "git diff | ./inspect", "echo foo | custom --read-only", "stat a > log",
    "find . -type f | sort | head -n 2 > result", "cat x >&result",
    "cat x 2>&1 && python -c \"print(1)\"", "cat < file > out", "head -1 <(touch x)",
    "sed -n '1,3p;w out' f", "sed -n '1e touch out' f", "sed -n -f script f",
    "git log -n 5 --output note.txt", "git show --ext-diff", "git log --exec-path=x",
    "ls | sort --compress-program=hello", "cat a | uniq -c input output",
    "git diff --pretty --output=note.txt", "git diff --color --output=note.txt",
    "rg -n word#fragment . --pre command", "git status && git diff --unknown",
    "git diff *", "git show HEAD:.env", "git diff --{stat,output=note.txt}",
    "cd src && cat local-link", "git status " + "x" * 1000,
    ".venv/bin/python -m pytest -q && git diff --stat",
    "cat orders.csv; echo ---; python3 report.py", "unknown --version", "node --version script.js",
    "sed -i 's/a/b/' note.txt", "sed -n '1w out.txt' note.txt",
    "find . -delete", "find . -exec touch surprise ';'",
    "rg --pre './run' word .", "git diff --output=out.txt",
    "git diff --ext-diff", "git status; touch surprise",
    "git branch new-branch", "git branch -D old",
    "git branch --set-upstream-to=origin/main", "git branch --show-current --force",
    "ls > out.txt", "cat $(touch surprise)", "ls $UNTRUSTED",
    "cat ~root/.bashrc", "printf -v result hi",
    "find . -maxdepth 2 -delete", "find . -type f -exec rm note.txt +",
    "find . -maxdepth 2 -fprint out.txt", "find . -maxdepth 2 -fprintf out.txt %p",
    "find . -L -maxdepth 2 -type f", "find . -maxdepth 2 -type f -fls out.txt",
    "git log -n 5 --output=out.txt", "git diff && git log --oneline -n 5 --output=out.txt",
    "find . -type f -not -path '*/.git/*' -delete",
    "find . -type f -not -path '*/.git/*' -exec rm note.txt +",
    "find . -type f -not -path '*/.git/*' -fprint out.txt",
    "find . -type f -not -path '*/.git/*' | head -50; touch surprise.txt",
])
def test_mutating_flags_and_uncertain_shell_are_not_statically_allowed(command):
    assert approval_parts(command) != ()


def test_session_bash_grant_ignores_preview_lines_but_keeps_timeout(make_runner):
    command = "touch preview-lines"
    runner, _ = make_runner(
        call("bash", {"command": command}, "first"),
        call("bash", {"command": command, "tail_lines": 1}, "preview"),
        call("bash", {"command": command, "timeout_seconds": 30}, "longer"),
        text(), mode="default",
    )

    assert runner.run("run").status == "waiting"
    assert runner.resume(runner.input_request.id, "2").status == "waiting"
    assert runner.core.inspect().waiting.payload["arguments"]["timeout_seconds"] == 30
    assert runner.resume(runner.input_request.id, "1").status == "complete"
    assert [result["error"] for result in results(runner)] == [None, None, None]


def test_git_query_cannot_authorize_output_or_a_different_target(make_runner, tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    first = "git diff --output=one.txt"
    second = "git diff --output=two.txt"
    runner, _ = make_runner(
        call("bash", {"command": "git diff --stat"}, "query"),
        call("bash", {"command": first}, "write"),
        call("bash", {"command": second}, "other"),
        text(),
    )

    assert runner.run("inspect").status == "waiting"
    assert runner.core.inspect().waiting.payload["arguments"]["command"] == first
    assert set(dict(runner.input_request.options)) == {"1", "2", "4"}
    with pytest.raises(ValueError):
        runner.resume(runner.input_request.id, "3")
    assert runner.resume(runner.input_request.id, "2").status == "waiting"
    assert runner.core.inspect().waiting.payload["arguments"]["command"] == second
    assert runner.resume(runner.input_request.id, "4").status == "complete"
    assert (tmp_path / "one.txt").is_file()
    assert not (tmp_path / "two.txt").exists()


def test_report_counts_permission_prompts_once_through_restart_and_reply(make_runner):
    command = "echo approved | tee result.txt"
    session, _ = make_runner(
        call("bash", {"command": "git status --short"}, "routine"),
        call("bash", {"command": "cat .env"}, "blocked"),
        call("bash", {"command": command}, "requested"), text("ASK_USER"),
        mode="auto-review",
    )
    assert session.run("check").status == "waiting"
    first = session.snapshot()
    assert first["waiting"]["payload"]["reason"] == "bash.ask"
    assert first["report"]["approval_reasons"] == {"bash.ask": 1}
    session.close()

    resumed, _ = make_runner(
        call("bash", {"command": command}, "granted"),
        call("edit", {"creates": [{"path": ".gitmodules", "content": "new"}]}, "write"),
        text("ASK_USER"), text(), mode="auto-review", session_id=session.core.id,
    )
    assert resumed.run().status == "waiting"
    assert resumed.resume(first["request"]["id"], "2").status == "waiting"
    assert resumed.snapshot()["waiting"]["payload"]["reason"] == "edit.ask"
    assert resumed.resume(resumed.input_request.id, "4").status == "complete"
    assert resumed.snapshot()["report"]["approval_reasons"] == {
        "bash.ask": 1, "edit.ask": 1,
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
            "creates": [{"path": "docs/.gitconfig", "content": "new file\n"}],
        }, "edit-1")

    runner, _ = make_runner(call("read", {"path": "note.txt"}), change, text("ASK_USER"), text(), mode="auto-review")
    assert runner.run("update").status == "waiting"
    assert "2 file(s)" in runner.input_request.message
    assert "--- /dev/null" in runner.input_request.message
    assert runner.resume(runner.input_request.id, "1").status == "complete"
    assert (tmp_path / "note.txt").read_text() == "after"
    assert (tmp_path / "docs/.gitconfig").read_text() == "new file\n"


def test_create_rechecks_nonexistence_after_approval(tmp_path, make_runner):
    runner, _ = make_runner(call("edit", {"creates": [{"path": ".gitmodules", "content": "agent"}]}), text("ASK_USER"), text(), mode="auto-review")
    assert runner.run("create").status == "waiting"
    (tmp_path / ".gitmodules").write_text("user")
    assert runner.resume(runner.input_request.id, "1").status == "complete"
    assert results(runner)[0]["value"]["meta"]["code"] == "invalid_edit"
    assert (tmp_path / ".gitmodules").read_text() == "user"


def test_existing_empty_file_can_be_filled_using_its_snapshot(tmp_path, make_runner):
    (tmp_path / ".bashrc").touch()

    def fill(request):
        snapshot = json.loads(request.messages[-1]["content"][0]["content"])["value"]["data"]["snapshot_id"]
        return call("edit", {"path": ".bashrc", "snapshot_id": snapshot, "old": "", "new": "value = 1\n"}, "edit-empty")

    runner, _ = make_runner(call("read", {"path": ".bashrc"}), fill, text("ASK_USER"), text(), mode="auto-review")
    assert runner.run("fill empty file").status == "waiting"
    assert "+value = 1" in runner.input_request.message
    assert runner.resume(runner.input_request.id, "1").status == "complete"
    assert (tmp_path / ".bashrc").read_text() == "value = 1\n"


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


@pytest.mark.parametrize("command", [
    "git status",
    "git diff --stat",
    "git status && git diff --stat",
    "git branch --show-current",
    "git diff && git log --oneline -n 5",
    "find . -maxdepth 2 -type f",
    "find . -type f -not -path '*/.git/*' | head -50",
    "ls -la && find . -path ./.git -prune -o -type f -print",
])
def test_default_mode_runs_readonly_checks_without_approval(command, make_runner, tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    if "git log" in command:
        (tmp_path / "note.txt").write_text("before\n")
        subprocess.run(["git", "add", "note.txt"], cwd=tmp_path, check=True)
        subprocess.run(
            ["git", "-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "-q", "-m", "init"],
            cwd=tmp_path, check=True,
        )
    runner, _ = make_runner(call("bash", {"command": command}, "check"), text(), mode="default")

    assert runner.run("inspect").status == "complete"
    assert results(runner)[0]["error"] is None


@pytest.mark.parametrize("command", [
    "git diff --output=out.txt",
    "rg --pre ./run word .",
    "git branch new-branch",
    "touch surprise.txt",
    ".venv/bin/python -m pytest -q",
    "find . -maxdepth 2 -fprint out.txt",
    "find . -type f -not -path '*/.git/*' | head -50; touch surprise.txt",
    "git log -n 5 --output=out.txt",
])
def test_default_mode_asks_before_unproven_commands(command, make_runner):
    runner, _ = make_runner(call("bash", {"command": command}, "check"), text(), mode="default")

    assert runner.run("inspect").status == "waiting"
    assert runner.core.inspect().waiting.payload["arguments"]["command"] == command
    assert set(dict(runner.input_request.options)) == {"1", "2", "4"}
    assert runner.resume(runner.input_request.id, "4").status == "complete"


def test_non_posix_shell_conservatively_asks(monkeypatch, make_runner):
    import penhin_code.tools.shell as shell_module

    monkeypatch.setattr(shell_module, "SHELL_PATH", "C:/Windows/System32/cmd.exe")
    monkeypatch.setattr(shell_module, "SHELL_NAME", "cmd")
    assert approval_parts("git status") is None

    runner, _ = make_runner(call("bash", {"command": "git status"}, "check"), text(), mode="default")
    assert runner.run("inspect").status == "waiting"
    assert runner.resume(runner.input_request.id, "4").status == "complete"


@pytest.mark.parametrize("condition", ["[ -f data ]", "test -d src", "grep -q pattern docs.md"])
def test_conditional_checks_every_branch_and_never_reuses_partial_grants(condition):
    command = f"if {condition}; then head -n 1 data | wc -c; else echo missing; fi"
    assert approval_parts(command, allow_edits=True) == ()
    for other in ("run-program", "echo ok > .gitconfig", "printf %n target", "ls $(unknown)"):
        assert approval_parts(command.replace("echo missing", other), allow_edits=True) is None


def test_quoted_formatting_and_operators_remain_data():
    assert approval_parts(r"printf '%s\n' title && nl -ba data", allow_edits=True) == ()
    for command in [
        r"printf '\n' && cat data > .bashrc", "printf '%n' var", "printf -v name x",
        "if [ -f notes ]; then ./unknown; fi", "'if' echo yes; then cat file; fi",
        "if [ -f notes ]; then echo yes", r"git diff --out\put=log",
    ]:
        assert approval_parts(command, allow_edits=True) != ()
