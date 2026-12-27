"""File tool contracts, reading, search, snapshots, editing, and change previews."""

from __future__ import annotations

import concurrent.futures
import difflib
import hashlib
import json
import os
import re
from collections import Counter
from pathlib import Path
from threading import Event
from typing import Annotated, Callable

from penhin import ToolInput, ToolResult, redact_text, tool
from pydantic import Field

from penhin_code.atomic_io import atomic_write_text
from penhin_code.result import Result
from penhin_code.tools.outputs import MAX_TOOL_OUTPUT_BYTES, MAX_TOOL_OUTPUT_LINES, MAX_TOOL_RESULT_BYTES, bound_text
from penhin_code.tools.workspace import (
    current_workspace,
    is_ignored_path,
    iter_workspace_files,
    workspace_root,
)


DEFAULT_FILE_LINES = 200
LINE_COLUMN = r"^[1-9][0-9]*:[1-9][0-9]*$"
ReadOffset = Annotated[int, Field(ge=1)] | Annotated[str, Field(pattern=LINE_COLUMN)]
FILE_CHANGES = frozenset({"edit", "write"})

EDIT_GUIDANCE = (
    "Use edit(path, snapshot_id, old, new) for an exact replacement. "
    "For a whole file use write(path, content) to create or include snapshot_id to replace."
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
    limit: Annotated[int, Field(ge=1)] | None = None,
    offset: ReadOffset = 1,
    snapshot_id: str | None = None,
    line_numbers: bool = True,
    query: Annotated[str, Field(min_length=1)] | list[Annotated[str, Field(min_length=1)]] | None = None,
    pattern: Annotated[str, Field(min_length=1)] | None = None,
) -> ToolResult:
    """Read a file, list a directory, or search with query (one literal or a list matching any). For directories, pattern limits listings or searches to a relative glob such as **/*.txt. File offsets start at line 1, default 200 lines, maximum 2000. Continue with snapshot_id and offset=next_offset, including "line:column" for long lines. For output: logs use 1-based UTF-8 byte offsets and byte limits without filters."""
    if path.startswith("output:"):
        if not isinstance(offset, int):
            return Result.failure("Output reads require an integer byte offset", code="invalid_output").to_tool_result()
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


def _json_text_bytes(text: str) -> int:
    """Size in the model's tool result, excluding the surrounding JSON quotes."""
    return len(json.dumps(text, ensure_ascii=False).encode("utf-8")) - 2


def _text_page(
    lines: list[str], limit: int, *, start: int = 1, column: int = 1, numbered: bool = False,
) -> tuple[list[str], int | None]:
    """Prefer whole lines. Split an oversized first line at a Unicode character boundary."""
    page = []
    remaining = MAX_TOOL_OUTPUT_BYTES
    for number in range(start, min(start + limit, len(lines) + 1)):
        skip = column - 1 if number == start else 0
        prefix = f"{number}: " if numbered and not skip else ""
        # A character costs at least one byte. Avoid copying the entire remainder of a long line.
        text = prefix + lines[number - 1][skip:skip + remaining + 1]
        size = _json_text_bytes(text)
        if size > remaining:
            if page:
                break
            low, high = len(prefix), len(text)
            while low + 1 < high:
                middle = (low + high) // 2
                if _json_text_bytes(text[:middle]) <= remaining:
                    low = middle
                else:
                    high = middle
            return [text[:low]], column + low - len(prefix)
        page.append(text)
        remaining -= size + 2  # A newline is two bytes in JSON.
        if remaining < 0:
            break
    return page, None


class _SearchInterrupted(Exception):
    """A newer user instruction stopped this search, not the whole run."""


def _search_paths(paths):
    # Cache validators must consult the current task, not the one that cached the search.
    interrupt = current_workspace().interrupt_search
    if interrupt and interrupt():
        raise _SearchInterrupted
    for path in paths:
        if interrupt and interrupt():
            raise _SearchInterrupted
        yield path


