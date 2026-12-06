"""File tool contracts, reading, search, snapshots, editing, and change previews."""

from __future__ import annotations

import concurrent.futures
import difflib
import hashlib
import os
import threading
from pathlib import Path
from typing import Annotated, Callable

from penhin import ToolInput, ToolResult, redact_text, tool
from pydantic import Field

from penhin_code.infrastructure.atomic_io import atomic_write_text
from penhin_code.result import Result
from penhin_code.tools.outputs import MAX_TOOL_OUTPUT_LINES, bound_text
from penhin_code.tools.workspace import (
    current_workspace,
    is_ignored_path,
    iter_workspace_files,
    workspace_root,
)


USAGE_INSTRUCTIONS = (
    "Workspace discovery excludes .venv, .git, __pycache__, credentials and internal state files. These exclusions are handled by read, not by writing shell exclusion lists.\n"
    'Discover with read(path="."), filter filenames with pattern="**/*.py", or search contents with query="literal text". '
    "Follow next_offset for complete listings and file reads; obtain a file snapshot_id before editing. "
    "- Use edit(edits=[...], creates=[...]) to group related file changes into one diff. creates is only for new paths; existing files need exact replacements and current read snapshots. Use bash for command-line workflows and verification.\n"
    "- For truncated results, read the output: reference using its next_offset. Outputs are retained locally, up to the stated storage limit.\n"
)


FILE_LOCK = threading.RLock()


class Edit(ToolInput):
    path: str
    snapshot_id: str
    old: str
    new: str


class Create(ToolInput):
    path: str
    content: str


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
    """Discover files with read(path="."), filter with pattern="**/*.py", or search contents with query="literal text". Internal/ignored files are excluded automatically. Read files for snapshot_id before editing; follow next_offset for more. For output: references, offset/next_offset are 1-based UTF-8 byte positions and limit is bytes (default 16000); other filters are unavailable."""
    if path.startswith("output:"):
        if any(value is not None for value in (snapshot_id, query, pattern)):
            return Result.failure(
                "Output reads do not accept file filters", code="invalid_output"
            ).to_tool_result()
        result = current_workspace().outputs.read(
            path, offset=offset - 1, limit=limit if limit is not None else 16_000
        )
        if result.ok:
            result.data["offset"] += 1
            if result.data["next_offset"] is not None:
                result.data["next_offset"] += 1
        return result.to_tool_result()
    return run_read(
        path, limit, line_numbers, offset, snapshot_id, query=query, pattern=pattern
    ).to_tool_result()


@tool
def edit(
    path: str | None = None,
    old: str | None = None,
    new: str | None = None,
    snapshot_id: str | None = None,
    edits: Annotated[list[Edit], Field(min_length=1)] | None = None,
    creates: Annotated[list[Create], Field(min_length=1)] | None = None,
) -> ToolResult:
    """Change files together in one reviewed diff. Use edits=[{path,snapshot_id,old,new}] for existing files and creates=[{path,content}] for NEW files; these can be combined. Creates never overwrite existing paths. Single path/snapshot_id/old/new also works; legacy path/old/new skips snapshot checking. All changes are validated before writing."""
    if edits is not None and any(
        value is not None for value in (path, old, new, snapshot_id)
    ):
        return Result.failure(
            "Use edits or single-file arguments, not both",
            code="invalid_tool_input",
        ).to_tool_result()
    batch = [item.model_dump() for item in edits] if edits is not None else None
    if snapshot_id is not None:
        if any(value is None for value in (path, old, new)):
            return Result.failure(
                "Provide path, old and new", code="invalid_tool_input"
            ).to_tool_result()
        batch = [dict(path=path, old=old, new=new, snapshot_id=snapshot_id)]
    if creates is not None and batch is None and any(value is not None for value in (path, old, new)):
        return Result.failure("Combine creates with snapshot-validated edits, not legacy single-file arguments", code="invalid_tool_input").to_tool_result()
    if batch is not None or creates is not None:
        return run_edit_batch(batch or [], creates=[item.model_dump() for item in creates or []]).to_tool_result()
    return run_edit(path, old, new).to_tool_result()


