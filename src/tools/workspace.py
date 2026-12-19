"""Host-owned workspace state, command processes, file caches, and discovery."""

from __future__ import annotations

import os
import subprocess
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from threading import RLock
from typing import Callable
from weakref import WeakValueDictionary

from penhin.cancellation import current_cancellation

from penhin_code.result import Result
from penhin_code.tools.outputs import OutputStore
from penhin_code.tools.processes import CommandManager


CacheKey = tuple
Validator = Callable[[], bool]


@dataclass
class CacheEntry:
    result: Result
    is_valid: Validator


class ToolResultCache:
    """Reuse file work without assuming earlier results remain in model context."""

    def __init__(self):
        self.entries: dict[CacheKey, CacheEntry] = {}

    def get(self, key: CacheKey) -> Result | None:
        entry = self.entries.get(key)
        if entry is None:
            return None

        if not entry.is_valid():
            self.entries.pop(key, None)
            return None

        return Result(
            ok=entry.result.ok,
            message=entry.result.message,
            data=entry.result.data,
            error=entry.result.error,
            meta={**entry.result.meta, "cached": True, "cache_hit": True},
        )

    def set(self, key: CacheKey, result: Result, is_valid: Validator) -> Result:
        if not result.ok:
            return result

        self.entries[key] = CacheEntry(
            result=result,
            is_valid=is_valid,
        )
        return result

    def clear(self) -> None:
        self.entries.clear()


class _Writers:
    """Keep edits and shells from different sessions out of each other's writes."""

    def __init__(self):
        self.lock = RLock()
        self.owner: CommandManager | None = None

    @contextmanager
    def acquire(self, commands, cancellation):
        while not self.lock.acquire(timeout=0.05):
            if cancellation:
                cancellation.check()
        try:
            if cancellation:
                cancellation.check()
            if self.owner and self.owner is not commands and self.owner.has_running_background():
                raise RuntimeError("Another session has a running background command. Stop it before writing.")
            self.owner = commands
            yield
        finally:
            self.lock.release()


_writers: WeakValueDictionary[Path, _Writers] = WeakValueDictionary()
_writers_lock = RLock()


@dataclass
class Workspace:
    root: Path
    snapshots: dict = field(default_factory=dict)
    snapshot_lock: RLock = field(default_factory=RLock)
    cache: ToolResultCache = field(default_factory=ToolResultCache)
    on_output: Callable | None = None
    on_command: Callable | None = None

    def __post_init__(self) -> None:
        self.root = self.root.resolve()
        self.outputs = OutputStore(self.root / ".penhin" / "outputs")
        self.processes = CommandManager(self.root, self.outputs)
        with _writers_lock:
            self._writes = _writers.setdefault(self.root, _Writers())

    def writing(self, cancellation=None):
        return self._writes.acquire(self.processes, cancellation or current_cancellation())

    def close(self) -> None:
        self.processes.close()


_current: ContextVar[Workspace | None] = ContextVar("penhin_workspace", default=None)


def current_workspace() -> Workspace:
    workspace = _current.get()
    if workspace is None:
        workspace = Workspace(Path.cwd().resolve())
        _current.set(workspace)
    return workspace


def workspace_root() -> Path:
    return current_workspace().root


@contextmanager
def using_workspace(workspace: Workspace):
    token = _current.set(workspace)
    try:
        yield workspace
    finally:
        _current.reset(token)


IGNORED_PATH_PARTS = [
    ".git",
    ".penhin",
    ".penhin_todos.json",
    ".tasks",
    ".venv",
    ".env",
    ".git-credentials",
    ".netrc",
    ".npmrc",
    ".pypirc",
    "__pycache__",
]


def is_ignored_name(name: str) -> bool:
    return name in IGNORED_PATH_PARTS or name.startswith(".env.")


def is_ignored_path(path: Path) -> bool:
    try:
        relative_parts = path.resolve().relative_to(workspace_root()).parts
    except ValueError:
        return True

    return any(is_ignored_name(part) for part in relative_parts)


def iter_workspace_files(root: Path):
    if root.is_file():
        yield root
        return

    for dirpath, dirnames, filenames in os.walk(root):
        current = Path(dirpath)
        dirnames[:] = [
            dirname for dirname in dirnames
            if not is_ignored_path(current / dirname)
        ]
        for filename in filenames:
            child = current / filename
            if not is_ignored_path(child):
                yield child


def run_git(args: list[str]) -> subprocess.CompletedProcess[str] | None:
    try:
        from penhin.auth.secrets import scrubbed_environment
        result = subprocess.run(
            ["git", *args],
            cwd=workspace_root(),
            capture_output=True,
            text=True,
            timeout=5,
            env=scrubbed_environment(),
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None

    if result.returncode != 0:
        return None
    return result


def git_branch_name() -> str:
    result = run_git(["branch", "--show-current"])
    if result is None:
        return "-"
    return result.stdout.strip() or "-"


def git_dirty_files_count() -> int | None:
    result = run_git(["status", "--short"])
    if result is None:
        return None
    return len([
        line for line in result.stdout.splitlines()
        if line.strip()
    ])


def test_command_hint() -> str:
    if (workspace_root() / "pytest.ini").exists() or (workspace_root() / "pyproject.toml").exists():
        return ".venv/bin/python -m pytest -q"
    return "-"


def workspace_info(tool_names: list[str] | None = None) -> dict[str, object]:
    return {
        "cwd": str(workspace_root()),
        "git_branch": git_branch_name(),
        "dirty_files_count": git_dirty_files_count(),
        "has_agents_md": (workspace_root() / "AGENTS.md").exists(),
        "ignored": IGNORED_PATH_PARTS,
        "test_command_hint": test_command_hint(),
        "tools": tool_names or [],
    }
