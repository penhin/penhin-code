"""Read-only, on-demand previews. No working copy contents are saved with reports."""

import difflib
import hashlib
import io
import ntpath
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import subprocess
from threading import Timer

from penhin import redact_text
from penhin.auth.secrets import scrubbed_environment
from penhin_code.tools.workspace import is_ignored_name

MAX_FILES = 1000
MAX_BYTES = 256 * 1024
MAX_LINES = 4096
MAX_LINE = 8192


class PreviewError(Exception):
    """A public state code. Never send subprocess output or OS exceptions to the UI."""


def _git(root, *args, limit=8 * 1024 * 1024, failure="error"):
    # Git also follows redirected .git directories. Reject these before asking it
    # for an index, including when the selected workspace is a subdirectory.
    for directory in (root, *root.parents):
        try:
            _, info = _local_path(directory, ".git")
        except FileNotFoundError:
            continue
        if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
            raise PreviewError("unsafe")
        break
    else:
        raise PreviewError(failure)
    env = {k: v for k, v in scrubbed_environment().items() if not k.upper().startswith("GIT_")}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="", GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1")
    cmd = ["git", "--no-optional-locks", "--literal-pathspecs", "-c", "core.fsmonitor=false", *args]
    with subprocess.Popen(cmd, cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
        timeout = Timer(5, proc.kill)
        timeout.start()
        try:
            output = proc.stdout.read(limit + 1)
            if len(output) > limit:
                proc.kill()
                raise PreviewError("large")
            if proc.wait():
                raise PreviewError(failure)
            return output
        finally:
            timeout.cancel()


def _safe_path(path):
    if not isinstance(path, str) or not path.isprintable() or ":" in path or "\\" in path:
        return False
    # Histories can move between Windows and WSL. ntpath.isreserved was added in 3.13.
    reserved = getattr(ntpath, "isreserved", lambda part: PureWindowsPath(part).is_reserved())
    return all(part and not part.endswith((" ", ".")) and not reserved(part)
               and not is_ignored_name(part.casefold()) for part in path.split("/")) and redact_text(path) == path


def _status(root, path="."):
    prefix = _git(root, "rev-parse", "--show-prefix", failure="not_git").removesuffix(b"\n")
    # Even status may run a clean filter to compare same-size files. Disable
    # configured programs for this read only, including required LFS filters.
    overrides = []
    for key in _git(root, "config", "--name-only", "--list", "-z").split(b"\0"):
        if re.fullmatch(rb"filter\..+\.(clean|process|required)", key):
            overrides.extend(["-c", key.decode() + ("=false" if key.endswith(b".required") else "=")])
    data = _git(root, *overrides, "status", "--porcelain=v2", "--branch", "--no-ahead-behind",
                "--no-renames", "--ignore-submodules=dirty", "--untracked-files=all", "-z", "--", path)
    branch, files, hidden, truncated = "", {}, 0, False
    for row in data.split(b"\0"):
        if row.startswith(b"# branch.head "):
            branch = redact_text(row[14:].decode("utf-8", "replace"))
            continue
        if row.startswith(b"? "):
            xy, raw = "??", row[2:]
        elif row.startswith((b"1 ", b"u ")):
            xy = row[2:4].decode("ascii").replace(".", " ")
            raw = row.split(b" ", 10 if row.startswith(b"u ") else 8)[-1]
        else:
            continue
        name = raw.removeprefix(prefix).decode("utf-8", "surrogateescape")
        if len(files) >= MAX_FILES and name not in files:
            truncated = True
        elif not raw.startswith(prefix) or not _safe_path(name):
            hidden += 1
        elif xy == "??" and name in files:
            # A staged deletion can be followed by an untracked replacement.
            files[name]["worktree"] = "?"
        else:
            files[name] = dict(path=name, index=xy[0], worktree=xy[1])
    return dict(state="ok", branch=branch, files=list(files.values()), hidden=hidden, truncated=truncated)


def review_list(root: Path):
    try:
        return _status(root)
    except (PreviewError, OSError, ValueError) as error:
        state = "not_git" if isinstance(error, PreviewError) and str(error) == "not_git" else "error"
        return dict(state=state, branch="", files=[], hidden=0, truncated=False)


def _local_path(root, path):
    # Never follow a symlink/junction, including one replacing a tracked parent.
    target = root
    for part in path.split("/"):
        if not part or part in (".", "..") or "\\" in part or ":" in part:
            raise PreviewError("unsafe")
        target /= part
        info = target.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise PreviewError("unsafe")
    return target, info


def _disk(root, path):
    target, info = _local_path(root, path)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise PreviewError("unsafe")
    if info.st_size > MAX_BYTES:
        raise PreviewError("large")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(target, flags), "rb") as stream:
        if not os.path.samestat(info, os.fstat(stream.fileno())) or target.resolve() != target:
            raise PreviewError("unsafe")
        data = stream.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise PreviewError("large")
        return data


