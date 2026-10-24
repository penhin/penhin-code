"""Fail-closed semantic review for auto-review approval misses."""
from __future__ import annotations

from dataclasses import dataclass

from penhin_code.approval_rules import bash_command_operations
from penhin_code.tools.builtin.shell import command_is_dangerous, command_references_ignored_path
from penhin.auth.secrets import safe_value
import json
import shlex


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
    if command_is_dangerous(command) or command_references_ignored_path(command):
        return ReviewDecision(ASK_USER, "high_risk_static")
    if readonly_command_is_allowed(command):
        return ReviewDecision(ALLOW, "static_readonly")
    try:
        if runtime is None:
            return ReviewDecision(ASK_USER, "reviewer_unavailable")
        from copy import copy
        reviewer = copy(runtime)
        reviewer.continuation = None
        response = reviewer.call_with_retry(
            system=REVIEW_SYSTEM,
            messages=[{"role": "user", "content": f"Command summary: {json.dumps(safe_value({'command': command}), ensure_ascii=False)}"}],
            max_tokens=8,
        )
        text = "".join(
            str(block.get("text", ""))
            for block in getattr(response, "content", [])
            if isinstance(block, dict) and block.get("type") == "text"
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
