"""File edit previews, independent of the agent loop and terminal."""

from __future__ import annotations

import difflib
import hashlib

from penhin_code.tools.builtin.files import safe_path
from penhin_code.tools.workspace import workspace_root


def edit_preview(arguments: dict) -> str:
    """Preview against current bytes; execution independently revalidates snapshots."""
    prepared = {}
    edits = arguments.get("edits") or [arguments]
    for edit in edits:
        path = safe_path(edit["path"])
        raw = path.read_bytes()
        original, updated = prepared.get(
            path, (raw.decode("utf-8"), raw.decode("utf-8"))
        )
        snapshot = edit.get("snapshot_id")
        if (
            snapshot
            and snapshot
            != hashlib.sha256(str(path).encode() + b"\0" + raw).hexdigest()[:24]
        ):
            raise ValueError(f"Stale read snapshot for {edit['path']}")
        if not edit["old"] or updated.count(edit["old"]) != 1:
            raise ValueError(f"Expected one matching hunk in {edit['path']}")
        prepared[path] = (original, updated.replace(edit["old"], edit["new"], 1))
    chunks, added, removed = [], 0, 0
    for path, (before, after) in prepared.items():
        relative = str(path.relative_to(workspace_root()))
        lines = list(
            difflib.unified_diff(
                before.splitlines(keepends=True),
                after.splitlines(keepends=True),
                fromfile=f"a/{relative}",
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