def _blob(root, path, source):
    # Read an exact regular-file object, without textconv, external diff, filters
    # or a user-supplied revision expression. Both commands use paths relative to cwd.
    args = ("ls-tree", "-z", "HEAD") if source == "head" else ("ls-files", "--stage", "-z")
    entry = _git(root, *args, "--", path, failure="unavailable")
    header, _, name = entry.partition(b"\t")
    if not header or name != path.encode() + b"\0":
        raise PreviewError("unavailable")
    mode, first, second = header.split()
    if mode not in (b"100644", b"100755"):
        raise PreviewError("unsafe")
    oid = (second if source == "head" else first).decode("ascii")
    if int(_git(root, "cat-file", "-s", oid)) > MAX_BYTES:
        raise PreviewError("large")
    return _git(root, "cat-file", "blob", oid, limit=MAX_BYTES)


def _lines(content):
    if not content:
        return []
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError:
        raise PreviewError("binary") from None
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", text):
        raise PreviewError("binary")
    if redact_text(text) != text or re.search(r"-----BEGIN [A-Z ]*PRIVATE KEY-----", text):
        raise PreviewError("unsafe")
    # Only LF delimits a code line. Treat CRLF as the same visual line on Windows.
    lines = io.StringIO(text.replace("\r\n", "\n")).readlines()
    if len(lines) > MAX_LINES or any(len(line) > MAX_LINE for line in lines):
        raise PreviewError("large")
    return lines


def _diff(before, after):
    try:
        diff = difflib.unified_diff(_lines(before), _lines(after))
    except PreviewError as error:
        return {"state": str(error)}
    if next(diff, None) is None:
        return {"state": "unchanged"}
    next(diff)  # Drop both file headers. The UI already has the validated path.
    patch, added, removed = [], 0, 0
    for line in diff:
        added += line.startswith("+")
        removed += line.startswith("-")
        patch.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
    return dict(state="ok", patch="".join(patch), added=added, removed=removed)


def review_file(root: Path, path: str, side: str):
    if not _safe_path(path) or side not in ("staged", "unstaged"):
        return {"state": "unsafe"}
    try:
        rows = _status(root, path)["files"]
        item = next((row for row in rows if row["path"] == path), None)
        if not item:
            return {"state": "stale"}
        x, y = item["index"], item["worktree"]
        if "U" in (x, y) or x + y in ("AA", "DD"):
            return {"state": "conflict"}
        if side == "staged":
            if x in (" ", "?"):
                return {"state": "stale"}
            result = _diff(None if x == "A" else _blob(root, path, "head"),
                           None if x == "D" else _blob(root, path, "index"))
        else:
            if y == " ":
                return {"state": "stale"}
            result = _diff(None if y in ("A", "?") else _blob(root, path, "index"),
                           None if y == "D" else _disk(root, path))
        if result["state"] in ("ok", "unchanged"):
            result["status"] = x if side == "staged" else y
        return result
    except PreviewError as error:
        return {"state": "error" if str(error) == "not_git" else str(error)}
    except FileNotFoundError:
        return {"state": "stale"}
    except (OSError, ValueError):
        return {"state": "error"}


def task_preview(root: Path, path: str, before: str | None, after: str | None):
    """Only versions matching the report's exact start/end fingerprints are eligible."""
    if not _safe_path(path):
        return {"state": "unsafe"}
    versions = {None: None}
    missing = "unavailable"
    for source in ("disk", "index", "head"):
        try:
            data = _disk(root, path) if source == "disk" else _blob(root, path, source)
        except PreviewError as error:
            if str(error) in ("large", "unsafe"):
                missing = str(error)
            continue
        except (OSError, ValueError):
            continue
        # Git may store LF for a file checked out with CRLF. A newline variant
        # is usable only when its exact bytes match the recorded fingerprint.
        lf = data.replace(b"\r\n", b"\n")
        for candidate in (data, lf, lf.replace(b"\n", b"\r\n")):
            if len(candidate) <= MAX_BYTES:
                versions[hashlib.sha256(candidate).hexdigest()] = candidate
        if before in versions and after in versions:
            return _diff(versions[before], versions[after])
    return {"state": missing}


def _task_file(root, session, report, file):
    from penhin_code.agent import history
    from penhin_code.agent.report import CodingReport

    path = file.replace(os.sep, "/")
    if not _safe_path(path) or not _safe_path(session):
        return {"state": "unsafe"}
    if not CodingReport.valid_task_id(report) or not hasattr(history, "load_for_review"):
        return {"state": "unavailable"}
    try:
        saved = history.load_for_review(root, session)
    except history.UnsafeStatePath:
        return {"state": "unsafe"}
    if saved is None:
        return {"state": "unavailable"}
    versions = saved.task_versions(report, file)
    if versions is None:
        return {"state": "history"}
    return task_preview(root, path, *versions)


def review(root, request):
    op = request["op"]
    if op == "list":
        return review_list(root)
    if op in ("staged", "unstaged"):
        return review_file(root, request["file"], op)
    if op == "task":
        try:
            return _task_file(root, request["session"], request["report"], request["file"])
        except PreviewError as error:
            return {"state": str(error)}
        except (FileNotFoundError, KeyError, ValueError):
            return {"state": "history"}
    return {"state": "error"}


if __name__ == "__main__":
    import json
    import sys

    try:
        result = review(Path.cwd().resolve(), json.loads(sys.stdin.readline()))
    except Exception:
        # The IPC error surface must not contain checkpoint data, Git output or credentials.
        result = {"state": "error"}
    print(json.dumps({"type": "result", **result}))
