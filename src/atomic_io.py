"""Atomic publication for configuration, reports, and workspace edits."""

from __future__ import annotations

import os
import threading
from pathlib import Path


def atomic_write_text(
    path: Path,
    content: str,
    mode: int | None = None,
    *,
    exclusive: bool = False,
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
            temp_path.replace(path)
        if mode is not None:
            os.chmod(path, mode)
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise
