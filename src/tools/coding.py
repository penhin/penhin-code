"""Workspace capabilities expressed as native Penhin tools."""

from __future__ import annotations

import json
from typing import Annotated

from penhin import ToolContext, ToolInput, ToolResult, ToolWait, tool
from pydantic import Field, model_validator

from penhin_code.agent.planning import valid_plan_input
from penhin_code.result import Result
from penhin_code.tools.builtin.files import run_edit, run_edit_batch, run_read
from penhin_code.tools.builtin.shell import run_bash
from penhin_code.tools.workspace import current_workspace


def core_result(result: Result) -> ToolResult:
    """Map the bounded, JSON-serializable business result into one native result.

    The value retains ok/message/data/error/meta (including output references).
    Native error carries the stable code; per-string truncation stays owned by
    Result.to_json so persistence sees exactly the same bounded representation.
    """
    return ToolResult(
        value=json.loads(result.to_json()),
        error=None if result.ok else result.meta.get("code", "tool_failed"),
    )


class Edit(ToolInput):
    path: str
    snapshot_id: str
    old: str
    new: str


class Question(ToolInput):
    question: Annotated[str, Field(min_length=1)]
    options: Annotated[list[str], Field(min_length=3, max_length=3)]

    @model_validator(mode="after")
    def check_options(self):
        if not valid_plan_input([self.model_dump()], None):
            raise ValueError(
                "Provide a question with three distinct nonempty suggestions"
            )
        return self


@tool
def read(
    path: str,
    limit: Annotated[int, Field(ge=0)] | None = None,
    offset: Annotated[int, Field(ge=1)] = 1,
    snapshot_id: str | None = None,
    line_numbers: bool = True,
    query: Annotated[str, Field(min_length=1)] | None = None,
    pattern: Annotated[str, Field(min_length=1)] | None = None,
) -> ToolResult:
    """Read files/directories or search literal query. Use snapshot_id before editing. For output: references, offset/next_offset are 1-based UTF-8 byte positions and limit is bytes (default 16000); other filters are unavailable."""
    if path.startswith("output:"):
        if any(value is not None for value in (snapshot_id, query, pattern)):
            return core_result(
                Result.failure(
                    "Output reads do not accept file filters", code="invalid_output"
                )
            )
        result = current_workspace().outputs.read(
            path, offset=offset - 1, limit=limit if limit is not None else 16_000
        )
        if result.ok:
            result.data["offset"] += 1
            if result.data["next_offset"] is not None:
                result.data["next_offset"] += 1
        return core_result(result)
    return core_result(
        run_read(
            path, limit, line_numbers, offset, snapshot_id, query=query, pattern=pattern
        )
    )


@tool
def edit(
    path: str | None = None,
    old: str | None = None,
    new: str | None = None,
    snapshot_id: str | None = None,
    edits: Annotated[list[Edit], Field(min_length=1)] | None = None,
) -> ToolResult:
    """Edit existing files. Prefer edits=[{path,snapshot_id,old,new}] for validated changes, or path/snapshot_id/old/new for one edit. Legacy path/old/new performs exact replacement without snapshot checking. Use bash for new files."""
    if edits is not None and any(
        value is not None for value in (path, old, new, snapshot_id)
    ):
        return core_result(
            Result.failure(
                "Use edits or single-file arguments, not both",
                code="invalid_tool_input",
            )
        )
    batch = [item.model_dump() for item in edits] if edits is not None else None
    if snapshot_id is not None:
        if any(value is None for value in (path, old, new)):
            return core_result(
                Result.failure("Provide path, old and new", code="invalid_tool_input")
            )
        batch = [dict(path=path, old=old, new=new, snapshot_id=snapshot_id)]
    if batch is not None:
        # Rehydrate process-local snapshots after restart. Batch editing still
        # compares the approved hashes against the current bytes before writing.
        for item in batch:
            current = run_read(item["path"])
            if not current.ok:
                return core_result(current)
        return core_result(run_edit_batch(batch))
    return core_result(run_edit(path, old, new))


@tool(version="2")
def bash(
    command: str,
    context: ToolContext,
    timeout_seconds: Annotated[float, Field(gt=0, le=86400)] = 300,
) -> ToolResult:
    """Run a workspace command with live output and cancellation. Default timeout 300s, max 86400s. Output tails include output: references readable with read; each stream retains up to 32 MiB."""
    return core_result(
        run_bash(
            command,
            timeout_seconds,
            cancellation=context.cancellation,
            call_id=context.invocation_id,
        )
    )


@tool
def ask_user(questions: Annotated[list[Question], Field(min_length=1)]) -> ToolWait:
    """Ask clarification questions with three suggestions plus host-provided free text. Answers never grant plan or tool approval."""
    return ToolWait(
        {"kind": "ask_user", "questions": [item.model_dump() for item in questions]}
    )


CODING_TOOLS = (read, edit, bash, ask_user)
