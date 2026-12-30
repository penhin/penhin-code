"""CLI language selection and the trusted local TTY for interactive shells."""

from __future__ import annotations

import os
import subprocess
import sys

from penhin import CancellationToken
from penhin.auth.secrets import scrubbed_environment

from penhin_code import local_shell
from penhin_code.config import get_language
from penhin_code.interaction import parse_shell as parse_shell
from penhin_code.local_shell import LocalResult
from penhin_code.tools import shell
from penhin_code.tools.workspace import Workspace


def _local_tty() -> bool:
    if any(os.environ.get(key) for key in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY")):
        return False
    try:
        return all(os.isatty(stream.fileno()) for stream in (sys.stdin, sys.stdout, sys.stderr))
    except (AttributeError, OSError, ValueError):
        return False


def shell_preflight(workspace: Workspace, command: str) -> str | None:
    return local_shell.shell_preflight(
        workspace, command, language=get_language(), interactive=not command and _local_tty(),
    )


def run_local_command(workspace: Workspace, command: str, cancellation: CancellationToken) -> LocalResult:
    return local_shell.run_local_command(workspace, command, cancellation, language=get_language())


def interactive_shell(workspace: Workspace) -> int:
    """Temporarily inherit the trusted local TTY while the caller suspends its UI."""
    if (blocked := shell_preflight(workspace, "")) is not None:
        raise ValueError(blocked)
    with workspace.writing():
        try:
            return subprocess.run(
                [str(shell.SHELL_PATH)], cwd=workspace.root, env=scrubbed_environment(), check=False,
            ).returncode
        finally:
            workspace.cache.clear()
