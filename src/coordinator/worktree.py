"""Opt-in, detached Git worktrees for declared text-file deliveries."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import subprocess
from pathlib import Path
from uuid import UUID

from penhin.auth.secrets import scrubbed_environment
from penhin_code.atomic_io import atomic_write_text
from penhin_code.tools.files import publish_changes
from penhin_code.tools.workspace import FileClaims, Workspace, target_path

logger = logging.getLogger(__name__)


def _git(root: Path, *args: str) -> str:
    env = {k: v for k, v in scrubbed_environment().items() if not k.startswith("GIT_")}
    process = subprocess.run(
        ["git", *args], cwd=root, capture_output=True, timeout=120, env=env,
        encoding="utf-8", stdin=subprocess.DEVNULL, check=False,
    )
    if process.returncode:
        raise ValueError("Git worktree operation failed: " + process.stderr.strip()[:500])
    return process.stdout.rstrip("\r\n")


def _digest(path: Path) -> str | None:
    if not path.exists():
        return None
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class TaskWorktree:
    @staticmethod
    def check_repository(root: Path) -> str:
        if Path(_git(root, "rev-parse", "--show-toplevel")).resolve() != root:
            raise ValueError("Worktree isolation requires opening the Git repository root")
        return _git(root, "rev-parse", "--verify", "HEAD")

    def __init__(self, root: Path, plan_id: str, session_id: str, outputs, inputs):
        self.root = root
        key = UUID(plan_id).hex + "-" + UUID(session_id).hex
        self.path = root / ".penhin" / "worktrees" / key
        self.manifest = self.path.with_suffix(".json")
        self.outputs = {str(target_path(root, name).relative_to(root)) for name in outputs}
        self.inputs = {str(target_path(root, name).relative_to(root)) for name in inputs}

    def _validate(self):
        if self.path.resolve() != self.path or self.manifest.resolve() != self.manifest:
            raise ValueError("Invalid worktree location")
        if not (self.path / ".git").is_file() or Path(_git(self.path, "rev-parse", "--show-toplevel")).resolve() != self.path:
            raise ValueError("The task's original Git worktree is missing")
        state = json.loads(self.manifest.read_bytes())
        if _git(self.path, "rev-parse", "HEAD") != state["head"]:
            raise ValueError("Worktree HEAD changed. Review the isolated checkout.")
        return state

    def prepare(self):
        if self.path.resolve() != self.path or self.manifest.resolve() != self.manifest:
            raise ValueError("Invalid worktree location")
        if self.manifest.exists():
            self._validate()
            return
        if self.path.exists():
            raise ValueError(f"Unrecognized worktree at {self.path}. Review it before resuming.")
        head = self.check_repository(self.root)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        _git(self.root, "worktree", "add", "--quiet", "--detach", str(self.path), head)
        # Include tracked local edits and explicitly assigned untracked files. Do not copy
        # unrelated untracked files, session state, the environment or the original index.
        with Workspace(self.root).writing():
            changed = _git(self.root, "diff", "--name-only", "-z", "--no-renames", head, "--")
            sources = self.outputs | self.inputs | set(filter(None, changed.split("\0")))
            baseline = {}
            for name in sorted(sources):
                source = target_path(self.root, name)
                dest = target_path(self.path, name)
                if source.is_file():
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source, dest)
                else:
                    dest.unlink(missing_ok=True)
                baseline[name] = _digest(dest)
            atomic_write_text(self.manifest, json.dumps({"head": head, "baseline": baseline}), mode=0o600)

    def publish(self, claims: FileClaims):
        """Compare every target before touching the first. Never stage or commit a user's files."""
        state = self._validate()
        targets = {name: target_path(self.root, name) for name in self.outputs}
        with Workspace(self.root, claims=claims).editing(targets.values()):
            if _git(self.root, "rev-parse", "HEAD") != state["head"]:
                raise ValueError("Worktree conflict: repository HEAD changed")
            for name in self.outputs | self.inputs:
                if _digest(target_path(self.root, name)) != state["baseline"][name]:
                    raise ValueError(f"Worktree conflict: {name} changed in the main workspace")
            prepared = {}
            for name, target in targets.items():
                original = target.read_bytes().decode("utf-8") if target.exists() else None
                result = target_path(self.path, name).read_bytes().decode("utf-8")
                if result != original:
                    prepared[target] = (original, result)
            publish_changes(prepared)

    def cleanup(self):
        """Only remove this registered checkout after the handoff is durable."""
        try:
            state = self._validate()
            diff = _git(self.path, "diff", "--name-only", "--no-renames", "-z", "HEAD", "--")
            extra = _git(self.path, "ls-files", "--others", "-z")
            for name in filter(None, (*diff.split("\0"), *extra.split("\0"))):
                if name == ".penhin/writing.lock":
                    continue
                relative = str(Path(name))
                expected = state["baseline"].get(name, state["baseline"].get(relative))
                if relative in self.outputs:
                    expected = _digest(target_path(self.root, relative))
                elif name not in state["baseline"] and relative not in state["baseline"]:
                    raise ValueError("Additional files present")
                if _digest(target_path(self.path, name)) != expected:
                    raise ValueError("Additional changes present")
            if self.path.resolve() != self.path or not self.path.is_relative_to(self.root / ".penhin" / "worktrees"):
                raise ValueError("Invalid cleanup path")
            _git(self.root, "worktree", "remove", "--force", str(self.path))
            self.manifest.unlink()
        except (ValueError, OSError, subprocess.SubprocessError):
            logger.warning("Keeping task worktree for inspection: %s", self.path)
