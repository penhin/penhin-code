"""Access checks and entry point for governed tool execution."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any
import itertools
import json
import time
import logging

from penhin_code.result import Result
from penhin_code.tools.catalog import ToolCatalog
from penhin_code.tools.registry import DEFAULT_TOOL_CATALOG
from penhin_code.tools.catalog import ToolInput

from .approval import ApprovalFlow, PermissionPolicy, default_approval_flow
from .validation import validate_tool_input, unknown_tool_input_fields
from .observability import log_tool_start, log_tool_done, log_tool_blocked

_CALL_IDS = itertools.count(1)


@dataclass
class ToolRun:
    result: Result
    approval_required: bool = False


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
    """Validate and authorize before invoking a handler or requesting session input."""
    approval = approval or default_approval_flow(policy, catalog)
    call_id, start = f"tool-{next(_CALL_IDS)}", time.perf_counter()
    spec = catalog.get(tool_name)
    if context is not None:
        blocked = context.check_tool_access(tool_name, spec)
        if blocked is not None:
            return ToolRun(blocked)
    access = check_tool_access(tool_name, tool_input, policy, approval, catalog)
    if access is not None:
        log_tool_blocked(call_id, tool_name, tool_input, access.result, (time.perf_counter() - start) * 1000,
                         "approval_required" if access.approval_required else "blocked")
        return access
    invalid = validate_tool_input(tool_name, tool_input, catalog)
    if invalid:
        return ToolRun(invalid)
    unknown = unknown_tool_input_fields(tool_name, tool_input, catalog)
    if unknown:
        logging.getLogger("penhin_code.tool_runtime").warning("[tool] unknown_input call_id=%s name=%s fields=%s", call_id, tool_name, json.dumps(unknown))
    log_tool_start(call_id, tool_name, tool_input)
    if tool_name == 'ask_user':
        result = (context.ask_user(tool_input['questions']) if context is not None
                  else Result.failure('No active session for questions.', code='missing_context'))
    elif spec is None or spec.handler is None:
        result = Result.failure(f"Unknown tool handler: {tool_name}", code="unknown_tool_handler")
    else:
        try:
            result = spec.handler(**tool_input)
        except TypeError as error:
            result = Result.failure(f"Invalid input for {tool_name}: {error}", code="invalid_tool_input")
        except Exception as error:
            result = Result.failure(f"Tool {tool_name} failed: {error}", code="tool_error")
        if not isinstance(result, Result):
            result = Result.failure(f"Tool {tool_name} returned no Result", code="invalid_tool_result")
    run = ToolRun(result)
    log_tool_done(call_id, tool_name, run, (time.perf_counter() - start) * 1000)
    return run
