"""Foreground shell tool, command restrictions and review policy."""

import re
import json
from dataclasses import dataclass
import shlex
import subprocess
from pathlib import Path
from typing import Annotated

from penhin import CancellationToken, ToolContext, ToolResult, safe_value, tool
from pydantic import Field
from penhin_code.result import Result
from penhin_code.tools.outputs import MAX_TOOL_OUTPUT_LINES
from penhin_code.tools.processes import SHELL_NAME, SHELL_PATH, run_command
from penhin_code.tools.workspace import (
    current_workspace,
    workspace_root,
)


USAGE_INSTRUCTIONS = (
    "Shell commands start in the workspace root and run without an OS sandbox.\n"
    'Run tests directly, e.g. bash(command="python -m pytest -q tests/test_example.py", tail_lines=20). '
    "Avoid 2>&1, pipes to head/tail and trailing commands that can hide failures or change the exit code. "
    "Bash returns stdout in value.message and stderr in value.error. If truncated, use read on "
    "value.data.stdout_output.output or value.data.stderr_output.output before rerunning. "
    "Only say you opened a saved log if you actually called read on it.\n"
    "For a service check, start, probe and stop the service in one script with cleanup in finally. "
    "Check optional tools when needed. For services across calls, look for tmux or PowerShell Start-Process. "
    "Use unique names or saved process IDs. Probe readiness and clean up only your own jobs."
)


TIMEOUT_GUIDANCE = (
    "The command may have partially completed. Inspect its effects before retrying. "
    "Narrow the check and run it directly with verbose output and a short timeout. "
    "Avoid piping through tail, which waits for the command to finish."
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


# Bind saved approvals to the interpreter without publishing its full path to the model.
@tool(version=f"5/{SHELL_PATH}", description=(
    f"Run a foreground command with {SHELL_NAME} in the workspace and wait for exit "
    "(default 300s, maximum 86400s). Use tail_lines to limit each returned stream without piping. "
    "Read saved logs via output: references, up to 32 MiB per stream."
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


TOOLS = (bash,)


def _runs_tests(words: list[str]) -> bool:
    index = 0
    while index < len(words) and re.match(r"\w+=", words[index]):
        index += 1
    if words[index:index + 1] == ["timeout"]:
        index += 2
    if words[index:index + 2] in (["uv", "run"], ["poetry", "run"]):
        index += 2
    if index >= len(words):
        return False
    name = Path(words[index].strip("\"'")).name.lower().removesuffix(".exe")
    args = words[index + 1:index + 3]
    if re.fullmatch(r"python[.\d]*|py", name):
        return args in (["-m", "pytest"], ["-m", "unittest"])
    if name in {"npm", "pnpm", "yarn", "bun", "go", "cargo", "dotnet"}:
        return args[:1] == ["test"] or args == ["run", "test"]
    return name in {"pytest", "py.test"}


# Skip quoted text, escapes and comments before looking for a pipe. Descriptor
# duplication such as 2>&1 stays with the command on the left of the pipe.
_SHELL_BOUNDARIES = re.compile(
    r"""\\[\s\S]|'[^']*'|"(?:\\.|[^"\\])*"|(?<!\S)#[^\n]*"""
    r"""|(?P<op>\|\||\|&?|&&|(?<![<>])&(?!>)|[;()\n])"""
)


def has_test_pipeline(command: str) -> bool:
    """Recognize common piped test commands for diagnostics only, never for authorization."""
    if "|" not in command:
        return False
    start = 0
    for match in _SHELL_BOUNDARIES.finditer(command):
        if not (op := match["op"]):
            continue
        if op in {"|", "|&"}:
            try:
                words = shlex.split(command[start:match.start()], posix=False)
            except ValueError:
                return False
            if _runs_tests(words):
                return True
        start = match.end()
    return False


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
                tail_lines=tail_lines, test_pipeline=has_test_pipeline(command),
            )
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        return Result.failure(redact_text(str(error)), code="command_failed")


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


PYTHON_COMMANDS = {"python", "python3", ".venv/bin/python", ".venv/Scripts/python.exe"}
READONLY_COMMANDS = {"cat", "cd", "echo", "find", "git", "grep", "head", "ls", "pwd", "pytest", "rg", "sed", "tail", "wc"} | PYTHON_COMMANDS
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
    if name in PYTHON_COMMANDS:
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