def run_read(
    path: str, limit: int | None = None, line_numbers: bool = True,
    offset: ReadOffset = 1, snapshot_id: str | None = None, *,
    query: str | list[str] | None = None, pattern: str | None = None,
) -> Result:
    """Read a file snapshot, discover directory files, or search literal content."""
    try:
        if isinstance(offset, str):
            if not snapshot_id or not re.fullmatch(LINE_COLUMN, offset):
                return Result.failure("Use a line:column offset with its file snapshot_id", code="invalid_offset")
        elif offset < 1:
            return Result.failure("Error: offset must be at least 1", code="invalid_offset")
        if limit is not None and limit < 1:
            return Result.failure("Error: limit must be positive", code="invalid_limit")
        file_path = safe_path(path)
        if pattern is not None:
            if not file_path.is_dir():
                return Result.failure("A filename pattern requires a directory path.", code="invalid_tool_input")
            glob = Path(pattern)
            if not glob.parts or glob.anchor or ".." in glob.parts:
                return Result.failure("Use a nonempty glob relative to the directory.", code="invalid_tool_input")
        if query is not None:
            empty = not query or isinstance(query, list) and not all(query)
            if empty or snapshot_id is not None or offset != 1:
                return Result.failure("Content search requires a nonempty query without snapshot_id or offset.", code="invalid_tool_input")
            if not file_path.exists():
                return Result.failure(f"Path does not exist: {path}", code="read_error")
            return _search(query, path, limit=limit, pattern=pattern)
        if file_path.is_dir():
            if snapshot_id is not None:
                return Result.failure("snapshot_id is only supported for file reads.", code="invalid_tool_input")
            return _read_directory(path, limit, offset, pattern)
        key = ("read", str(file_path), limit, line_numbers, offset, snapshot_id)
        cached = current_workspace().cache.get(key)
        if cached is not None:
            return cached

        continuing_snapshot = snapshot_id is not None
        snapshot_id, snapshot_lines, original_bytes = _read_snapshot(file_path, snapshot_id)
        signature = file_signature(file_path) if not continuing_snapshot else None
        start = offset
        column = 1
        if isinstance(offset, str):
            offset, column = map(int, offset.split(":"))
            if offset > len(snapshot_lines) or column > len(snapshot_lines[offset - 1]):
                return Result.failure("Offset outside the requested snapshot", code="invalid_offset")
        requested_lines = DEFAULT_FILE_LINES if limit is None else min(limit, MAX_TOOL_OUTPUT_LINES)
        total_lines = len(snapshot_lines)
        page, next_column = _text_page(
            snapshot_lines, requested_lines, start=offset, column=column, numbered=line_numbers,
        )
        end_offset = offset + len(page) - 1
        next_offset = end_offset + 1 if end_offset < total_lines else None
        covered = {"start": offset, "end": end_offset}
        omitted_ranges = []
        if column > 1:
            covered["start_column"] = column
            omitted_ranges.append({"start": 1, "end": offset, "end_column": column - 1})
        elif offset > 1:
            omitted_ranges.append({"start": 1, "end": offset - 1})
        end = end_offset
        if next_column is not None:
            next_offset = f"{offset}:{next_column}"
            covered["end_column"] = next_column - 1
            end = f"{offset}:{next_column - 1}"
            omitted_ranges.append({"start": offset, "start_column": next_column, "end": total_lines})
        elif next_offset is not None:
            omitted_ranges.append({"start": next_offset, "end": total_lines})
        result = Result.success(
            "\n".join(page),
            data={
                "path": path,
                "snapshot_id": snapshot_id,
                "evidence_ref": f"read:{snapshot_id}:{start}-{end}",
                "covered_range": covered,
                "next_offset": next_offset,
                "complete": next_offset is None,
                "omitted_ranges": omitted_ranges,
            },
            truncated=next_offset is not None,
            original_bytes=original_bytes,
            original_lines=total_lines,
        )
        return current_workspace().cache.set(
            key,
            result,
            is_valid=(lambda: True) if signature is None else file_validator(file_path, signature),
        )
    except _SearchInterrupted:
        return Result.failure(
            "Search stopped for an urgent user correction. Results are incomplete. Do not infer absence of matches.",
            code="search_interrupted", data={"complete": False}, truncated=True,
        )
    except Exception as error:
        return Result.failure(f"Error: {error}", code="read_error")


def _matching_files(root: Path, pattern: str | None):
    workspace = current_workspace()
    paths = root.glob(pattern) if pattern is not None else iter_workspace_files(root)
    for file in _search_paths(paths):
        if pattern is not None and (not file.is_file() or is_ignored_path(file)):
            continue
        if workspace.visible(file) and (root == workspace.root or file.resolve().is_relative_to(root)):
            yield file


