"""Workspace state bound to a run, including file evidence and result caches."""

from __future__ import annotations
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from threading import RLock
from typing import Callable
from .builtin.cache import ToolResultCache
from .artifacts import OutputStore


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
