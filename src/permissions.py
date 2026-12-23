"""Permission modes, session grants, and the approval interaction."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from enum import Enum

from penhin import Permission, Tool, safe_value
from penhin_code.interaction import Choice
from penhin_code.tools.shell import (
    ALLOW, bash_prefix_matches, command_preflight, review_bash, suggest_bash_prefix,
)


class PermissionMode(str, Enum):
    DEFAULT = "default"
    AUTO_REVIEW = "auto-review"
    FULL_ACCESS = "full-access"


class ApprovalAction(str, Enum):
    ALLOW_ONCE = "permission.allow_once"
    ALLOW_SESSION = "permission.allow_session"
    ALLOW_PREFIX = "permission.allow_prefix"
    REJECT = "permission.reject"


APPROVAL_CHOICES = (
    Choice("1", "allow once", ApprovalAction.ALLOW_ONCE.value, zh="允许一次"),
    Choice("2", "allow this invocation for this session", ApprovalAction.ALLOW_SESSION.value, zh="本会话允许此调用"),
    Choice("4", "reject", ApprovalAction.REJECT.value, zh="拒绝"),
)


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

    @staticmethod
    def instructions(mode: str) -> str:
        policy = {
            "default": "Edits, shell commands and plugin calls normally require approval.",
            "auto-review": "Routine checks may run automatically. Edits are presented as diffs for approval.",
            "full-access": "Tools run without approval prompts. Stay within the user's request.",
        }[mode]
        return (
            f"Current permission mode: {mode}. {policy}\n"
            "Leave approvals to the host. Clarification never grants permission.\n"
            "Respect workspace restrictions. For policy failures, follow value.meta.next_step when provided.\n"
            "A permission_denied result without details means the user declined. Never retry or bypass a rejection. "
            "If blocked, explain what remains and the next step."
        )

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
            tool.name in {"read", "ask_user"}
            or mode == "full-access"
            or self.is_approved(tool, arguments)
        ):
            return Permission()
        reason = tool.name if tool.name in {"edit", "remember_project"} else "plugin"
        if tool.name == "bash":
            reason = "bash.default"
            if mode == "auto-review":
                review = review_bash(arguments.get("command"), runtime)
                if review.decision == ALLOW:
                    return Permission()
                reason = f"bash.{review.evidence}"
        preview = ""
        if tool.name == "edit":
            from penhin_code.tools.files import edit_approval_preview

            outcome = edit_approval_preview(arguments, workspace.outputs)
            if not outcome.ok:
                return Permission("deny", outcome.to_tool_result().value)
            preview = outcome.message
        return Permission(
            "wait",
            {
                "tool": tool.name,
                "arguments": arguments,
                "fingerprint": tool.fingerprint,
                "reason": reason,
                "preview": preview,
            },
        )

    @staticmethod
    def request(payload: dict) -> tuple[str, tuple[Choice, ...]]:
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
        options = APPROVAL_CHOICES[:2]
        prefix = (
            suggest_bash_prefix(str(payload["arguments"].get("command", "")))
            if payload["tool"] == "bash"
            else None
        )
        if prefix:
            options += (Choice(
                "3", f"allow command prefix this session: {prefix}",
                ApprovalAction.ALLOW_PREFIX.value, zh=f"本会话允许命令前缀：{prefix}",
            ),)
        options += APPROVAL_CHOICES[2:]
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