def _read_directory(path: str, limit: int | None, offset: int, pattern: str | None) -> Result:
    paths = sorted(str(f.relative_to(workspace_root())) for f in _matching_files(safe_path(path), pattern))
    page_size = MAX_TOOL_OUTPUT_LINES if limit is None else min(limit, MAX_TOOL_OUTPUT_LINES)
    # The persisted result has both a display string and a paths array. Reserve 1 KiB
    # for the envelope so the core never replaces the page and its cursor with a log.
    remaining = MAX_TOOL_RESULT_BYTES - 1024 - _json_text_bytes(path) - _json_text_bytes(pattern or "")
    page = []
    for name in paths[offset - 1:offset - 1 + page_size]:
        remaining -= 2 * _json_text_bytes(name) + 5  # Escaped newline, quotes and comma.
        if remaining < 0:
            if not page:
                raise ValueError("Directory entry exceeds the result size limit")
            break
        page.append(name)
    next_offset = offset + len(page) if offset - 1 + len(page) < len(paths) else None
    return Result.success(
        "\n".join(page),
        data={"kind": "directory", "path": path, "pattern": pattern,
              "paths": page, "total_count": len(paths), "next_offset": next_offset,
              "complete": next_offset is None},
        count=len(page), truncated=next_offset is not None,
    )


# Settings and startup hooks can change what runs in later sessions.
_PROTECTED_DIRECTORIES = frozenset("""
    .git .vscode .idea .husky .cargo .devcontainer .yarn .mvn .claude .penhin
""".split())
_PROTECTED_FILES = frozenset("""
    .claude.json .mcp.json .gitconfig .gitmodules
    .bashrc .bash_profile .bash_login .bash_aliases .bash_logout .profile
    .zshrc .zprofile .zshenv .zlogin .zlogout .envrc .npmrc .yarnrc .yarnrc.yml
    .pnp.cjs .pnp.loader.mjs .pnpmfile.cjs bunfig.toml .bunfig.toml .bazelrc
    .bazelversion .bazeliskrc .pre-commit-config.yaml lefthook.yml lefthook.yaml
    .lefthook.yml .lefthook.yaml gradle-wrapper.properties maven-wrapper.properties
    .devcontainer.json .ripgreprc pyrightconfig.json remote-settings.json
""".split())


def _protected_change(path: Path) -> bool:
    parts = tuple(p.casefold() for p in path.relative_to(workspace_root()).parts)
    return (
        bool(_PROTECTED_DIRECTORIES.intersection(parts))
        or (".config", "git") in zip(parts, parts[1:])
        or parts[-1] in _PROTECTED_FILES
    )


def ordinary_shell_target(name: str, *, directory: bool = False) -> bool:
    """Only literal, ordinary workspace destinations qualify for direct shell writes."""
    try:
        path = safe_path(name)
        if path == workspace_root() or path != Path(os.path.abspath(workspace_root() / name)):
            return False
        if _protected_change(path):
            return False
        if not path.exists():
            return True
        return path.is_dir() if directory else path.is_file() and path.stat().st_nlink == 1
    except (OSError, ValueError, RuntimeError):
        return False


def edit_approval_preview(arguments: dict, outputs, *, auto_review: bool = False) -> Result:
    """Validate the whole batch before deciding whether it needs a preview."""
    try:
        prepared, requested = _preview_targets(arguments)
        implicit = ordinary = False
        if auto_review:
            # Compare names to the very targets validated by _prepare_changes.
            protected = {path for path in prepared if _protected_change(path)}
            named = {path for path in requested if _protected_change(path)}
            implicit = protected != named
            ordinary = not protected and not named
            if ordinary and all(
                redact_text(text) == text for pair in prepared.values() for text in pair if text
            ):
                return Result.success(ordinary=True)
        diff, stats = _edit_diff(prepared)
        preview = redact_text(diff)
        if ordinary and preview == diff:
            return Result.success(ordinary=True)
        if len(preview.encode("utf-8")) > 12_000:
            saved = outputs.save(preview)
            preview = (
                bound_text(preview, max_bytes=12_000).text
                + f"\nFull diff: {saved['output']}"
            )
        return Result.success(preview, complete=preview == diff, implicit=implicit, preview_stats=stats)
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
    """Preview against current bytes. Execution independently revalidates snapshots."""
    prepared, _ = _preview_targets(arguments)
    preview, _ = _edit_diff(prepared)
    return preview


