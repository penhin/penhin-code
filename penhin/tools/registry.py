"""The core tool catalog shared by model projection and governed execution."""
import hashlib
import json
from typing import Any

from penhin.result import Result
from .builtin.files import run_edit, run_read
from .builtin.shell import run_bash
from .types import ToolApproval, ToolCategory, ToolSchema, ToolSpec, ToolEffect, ToolOutcome
from .catalog import ToolCatalog


def _short_digest(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def object_schema(properties: ToolSchema | None = None, required: list[str] | None = None) -> ToolSchema:
    return {"type": "object", "properties": properties or {}, "required": required or []}


TOOL_SPECS: dict[str, ToolSpec] = {
    "read": ToolSpec(
        name="read",
        description="Inspect the workspace without shell commands. A file path reads a bounded snapshot; a directory path lists files recursively. Use pattern (e.g. **/*.py) to filter filenames, OR query for a literal, case-sensitive content search. Directory listings support offset/next_offset; file reads also support snapshot_id for stable evidence. Search results are bounded; narrow the query or path when truncated.",
        input_schema=object_schema(
            {
                "path": {"type": "string"},
                "limit": {"type": "integer", "minimum": 0},
                "offset": {"type": "integer", "minimum": 1},
                "snapshot_id": {"type": "string", "description": "File reads only."},
                "line_numbers": {"type": "boolean", "description": "File reads only."},
                "query": {"type": "string", "minLength": 1, "description": "Literal content search in this file or directory. Cannot combine with pattern, snapshot_id, or offset."},
                "pattern": {"type": "string", "minLength": 1, "description": "Glob filename pattern relative to a directory, e.g. **/*.py. Cannot combine with query."},
            },
            ["path"],
        ),
        category=ToolCategory.readonly,
        handler=lambda **kwargs: ToolOutcome(run_read(
            kwargs["path"], kwargs.get("limit"), kwargs.get("line_numbers", True), kwargs.get("offset", 1), kwargs.get("snapshot_id"),
            query=kwargs.get("query"), pattern=kwargs.get("pattern"),
        )),
        parallel_safe=True,
        approval=ToolApproval(),
    ),
    "edit": ToolSpec(
        name="edit",
        description="Apply structured edits atomically using read snapshot IDs. Use edits for related changes across files. Legacy path/old/new supports a single exact replacement. Create new files through governed bash commands.",
        input_schema=object_schema(
            {
                "path": {"type": "string"},
                "old": {"type": "string"},
                "new": {"type": "string"},
                "edits": {"type": "array", "minItems": 1, "items": object_schema({
                    "path": {"type": "string"}, "snapshot_id": {"type": "string"},
                    "old": {"type": "string"}, "new": {"type": "string"},
                }, ["path", "snapshot_id", "old", "new"])},
            },
            [],
        ),
        category=ToolCategory.write,
        handler=lambda **kwargs: ToolOutcome(run_edit(**kwargs)),
        parallel_safe=False,
        approval=ToolApproval(requires_approval=True, key=lambda tool_input: _short_digest(tool_input)),
    ),
    "bash": ToolSpec(
        name="bash",
        description="Run a shell command in the current project directory. Large output keeps its tail.",
        input_schema=object_schema({"command": {"type": "string"}}, ["command"]),
        category=ToolCategory.shell,
        handler=lambda **kwargs: ToolOutcome(run_bash(kwargs["command"])),
        parallel_safe=False,
        approval=ToolApproval(requires_approval=True, key=lambda tool_input: str(tool_input.get("command", ""))),
    ),
    "ask_user": ToolSpec(
        name="ask_user",
        description="Ask structured clarification questions during ordinary work or planning. Each question has three suggestions plus host-provided free text. Answers never grant plan or permission approval. Cancellation pauses for later resumption.",
        input_schema=object_schema({"questions": {"type": "array", "minItems": 1, "items": object_schema({
            "question": {"type": "string"},
            "options": {"type": "array", "minItems": 3, "maxItems": 3, "items": {"type": "string"}},
        }, ["question", "options"])}}, ["questions"]),
        category=ToolCategory.state,
        handler=lambda **kwargs: ToolOutcome(
            Result.success(), (ToolEffect("ask_user", {"questions": kwargs["questions"]}),),
        ),
        parallel_safe=False,
        available_to_child=False,
        approval=ToolApproval(),
    ),
}


DEFAULT_TOOL_CATALOG = ToolCatalog(TOOL_SPECS)
PARENT_TOOLS = DEFAULT_TOOL_CATALOG.schemas("parent")
CHILD_TOOLS = DEFAULT_TOOL_CATALOG.schemas("child")


def tool_description_lines(tools: list[ToolSchema] = PARENT_TOOLS) -> list[str]:
    return [f"- {tool['name']}: {tool['description']}" for tool in tools]


def tool_names(tools: list[ToolSchema] = PARENT_TOOLS) -> list[str]:
    return [tool["name"] for tool in tools]
