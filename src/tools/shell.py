"""Shell tool contracts, command restrictions, and managed process access."""

import re
import shlex
from pathlib import Path
from typing import Annotated

from penhin import CancellationToken, ToolContext, ToolResult, tool
from pydantic import Field
from penhin_code.result import Result
from penhin_code.tools.workspace import (
    current_workspace,
    workspace_root,
)


DANGEROUS_COMMAND_NAMES = {"sudo", "shutdown", "reboot"}
DANGEROUS_RM_ROOT = re.compile(r"(^|[;&|]\s*)rm\s+(-[A-Za-z]*[rf][A-Za-z]*\s+)+/(\s|$)")
SENSITIVE_CREDENTIAL_COMMAND = re.compile(
    r"(?:\bkeyring\b|\bsecret-tool\b|find-generic-password|\bcmdkey\b|credentialmanager)",
    re.IGNORECASE,
)
PROTECTED_PATH_PARTS = {".penhin", ".penhin_todos.json", ".tasks", ".env", ".git-credentials", ".netrc", ".npmrc", ".pypirc", "auth.json"}


def bash_command_operations(command: str, *, redirects: bool = False) -> list[list[str]] | None:
    """Recognize a bounded shell subset, not a shell sandbox or full parser.

    Expansion, heredocs, grouping and background syntax need human review.
    Quoted patterns remain arguments; they are never scanned as shell source.
    """
    if any(char in command for char in ("\n", "`", "$", "(", ")")):
        return None
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";|&<>")
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return None
    operations: list[list[str]] = [[]]
    for token in tokens:
        if token.startswith("~"):
            return None
        if token in {"&&", "||", ";", "|"}:
            if not operations[-1]:
                return None
            operations.append([])
        elif token in {"<", ">", ">>", ">&", "<&"} and redirects:
            operations[-1].append(token)
        elif any(char in token for char in ";|&<>"):
            return None
        else:
            operations[-1].append(token)
    return operations if operations[-1] else None


def _operation_paths(tokens: list[str]) -> list[str]:
    """Select path operands, excluding search patterns, scripts and URLs."""
    paths, args = [], []
    index = 1
    while index < len(tokens):
        token = tokens[index]
        if token in {"<", ">", ">>"} and index + 1 < len(tokens):
            paths.append(tokens[index + 1])
            index += 2
        elif token in {">&", "<&"}:
            index += 2  # File descriptor duplication, not a filename.
        else:
            args.append(token)
            index += 1
    name = Path(tokens[0]).name
    if name in {"echo", "printf"}:
        return paths
    if name == "find":
        for arg in args:
            if arg.startswith("-"):
                break
            paths.append(arg)
        return paths
    if name in {"curl", "wget"}:
        for index, arg in enumerate(args[:-1]):
            if arg in {"-o", "--output", "-O", "--output-document", "-T", "--upload-file", "--config", "-K"}:
                paths.append(args[index + 1])
        return paths
    pattern_pending = name in {"rg", "grep", "sed"} and "--files" not in args
    skip_value = False
    for arg in args:
        if skip_value:
            skip_value = False
            continue
        if arg in {"-c"} and name.startswith("python"):
            skip_value = True
            continue
        if name in {"rg", "grep", "sed"}:
            if arg in {"-e", "--regexp", "--expression", "-f", "--file"}:
                pattern_pending = False
                skip_value = arg not in {"-f", "--file"}
                continue
            if arg in {"-g", "--glob", "--iglob", "--include", "--exclude", "--exclude-dir"}:
                skip_value = True
                continue
            if arg in {"-m", "-A", "-B", "-C", "-t", "--max-count", "--max-depth", "--type"}:
                skip_value = True
                continue
            if arg.startswith(("--regexp=", "--expression=", "-e")):
                pattern_pending = False
                continue
            if arg.startswith(("--glob=", "--iglob=", "--include=", "--exclude=", "--exclude-dir=")):
                continue
            if not arg.startswith("-") and pattern_pending:
                pattern_pending = False
                continue
        if arg.startswith("-") and "=" not in arg:
            continue
        candidate = arg.split("=", 1)[-1] if arg.startswith("-") else arg
        paths.append(candidate)
    return paths


def _command_paths(command: str) -> list[str]:
    operations = bash_command_operations(command, redirects=True)
    # Do not interpret arbitrary source code or heredoc bodies as path operands.
    return [path for tokens in operations or [] for path in _operation_paths(tokens)]


@tool(version="3")
def bash(
    command: str,
    context: ToolContext,
    timeout_seconds: Annotated[float, Field(gt=0, le=86400)] = 300,
    run_in_background: bool = False,
) -> ToolResult:
    """Run a workspace command. Set run_in_background=true for a server or long job: returns task_id immediately, then use task_output/task_stop. Running does not mean ready; verify readiness. Timeout is total process lifetime (default 300s, max 86400s), including background work. Logs have output: references readable with read, up to 32 MiB per stream. Tasks stop on host exit, including --once/JSON."""
    return run_bash(
        command,
        timeout_seconds,
        cancellation=context.cancellation,
        call_id=context.invocation_id,
        run_in_background=run_in_background,
    ).to_tool_result()


