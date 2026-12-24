"""File tool contracts, reading, search, snapshots, editing, and change previews."""

from __future__ import annotations

import concurrent.futures
import difflib
import hashlib
import os
from collections import Counter
from pathlib import Path
from typing import Annotated, Callable

from penhin import ToolInput, ToolResult, redact_text, tool
from pydantic import Field

from penhin_code.atomic_io import atomic_write_text
from penhin_code.result import Result
from penhin_code.tools.outputs import MAX_TOOL_OUTPUT_BYTES, MAX_TOOL_OUTPUT_LINES, bound_text
from penhin_code.tools.workspace import (
    current_workspace,
    is_ignored_path,
    iter_workspace_files,
    workspace_root,
)


DEFAULT_FILE_LINES = 200
FILE_CHANGES = frozenset({"edit", "write"})

EDIT_GUIDANCE = (
    "Use edit(path, snapshot_id, old, new) for an exact replacement. "
    "For a whole file use write(path, content) to create or include snapshot_id to replace."
)
USAGE_INSTRUCTIONS = (
    "Send independent read calls together in one response. Search with query=[\"symbol1\",\"symbol2\"] "
    "before reading large files. Reuse results and follow next_offset only as needed.\n"
    + EDIT_GUIDANCE
)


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
    query: Annotated[str, Field(min_length=1)] | list[Annotated[str, Field(min_length=1)]] | None = None,
    pattern: Annotated[str, Field(min_length=1)] | None = None,
) -> ToolResult:
    """List files with read(path="."), filter with pattern="**/*.py", or search using query (one literal or a list matching any literal, no regex). Ignored files are excluded. File reads use 1-based line offsets and default to 200 lines (limit up to 2000). Use snapshot_id for edits or continuation. For output: references use 1-based UTF-8 byte offsets and byte limits (default 16000) without filters."""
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
    """Replace one exact, unique match using path, snapshot_id, old and new. For one reviewed batch, use edits with each file's initial snapshot_id and optional creates for new files. Returns updated snapshots in change_set."""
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


def _write_batch(path: str, content: str, snapshot_id: str | None = None) -> dict:
    if snapshot_id is None:
        return {"edits": [], "creates": [{"path": path, "content": content}]}
    return {"edits": [{"path": path, "content": content, "snapshot_id": snapshot_id}]}


@tool
def write(path: str, content: str, snapshot_id: str | None = None) -> ToolResult:
    """Write a complete UTF-8 file. Omit snapshot_id to create a new file. To replace an existing file, supply its current snapshot_id from read or change_set."""
    return run_edit_batch(**_write_batch(path, content, snapshot_id)).to_tool_result()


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
    if not current_workspace().visible(resolved):
        raise ValueError("File is outside this assignment's read scope. Use the assigned reader's report.")

    return resolved


def _snapshot_id(file_path: Path, raw: bytes) -> str:
    return hashlib.sha256(str(file_path).encode() + b"\0" + raw).hexdigest()[:24]


def _remember_snapshot(file_path: Path, raw: bytes, expected: str | None = None) -> tuple[str, list[str], int]:
    identifier = _snapshot_id(file_path, raw)
    if expected is not None and identifier != expected:
        raise ValueError("Read snapshot is unavailable for this path. Read again without snapshot_id.")
    lines = raw.decode("utf-8").splitlines()
    with current_workspace().snapshot_lock:
        current_workspace().snapshots[identifier] = (file_path, lines, len(raw))
    return identifier, lines, len(raw)


def _written_snapshot(file_path: Path, text: str) -> str:
    # Match the UTF-8 text stream used by atomic_write_text. Never attribute a
    # later external write to this edit by reopening the path after publication.
    return _remember_snapshot(file_path, text.encode("utf-8"))[0]


