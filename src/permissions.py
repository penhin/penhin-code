"""Permission modes, session grants, shell approval rules, and automatic review."""

from __future__ import annotations

import hashlib
import json
import shlex
from dataclasses import dataclass, field
from enum import Enum

from penhin import Permission, Tool, redact_text, safe_value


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
        if mode == "auto-review" and tool.name == "edit":
            return Permission("deny", "Denied by permission policy")
        if (
            tool.name in {"read", "ask_user"}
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
                preview = f"Preview unavailable: {redact_text(str(error))}"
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

UNSAFE_SHELL_OPERATORS = {"&&", "||", ";", "|", "&"}
SHELL_PUNCTUATION = ";|&<>"


def bash_command_operations(command: str) -> list[list[str]] | None:
    """Parse simple shell operations without treating a compound command as one grant.

    Shell substitution and redirection deliberately return ``None``: callers must
    ask for a one-off review rather than infer a reusable prefix from syntax that
    can hide another operation.
    """
    if "\n" in command:
        return None
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=SHELL_PUNCTUATION)
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return None
    if not tokens or any("`" in token or "$(" in token for token in tokens):
        return None
    operations: list[list[str]] = [[]]
    for token in tokens:
        if token in UNSAFE_SHELL_OPERATORS:
            if not operations[-1]:
                return None
            operations.append([])
        elif any(character in SHELL_PUNCTUATION for character in token):
            return None
        else:
            operations[-1].append(token)
    return operations if operations[-1] else None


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
    if operations is None or len(operations) != 1:
        return ReviewDecision(ASK_USER, "compound_or_unsupported")
    from penhin_code.tools.shell import (
        command_is_dangerous,
        command_references_ignored_path,
    )

    if command_is_dangerous(command) or command_references_ignored_path(command):
        return ReviewDecision(ASK_USER, "high_risk_static")
    if readonly_command_is_allowed(command):
        return ReviewDecision(ALLOW, "static_readonly")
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


READONLY_COMMANDS = {"cat", "find", "git", "grep", "head", "ls", "pwd", "pytest", "rg", "sed", "tail", "wc"}
READONLY_GIT_SUBCOMMANDS = {"diff", "grep", "log", "show", "status"}


def readonly_command_is_allowed(command: str) -> bool:
    try:
        tokens = shlex.split(command)
    except ValueError:
        return False
    if not tokens or any(operator in command for operator in (";", "&&", "||", ">", "<", "|", "`", "$(`")):
        return False
    executable = tokens[0]
    if executable in READONLY_COMMANDS - {"git"}:
        return True
    if executable in {"python", "python3", ".venv/bin/python"}:
        return len(tokens) >= 3 and tokens[1:3] == ["-m", "pytest"]
    if executable == "git" and len(tokens) >= 2:
        return tokens[1] in READONLY_GIT_SUBCOMMANDS
    return False