TOOLS = (read, edit)


def file_signature(path: Path) -> tuple[int, int]:
    stat = path.stat()
    return stat.st_mtime_ns, stat.st_size


def file_validator(path: Path, signature: tuple[int, int]) -> Callable[[], bool]:
    def is_valid() -> bool:
        try:
            return file_signature(path) == signature
        except OSError:
            return False

    return is_valid


def tree_signature(paths, workdir: Path) -> tuple:
    entries = []
    for path in paths:
        try:
            stat = path.stat()
            rel_path = str(path.relative_to(workdir))
        except (OSError, ValueError):
            continue
        entries.append((rel_path, stat.st_mtime_ns, stat.st_size))
    return tuple(sorted(entries))


def tree_validator(
    signature_factory: Callable[[], tuple], signature: tuple
) -> Callable[[], bool]:
    def is_valid() -> bool:
        try:
            return signature_factory() == signature
        except OSError:
            return False

    return is_valid


def safe_path(path: str) -> Path:
    resolved = (workspace_root() / path).resolve()

    if not resolved.is_relative_to(workspace_root()):
        raise ValueError(f"Path escapes workspace: {path}")

    if is_ignored_path(resolved):
        raise ValueError(f"Path is inside blocked directory: {path}")

    return resolved


def _read_snapshot(file_path: Path, snapshot_id: str | None) -> tuple[str, list[str], int]:
    if snapshot_id is not None:
        with current_workspace().snapshot_lock:
            snapshot = current_workspace().snapshots.get(snapshot_id)
        if snapshot is None or snapshot[0] != file_path:
            raise ValueError("Read snapshot is unavailable for this path")
        return snapshot_id, snapshot[1], snapshot[2]
    raw = file_path.read_bytes()
    identifier = hashlib.sha256(str(file_path).encode("utf-8") + b"\0" + raw).hexdigest()[:24]
    lines = raw.decode("utf-8").splitlines()
    with current_workspace().snapshot_lock:
        current_workspace().snapshots[identifier] = (file_path, lines, len(raw))
    return identifier, lines, len(raw)


def run_read(
    path: str, limit: int | None = None, line_numbers: bool = True,
    offset: int = 1, snapshot_id: str | None = None, *,
    query: str | None = None, pattern: str | None = None,
) -> Result:
    """Read a file snapshot, discover directory files, or search literal content."""
    try:
        if offset < 1:
            return Result.failure("Error: offset must be at least 1", code="invalid_offset")
        if limit is not None and limit < 0:
            return Result.failure("Error: limit cannot be negative", code="invalid_limit")
        file_path = safe_path(path)
        if query is not None:
            if not query or pattern is not None or snapshot_id is not None or offset != 1:
                return Result.failure("Content search requires a nonempty query; pattern, snapshot_id and offset are not supported.", code="invalid_tool_input")
            if not file_path.exists():
                return Result.failure(f"Path does not exist: {path}", code="read_error")
            return _search(query, path, limit=limit)
        if file_path.is_dir():
            if snapshot_id is not None:
                return Result.failure("snapshot_id is only supported for file reads.", code="invalid_tool_input")
            return _read_directory(path, limit, offset, pattern)
        if pattern is not None:
            return Result.failure("A filename pattern requires a directory path.", code="invalid_tool_input")
        key = ("read", str(file_path), limit, line_numbers, offset, snapshot_id)
        cached = current_workspace().cache.get(key)
        if cached is not None:
            return cached

        continuing_snapshot = snapshot_id is not None
        snapshot_id, snapshot_lines, original_bytes = _read_snapshot(file_path, snapshot_id)
        signature = file_signature(file_path) if not continuing_snapshot else None
        requested_lines = MAX_TOOL_OUTPUT_LINES if limit is None else min(max(limit, 0), MAX_TOOL_OUTPUT_LINES)
        total_lines = len(snapshot_lines)
        lines = snapshot_lines[offset - 1:offset - 1 + requested_lines]
        if line_numbers:
            lines = [f"{i}: {line}" for i, line in enumerate(lines, start=offset)]
        bounded = bound_text("\n".join(lines))
        returned_lines = len(bounded.text.splitlines())
        end_offset = offset + returned_lines - 1
        next_offset = end_offset + 1 if end_offset < total_lines else None
        omitted_ranges = []
        if offset > 1:
            omitted_ranges.append({"start": 1, "end": offset - 1})
        if next_offset is not None:
            omitted_ranges.append({"start": next_offset, "end": total_lines})
        result = Result.success(
            bounded.text,
            data={
                "path": path,
                "snapshot_id": snapshot_id,
                "evidence_ref": f"read:{snapshot_id}:{offset}-{end_offset}",
                "covered_range": {"start": offset, "end": end_offset},
                "next_offset": next_offset,
                "complete": next_offset is None,
                "omitted_ranges": omitted_ranges,
            },
            truncated=bounded.truncated or next_offset is not None,
            original_bytes=original_bytes,
            original_lines=total_lines,
        )
        return current_workspace().cache.set(
            key,
            result,
            is_valid=(lambda: True) if signature is None else file_validator(file_path, signature),
        )
    except Exception as error:
        return Result.failure(f"Error: {error}", code="read_error")


