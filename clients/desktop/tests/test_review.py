"""Exercise the embedded review adapter against temporary, offline Git worktrees."""

from hashlib import sha256
import os
from pathlib import Path
import runpy
import subprocess

import pytest


adapter = runpy.run_path(str(Path(__file__).resolve().parents[1] / "review.py"))
review_list = adapter["review_list"]
review_file = adapter["review_file"]
task_preview = adapter["task_preview"]


def git(root, *args, data=None):
    return subprocess.run(["git", *args], cwd=root, input=data, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    for key in tuple(os.environ):
        if key.upper().startswith("GIT_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    root = tmp_path / "review"
    root.mkdir()
    git(root, "init", "-q", "-b", "demo")
    git(root, "config", "user.name", "Review")
    git(root, "config", "user.email", "review@example.invalid")
    git(root, "config", "core.autocrlf", "false")
    return root


def baseline(root):
    git(root, "add", ".")
    tree = git(root, "write-tree")
    git(root, "update-ref", "HEAD", git(root, "commit-tree", tree, "-m", "fixture"))


def digest(text):
    return sha256(text.encode()).hexdigest()


def test_current_and_task_versions_are_independent_in_subdirectory(repo):
    root = repo / "sub project"
    root.mkdir()
    path = "名字 [1].txt"
    file = root / path
    file.write_bytes(b"first\n")
    baseline(repo)
    assert review_list(root) == dict(state="ok", branch="demo", files=[], hidden=0, truncated=False)
    (repo / "outside").write_text("other workspace")
    file.write_bytes(b"second\n")
    git(root, "add", ".")
    file.write_bytes(b"third\n")
    assert review_list(root)["files"] == [dict(path=path, index="M", worktree="M")]
    expected = dict(state="ok", patch="@@ -1 +1 @@\n-first\n+second\n", added=1, removed=1)
    assert review_file(root, path, "staged") == dict(expected, status="M")
    assert review_file(root, path, "unstaged")["patch"].endswith("-second\n+third\n")
    assert task_preview(root, path, digest("first\n"), digest("second\n")) == expected
    assert task_preview(root, path, digest("first\n"), digest("third\n"))["patch"].endswith("-first\n+third\n")
    assert task_preview(root, path, digest("first\n"), digest("missing")) == {"state": "unavailable"}
    assert review_file(root, "outside", "unstaged") == {"state": "stale"}


def test_untracked_staged_and_deleted(repo):
    nested = repo / "nested"
    nested.mkdir()
    (nested / "-option").write_bytes(b"one\ntwo")
    path = "nested/-option"
    assert review_list(repo)["files"] == [dict(path=path, index="?", worktree="?")]
    assert review_file(repo, path, "staged") == {"state": "stale"}
    preview = review_file(repo, path, "unstaged")
    assert preview == dict(state="ok", status="?", added=2, removed=0,
                           patch="@@ -0,0 +1,2 @@\n+one\n+two\n\\ No newline at end of file\n")
    git(repo, "add", ".")
    assert review_file(repo, path, "staged") == dict(preview, status="A")
    assert review_file(repo, path, "unstaged") == {"state": "stale"}
    baseline(repo)
    (repo / path).unlink()
    deletion = review_file(repo, path, "unstaged")
    assert deletion["removed"] == 2
    assert dict(task_preview(repo, path, digest("one\ntwo"), None), status="D") == deletion
    git(repo, "add", "-u")
    (repo / path).write_text("again")
    assert review_list(repo)["files"] == [dict(path=path, index="D", worktree="?")]
    assert review_file(repo, path, "staged") == deletion
    assert review_file(repo, path, "unstaged")["patch"].startswith("@@ -0,0 +1 @@\n+again")


def test_non_git_task_and_missing_file(tmp_path):
    assert review_list(tmp_path)["state"] == "not_git"
    path = tmp_path / "new"
    path.write_bytes(b"text\n")
    assert task_preview(tmp_path, "new", None, digest("text\n"))["added"] == 1
    path.unlink()
    assert task_preview(tmp_path, "new", None, digest("text\n")) == {"state": "unavailable"}


def test_conflicts_and_broken_index_are_not_empty_results(repo):
    entries = []
    for stage, text in enumerate(("base", "ours", "theirs"), start=1):
        oid = git(repo, "hash-object", "-w", "--stdin", data=text)
        entries.append(f"100644 {oid} {stage}\tmerge file\n")
    git(repo, "update-index", "--index-info", data="".join(entries))
    assert review_list(repo)["files"] == [dict(path="merge file", index="U", worktree="U")]
    assert review_file(repo, "merge file", "unstaged") == {"state": "conflict"}
    (repo / ".git/index").write_bytes(b"invalid")
    assert review_list(repo)["state"] == "error"
    assert review_file(repo, "merge file", "staged") == {"state": "error"}


def test_ordinary_context_does_not_include_unrelated_content(repo):
    original = b"hidden\n1\n2\n3\nold\n4\n5\n6\nhidden\n"
    file = repo / "sample"
    file.write_bytes(original)
    baseline(repo)
    file.write_bytes(original.replace(b"old", b"new").replace(b"\n", b"\r\n"))
    result = review_file(repo, "sample", "unstaged")
    assert result["patch"] == "@@ -2,7 +2,7 @@\n 1\n 2\n 3\n-old\n+new\n 4\n 5\n 6\n"
    file.write_bytes(original)
    assert review_file(repo, "sample", "unstaged") == {"state": "stale"}


def test_private_and_outside_paths_are_not_visible(repo, monkeypatch):
    monkeypatch.setenv("API_KEY", "credential-value")
    (repo / "text").write_text("API_KEY=credential-value")
    for name in (".env", ".env.production", ".git-credentials", ".PENHIN/log", "credential-value"):
        target = repo / name
        target.parent.mkdir(exist_ok=True)
        target.write_text("should never appear")
    result = review_list(repo)
    assert result["files"] == [dict(path="text", index="?", worktree="?")]
    assert result["hidden"] == 5
    for path in ("text", ".env", ".env.production", ".git-credentials", ".PENHIN/log", "credential-value", "../secret",
                 "..\\secret", "x/../secret", r"C:\file", "/etc/passwd", "input:stream", ".git/config", "NUL",
                 "file.", "dir /name", "path\nname", ""):
        assert review_file(repo, path, "unstaged") == {"state": "unsafe"}
        assert task_preview(repo, path, None, digest("API_KEY=credential-value")) == {"state": "unsafe"}


def test_linked_files_are_never_followed(repo):
    other = repo.parent / "outside"
    other.mkdir()
    secret = other / "secret"
    secret.write_text("outside")
    try:
        (repo / "link").symlink_to(secret)
        (repo / "folder").symlink_to(other, target_is_directory=True)
        (repo / "hardlink").hardlink_to(secret)
    except OSError:
        pytest.skip("Creating links is not permitted")
    for path in ("link", "hardlink", "folder/secret"):
        assert task_preview(repo, path, None, digest("outside")) == {"state": "unsafe"}
        assert review_file(repo, path, "unstaged").get("patch") is None
    git(repo, "add", "link")
    assert review_file(repo, "link", "staged") == {"state": "unsafe"}


def test_bounded_previews(repo, monkeypatch):
    monkeypatch.setitem(review_list.__globals__, "MAX_FILES", 2)
    for name, payload, state in (
        ("binary", b"image\0data", "binary"),
        ("encoding", b"\xff", "binary"),
        ("empty", b"", "unchanged"),
        ("too_big", b"a" * (256 * 1024 + 1), "large"),
        ("many_lines", b"line\n" * 4097, "large"),
        ("one_line", b"a" * 8193, "large"),
    ):
        (repo / name).write_bytes(payload)
        expected = dict(state=state, status="?") if state == "unchanged" else {"state": state}
        assert review_file(repo, name, "unstaged") == expected
    listing = review_list(repo)
    assert len(listing["files"]) == 2 and listing["truncated"]
    git(repo, "add", ".")
    assert review_file(repo, "too_big", "staged") == {"state": "large"}


def test_no_git_helpers_or_inherited_redirection(repo, monkeypatch):
    (repo / ".gitattributes").write_text("test filter=review diff=review\n")
    (repo / "test").write_text("abc")
    baseline(repo)
    for key in ("filter.review.clean", "diff.review.textconv", "diff.external", "core.fsmonitor"):
        git(repo, "config", key, "echo ran > marker")
    (repo / "test").write_text("def")
    monkeypatch.setenv("GIT_DIR", str(repo.parent / "elsewhere"))
    monkeypatch.setenv("GIT_WORK_TREE", str(repo.parent))
    assert review_list(repo)["state"] == "ok"
    assert "-abc" in review_file(repo, "test", "unstaged")["patch"]
    assert not (repo / "marker").exists()


def test_windows_checkout_requires_an_exact_digest_even_after_git_normalization(repo):
    path = repo / "code.txt"
    path.write_bytes(b"one\ntwo\n")
    baseline(repo)
    path.write_bytes(b"one\r\nthree\r\n")
    end = digest("one\r\nthree\r\n")
    result = task_preview(repo, "code.txt", digest("one\r\ntwo\r\n"), end)
    assert result["patch"] == "@@ -1,2 +1,2 @@\n one\n-two\n+three\n"
    assert task_preview(repo, "code.txt", digest("one\r\nother\r\n"), end) == {"state": "unavailable"}


def test_redirected_git_directory_cannot_expose_outside_deletions(repo):
    (repo / "external").write_bytes(b"private")
    baseline(repo)
    sibling = repo.parent / "sibling"
    sibling.mkdir()
    try:
        (sibling / ".git").symlink_to(repo / ".git", target_is_directory=True)
    except OSError:
        pytest.skip("Creating links is not permitted")
    assert review_list(sibling)["state"] == "error"
    assert review_file(sibling, "external", "unstaged") == {"state": "unsafe"}
    assert task_preview(sibling, "external", digest("private"), None) == {"state": "unsafe"}
