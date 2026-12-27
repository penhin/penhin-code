"""Remove when the minimum Penhin version provides local history and deletion."""

from __future__ import annotations

import ntpath
import re
from pathlib import Path, PureWindowsPath

from filelock import FileLock
from penhin import FileSessionStore, Session, SessionConflict, SessionView

from penhin_code.atomic_io import UnsafeStatePath as UnsafeSessionPath, local_state_path


def lookup_call(core: Session, call_id: str):
    for message in reversed(core.state.messages):
        if message["role"] == "assistant" and isinstance(message["content"], list):
            for block in message["content"]:
                if block.get("type") == "tool_use" and block.get("id") == call_id:
                    return block
    return None


def local_checkpoint(core: Session):
    view = core.inspect()
    state = core.state
    if view.revision != state.revision:
        # Suppress actions if another commit overtakes even the second inspection.
        view = core.inspect()
        if view.revision != state.revision:
            view = SessionView(state.id, state.revision, "running")
    return state, view


class LegacyFiles:
    """Penhin 0.1.2 stores the revision hint, anchors and lock under the ID."""

    def __init__(self, store: FileSessionStore):
        self.store = store

    def session_directory(self, identifier: str) -> Path:
        reserved = getattr(ntpath, "isreserved", lambda name: PureWindowsPath(name).is_reserved())
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", identifier) or reserved(identifier):
            raise UnsafeSessionPath("Invalid session identifier")
        return self.store.directory / identifier

    def load_local(self, identifier: str) -> Session:
        directory = self.session_directory(identifier)
        if not local_state_path(self.store.directory, directory, directory=True):
            raise KeyError(identifier)
        for path in directory.iterdir():
            if path.name.casefold() in (".head", ".lock") or path.suffix.casefold() == ".json":
                local_state_path(directory, path)
        return Session.load(self.store, identifier)

    def iter_local(self):
        for path in sorted(self.store.directory.iterdir()):
            try:
                core = self.load_local(path.name)
            except (KeyError, OSError, ValueError, TypeError, AttributeError, RecursionError):
                continue
            yield core

    def delete(self, identifier: str, *, expected_revision: int, sidecars=()) -> None:
        directory = self.session_directory(identifier)
        lock = directory / ".lock"
        local_state_path(directory, lock)
        with FileLock(lock, timeout=2):
            contents = list(directory.iterdir())
            for path in contents:
                local_state_path(directory, path)
                if (not re.fullmatch(r"(?:(?:0|[1-9][0-9]*)\.json|\.head|\.lock)", path.name)
                        and path.name not in sidecars):
                    raise ValueError("Unexpected session file")
            if max(self.store.history(identifier), default=-1) != expected_revision:
                raise SessionConflict("Reload the session before deleting it")
            if not Session.load(self.store, identifier).inspect().can_accept_query:
                raise ValueError("Cannot delete a session with unfinished execution")
            for path in contents:
                if path != lock:
                    path.unlink()
        lock.unlink(missing_ok=True)
        directory.rmdir()