def _read_snapshot(file_path: Path, snapshot_id: str | None) -> tuple[str, list[str], int]:
    if snapshot_id is not None:
        with current_workspace().snapshot_lock:
            snapshot = current_workspace().snapshots.get(snapshot_id)
        if snapshot is not None and snapshot[0] == file_path:
            return snapshot_id, snapshot[1], snapshot[2]
    # A resumed session has no in-memory pages. Only rebuild the requested
    # snapshot if the path and the file's current bytes still match its ID.
    return _remember_snapshot(file_path, file_path.read_bytes(), snapshot_id)


def run_read(
    path: str, limit: int | None = None, line_numbers: bool = True,
    offset: int = 1, snapshot_id: str | None = None, *,
    query: str | list[str] | None = None, pattern: str | None = None,
) -> Result:
    """Read a file snapshot, discover directory files, or search literal content."""
    try:
        if offset < 1:
            return Result.failure("Error: offset must be at least 1", code="invalid_offset")
        if limit is not None and limit < 0:
            return Result.failure("Error: limit cannot be negative", code="invalid_limit")
        file_path = safe_path(path)
        if query is not None:
            empty = not query or isinstance(query, list) and not all(query)
            if empty or pattern is not None or snapshot_id is not None or offset != 1:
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
        requested_lines = DEFAULT_FILE_LINES if limit is None else min(limit, MAX_TOOL_OUTPUT_LINES)
        total_lines = len(snapshot_lines)
        lines = snapshot_lines[offset - 1:offset - 1 + requested_lines]
        if line_numbers:
            lines = [f"{i}: {line}" for i, line in enumerate(lines, start=offset)]
        bounded = bound_text("\n".join(lines))
        # We join logical lines with one separator. Even a blank first or
        # last line occupies a row, including just before the byte cutoff.
        returned_lines = bounded.text.count("\n") + 1 if lines else 0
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
    paths = sorted(str(file.relative_to(workspace_root())) for file in files if current_workspace().visible(file))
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
            f"File change cannot be applied: {redact_text(str(error))}",
            code="invalid_edit", origin="edit_preflight",
            next_step="No approval was requested. Correct the input before resubmitting. " + EDIT_GUIDANCE,
        )


def _diff(before: str | None, after: str, relative: str):
    return difflib.unified_diff(
        (before or "").splitlines(keepends=True), after.splitlines(keepends=True),
        fromfile=f"a/{relative}" if before is not None else "/dev/null", tofile=f"b/{relative}",
    )


def _line_counts(lines):
    added = removed = 0
    for index, line in enumerate(lines):
        if index >= 2:  # Exclude the two file headers, even for lines starting with +++ or ---.
            added += line.startswith("+")
            removed += line.startswith("-")
    return added, removed


def _edit_stats(changes):
    # Don't repeat an expensive full diff for large files solely for the transcript.
    if sum(len(before or "") + len(after) for before, after in changes) > 512_000:
        return {}
    counts = [_line_counts(_diff(before, after, "")) for before, after in changes]
    return {"lines_added": sum(a for a, _ in counts), "lines_removed": sum(r for _, r in counts)}


def edit_preview(arguments: dict) -> str:
    """Preview against current bytes; execution independently revalidates snapshots."""
    if "content" in arguments:
        arguments = _write_batch(**arguments)
    single = any(arguments.get(key) is not None for key in ("path", "old", "new", "snapshot_id"))
    if arguments.get("edits") is not None and single:
        raise ValueError("Use edits or single-file arguments, not both")
    if arguments.get("creates") and single and not arguments.get("snapshot_id"):
        raise ValueError("Put new paths inside creates. Omit top-level path, old and new. Use edits for replacements.")
    edits = arguments.get("edits") or ([arguments] if single else [])
    prepared = _prepare_changes(edits, arguments.get("creates") or [], require_snapshots=False)
    chunks, added, removed = [], 0, 0
    for path, (before, after) in prepared.items():
        relative = str(path.relative_to(workspace_root()))
        lines = list(_diff(before, after, relative))
        additions, deletions = _line_counts(lines)
        added += additions
        removed += deletions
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


