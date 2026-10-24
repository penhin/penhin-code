"""Coding permission modes and session grants for native Penhin tools."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from enum import Enum

from penhin import Tool

from penhin_code.approval_rules import bash_prefix_matches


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
