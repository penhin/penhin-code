"""Host-owned evidence for one coding task, including its initial working tree."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from collections.abc import Iterable
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from time import monotonic_ns

from filelock import FileLock
from penhin import safe_value
from penhin_code.atomic_io import atomic_write_text, local_state_path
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


def _target_digest(name: str) -> str | None:
    path = Path(name)
    try:
        return None if is_ignored_path(path) else _file_digest(path)
    except (OSError, RuntimeError):
        return None  # A parent may have been removed or replaced with a symlink loop.


def _version(digests: Iterable[str | None]) -> str | None:
    """One fingerprint per command for a fixed, ordered set of edit targets."""
    version = hashlib.sha256()
    for digest in digests:
        if digest is None:
            return None
        version.update(digest.encode("ascii"))
    return version.hexdigest()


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
        if not entry or re.fullmatch(r"\?\? (?:.*/)?\.penhin/session-locks/[A-Za-z0-9_-]+\.lock", entry):
            continue
        paths.append(entry[3:].replace("/", os.sep))
        if "R" in entry[:2] or "C" in entry[:2]:
            paths.append(next(entries, "").replace("/", os.sep))
    return paths


@dataclass(frozen=True, slots=True)
class CommandFact:
    number: int
    call_id: str | None
    state: str | None
    exit_code: int | None
    timeout: bool
    cancelled: bool
    exited_zero: bool
    comparison: str
    comparison_recorded: bool


@dataclass(frozen=True, slots=True)
class CommandFacts:
    rows: tuple[CommandFact, ...]
    before_last_edit: int | None

    def by_call(self) -> dict[str, CommandFact | None]:
        """Only a unique call can identify a row. Never renumber the other rows."""
        index = {}
        for row in self.rows:
            if row.call_id:
                index[row.call_id] = None if row.call_id in index else row
        return index


def command_facts(summary: dict) -> CommandFacts:
    """Read the recorded comparison window without consulting the current workspace."""
    commands = summary.get("commands")
    if not isinstance(commands, list):
        commands = []
    before = summary.get("commands_before_last_edit")
    if type(before) is not int or not 0 <= before <= len(commands):
        before = None
    rows = []
    for number, run in enumerate(commands, 1):
        if not isinstance(run, dict):
            run = {}
        call, state, code = run.get("call_id"), run.get("state"), run.get("returncode")
        timeout, cancelled = bool(run.get("timeout")), bool(run.get("cancelled"))
        recorded = run.get("edited_files")
        comparison = "unknown"
        if before is not None:
            if number <= before:
                comparison = "before_edit"
            elif recorded in ("same", "changed"):
                comparison = recorded
        rows.append(CommandFact(
            number=number, call_id=call if isinstance(call, str) and call else None,
            state=state if isinstance(state, str) else None,
            exit_code=code if type(code) is int else None, timeout=timeout, cancelled=cancelled,
            # Keep the legacy CLI count (including False == 0) separate from strict integer evidence.
            exited_zero=code == 0 and not timeout and not cancelled,
            comparison=comparison, comparison_recorded=recorded in ("same", "changed", "unknown"),
        ))
    return CommandFacts(tuple(rows), before)


def match_command(recorded: dict | None, exit_code: int | None) -> dict:
    """A tool result can lack a code, but a conflicting code rules out a history match."""
    if not recorded or (exit_code is not None and exit_code != recorded["exit_code"]):
        return dict(exit_code=exit_code, comparison="unknown")
    return {key: recorded[key] for key in ("number", "exit_code", "comparison")}


@dataclass(frozen=True, slots=True)
class FileChange:
    path: str
    operation: str | None
    preexisting_change: bool | None


def file_facts(summary: dict, *, final_only: bool = False) -> tuple[FileChange, ...] | None:
    """Preserve report order and distinguish an unknown file list from an empty one."""
    if final_only and summary.get("status") not in ("complete", "failed", "cancelled", "limit"):
        return None
    changes = summary.get("changes")
    if not isinstance(changes, list):
        return None
    rows = []
    for change in changes:
        if not isinstance(change, dict) or not isinstance(change.get("path"), str):
            return None
        # Activity summaries can contain paths alone. Final comparisons require an operation.
        operation = change.get("operation")
        if operation not in ("created", "modified", "deleted"):
            if final_only:
                return None
            operation = None
        prior = change.get("preexisting_change")
        rows.append(FileChange(change["path"], operation, prior if isinstance(prior, bool) else None))
    return tuple(rows)


def _valid_elapsed(value) -> bool:
    return type(value) is int and 0 <= value < 2**53


class CodingReport:
    @staticmethod
    def valid_task_id(value) -> bool:
        return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{32}", value) is not None

    def __init__(self, root: Path, session_id: str, report_id: str = "latest", *, storage_root: Path | None = None):
        if not isinstance(session_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", session_id):
            raise ValueError("Invalid coding session identifier")
        if report_id != "latest" and not self.valid_task_id(report_id):
            raise ValueError("Invalid coding report identifier")
        self.root = root
        self.storage_root = storage_root or root
        self.path = self.storage_root / ".penhin" / "reports" / session_id / f"{report_id}.json"
        self.lock = RLock()
        self.state = {}
        self.unsaved = False
        try:
            if local_state_path(self.storage_root, self.path):
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if (isinstance(loaded, dict) and isinstance(loaded.get("baseline"), dict)
                        and ("identity" not in loaded or loaded["identity"] == [session_id, report_id])):
                    self.state = loaded
        except (OSError, ValueError):
            pass  # Reports are evidence, never the authority for execution recovery.

    def writer_lock(self) -> FileLock:
        """One writer across all attempts and reports of this session, including worktrees."""
        # Keep the lock outside both directories removed by archive deletion.
        path = self.storage_root / ".penhin" / "session-locks" / f"{self.path.parent.name}.lock"
        info = local_state_path(self.storage_root, path)
        if info and info.st_size:
            raise OSError("Unexpected contents in session lock")
        return FileLock(path, mode=0o600)

    def _save(self):
        try:
            local_state_path(self.storage_root, self.path)
            atomic_write_text(
                self.path, json.dumps(self.state, ensure_ascii=False), mode=0o600, shared_state=True
            )
            self.unsaved = False
        except OSError as error:
            self.unsaved = True
            self.state["save_error"] = str(error)

    def start(self, *, required_check: str | None = None, link_task: bool = False):
        with self.lock:
            self.state = {
                "baseline": workspace_snapshot(self.root),
                "preexisting": dirty_paths(),
                "commands": [],
                "approval_reasons": {},
                "reviews": [],
                "failures": [],
                "usage": [],
                "compactions": [],
                "status": "running",
            }
            if link_task:
                self.state["identity"] = [self.path.parent.name, self.path.stem]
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
                    if targets := self.state.get("edited_targets"):
                        self.state["command_versions"].append(_version(_target_digest(p) for p in targets))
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
                name: _target_digest(name)
                for name, ok in self.state.get("edit_outcomes", {}).items() if ok
            }

    def count_approval(self, reason: str):
        with self.lock:
            if self.state:
                counts = self.state.setdefault("approval_reasons", {})
                counts[reason] = counts.get(reason, 0) + 1
                self._save()

    def declined_call(self, key: str) -> bool:
        with self.lock:
            return key in self.state.get("declined_calls", ())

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

    def record_solo_edit(self, arguments) -> None:
        """A successful built-in edit starts a new comparison window for all edited files."""
        with self.lock:
            if not self.state:
                return
            targets = set(self.state.get("edited_targets", ()))
            targets.update(self._edit_target(path) for path in self.edit_paths(arguments))
            self.state["edited_targets"] = sorted(targets)
            self.state["command_versions"] = []
            commands = self.state["commands"]
            for run in commands[self.state.get("commands_before_last_edit", 0):]:
                run.pop("edited_files", None)
            self.state["commands_before_last_edit"] = len(commands)
            self._save()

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
            for run in reversed(self.state.get("commands", [])[since:]):
                if run["command"] == command:
                    return run["returncode"] not in (None, 0)
            return False

    def revise_rejected_input(self):
        """A clarification resumes this turn. Retain command history but require a fresh edit and check."""
        with self.lock:
            self.state["check_since"] = len(self.state["commands"])
            self.state.pop("checked_files", None)
            self.state.pop("submission", None)
            self.state.pop("edit_outcomes", None)
            self._save()

    def start_attempt(self, *, first: bool) -> tuple[int, int] | None:
        """Measure only active Solo attempts. A missing earlier interval stays unknown."""
        with self.lock:
            if "identity" not in self.state or self.state.get("save_error"):
                return None
            # Invalidate the total on the next evidence write. Before then, a lost
            # writer must leave the previous attempt's report byte-for-byte intact.
            elapsed = 0 if first else self.state.pop("elapsed_ms", None)
            if not _valid_elapsed(elapsed) or self.state.get("status") == "complete":
                return None  # A restored wait cannot inherit a later attempt's time.
            return elapsed, monotonic_ns()

    def finish(self, status, *, timing: tuple[int, int] | None = None):
        with self.lock:
            if not self.state:
                return {}
            if timing is not None:
                elapsed, started = timing
                duration = monotonic_ns() - started
                if duration >= 0:
                    self.state["elapsed_ms"] = elapsed + duration // 1_000_000
            after = workspace_snapshot(self.root)
            checked = self.state.get("checked_files")
            versions = self.state.get("command_versions")
            if checked or versions:
                # Reuse the end-of-turn scan, comparing only the known edit targets.
                current = {self._edit_target(name): digest for name, digest in after.items()}
                if checked and any(not digest or current.get(name) != digest for name, digest in checked.items()):
                    self.state.pop("checked_files")
                if versions:
                    final = _version(current.get(name) for name in self.state["edited_targets"])
                    for index, version in enumerate(versions, self.state["commands_before_last_edit"]):
                        comparison = "unknown"
                        if version and final:
                            comparison = "same" if version == final else "changed"
                        self.state["commands"][index]["edited_files"] = comparison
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
            if "identity" in self.state and status in ("complete", "failed", "cancelled", "limit"):
                # Only changed paths need a second fingerprint for a later review.
                # A recorded deletion is distinct from a legacy report with no evidence.
                self.state["final_digests"] = {
                    item["path"]: after.get(item["path"]) for item in self.state["changes"]
                }
            else:
                self.state.pop("final_digests", None)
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
                "nonzero_exits": sum(
                    command.get("returncode") not in (None, 0) and not command.get("cancelled")
                    for command in commands
                ),
                "tool_failures": len(self.state.get("failures", [])),
                "changed_files": len(self.state.get("changes", [])),
            }

    def steering_batches(self) -> Iterable[tuple[list[str], str]]:
        """Only a contiguous sequence of identified inputs can extend this task."""
        if self.state.get("identity") != [self.path.parent.name, self.path.stem] or self.state.get("save_error"):
            return
        batches = self.state.get("steering")
        if not isinstance(batches, list):
            return
        seen = set()
        for batch in batches:
            if (not isinstance(batch, dict) or type(batch.get("offset")) is not int
                    or batch["offset"] != len(seen) or not isinstance(batch.get("fingerprint"), str)):
                return
            ids = batch.get("ids")
            if (not isinstance(ids, list) or not ids or not all(map(self.valid_task_id, ids))
                    or len(set(ids)) != len(ids) or not seen.isdisjoint(ids)):
                return
            seen.update(ids)
            yield ids, batch["fingerprint"]

    def task_result(self) -> dict:
        """Historical facts for one task. Missing evidence is distinct from an empty diff."""
        with self.lock:
            state = self.state
            if state.get("identity") != [self.path.parent.name, self.path.stem] or state.get("save_error"):
                return {}
            status = state.get("status")
            if status not in ("complete", "cancelled", "failed", "waiting", "pending", "limit", "interrupted"):
                return {}
            evidence = {
                call: None if row is None else dict(
                    number=row.number, exit_code=row.exit_code, comparison=row.comparison,
                )
                for call, row in command_facts(state).by_call().items()
            }
            result = {"status": status, "changes": deepcopy(state.get("changes")), "commands": evidence}
            elapsed = state.get("elapsed_ms")
            if status in ("complete", "cancelled", "failed", "limit") and _valid_elapsed(elapsed):
                result["elapsed_ms"] = elapsed
            return result

    def file_versions(self, path: str) -> tuple[str | None, str | None] | None:
        """Read one recorded comparison. No file lookup or fallback to current contents."""
        with self.lock:
            changes = self.state.get("changes")
            final = self.state.get("final_digests")
            if not isinstance(path, str) or not path or not isinstance(final, dict) or path not in final:
                return None
            if not isinstance(changes, list) or not all(isinstance(item, dict) for item in changes):
                return None
            operations = [item.get("operation") for item in changes if item.get("path") == path]
            baseline = self.state["baseline"]
            before, after = baseline.get(path), final[path]
            if before == after or (path in baseline and before is None):
                return None
            for digest in before, after:
                if digest is not None and not (isinstance(digest, str) and re.fullmatch(r"[a-f0-9]{64}", digest)):
                    return None
            operation = "created" if before is None else "deleted" if after is None else "modified"
            return (before, after) if operations == [operation] else None

    def latest_token_counts(self) -> tuple[dict[str, int] | None, dict[str, int] | None]:
        """Project just the last complete counter pairs, even from older reports."""
        def counts(key, first, second):
            records = self.state.get(key)
            if not isinstance(records, list) or not records or not isinstance(records[-1], dict):
                return None
            record = records[-1]
            if not all(type(record.get(k)) is int and record[k] >= 0 for k in (first, second)):
                return None
            return {first: record[first], second: record[second]}

        # A live status read must not wait for report persistence or filesystem scans.
        if not self.lock.acquire(blocking=False):
            return None, None
        try:
            return (
                counts("usage", "input_tokens", "output_tokens"),
                counts("compactions", "before_tokens", "after_tokens"),
            )
        finally:
            self.lock.release()

    def summary(self):
        with self.lock:
            return deepcopy({
                key: value for key, value in self.state.items()
                if key not in {"identity", "baseline", "required_check", "checked_files", "submission", "check_since",
                               "edited_targets", "command_versions", "final_digests", "elapsed_ms",
                               "last_failed_call", "declined_calls", "repeats", "steering"}
            })