def _read_directory(path: str, limit: int | None, offset: int, pattern: str | None) -> Result:
    root = safe_path(path)
    if pattern is not None:
        if not pattern:
            return Result.failure("Filename pattern cannot be empty.", code="invalid_tool_input")
        files = (file for file in root.glob(pattern) if file.is_file() and not is_ignored_path(file))
    else:
        files = iter_workspace_files(root)
    paths = sorted(str(file.relative_to(workspace_root())) for file in files)
    page_size = MAX_TOOL_OUTPUT_LINES if limit is None else min(limit, MAX_TOOL_OUTPUT_LINES)
    page = paths[offset - 1:offset - 1 + page_size]
    bounded = bound_text("\n".join(page))
    page = page[:len(bounded.text.splitlines())]
    next_offset = offset + len(page) if offset - 1 + len(page) < len(paths) else None
    return Result.success(
        bounded.text,
        data={"kind": "directory", "path": path, "pattern": pattern,
              "paths": page, "total_count": len(paths), "next_offset": next_offset,
              "complete": next_offset is None},
        count=len(page), truncated=next_offset is not None or bounded.truncated,
    )


def edit_approval_preview(arguments: dict, outputs) -> Result:
    """Prepare a bounded review, or explain why this edit cannot be applied."""
    try:
        preview = redact_text(edit_preview(arguments))
        if len(preview.encode("utf-8")) > 12_000:
            saved = outputs.save(preview)
            preview = (
                bound_text(preview, max_bytes=12_000).text
                + f"\nFull diff: {saved['output']}"
            )
        return Result.success(preview)
    except (OSError, ValueError, KeyError, TypeError) as error:
        return Result.failure(
            f"File change cannot be applied: {redact_text(str(error))}. Read the affected files and prepare a new change; repeating or approving this request will not fix it.",
            code="invalid_edit", origin="edit_preflight",
            next_step="Read current files, refresh snapshots and submit a corrected edit. creates requires a new path.",
        )


