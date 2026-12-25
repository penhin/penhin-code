"""Foreground shell tool, command restrictions and review policy."""

import re
import shlex
import subprocess
from pathlib import Path
from typing import Annotated

from penhin import CancellationToken, ToolContext, ToolResult, tool
from pydantic import Field
from penhin_code.result import Result
from penhin_code.tools.files import ordinary_shell_target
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


def _shell_lexer(command: str):
    lexer = shlex.shlex(command, posix=True, punctuation_chars=";|&<>()\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    return lexer


def _preflight_operations(command: str) -> list[list[str]]:
    """Keep literal operands from complex commands for denials only."""
    operations: list[list[str]] = [[]]
    try:
        for token in _shell_lexer(command):
            if token == "<<":
                break  # A heredoc body is data, not a list of paths.
            if re.fullmatch(r"[;|&()\n]+", token):
                if operations[-1]:
                    operations.append([])
            else:
                operations[-1].append(token)
    except ValueError:
        pass  # Still check operands already seen before an unmatched quote.
    return [op for op in operations if op]


def bash_command_operations(command: str, *, redirects: bool = False) -> list[list[str]] | None:
    """Only a fully recognized, static shell expression can qualify for local approval."""
    if any(char in command for char in ("\n", "`", "$", "(", ")")):
        return None
    try:
        tokens = list(_shell_lexer(command))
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
        elif token in {">&", "<&"} and index + 1 < len(tokens):
            target = tokens[index + 1]
            if not target.isdigit() and target != "-":
                paths.append(target)
            index += 2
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


def _command_paths(operations: list[list[str]]) -> list[str]:
    return [path for tokens in operations for path in _operation_paths(tokens)]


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
    operations = _preflight_operations(command)
    return _ignored_target(operations, _command_paths(operations))


def _ignored_target(operations: list[list[str]], paths: list[str]) -> str | None:
    for tokens in operations:
        name = Path(tokens[0]).name
        if name in {"keyring", "secret-tool", "cmdkey", "credentialmanager"} or name == "security" and "find-generic-password" in tokens:
            return "credential access"
        if name.startswith("python") and "-c" in tokens:
            index = tokens.index("-c") + 1
            if index < len(tokens) and SENSITIVE_CREDENTIAL_COMMAND.search(tokens[index]) and "get_password" in tokens[index]:
                return "credential access"
    for candidate in paths:
        resolved = (workspace_root() / candidate).resolve()
        parts = Path(candidate).parts
        if resolved.is_relative_to(workspace_root()):
            parts += resolved.relative_to(workspace_root()).parts
        if any(part in PROTECTED_PATH_PARTS or part.startswith(".env.") for part in parts):
            return candidate
    return None


def command_is_dangerous(command: str) -> str | None:
    return _dangerous_command(command, _preflight_operations(command))


def _dangerous_command(command: str, operations: list[list[str]]) -> str | None:
    for tokens in operations:
        if tokens[0] in DANGEROUS_COMMAND_NAMES:
            return tokens[0]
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
    operations = _preflight_operations(command)
    paths = _command_paths(operations)
    subject = _dangerous_command(command, operations)
    code, next_step = "blocked_command", "Use a workspace-scoped operation without privileged or destructive system commands."
    if not subject:
        for candidate in paths:
            if candidate != "/dev/null" and (".." in Path(candidate).parts or not (workspace_root() / candidate).resolve().is_relative_to(workspace_root())):
                subject = candidate
                code, next_step = "workspace_escape", "Use a path inside the current workspace, or have the user open the intended workspace."
                break
    if not subject:
        subject = _ignored_target(operations, paths)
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


# Syntax describes composition, not the effects of an arbitrary executable.
# Display utilities only select inputs and format stdout. For multi-purpose
# tools, recognize read-only interfaces separately from paths and pipelines.
_DISPLAY_ONLY = frozenset({"cat", "echo", "head", "nl", "od", "pwd", "stat"})
_READ_OPTIONS = {
    "ls": r"-[aAlh1FirtRSd]+|--(?:all|almost-all|human-readable|color(?:=auto)?)",
    "tail": r"-[qvnc0-9]+|--(?:lines|bytes)(?:=[0-9]+)?",
    "wc": r"-[clLmw]+|--(?:lines|words|bytes|chars)",
    "du": r"-[ahksm0]+|--(?:summarize|human-readable|max-depth=[0-9]+)",
    "which": r"-a",
    "diff": r"-[abBicqrstuUw0-9]+|--(?:brief|recursive|unified)",
    "sort": r"-[bdfghinrRsuVz]+|--(?:reverse|unique|numeric-sort)",
    "uniq": r"-[cdiu]+",
    "grep": r"-[aAbBcCEFhilLmnoqrsvwx0-9]+|--(?:line-number|ignore-case|fixed-strings|count)",
    "rg": r"-[aAbBcCEFghilmnosStuvwx0-9]+|--(?:fixed-strings|line-number|count|glob|type|no-heading|ignore-case|files-with-matches|max-depth)",
    "find": r"-(?:maxdepth|mindepth|type|i?name|i?path|prune|print0?|empty|o|not|a)",
    "git status": r"-[sb]+|--(?:short|branch|porcelain(?:=v[12])?)",
    "git diff": r"-[bswU0-9]+|--(?:shortstat|stat|name-only|name-status|staged|cached|check|no-color)",
    "git log": r"-[0-9]+|-n[0-9]*|-p|--(?:oneline|stat|name-only|name-status|graph|all|decorate|no-color|max-count=[0-9]+)",
    "git show": r"-[sp]|--(?:oneline|stat|name-only|name-status|no-patch|no-color)",
    "git ls-files": r"-[czmos]+|--(?:cached|modified|others|exclude-standard)",
}


def _local_query(tokens: list[str]) -> bool:
    """Each stage must be a known reader, with no file output or executable argument."""
    name, *args = tokens
    if name in _DISPLAY_ONLY:
        return True
    if name in {"[", "test"}:
        if name == "[":
            if args[-1:] != ["]"]:
                return False
            args = args[:-1]
        return len(args) == 2 and args[0] in {"-d", "-e", "-f", "-r", "-s"}
    if name in {"node", "python", "python3"}:
        return args == ["--version"]
    if " " in name:
        return False
    if name == "git" and args:
        name = f"{name} {args.pop(0)}"
        if name == "git branch":
            return args == ["--show-current"]
        if any(":" in arg for arg in args):
            return False
    if name == "sed":
        # Restrict the embedded language to printing a line or range.
        return (len(args) >= 2 and args[0] == "-n"
                and bool(re.fullmatch(r"[0-9]+(?:,[0-9]+)?p", args[1]))
                and all(not arg.startswith("-") for arg in args[2:]))
    options = _READ_OPTIONS.get(name)
    if options is None:
        return False
    # uniq can write its second positional argument.
    if name == "uniq":
        if "--" in args or sum(not arg.startswith("-") or arg == "-" for arg in args) > 1:
            return False
    return all(not arg.startswith("-") or arg in {"-", "--"} or re.fullmatch(options, arg) for arg in args)


def _auto_operation(tokens: list[str]) -> bool:
    name, *args = tokens
    if name == "printf":
        # Bash printf can assign shell variables with -v or %n.
        return bool(args) and not args[0].startswith("-") and bool(re.fullmatch(r"(?:[^%]|%[s%])*", args[0]))
    if name == "mkdir" and args[:1] == ["-p"]:
        args = args[1:]
    if not args or any(not arg or arg.startswith("-") for arg in args):
        return False
    if name in {"touch", "mkdir"}:
        return all(ordinary_shell_target(arg, directory=name == "mkdir") for arg in args)
    if name == "cp" and len(args) == 2:
        return all(ordinary_shell_target(arg) for arg in args)
    return False


def _local_stage(tokens: list[str], allow_edits: bool) -> bool:
    """Check the operation and every redirection independently."""
    args = []
    words = iter(tokens)
    for token in words:
        if token in {"<", ">", ">>", ">&", "<&"}:
            target = next(words, None)
            if not args or not target:
                return False
            if token == "<" and not target.startswith("-"):
                continue
            if token in {">", ">>"}:
                if target == "/dev/null" or (allow_edits and ordinary_shell_target(target)):
                    continue
            if token in {">&", "<&"} and target in {"0", "1", "2"}:
                continue
            return False
        args.append(token)
    return bool(args) and (_local_query(args) or allow_edits and _auto_operation(args))


def _local_branches(command: str, operations: list[list[str]], allow_edits: bool) -> bool:
    """Inspect both branches of static conditionals. Never evaluate a test to skip a branch."""
    clauses = re.split(r"&&|\|\||[;|]", command)
    if len(clauses) != len(operations):
        return False
    stack = []
    for raw, tokens in zip(clauses, operations):
        word = tokens[0]
        if word in {"if", "then", "else", "elif", "fi"}:
            if raw.strip().split(maxsplit=1)[0] != word:
                return False  # A quoted keyword names an executable.
            if word == "if":
                stack.append("if")
            elif word == "then" and stack and stack[-1] == "if":
                stack[-1] = "then"
            elif word in {"elif", "else"} and stack and stack[-1] == "then":
                stack[-1] = "if" if word == "elif" else "else"
            elif word == "fi" and len(tokens) == 1 and stack and stack[-1] != "if":
                stack.pop()
                continue
            else:
                return False
            tokens = tokens[1:]
        if not tokens or not _local_stage(tokens, allow_edits):
            return False
    return not stack


def approval_parts(command: str, *, allow_edits: bool = False) -> tuple[str, ...] | None:
    """Empty means all stages qualify locally. None means review the entire command."""
    if not command or len(command) > 1_000 or SHELL_PATH is None:
        return None
    if Path(SHELL_PATH).name.lower().removesuffix(".exe") not in {"sh", "bash", "dash"}:
        return None
    # Escapes inside a single-quoted string stay literal. Do not split quoted operators.
    literal = re.sub(r"'[^';&|<>]*'", "q", command)
    bare = re.sub(r'"[^";&|<>]*"', "q", literal)
    bare = re.sub(r"(?<!\S)[\[\]](?=\s|;|$)", "", bare)
    if "\\" in literal or re.search(r"""[#*?{}\[\]'"\r]""", bare):
        return None
    operations = bash_command_operations(command, redirects=True)
    if not operations:
        return None
    if any(tokens[0] in {"if", "then", "elif", "else", "fi"} for tokens in operations):
        return () if _local_branches(command, operations, allow_edits) else None
    local = [_local_stage(tokens, allow_edits) for tokens in operations]
    if all(local):
        return ()
    if "<" in command or ">" in command:
        return None  # Never borrow a grant for redirected input or output.
    parts = re.split(r"&&|\|\||;", command)
    if len(parts) < 2 or len(parts) != len(operations):
        return None
    pending = []
    for raw, tokens, allowed in zip(parts, operations, local):
        name = tokens[0]
        if not re.fullmatch(r"[\w./+-]+", name) or name in _SHELL_CONTEXT:
            return None
        if name == "printf" and any(arg.startswith("-v") or "%" in arg for arg in tokens[1:]):
            return None
        if not allowed:
            pending.append(raw.strip(" \t"))
    return tuple(dict.fromkeys(pending))
