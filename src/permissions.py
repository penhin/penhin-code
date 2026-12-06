"""Permission modes, session grants, shell approval rules, and automatic review."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from enum import Enum

from penhin import Permission, Tool, redact_text, safe_value
from penhin_code.tools.shell import bash_command_operations, command_preflight


class PermissionMode(str, Enum):
    DEFAULT = "default"
    AUTO_REVIEW = "auto-review"
    FULL_ACCESS = "full-access"


PERMISSION_MODES = {m.value for m in PermissionMode}
PERMISSION_CYCLE = tuple(mode.value for mode in PermissionMode)


def normalize_permission_mode(mode: str) -> PermissionMode:
    try:
        return PermissionMode(mode.strip().lower())
    except ValueError:
        raise ValueError(f"Unknown permission mode: {mode}") from None


def _approval_key(tool: Tool, arguments: dict) -> str:
    digest = hashlib.sha256(json.dumps(arguments, sort_keys=True).encode()).hexdigest()
    return f"{tool.name}:{tool.fingerprint}:{digest}"


@dataclass
class ApprovalFlow:
    approved: set[str] = field(default_factory=set)
    bash_prefixes: set[str] = field(default_factory=set)

    def approve(self, tool: Tool, arguments: dict) -> None:
        self.approved.add(_approval_key(tool, arguments))

    def is_approved(self, tool: Tool, arguments: dict) -> bool:
        if _approval_key(tool, arguments) in self.approved:
            return True
        return tool.name == "bash" and any(
            bash_prefix_matches(str(arguments.get("command", "")), prefix)
            for prefix in self.bash_prefixes
        )

    def permission(
        self,
        tool: Tool,
        arguments: dict,
        *,
        mode: str,
        planning_active: bool,
        runtime,
        workspace,
    ) -> Permission:
        """Apply execution rules and prepare the durable approval request."""
        if planning_active and tool.name not in {"read", "ask_user"}:
            return Permission("deny", "Implementation waits for final plan approval")
        if tool.name == "bash":
            blocked = command_preflight(arguments.get("command", ""))
            if blocked is not None:
                return Permission("deny", blocked.to_tool_result().value)
        if (
            tool.name in {"read", "ask_user", "task_output"}
            or mode == "auto-review" and tool.name == "task_stop"
            or mode == "full-access"
            or self.is_approved(tool, arguments)
        ):
            return Permission()
        if mode == "auto-review" and tool.name == "bash":
            if review_bash(arguments.get("command"), runtime).decision == ALLOW:
                return Permission()
        preview = ""
        if tool.name == "edit":
            from penhin_code.tools.files import edit_preview
            from penhin_code.tools.outputs import bound_text

            try:
                preview = redact_text(edit_preview(arguments))
                if len(preview.encode("utf-8")) > 12_000:
                    saved = workspace.outputs.save(preview)
                    preview = (
                        bound_text(preview, max_bytes=12_000).text
                        + f"\nFull diff: {saved['output']}"
                    )
            except (OSError, ValueError, KeyError, TypeError) as error:
                from penhin_code.result import Result

                return Permission("deny", Result.failure(
                    f"File change cannot be applied: {redact_text(str(error))}. Read the affected files and prepare a new change; repeating or approving this request will not fix it.",
                    code="invalid_edit", origin="edit_preflight",
                    next_step="Read current files, refresh snapshots and submit a corrected edit. creates requires a new path.",
                ).to_tool_result().value)
        return Permission(
            "wait",
            {
                "tool": tool.name,
                "arguments": arguments,
                "fingerprint": tool.fingerprint,
                "preview": preview,
            },
        )

    @staticmethod
    def request(payload: dict) -> tuple[str, tuple[tuple[str, str], ...]]:
        """Present an existing request without regenerating its saved preview."""
        from penhin_code.tools.outputs import bound_text

        message = payload.get("preview") or bound_text(
            json.dumps(
                safe_value({key: payload[key] for key in ("tool", "arguments")}),
                ensure_ascii=False,
                indent=2,
            ),
            max_bytes=12_000,
        ).text
        options = (
            ("1", "allow once"),
            ("2", "allow this invocation for this session"),
        )
        prefix = (
            suggest_bash_prefix(str(payload["arguments"].get("command", "")))
            if payload["tool"] == "bash"
            else None
        )
        if prefix:
            options += (("3", f"allow command prefix this session: {prefix}"),)
        options += (("4", "reject"),)
        return message, options

    def answer(self, payload: dict, reply: str, tools) -> bool:
        """Validate a reply and retain grants only for the current tool contract."""
        name, arguments = payload["tool"], payload["arguments"]
        current = next((tool for tool in tools if tool.name == name), None)
        same_contract = current is not None and current.fingerprint == payload.get(
            "fingerprint"
        )
        if reply in {"2", "ys"}:
            if same_contract:
                self.approve(current, arguments)
        elif (
            reply in {"3", "yp"}
            and name == "bash"
            and (prefix := suggest_bash_prefix(arguments["command"]))
        ):
            if same_contract:
                self.bash_prefixes.add(prefix)
        elif reply not in {"1", "y", "4", "n"}:
            raise ValueError("Choose one of the offered approval options")
        return reply not in {"4", "n"}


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