def _preview_targets(arguments: dict):
    if "content" in arguments:
        arguments = _write_batch(**arguments)
    single = any(arguments.get(key) is not None for key in ("path", "old", "new", "snapshot_id"))
    if arguments.get("edits") is not None and single:
        raise ValueError("Use edits or single-file arguments, not both")
    if arguments.get("creates") and single and not arguments.get("snapshot_id"):
        raise ValueError("Put new paths inside creates. Omit top-level path, old and new. Use edits for replacements.")
    edits = arguments.get("edits") or ([arguments] if single else [])
    creates = arguments.get("creates") or []
    prepared = _prepare_changes(edits, creates, require_snapshots=False)
    requested = {Path(os.path.abspath(workspace_root() / item["path"])) for item in (*edits, *creates)}
    return prepared, requested


def _edit_diff(prepared) -> tuple[str, dict[str, int]]:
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
    header = f"{len(prepared)} file(s), +{added} / -{removed}: {paths}\n\n"
    return header + "\n\n".join(chunks), dict(files=len(prepared), added=added, removed=removed)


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


def _matching_lines(terms: tuple[str, ...], lines, relative: Path, limit: int, check: Callable[[], None]) -> list[str]:
    if limit <= 0:
        return []
    matches = []
    for number, line in enumerate(lines, start=1):
        if number % 256 == 1:
            check()
        if any(term in line for term in terms):
            line_text = line.rstrip("\r\n")
            matches.append(f"{relative}:{number}:{line_text}")
            if len(matches) >= limit:
                break
    return matches


def _search_file(terms: tuple[str, ...], file_path: Path, workdir: Path, limit: int, check: Callable[[], None]) -> list[str]:
    check()
    try:
        with file_path.open("r", encoding="utf-8") as handle:
            return _matching_lines(terms, handle, file_path.relative_to(workdir), limit, check)
    except (UnicodeDecodeError, OSError):
        return []


def _search(
    query: str | list[str], path: str = ".", limit: int | None = None, timeout: int = 30,
    *, pattern: str | None = None,
) -> Result:
    # Pool workers do not inherit the workspace context. Once one worker
    # stops, no sibling may publish the resulting incomplete set as complete.
    interrupt = current_workspace().interrupt_search
    stopped = Event()

    def check():
        if stopped.is_set() or (interrupt and interrupt()):
            stopped.set()
            raise _SearchInterrupted

    try:
        check()
        file_path = safe_path(path)
        terms = (query,) if isinstance(query, str) else tuple(query)
        key = ("search", str(file_path), query if isinstance(query, str) else terms, pattern, limit, timeout)
        cached = current_workspace().cache.get(key)
        if cached is not None:
            return cached

        data = {"query": query, "path": path, "limit": limit}
        if pattern is not None:
            data["pattern"] = pattern
        all_files = list(_matching_files(file_path, pattern))
        if not all_files:
            return Result.success("", data=data, count=0)

        def signature_factory():
            return tree_signature(_matching_files(file_path, pattern), workspace_root())

        signature = tree_signature(_search_paths(all_files), workspace_root())
        results: list[str] = []
        timed_out = False
        result_limit = min(limit, MAX_TOOL_OUTPUT_LINES) if limit is not None else MAX_TOOL_OUTPUT_LINES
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
                    results = _matching_lines(terms, lines, relative, result_limit, check)
            else:
                results = _search_file(terms, file_path, workspace_root(), result_limit, check)
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(os.cpu_count() or 1, 8)) as executor:
                futures = []
                try:
                    for f in all_files:
                        check()
                        futures.append(executor.submit(_search_file, terms, f, workspace_root(), result_limit, check))
                    for future in concurrent.futures.as_completed(futures, timeout=timeout):
                        results.extend(future.result())
                        if len(results) >= result_limit:
                            break
                except concurrent.futures.TimeoutError:
                    timed_out = True
                finally:
                    if stopped.is_set():
                        for future in futures:
                            future.cancel()

        check()
        results = results[:result_limit]
        page, next_column = _text_page(results, result_limit)
        limit_reached = len(results) >= result_limit
        truncated = timed_out or limit_reached or len(page) < len(results) or next_column is not None
        result = Result.success(
            "\n".join(page),
            data={**data, "narrow_query_to_continue": truncated},
            count=len(page),
            collected_matches=len(results),
            truncated=truncated,
            limit_reached=limit_reached,
        )
        if timed_out:
            return result
        return current_workspace().cache.set(
            key,
            result,
            is_valid=tree_validator(signature_factory, signature),
        )
    except _SearchInterrupted:
        raise
    except Exception as error:
        return Result.failure(f"Error: {error}", code="search_error")
