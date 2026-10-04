"""Access checks and entry point for governed tool execution."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from penhin.result import Result
from penhin.tools.catalog import ToolCatalog
from penhin.tools.registry import DEFAULT_TOOL_CATALOG
from penhin.tools.types import ToolInput

from .approval import ApprovalFlow, PermissionPolicy


@dataclass
class ToolRun:
    result: Result
    approval_required: bool = False
    effects: list[dict[str, str]] = field(default_factory=list)


def check_tool_access(tool_name: str, tool_input: ToolInput, policy: PermissionPolicy, approval: ApprovalFlow, catalog: ToolCatalog = DEFAULT_TOOL_CATALOG) -> ToolRun | None:
    if tool_name in policy.deny:
        return ToolRun(Result.failure(f"Denied by policy: {tool_name}", code="tool_denied"))
    spec = catalog.get(tool_name)
    if spec is None:
        return ToolRun(Result.failure(f"Unknown tool: {tool_name}", code="unknown_tool"))
    if tool_name not in policy.allow:
        return ToolRun(Result.failure(f"Not allowed by policy: {tool_name}", code="tool_not_allowed"))
    if approval.is_rejected(tool_name, tool_input, catalog):
        return ToolRun(Result.failure(f"Approval rejected for tool: {tool_name}", code="tool_approval_rejected"))
    if spec.approval.requires_approval and not approval.is_approved(tool_name, tool_input, catalog):
        return ToolRun(Result.failure(f"Approval required for tool: {tool_name}", code="tool_approval_required"), approval_required=True)
    return None


def run_tool(tool_name: str, tool_input: ToolInput, policy: PermissionPolicy, approval: ApprovalFlow = None, context: Any = None, catalog: ToolCatalog = DEFAULT_TOOL_CATALOG) -> ToolRun:
    """ToolInvocation is the only execution seam."""
    from .invocation import ToolInvocation
    return ToolInvocation().invoke(tool_name, tool_input, policy, approval, context, catalog)
