"""Host-owned evidence for one coding task, including its initial working tree."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from copy import deepcopy
from pathlib import Path
from threading import RLock

from penhin import safe_value
from penhin_code.atomic_io import atomic_write_text
from penhin_code.tools.workspace import (
    iter_workspace_files,
    is_ignored_name,
    is_ignored_path,
    run_git,
)


def _snapshot_paths(root: Path):
    files = run_git(["ls-files", "-c", "-o", "--exclude-standard", "-z"])
    if files is None:
        for path in iter_workspace_files(root):
            yield str(path.relative_to(root)), path
        return

    # Resolve each parent once per scan. Git can list a tracked path even
    # when an ancestor was replaced with a symlink since the last snapshot.
    parents: dict[str, Path | None] = {}
    for name in dict.fromkeys(files.stdout.split("\0")):
        directory, leaf = os.path.split(name)
        if not leaf or is_ignored_name(leaf):
            continue
        if directory not in parents:
            parent = root / directory
            parents[directory] = None if is_ignored_path(parent) else parent
        if (parent := parents[directory]) is not None:
            yield name.replace("/", os.sep), parent / leaf


def _file_digest(path: Path) -> str | None:
    try:
        if stat.S_ISREG(path.lstat().st_mode):
            with path.open("rb") as stream:
                return hashlib.file_digest(stream, "sha256").hexdigest()
    except OSError:
        pass
    return None


def workspace_snapshot(root: Path) -> dict[str, str]:
    snapshot = {}
    for name, path in _snapshot_paths(root):
        if digest := _file_digest(path):
            snapshot[name] = digest
    return snapshot


def dirty_paths() -> list[str] | None:
    result = run_git(["status", "--porcelain=v1", "-z", "--untracked-files=all"])
    if result is None:
        return None
    paths, entries = [], iter(result.stdout.split("\0"))
    for entry in entries:
        if not entry:
            continue
        paths.append(entry[3:].replace("/", os.sep))
        if "R" in entry[:2] or "C" in entry[:2]:
            paths.append(next(entries, "").replace("/", os.sep))
    return paths


class CodingReport:
    def __init__(self, root: Path, session_id: str, report_id: str = "latest", *, storage_root: Path | None = None):
        if not isinstance(report_id, str) or not re.fullmatch(
            r"(?:[a-f0-9]{32}|latest)", report_id
        ):
            raise ValueError("Invalid coding report identifier")
        self.root = root
        self.path = (storage_root or root) / ".penhin" / "reports" / session_id / f"{report_id}.json"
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
                self.path, json.dumps(self.state, ensure_ascii=False), mode=0o600, shared_state=True
            )
        except OSError as error:
            self.state["save_error"] = str(error)

    def start(self, *, required_check: str | None = None):
        with self.lock:
            self.state = {
                "baseline": workspace_snapshot(self.root),
                "preexisting": dirty_paths(),
                "commands": [],
                "approval_reasons": {},
                "failures": [],
                "usage": [],
                "compactions": [],
                "status": "running",
            }
            if required_check:
                self.state["required_check"] = required_check
            self._save()

    def record(self, field, value):
        with self.lock:
            if self.state:
                if field == "commands":
                    self.state.pop("submission", None)
                    if self.state.get("required_check"):
                        self._record_check(value)
                self.state.setdefault(field, []).append(safe_value(value))
                self._save()

    def submit(self, summary: str):
        # Approvals reopen the same report. A follow-up starts a fresh one.
        with self.lock:
            self.state["submission"] = summary
            self._save()

    @property
    def submission(self) -> str | None:
        with self.lock:
            return self.state.get("submission")

    def _record_check(self, run):
        if run["command"] != self.state["required_check"]:
            return
        # Only the latest attempt counts. The foreground command still holds the
        # workspace write lock here, even if the model takes time to reply.
        self.state.pop("checked_files", None)
        if run["state"] == "completed" and run["returncode"] == 0:
            self.state["checked_files"] = {
                name: None if is_ignored_path(Path(name)) else _file_digest(Path(name))
                for name, ok in self.state.get("edit_outcomes", {}).items() if ok
            }

    def count_approval(self, reason: str):
        with self.lock:
            if self.state:
                counts = self.state.setdefault("approval_reasons", {})
                counts[reason] = counts.get(reason, 0) + 1
                self._save()

    def retry_blocker(self, key: str) -> str | None:
        with self.lock:
            if key in self.state.get("declined_calls", []):
                return "The user declined this action. Do not retry it in this turn."
            if self.state.get("last_failed_call") == key and self.state.get("repeats", 0) >= 2:
                return "This call already failed twice. Inspect the cause or correct the arguments before retrying."
        return None

    def tool_outcome(self, key, result):
        with self.lock:
            if not self.state:
                return
            if result.error:
                if result.error == "permission_denied" and result.value is None:
                    self.state.setdefault("declined_calls", []).append(key)
                if self.state.get("last_failed_call") != key:
                    self.state.update(last_failed_call=key, repeats=0)
                self.state["repeats"] += 1
            elif "last_failed_call" in self.state:
                self.state.pop("last_failed_call")
                self.state.pop("repeats")
            else:
                return
            self._save()

    def _edit_target(self, path: str) -> str:
        return os.path.normcase(os.path.normpath(self.root / path))

    @staticmethod
    def edit_paths(arguments) -> set[str]:
        items = [arguments]
        if isinstance(arguments, dict):
            for key in ("creates", "edits"):
                if isinstance(arguments.get(key), list):
                    items.extend(arguments[key])
        return {
            item["path"]
            for item in items if isinstance(item, dict) and isinstance(item.get("path"), str) and item["path"]
        }

    def within_assignment(self, arguments, allowed: tuple[str, ...]) -> bool:
        targets = {self._edit_target(path) for path in allowed}
        try:
            return all(
                os.path.normcase((self.root / path).resolve()) == self._edit_target(path) in targets
                for path in self.edit_paths(arguments)
            )
        except (OSError, ValueError, RuntimeError):
            return False

    def record_edit(self, arguments, *, failed: bool) -> None:
        """Only a successful edit of the same targets resolves a failed write."""
        with self.lock:
            if not self.state:
                return
            self.state.pop("submission", None)
            paths = {self._edit_target(path) for path in self.edit_paths(arguments)}
            outcomes = self.state.setdefault("edit_outcomes", {})
            if not failed:
                self.state.pop("checked_files", None)
                outcomes.pop("", None)  # Malformed invocations can lack an identifiable path.
            for path in paths or {""}:
                outcomes[path] = not failed
            self._save()

    def outstanding_edits(self, required: list[str]) -> list[str]:
        with self.lock:
            outcomes = self.state.get("edit_outcomes", {})
            return [path for path in required if not outcomes.get(self._edit_target(path))]

    def has_failed_edit(self) -> bool:
        with self.lock:
            return False in self.state.get("edit_outcomes", {}).values()

    def required_check_passed(self, command: str) -> bool:
        with self.lock:
            checked = self.state.get("checked_files")
            return self.state.get("required_check") == command and checked is not None and all(
                digest and _file_digest(Path(path)) == digest for path, digest in checked.items()
            )

    def failed_required_check(self) -> bool:
        with self.lock:
            command = self.state.get("required_check")
            since = self.state.get("check_since", 0)
            return bool(command) and any(
                run["command"] == command and run["returncode"] not in (None, 0)
                for run in self.state.get("commands", [])[since:]
            )

    def revise_rejected_input(self):
        """A clarification resumes this turn. Retain command history but require a fresh edit and check."""
        with self.lock:
            self.state["check_since"] = len(self.state["commands"])
            self.state.pop("checked_files", None)
            self.state.pop("submission", None)
            self.state.pop("edit_outcomes", None)
            self._save()

    def finish(self, status):
        with self.lock:
            if not self.state:
                return {}
            after = workspace_snapshot(self.root)
            if checked := self.state.get("checked_files"):
                # Compare only this owner's deliverables against the existing end-of-turn scan.
                current = {self._edit_target(name): digest for name, digest in after.items()}
                if any(not digest or current.get(name) != digest for name, digest in checked.items()):
                    self.state.pop("checked_files")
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

    def user_declined(self) -> bool:
        with self.lock:
            return any(
                failure.get("error") == "permission_denied" and failure.get("detail") is None
                for failure in self.state.get("failures", [])
            )

    def evidence_counts(self) -> dict[str, int]:
        """A point-in-time snapshot for the Coordinator, without commands, paths or output."""
        with self.lock:
            commands = self.state.get("commands", [])
            return {
                "commands": len(commands),
                "edited_files": sum(self.state.get("edit_outcomes", {}).values()),
                "test_pipelines": sum(bool(command.get("test_pipeline")) for command in commands),
                "nonzero_exits": sum(
                    command.get("returncode") not in (None, 0) and not command.get("cancelled")
                    for command in commands
                ),
                "tool_failures": len(self.state.get("failures", [])),
                "changed_files": len(self.state.get("changes", [])),
            }

    def summary(self):
        with self.lock:
            return deepcopy({
                key: value for key, value in self.state.items()
                if key not in {"baseline", "required_check", "checked_files", "submission", "check_since",
                               "last_failed_call", "declined_calls", "repeats"}
            })