def edit_preview(arguments: dict) -> str:
    """Preview against current bytes; execution independently revalidates snapshots."""
    single = any(arguments.get(key) is not None for key in ("path", "old", "new", "snapshot_id"))
    if arguments.get("edits") is not None and single:
        raise ValueError("Use edits or single-file arguments, not both")
    if arguments.get("creates") and single and not arguments.get("snapshot_id"):
        raise ValueError("Combine creates with snapshot-validated edits")
    edits = arguments.get("edits") or ([arguments] if single else [])
    prepared = _prepare_changes(edits, arguments.get("creates") or [], require_snapshots=False)
    chunks, added, removed = [], 0, 0
    for path, (before, after) in prepared.items():
        relative = str(path.relative_to(workspace_root()))
        lines = list(
            difflib.unified_diff(
                (before or "").splitlines(keepends=True),
                after.splitlines(keepends=True),
                fromfile=f"a/{relative}" if before is not None else "/dev/null",
                tofile=f"b/{relative}",
            )
        )
        added += sum(line.startswith("+") for line in lines[2:])
        removed += sum(line.startswith("-") for line in lines[2:])
        chunks.append(
            "".join(
                line
                if line.endswith("\n")
                else line + "\n\\ No newline at end of file\n"
                for line in lines
            )
        )
    paths = ", ".join(str(path.relative_to(workspace_root())) for path in prepared)
    return f"{len(prepared)} file(s), +{added} / -{removed}: {paths}\n\n" + "\n\n".join(
        chunks
    )


def run_edit(path: str | None = None, old: str | None = None, new: str | None = None, *, edits: list[dict[str, str]] | None = None) -> Result:
    if edits is not None:
        if any(value is not None for value in (path, old, new)):
            return Result.failure("Use edits or path/old/new, not both", code="invalid_tool_input")
        return run_edit_batch(edits)
    if path is None or old is None or new is None:
        return Result.failure("Provide edits or path/old/new", code="invalid_tool_input")
    try:
        file_path = safe_path(path)
        with FILE_LOCK:
            text = file_path.read_text(encoding="utf-8")

            count = text.count(old)
            if count == 0:
                return Result.failure("Error: old text not found", code="old_text_not_found")
            if count > 1:
                return Result.failure(f"Error: old text appears {count} times", code="old_text_not_unique", count=count)

            updated = text.replace(old, new, 1)
            atomic_write_text(file_path, updated)

        current_workspace().cache.clear()
        return Result.success(f"Edited {path}", data={"path": path, "replacements": 1})
    except Exception as error:
        return Result.failure(f"Error: {error}", code="edit_error")


def _prepare_changes(edits, creates, *, require_snapshots=True) -> dict[Path, tuple[str | None, str]]:
    if not edits and not creates:
        raise ValueError("Provide edits or creates")
    prepared = {}
    for item in edits:
        keys = ("path", "old", "new", "snapshot_id") if require_snapshots else ("path", "old", "new")
        if not isinstance(item, dict) or not all(isinstance(item.get(key), str) for key in keys):
            raise ValueError(f"Each edit requires string {', '.join(keys)}")
        path = safe_path(item["path"])
        raw = path.read_bytes()
        identity = hashlib.sha256(str(path).encode() + b"\0" + raw).hexdigest()[:24]
        if item.get("snapshot_id") is not None and identity != item["snapshot_id"]:
            raise ValueError(f"Stale read snapshot for {item['path']}")
        original, current = prepared.get(path, (raw.decode("utf-8"), raw.decode("utf-8")))
        if current.count(item["old"]) != 1:
            raise ValueError(f"Expected one matching hunk in {item['path']}")
        prepared[path] = (original, current.replace(item["old"], item["new"], 1))
    for item in creates:
        if not isinstance(item, dict) or not all(isinstance(item.get(key), str) for key in ("path", "content")):
            raise ValueError("Each create requires string path and content")
        path = safe_path(item["path"])
        if path in prepared or os.path.lexists(workspace_root() / item["path"]):
            raise ValueError(f"Create requires a new path: {item['path']}")
        prepared[path] = (None, item["content"])
    return prepared


