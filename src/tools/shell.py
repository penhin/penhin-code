"""Shell tool contracts, command restrictions, and managed process access."""

import re
import json
from dataclasses import dataclass
import shlex
from pathlib import Path
from typing import Annotated

from penhin import CancellationToken, ToolContext, ToolResult, safe_value, tool
from pydantic import Field
from penhin_code.result import Result
from penhin_code.tools.workspace import (
    current_workspace,
    workspace_root,
)


USAGE_INSTRUCTIONS = (
    "Shell commands start in the workspace root and run without an OS sandbox.\n"
    "Run tests as a standalone command, e.g. python -m pytest -q tests/test_example.py. "
    "Avoid 2>&1, pipes to head/tail and trailing commands that can hide failures or change the exit code. "
    "Bash returns stdout in value.message and stderr in value.error. If truncated, use read on "
    "value.data.stdout_output.output or value.data.stderr_output.output before rerunning. "
    "Only say you opened a saved log if you actually called read on it.\n"
    "Verify background services with a real request and stop them when no longer needed."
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


TOOLS = (bash, task_output, task_stop)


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
        with workspace.writing(cancellation):
            task = workspace.processes.start(
                command, timeout_seconds, background=run_in_background,
                call_id=call_id, on_output=workspace.on_output,
                on_command=workspace.on_command,
            )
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
    except (OSError, RuntimeError) as error:
        return Result.failure(redact_text(str(error)), code="command_start_failed")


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


SAFE_SINGLE_WORD_PREFIXES = {
    "grep",
    "ls",
    "pwd",
    "pytest",
    "rg",
}

SAFE_TWO_WORD_PREFIXES = {
    ("git", "diff"),
    ("git", "log"),
    ("git", "show"),
    ("git", "status"),
    ("python", "-m"),
    ("python3", "-m"),
}

def suggest_bash_prefix(command: str) -> str | None:
    operations = bash_command_operations(command)
    if operations is None or len(operations) != 1:
        return None
    tokens = operations[0]

    if len(tokens) >= 2 and tuple(tokens[:2]) in SAFE_TWO_WORD_PREFIXES:
        if tokens[:2] in (["python", "-m"], ["python3", "-m"]):
            if len(tokens) >= 3 and tokens[2] == "pytest":
                return " ".join(tokens[:3]) + ":*"
            return None
        return " ".join(tokens[:2]) + ":*"

    if tokens[0] in SAFE_SINGLE_WORD_PREFIXES:
        return tokens[0] + ":*"

    return None


def bash_prefix_matches(command: str, prefix_rule: str) -> bool:
    if not prefix_rule.endswith(":*"):
        return command.strip() == prefix_rule.strip()

    operations = bash_command_operations(command)
    if operations is None or len(operations) != 1:
        return False

    prefix = prefix_rule[:-2].strip()
    normalized_command = " ".join(operations[0])
    return normalized_command == prefix or normalized_command.startswith(prefix + " ")


ALLOW = "ALLOW"
ASK_USER = "ASK_USER"
REVIEW_SYSTEM = (
    "You review a single developer shell command for automatic execution. "
    "Reply with exactly ALLOW only when it is clearly routine and low risk. "
    "Reply ASK_USER for uncertainty, writes, network access, credentials, destructive actions, "
    "or anything outside routine local development checks."
)


@dataclass(frozen=True)
class ReviewDecision:
    decision: str
    evidence: str


def review_bash(command: object, runtime=None) -> ReviewDecision:
    """Return an ephemeral decision; never persist or grant a session approval."""
    if not isinstance(command, str) or not command.strip() or len(command) > 1_000:
        return ReviewDecision(ASK_USER, "invalid_or_oversized")
    operations = bash_command_operations(command)
    if operations is None:
        return ReviewDecision(ASK_USER, "compound_or_unsupported")
    if command_preflight(command) is not None:
        return ReviewDecision(ASK_USER, "high_risk_static")
    if readonly_command_is_allowed(command):
        return ReviewDecision(ALLOW, "static_readonly")
    if len(operations) != 1 or operations[0][0] in READONLY_COMMANDS:
        return ReviewDecision(ASK_USER, "unsupported_arguments")
    try:
        if runtime is None:
            return ReviewDecision(ASK_USER, "reviewer_unavailable")
        text = runtime.generate_text(
            system=REVIEW_SYSTEM,
            prompt=f"Command summary: {json.dumps(safe_value({'command': command}), ensure_ascii=False)}",
            max_tokens=8,
        ).strip()
    except Exception:
        return ReviewDecision(ASK_USER, "reviewer_unavailable")
    return ReviewDecision(ALLOW if text == ALLOW else ASK_USER, "semantic" if text in {ALLOW, ASK_USER} else "reviewer_uncertain")


READONLY_COMMANDS = {"cat", "cd", "echo", "find", "git", "grep", "head", "ls", "pwd", "pytest", "rg", "sed", "tail", "wc", "python", "python3", ".venv/bin/python"}
READONLY_GIT_SUBCOMMANDS = {"diff", "grep", "log", "show", "status"}


def _known_flags(args, short: str, long: set[str], values: set[str] = frozenset()) -> bool:
    """Accept only documented inspection flags; unknown variants need review."""
    pending = False
    for arg in args:
        if pending:
            pending = False
        elif arg == "--":
            return True
        elif arg in values:
            pending = True
        elif arg.startswith("--"):
            name, separator, _value = arg.partition("=")
            if name not in long and not (separator and name in values):
                return False
        elif arg.startswith("-") and arg != "-":
            if not all(char in short or char.isdigit() for char in arg[1:]):
                return False
    return not pending


def _routine_operation(tokens: list[str]) -> bool:
    name, args = tokens[0], tokens[1:]
    if name in {"python", "python3", ".venv/bin/python"}:
        return args in (["--version"], ["-V"]) or len(args) >= 2 and args[0] == "-m" and args[1] in {"pytest", "unittest"}
    if name == "echo":
        return True
    if name == "cd":
        return len(args) == 1 and not args[0].startswith("-")
    if name == "pytest":
        return True  # Local test execution is routine; it still runs project code.
    if name == "git":
        return bool(args) and args[0] in READONLY_GIT_SUBCOMMANDS and _known_flags(
            args[1:], "psbuzUnwMCRrh", {"--short", "--stat", "--numstat", "--name-only", "--name-status", "--cached", "--staged", "--check", "--oneline", "--no-pager", "--no-ext-diff", "--no-textconv", "--color", "--no-color", "--patch", "--quiet", "--exit-code", "--all", "--porcelain"},
            {"-n", "-U", "-S", "-G", "--max-count", "--format", "--pretty", "--porcelain", "--color"},
        )
    if name == "find":
        predicates = {"-type", "-name", "-iname", "-path", "-ipath", "-maxdepth", "-mindepth"}
        pending = False
        for arg in args:
            if pending:
                pending = False
            elif arg in predicates:
                pending = True
            elif arg.startswith("-") and arg not in {"-not", "-a", "-o", "-print", "-print0", "-prune"}:
                return False
        return not pending
    if name == "sed":
        # Only simple line selection, not sed's write/execute/in-place language.
        return len(args) >= 2 and args[0] == "-n" and bool(re.fullmatch(r"\d+(?:,\$|,\d+)?p", args[1])) and all(not arg.startswith("-") for arg in args[2:])
    flags = {
        "ls": ("alhAFRdSrt1", {"--all", "--almost-all", "--human-readable", "--recursive", "--directory"}, set()),
        "pwd": ("LP", set(), set()),
        "cat": ("nbsETvA", {"--number", "--show-all"}, set()),
        "head": ("ncvq", {"--quiet", "--verbose"}, {"-n", "-c", "--lines", "--bytes"}),
        "tail": ("ncvq", {"--quiet", "--verbose"}, {"-n", "-c", "--lines", "--bytes"}),
        "wc": ("lwmcL", {"--lines", "--words", "--chars", "--bytes"}, set()),
        "rg": ("nilsoqvFwcxHNrU", {"--files", "--hidden", "--line-number", "--count", "--files-with-matches", "--fixed-strings", "--no-heading", "--ignore-case", "--no-ignore", "--no-messages"}, {"-e", "-f", "-g", "-t", "-A", "-B", "-C", "-m", "--glob", "--iglob", "--regexp", "--file", "--type", "--max-count", "--max-depth"}),
        "grep": ("nilsqvFwcxHrRE", {"--line-number", "--count", "--fixed-strings", "--recursive", "--ignore-case"}, {"-e", "-f", "-A", "-B", "-C", "-m", "--regexp", "--file", "--include", "--exclude", "--exclude-dir"}),
    }
    return name in flags and _known_flags(args, *flags[name])


def readonly_command_is_allowed(command: str) -> bool:
    operations = bash_command_operations(command)
    return bool(operations) and all(_routine_operation(tokens) for tokens in operations)
