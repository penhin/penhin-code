"""Foreground shell tool, command restrictions and review policy."""

import re
import shlex
import subprocess
from pathlib import Path
from typing import Annotated

from penhin import CancellationToken, ToolContext, ToolResult, tool
from pydantic import Field
from penhin_code.result import Result
from penhin_code.tools.outputs import MAX_TOOL_OUTPUT_LINES
from penhin_code.tools.processes import SHELL_NAME, SHELL_PATH, run_command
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
        lexer.commenters = ""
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


# Bind saved approvals to the interpreter without publishing its full path to the model.
@tool(version=f"5/{SHELL_PATH}", description=(
    f"Run a foreground command with {SHELL_NAME} in the workspace root without an OS sandbox. "
    "Returns stdout, stderr and returncode. tail_lines limits each preview. "
    "Use read on output: references for truncated logs."
))
def bash(
    command: str,
    context: ToolContext,
    timeout_seconds: Annotated[float, Field(gt=0, le=86400)] = 300,
    tail_lines: Annotated[int, Field(strict=True, ge=1, le=MAX_TOOL_OUTPUT_LINES)] = MAX_TOOL_OUTPUT_LINES,
) -> ToolResult:
    return run_bash(
        command,
        timeout_seconds,
        tail_lines=tail_lines,
        cancellation=context.cancellation,
        call_id=context.invocation_id,
    ).to_tool_result()


def required_check_tool(command: str):
    # A pending approval must never survive a change to the shell or the assigned command.
    @tool(version=f"1/{SHELL_PATH}/{command}")
    def run_required_check(context: ToolContext) -> ToolResult:
        """Run the assigned standalone verification from the workspace root. Takes no arguments."""
        return run_bash(command, cancellation=context.cancellation, call_id=context.invocation_id).to_tool_result()

    return run_required_check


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


def command_preflight(command: str) -> Result | None:
    """The same deterministic restrictions run before approval and execution."""
    if SHELL_PATH is None:
        return Result.failure(
            "No usable shell. Set shell_path in ~/.penhin/config.json to an absolute executable "
            "path or remove the setting for automatic discovery, then restart.",
            code="shell_unavailable",
        )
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


def run_bash(
    command: str,
    timeout_seconds: float = 300,
    *,
    tail_lines: int = MAX_TOOL_OUTPUT_LINES,
    cancellation: CancellationToken | None = None,
    call_id: str = "",
) -> Result:
    if not 0 < timeout_seconds <= 86400:
        return Result.failure(
            "timeout_seconds must be between 0 and 86400", code="invalid_timeout"
        )
    if type(tail_lines) is not int or not 1 <= tail_lines <= MAX_TOOL_OUTPUT_LINES:
        return Result.failure(
            f"tail_lines must be an integer between 1 and {MAX_TOOL_OUTPUT_LINES}",
            code="invalid_tail_lines",
        )
    blocked = command_preflight(command)
    if blocked is not None:
        return blocked
    from penhin.auth.secrets import redact_text

    workspace = current_workspace()
    cancellation = cancellation or CancellationToken()
    cancellation.check()
    try:
        with workspace.writing(cancellation):
            return run_command(
                workspace, command, timeout_seconds, cancellation, call_id,
                tail_lines=tail_lines,
            )
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        return Result.failure(redact_text(str(error)), code="command_failed")


# A preceding shell built-in can change the meaning of a later command.
_SHELL_CONTEXT = frozenset("""
    . alias bind builtin cd command declare dirs enable eval exec export getopts
    hash let local mapfile popd pushd read readarray readonly set shift shopt
    if then else elif fi case esac do done for in while until select time coproc function
    source trap typeset ulimit umask unalias unset
""".split())


def _local_query(tokens: list[str]) -> bool:
    """Small, offline shortcut for common inspection commands."""
    name, *args = tokens
    if name == "echo":
        return True
    if name == "git":
        if args == ["branch", "--show-current"]:
            return True
        return bool(args) and args[0] in {"status", "diff", "log"} and all(
            (not arg.startswith("-") and ":" not in arg)
            or arg in {"--", "-s", "-b", "--short", "--porcelain", "--stat", "--name-only",
                       "--name-status", "--oneline", "--staged", "--cached", "--check"}
            or re.fullmatch(r"-[0-9]+", arg)
            for arg in args[1:]
        )
    if name in {"pwd", "ls", "cat", "head", "tail", "wc", "rg", "grep"}:
        return all(not arg.startswith("-") or re.fullmatch(r"-[alhnciw0-9]+", arg) for arg in args)
    return False


def approval_parts(command: str) -> tuple[str, ...] | None:
    """Empty means all local queries. None means review the entire command."""
    if not command or len(command) > 1_000 or SHELL_PATH is None:
        return None
    if Path(SHELL_PATH).name.lower().removesuffix(".exe") not in {"sh", "bash", "dash"}:
        return None
    # shlex drops quotes. Refuse to split quoted operators, escapes or expansions.
    bare = re.sub(r"'[^';&|<>]*'|\"[^\";&|<>]*\"", "", command)
    if "\\" in command or re.search(r"""[#*?{}\[\]'"\r]""", bare):
        return None
    operations = bash_command_operations(command)
    if not operations:
        return None
    if all(_local_query(tokens) for tokens in operations):
        return ()
    parts = re.split(r"&&|\|\||;", command)
    if len(parts) < 2 or len(parts) != len(operations):
        return None
    pending = []
    for raw, tokens in zip(parts, operations):
        name = tokens[0]
        if not re.fullmatch(r"[\w./+-]+", name) or name in _SHELL_CONTEXT:
            return None
        if name == "printf" and any(arg.startswith("-v") or "%" in arg for arg in tokens[1:]):
            return None
        if not _local_query(tokens):
            pending.append(raw.strip(" \t"))
    return tuple(dict.fromkeys(pending))