def command_references_ignored_path(command: str) -> str | None:
    try:
        operations = bash_command_operations(command, redirects=True) or [shlex.split(command)]
    except ValueError:
        operations = []
    for tokens in operations:
        if not tokens:
            continue
        name = Path(tokens[0]).name
        if name in {"keyring", "secret-tool", "cmdkey", "credentialmanager"} or name == "security" and "find-generic-password" in tokens:
            return "credential access"
        if name.startswith("python") and "-c" in tokens:
            index = tokens.index("-c") + 1
            if index < len(tokens) and SENSITIVE_CREDENTIAL_COMMAND.search(tokens[index]) and "get_password" in tokens[index]:
                return "credential access"
    for candidate in _command_paths(command):
        resolved = (workspace_root() / candidate).resolve()
        parts = Path(candidate).parts
        if resolved.is_relative_to(workspace_root()):
            parts += resolved.relative_to(workspace_root()).parts
        if any(part in PROTECTED_PATH_PARTS or part.startswith(".env.") for part in parts):
            return candidate
    return None


def command_uses_dangerous_name(command: str) -> str | None:
    try:
        operations = bash_command_operations(command, redirects=True) or [shlex.split(command)]
    except ValueError:
        return None
    for tokens in operations:
        if tokens and tokens[0] in DANGEROUS_COMMAND_NAMES:
            return tokens[0]
    return None


def command_is_dangerous(command: str) -> str | None:
    dangerous_name = command_uses_dangerous_name(command)
    if dangerous_name:
        return dangerous_name
    if DANGEROUS_RM_ROOT.search(command):
        return "rm"
    return None


def command_escapes_workspace(command: str) -> str | None:
    for candidate in _command_paths(command):
        if candidate == "/dev/null":
            continue
        if ".." in Path(candidate).parts:
            return "parent traversal"
        if Path(candidate).is_absolute() and not Path(candidate).resolve().is_relative_to(workspace_root()):
            return "absolute path outside workspace"
    return None


def command_preflight(command: str) -> Result | None:
    """The same deterministic restrictions run before approval and execution."""
    subject = command_is_dangerous(command)
    code, next_step = "blocked_command", "Use a workspace-scoped operation without privileged or destructive system commands."
    if not subject:
        for candidate in _command_paths(command):
            if candidate != "/dev/null" and (".." in Path(candidate).parts or not (workspace_root() / candidate).resolve().is_relative_to(workspace_root())):
                subject = candidate
                code, next_step = "workspace_escape", "Use a path inside the current workspace, or have the user open the intended workspace."
                break
    if not subject:
        subject = command_references_ignored_path(command)
        code, next_step = "ignored_path", "Use non-sensitive workspace files; read(path=\".\") discovers files without internal state or credentials."
    if subject:
        return Result.failure(
            f"Command blocked by workspace policy: {subject}. {next_step} Approval or repeating this command will not bypass this restriction.",
            code=code, origin="workspace_policy", subject=subject, next_step=next_step,
        )
    return None


@tool
def task_output(
    context: ToolContext,
    task_id: str | None = None,
    timeout_seconds: Annotated[float, Field(ge=0, le=30)] = 0,
) -> ToolResult:
    """Inspect a background bash task, or list this host's tasks when task_id is omitted. Optionally wait up to 30s for completion; cancelling this wait leaves the task running. Returns current bounded output tails, status, exit code, and output: references for paged logs via read. Handles do not survive a host restart."""
    return run_task_output(
        task_id, timeout_seconds, cancellation=context.cancellation,
    ).to_tool_result()


@tool
def task_stop(task_id: str) -> ToolResult:
    """Stop and reap a background bash task and its ordinary descendants. Only accepts a task_id returned by this host; repeated stops are safe. Logs remain readable."""
    return run_task_stop(task_id).to_tool_result()


def run_bash(
    command: str,
    timeout_seconds: float = 300,
    *,
    cancellation: CancellationToken | None = None,
    call_id: str = "",
    run_in_background: bool = False,
) -> Result:
    if not 0 < timeout_seconds <= 86400:
        return Result.failure(
            "timeout_seconds must be between 0 and 86400", code="invalid_timeout"
        )
    blocked = command_preflight(command)
    if blocked is not None:
        return blocked
    from penhin.auth.secrets import redact_text

    workspace = current_workspace()
    cancellation = cancellation or CancellationToken()
    cancellation.check()
    try:
        task = workspace.processes.start(
            command, timeout_seconds, background=run_in_background,
            call_id=call_id, on_output=workspace.on_output,
            on_command=workspace.on_command,
        )
    except (OSError, RuntimeError) as error:
        return Result.failure(redact_text(str(error)), code="command_start_failed")
    try:
        cancellation.check()
        if not run_in_background:
            task.wait(cancellation=cancellation)
        return task.result()
    except BaseException:
        task.stop()
        raise
    finally:
        if not run_in_background:
            workspace.processes.release(task)


def run_task_output(
    task_id: str | None = None,
    timeout_seconds: float = 0,
    *,
    cancellation: CancellationToken | None = None,
) -> Result:
    if not 0 <= timeout_seconds <= 30:
        return Result.failure("timeout_seconds must be between 0 and 30", code="invalid_timeout")
    cancellation = cancellation or CancellationToken()
    cancellation.check()
    processes = current_workspace().processes
    if task_id is None:
        return Result.success(data={"tasks": processes.tasks()})
    task = processes.get(task_id)
    if task is None:
        return Result.failure(
            "Task unavailable in this host. Handles expire on restart; no command was restarted.",
            code="task_unavailable",
        )
    task.wait(timeout_seconds, cancellation)
    return task.result()


def run_task_stop(task_id: str) -> Result:
    task = current_workspace().processes.get(task_id)
    if task is None:
        return Result.failure(
            "Task unavailable in this host. Handles expire on restart; no command was restarted.",
            code="task_unavailable",
        )
    task.stop()
    return task.result()
