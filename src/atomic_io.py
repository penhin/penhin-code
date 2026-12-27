"""Atomic publication for configuration, reports, and workspace edits."""

from __future__ import annotations

import os
import stat
import threading
import time
from pathlib import Path


def atomic_write_text(
    path: Path,
    content: str,
    mode: int | None = None,
    *,
    exclusive: bool = False,
    shared_state: bool = False,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        descriptor = os.open(temp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode if mode is not None else 0o666)
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        if exclusive:
            # Publish complete bytes without ever replacing a concurrently created path.
            os.link(temp_path, path)
            temp_path.unlink()
        else:
            # A Windows reader may briefly hold the previous state without FILE_SHARE_DELETE.
            # Retry only publication of host state, never a user edit or its validation.
            for attempt in range(6):
                try:
                    temp_path.replace(path)
                    break
                except PermissionError as error:
                    if not shared_state or getattr(error, "winerror", None) not in {5, 32} or attempt == 5:
                        raise
                    time.sleep(0.01 * 2**attempt)
        if mode is not None:
            os.chmod(path, mode)
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise


class UnsafeStatePath(OSError):
    """A host state path is redirected or has an unexpected file type."""


def local_state_path(root: Path, target: Path, *, directory: bool = False) -> os.stat_result | None:
    """Check existing components below a trusted root before accessing host state.

    Missing components are allowed for creation. This preflight cannot prevent
    replacement after inspection by another process.
    """
    path = root
    for part in target.relative_to(root).parts:
        if part == "..":
            raise UnsafeStatePath("State must stay under its storage root")
        path /= part
        try:
            info = path.lstat()
        except FileNotFoundError:
            return None
        if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise UnsafeStatePath("Redirected state path")
        if path == target and not directory:
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise UnsafeStatePath("Expected a single local state file")
            return info
        if not stat.S_ISDIR(info.st_mode):
            raise UnsafeStatePath("Expected a local state directory")
        if path == target:
            return info
    raise UnsafeStatePath("Expected a path below the storage root")
