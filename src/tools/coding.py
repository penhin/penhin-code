"""Workspace capabilities expressed as native Penhin tools."""

from __future__ import annotations

import json
from typing import Annotated

from penhin import ToolInput, ToolResult, ToolWait, tool
from pydantic import Field, model_validator

from penhin_code.agent.planning import valid_plan_input
from penhin_code.result import Result
from penhin_code.tools.builtin.files import run_edit, run_edit_batch, run_read
from penhin_code.tools.builtin.shell import run_bash


def core_result(result: Result) -> ToolResult:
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
    """Read a file snapshot, list a directory (offset/next_offset), filter filenames with pattern, or search literal query. Read files before editing and use the returned snapshot_id."""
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
    """Edit existing files. Prefer edits=[{path,snapshot_id,old,new}] for atomic changes, or path/snapshot_id/old/new for one edit. Legacy path/old/new performs exact replacement without snapshot checking. Create files through bash."""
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


@tool
def bash(command: str) -> ToolResult:
    """Run a command inside the workspace under the host's permission policy. Large output keeps its tail."""
    return core_result(run_bash(command))


@tool
def ask_user(questions: Annotated[list[Question], Field(min_length=1)]) -> ToolWait:
    """Ask clarification questions with three suggestions plus host-provided free text. Answers never grant plan or tool approval."""
    return ToolWait(
        {"kind": "ask_user", "questions": [item.model_dump() for item in questions]}
    )


CODING_TOOLS = (read, edit, bash, ask_user)
