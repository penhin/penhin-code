"""Atomic publication for configuration, reports, and workspace edits."""

from __future__ import annotations

import os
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
