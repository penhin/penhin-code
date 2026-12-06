"""Host-owned evidence for one coding task, including its initial working tree."""

from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from pathlib import Path
from threading import RLock

from penhin import safe_value
from penhin_code.infrastructure.atomic_io import atomic_write_text
from penhin_code.tools.workspace import (
    iter_workspace_files,
    is_ignored_path,
    run_git,
)


def workspace_snapshot(root: Path) -> dict[str, str]:
    snapshot = {}
    files = run_git(["ls-files", "-c", "-o", "--exclude-standard", "-z"])
    paths = (
        (root / name for name in sorted(set(files.stdout.split("\0"))) if name)
        if files
        else iter_workspace_files(root)
    )
    for path in paths:
        if is_ignored_path(path) or path.is_symlink():
            continue
        try:
            with path.open("rb") as stream:
                snapshot[str(path.relative_to(root))] = hashlib.file_digest(
                    stream, "sha256"
                ).hexdigest()
        except OSError:
            continue
    return snapshot


def dirty_paths() -> list[str] | None:
    result = run_git(["status", "--porcelain=v1", "-z", "--untracked-files=all"])
    if result is None:
        return None
    paths, entries = [], iter(result.stdout.split("\0"))
    for entry in entries:
        if not entry:
            continue
        paths.append(entry[3:])
        if "R" in entry[:2] or "C" in entry[:2]:
            paths.append(next(entries, ""))
    return paths


class CodingReport:
    def __init__(self, root: Path, session_id: str, report_id: str = "latest"):
        if not isinstance(report_id, str) or not re.fullmatch(
            r"(?:[a-f0-9]{32}|latest)", report_id
        ):
            raise ValueError("Invalid coding report identifier")
        self.root = root
        self.path = root / ".penhin" / "reports" / session_id / f"{report_id}.json"
        self.lock = RLock()
        self.state = {}
        try:
            if self.path.exists():
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and isinstance(
                    loaded.get("baseline"), dict
                ):
                    self.state = loaded
        except (OSError, ValueError):
            pass  # Reports are evidence, never the authority for execution recovery.

    def _save(self):
        try:
            atomic_write_text(
                self.path, json.dumps(self.state, ensure_ascii=False), mode=0o600
            )
        except OSError as error:
            self.state["save_error"] = str(error)

    def start(self):
        with self.lock:
            self.state = {
                "baseline": workspace_snapshot(self.root),
                "preexisting": dirty_paths(),
                "commands": [],
                "failures": [],
                "usage": [],
                "compactions": [],
                "status": "running",
            }
            self._save()

    def record(self, field, value):
        with self.lock:
            if self.state:
                self.state.setdefault(field, []).append(safe_value(value))
                self._save()

    def record_command(self, value):
        """Update a background command as it progresses, retaining one record."""
        with self.lock:
            if not self.state:
                return
            value = safe_value(value)
            commands = self.state.setdefault("commands", [])
            task_id = value.get("task_id")
            for index, existing in enumerate(commands):
                if task_id and existing.get("task_id") == task_id:
                    commands[index] = value
                    break
            else:
                commands.append(value)
            self._save()

    def finish(self, status):
        with self.lock:
            if not self.state:
                return {}
            after = workspace_snapshot(self.root)
            before = self.state["baseline"]
            existing = self.state["preexisting"]
            self.state["changes"] = [
                {
                    "path": path,
                    "operation": "created"
                    if path not in before
                    else "deleted"
                    if path not in after
                    else "modified",
                    "preexisting_change": path in existing
                    if existing is not None
                    else None,
                }
                for path in sorted(before.keys() | after.keys())
                if before.get(path) != after.get(path)
            ]
            self.state["status"] = status
            self._save()
            return self.summary()

    def summary(self):
        with self.lock:
            return deepcopy({
                key: value for key, value in self.state.items() if key != "baseline"
            })