def _match_line_endings(text: str, old: str, new: str) -> tuple[str, str]:
    # read presents lines with LF. Keep mixed-ending files byte-exact.
    if "\r\n" in text and "\n" not in text.replace("\r\n", ""):
        old = old.replace("\r\n", "\n").replace("\n", "\r\n")
        new = new.replace("\r\n", "\n").replace("\n", "\r\n")
    return old, new


def run_edit(path: str | None = None, old: str | None = None, new: str | None = None, *, edits: list[dict[str, str]] | None = None) -> Result:
    if edits is not None:
        if any(value is not None for value in (path, old, new)):
            return Result.failure("Use edits or path/old/new, not both", code="invalid_tool_input")
        return run_edit_batch(edits)
    if path is None or old is None or new is None:
        return Result.failure("Provide edits or path/old/new", code="invalid_tool_input")
    try:
        file_path = safe_path(path)
        with current_workspace().editing([file_path]):
            text = file_path.read_bytes().decode("utf-8")
            old, new = _match_line_endings(text, old, new)

            count = text.count(old)
            if count == 0:
                return Result.failure("Error: old text not found", code="old_text_not_found")
            if count > 1:
                return Result.failure(f"Error: old text appears {count} times", code="old_text_not_unique", count=count)

            updated = text.replace(old, new, 1)
            atomic_write_text(file_path, updated)

        current_workspace().cache.clear()
        return Result.success(
            f"Edited {path}",
            data={"path": path, "replacements": 1, "snapshot_id": _written_snapshot(file_path, updated)},
            **_edit_stats([(text, updated)]),
        )
    except Exception as error:
        return Result.failure(f"Error: {error}", code="edit_error")


def _prepare_changes(edits, creates, *, require_snapshots=True) -> dict[Path, tuple[str | None, str]]:
    if not edits and not creates:
        raise ValueError("Provide edits or creates")
    prepared = {}
    identities = {}
    for item in edits:
        whole_file = isinstance(item, dict) and "content" in item
        keys = ("path", "content") if whole_file else ("path", "old", "new")
        if require_snapshots or whole_file:
            keys += ("snapshot_id",)
        if not isinstance(item, dict) or not all(isinstance(item.get(key), str) for key in keys):
            raise ValueError(f"Each edit requires string {', '.join(keys)}")
        path = safe_path(item["path"])
        if path not in prepared:
            raw = path.read_bytes()
            identities[path] = _snapshot_id(path, raw)
            text = raw.decode("utf-8")
            prepared[path] = (text, text)
        if item.get("snapshot_id") is not None and identities[path] != item["snapshot_id"]:
            raise ValueError(f"Stale read snapshot for {item['path']}")
        original, current = prepared[path]
        if whole_file:
            _, updated = _match_line_endings(original, "", item["content"])
            prepared[path] = (original, updated)
            continue
        old, new = _match_line_endings(original, item["old"], item["new"])
        if current.count(old) != 1:
            raise ValueError(f"Expected one matching hunk in {item['path']}")
        prepared[path] = (original, current.replace(old, new, 1))
    for item in creates:
        if not isinstance(item, dict) or not all(isinstance(item.get(key), str) for key in ("path", "content")):
            raise ValueError("Each create requires string path and content")
        path = safe_path(item["path"])
        if path in prepared or os.path.lexists(workspace_root() / item["path"]):
            raise ValueError(
                f"Create requires a new path: {item['path']}. Replacing a file requires its current snapshot_id."
            )
        prepared[path] = (None, item["content"])
    return prepared


def publish_changes(prepared: dict[Path, tuple[str | None, str]]) -> None:
    """Publish a prevalidated batch under the caller's workspace lock."""
    written = []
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


