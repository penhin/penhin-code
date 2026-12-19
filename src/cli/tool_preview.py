"""Bounded, plain-text previews of untrusted Tool Invocation input."""

from penhin import redact_text
from penhin.auth.secrets import sensitive_name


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
                if name in {"read", "edit"} and key == "snapshot_id":
                    continue
                if name == "edit" and key in {"old", "new", "content"}:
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