def run_edit_batch(edits: list[dict[str, str]], *, creates: list[dict[str, str]] | None = None) -> Result:
    """Validate the whole batch, then write; creation is exclusive even after review."""
    creates = creates or []
    if not edits and not creates:
        return Result.failure("Error: edits or creates are required", code="invalid_edit_batch")
    try:
        with FILE_LOCK:
            prepared = _prepare_changes(edits, creates)
            written: list[Path] = []
            try:
                for file_path, (original, updated) in prepared.items():
                    atomic_write_text(file_path, updated, exclusive=original is None)
                    written.append(file_path)
            except Exception:
                for file_path in written:
                    original = prepared[file_path][0]
                    if original is None:
                        file_path.unlink()
                    else:
                        atomic_write_text(file_path, original)
                raise
        current_workspace().cache.clear()
        return Result.success(
            f"Applied {len(edits)} edits and {len(creates)} creates across {len(prepared)} files",
            data={
                "base_snapshots": [{"path": item["path"], "snapshot_id": item["snapshot_id"]} for item in edits],
                "change_set": [{"path": str(path.relative_to(workspace_root())), "operation": "created" if before is None else "modified", "replacements": sum(1 for item in edits if safe_path(item["path"]) == path)} for path, (before, _after) in prepared.items()],
            },
        )
    except Exception as error:
        return Result.failure(
            f"Error: {error}", code="edit_batch_conflict", conflict={"reason": str(error)},
        )


def _search_file(query: str, file_path: Path, workdir: Path, limit: int) -> list[str]:
    """Search a single file. Extracted for ThreadPoolExecutor."""
    if limit <= 0:
        return []
    try:
        handle = file_path.open("r", encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return []

    rel_path = file_path.relative_to(workdir)
    matches = []
    try:
        for line_number, line in enumerate(handle, start=1):
            if query in line:
                line_text = line.rstrip("\r\n")
                matches.append(f"{rel_path}:{line_number}:{line_text}")
                if len(matches) >= limit:
                    break
    except UnicodeDecodeError:
        return []
    finally:
        handle.close()
    return matches


def _search(query: str, path: str = ".", limit: int | None = None, timeout: int = 30) -> Result:
    try:
        if limit is not None and limit < 0:
            return Result.failure("Error: limit cannot be negative", code="invalid_limit")
        file_path = safe_path(path)
        key = ("search", str(file_path), query, limit, timeout)
        cached = current_workspace().cache.get(key)
        if cached is not None:
            return cached

        all_files = list(iter_workspace_files(file_path))
        if not all_files:
            return Result.success(
                "", data={"query": query, "path": path, "limit": limit}, count=0
            )

        def signature_factory():
            return tree_signature(iter_workspace_files(file_path), workspace_root())

        signature = tree_signature(all_files, workspace_root())
        results: list[str] = []
        result_limit = min(limit, MAX_TOOL_OUTPUT_LINES) if limit is not None else MAX_TOOL_OUTPUT_LINES
        with concurrent.futures.ThreadPoolExecutor(
            max_workers=min(os.cpu_count() or 1, 8)
        ) as executor:
            futures = {executor.submit(_search_file, query, f, workspace_root(), result_limit): f for f in all_files}
            try:
                for future in concurrent.futures.as_completed(futures, timeout=timeout):
                    matches = future.result()
                    results.extend(matches)
                    if len(results) >= result_limit:
                        break
            except concurrent.futures.TimeoutError:
                pass  # return partial results

        results = results[:result_limit]
        bounded = bound_text("\n".join(results))
        returned_count = len(bounded.text.splitlines())
        limit_reached = result_limit > 0 and len(results) >= result_limit
        result = Result.success(
            bounded.text,
            data={"query": query, "path": path, "limit": limit, "narrow_query_to_continue": limit_reached},
            count=returned_count,
            collected_matches=len(results),
            truncated=bounded.truncated or limit_reached,
            limit_reached=limit_reached,
        )
        return current_workspace().cache.set(
            key,
            result,
            is_valid=tree_validator(signature_factory, signature),
        )
    except Exception as error:
        return Result.failure(f"Error: {error}", code="search_error")
