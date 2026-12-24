"""Bounded, plain-text previews of tool inputs and execution results."""

from dataclasses import dataclass

from penhin import redact_text
from penhin.auth.secrets import sensitive_name
from penhin_code.tools.files import FILE_CHANGES


MAX_TOOL_CARD_CHARS = 1_200
MAX_TOOL_CARD_LINES = 8
_MAX_NODES = 64
_MAX_DEPTH = 6
_MAX_STRING_CHARS = 16_384


def terminal_text(text: str, *, multiline: bool = True) -> str:
    """Remove terminal controls, retaining only deliberate line breaks."""
    return "".join(
        character if character.isprintable() or (multiline and character == "\n") else " "
        for character in text
    )


@dataclass(frozen=True)
class ToolOutcome:
    """Keep only the result fields needed for a transcript, never file bodies."""

    read_path: str = ""
    edit_paths: tuple[str, ...] = ()
    line_counts: tuple[int, int] | None = None
    exit_code: int | None = None
    reason: str = ""
    error: str = ""
    hint: str = ""
    logs: tuple[tuple[str, str, bool], ...] = ()

    @classmethod
    def from_result(cls, name, ok, detail):
        if type(detail) is not dict:
            return cls()
        data = detail["data"] if type(detail.get("data")) is dict else {}
        meta = detail["meta"] if type(detail.get("meta")) is dict else {}

        def plain(text):
            return terminal_text(redact_text(text))[:MAX_TOOL_CARD_CHARS] if type(text) is str else ""

        if ok and name == "read" and data.get("snapshot_id"):
            return cls(read_path=plain(data.get("path")))
        if ok and name in FILE_CHANGES:
            changes = data.get("change_set") or [data]
            paths = tuple(plain(item["path"]) for item in changes if type(item) is dict and "path" in item)
            counts = meta.get("lines_added"), meta.get("lines_removed")
            return cls(edit_paths=paths, line_counts=counts if all(type(n) is int and n >= 0 for n in counts) else None)
        logs = []
        if name == "bash":
            for channel in ("stdout", "stderr"):
                log = data.get(channel + "_output")
                if type(log) is dict and log.get("bytes") and type(log.get("output")) is str:
                    logs.append((channel, log["output"], bool(log.get("storage_truncated"))))
        code = data.get("returncode")
        return cls(
            exit_code=code if type(code) is int else None,
            reason=plain(meta.get("code")),
            error=plain(detail.get("error")) if not ok else "",
            hint=plain(meta.get("next_step")) if not ok else "",
            logs=tuple(logs),
        )


def tool_preview(value: object, *, name: str = "") -> str:
    """Bound traversal as well as output; never call arbitrary object repr/str."""
    remaining = _MAX_NODES
    lines: list[str] = []
    chars = 0

    def plain(text: str) -> str:
        # Do not slice a possible secret before redaction. Very large values are
        # omitted outright so neither redaction nor rendering scans megabytes.
        if len(text) > _MAX_STRING_CHARS:
            return "(value too large)"
        return terminal_text(redact_text(text))

    def emit(text: str) -> None:
        nonlocal chars
        available = MAX_TOOL_CARD_CHARS - chars
        lines.append(text[:available])
        chars += len(lines[-1]) + 1
        if len(text) > available or chars >= MAX_TOOL_CARD_CHARS or len(lines) >= MAX_TOOL_CARD_LINES:
            raise OverflowError

    def visit(item: object, prefix: str = "", depth: int = 0) -> None:
        nonlocal remaining
        remaining -= 1
        if remaining < 0 or depth > _MAX_DEPTH:
            raise OverflowError
        if type(item) is dict:
            for key, child in item.items():
                if type(key) is not str or len(key) > _MAX_STRING_CHARS:
                    raise ValueError
                # Show edit targets in the activity log. The approval surface
                # already presents the diff, and snapshot IDs are internal.
                if key == "snapshot_id" and (name == "read" or name in FILE_CHANGES):
                    continue
                if name in FILE_CHANGES and key in {"old", "new", "content"}:
                    continue
                label = " ".join(plain(key).split())
                if sensitive_name(key):
                    emit(f"{prefix}{label}: <redacted>")
                elif type(child) in (dict, list, tuple):
                    emit(f"{prefix}{label}")
                    visit(child, prefix + "  ", depth + 1)
                else:
                    visit(child, f"{prefix}{label}: ", depth + 1)
        elif type(item) in (list, tuple):
            for child in item:
                visit(child, prefix + "- ", depth + 1)
        else:
            if type(item) is str:
                text = plain(item)
            elif item is None:
                text = "null"
            elif type(item) is bool:
                text = "true" if item else "false"
            elif type(item) in (int, float):
                text = str(item)
            else:
                raise ValueError
            for line in text.splitlines() or [""]:
                emit(prefix + line)

    try:
        visit(value)
    except OverflowError:
        content = "\n".join(lines)
        return content[:MAX_TOOL_CARD_CHARS - 1].rstrip() + "…"
    except Exception:
        return "(input unavailable)"
    return "\n".join(lines) or "(no input)"