def run_edit_batch(edits: list[dict[str, str]], *, creates: list[dict[str, str]] | None = None) -> Result:
    """Validate the whole batch, then write; creation is exclusive even after review."""
    creates = creates or []
    if not edits and not creates:
        return Result.failure("Error: edits or creates are required", code="invalid_edit_batch")
    try:
        targets = [safe_path(item["path"]) for item in (*edits, *creates)]
        with current_workspace().editing(targets):
            prepared = _prepare_changes(edits, creates)
            if set(prepared) != set(targets):
                raise ValueError("Edit targets changed. Inspect the workspace again.")
            replacements = Counter(safe_path(item["path"]) for item in edits)
            publish_changes(prepared)
        current_workspace().cache.clear()
        return Result.success(
            f"Applied {len(edits)} edits and {len(creates)} creates across {len(prepared)} files",
            data={
                "base_snapshots": [{"path": item["path"], "snapshot_id": item["snapshot_id"]} for item in edits],
                "change_set": [{
                    "path": str(path.relative_to(workspace_root())),
                    "operation": "created" if before is None else "modified",
                    "replacements": replacements[path],
                    "snapshot_id": _written_snapshot(path, after),
                } for path, (before, after) in prepared.items()],
            },
            **_edit_stats(prepared.values()),
        )
    except Exception as error:
        return Result.failure(
            f"Error: {error}", code="edit_batch_conflict", conflict={"reason": str(error)},
        )


def _matching_lines(terms: tuple[str, ...], lines, relative: Path, limit: int) -> list[str]:
    if limit <= 0:
        return []
    matches = []
    for number, line in enumerate(lines, start=1):
        if any(term in line for term in terms):
            line_text = line.rstrip("\r\n")
            matches.append(f"{relative}:{number}:{line_text}")
            if len(matches) >= limit:
                break
    return matches


def _search_file(terms: tuple[str, ...], file_path: Path, workdir: Path, limit: int) -> list[str]:
    try:
        with file_path.open("r", encoding="utf-8") as handle:
            return _matching_lines(terms, handle, file_path.relative_to(workdir), limit)
    except (UnicodeDecodeError, OSError):
        return []


def _search(query: str | list[str], path: str = ".", limit: int | None = None, timeout: int = 30) -> Result:
    try:
        if limit is not None and limit < 0:
            return Result.failure("Error: limit cannot be negative", code="invalid_limit")
        file_path = safe_path(path)
        terms = (query,) if isinstance(query, str) else tuple(query)
        key = ("search", str(file_path), query if isinstance(query, str) else terms, limit, timeout)
        cached = current_workspace().cache.get(key)
        if cached is not None:
            return cached

        def searchable():
            return (f for f in iter_workspace_files(file_path) if current_workspace().visible(f))

        all_files = list(searchable())
        if not all_files:
            return Result.success(
                "", data={"query": query, "path": path, "limit": limit}, count=0
            )

        def signature_factory():
            return tree_signature(searchable(), workspace_root())

        signature = tree_signature(all_files, workspace_root())
        results: list[str] = []
        result_limit = min(limit, MAX_TOOL_OUTPUT_LINES) if limit is not None else MAX_TOOL_OUTPUT_LINES
        data = {"query": query, "path": path, "limit": limit}
        if file_path.is_file():
            relative = file_path.relative_to(workspace_root())
            # A targeted search can double as the read for an edit. Keep large
            # files and directory searches streaming, without retaining a tree of snapshots.
            if file_path.stat().st_size <= MAX_TOOL_OUTPUT_BYTES:
                try:
                    data["snapshot_id"], lines, _ = _read_snapshot(file_path, None)
                except UnicodeDecodeError:
                    pass  # Skip binary files just like streaming searches.
                else:
                    results = _matching_lines(terms, lines, relative, result_limit)
            else:
                results = _search_file(terms, file_path, workspace_root(), result_limit)
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(os.cpu_count() or 1, 8)) as executor:
                futures = [executor.submit(_search_file, terms, f, workspace_root(), result_limit) for f in all_files]
                try:
                    for future in concurrent.futures.as_completed(futures, timeout=timeout):
                        results.extend(future.result())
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
            data={**data, "narrow_query_to_continue": limit_reached},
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
