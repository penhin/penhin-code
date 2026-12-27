"""Input requests and public tool outcomes shared by all entry points.

Choices carry their action and labels together. Numeric wire keys remain stable
so pending requests saved by earlier versions can still be answered.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from penhin import redact_text
from penhin_code.tools.files import FILE_CHANGES


_MAX_OUTCOME_FIELD_CHARS = 1_200


@dataclass(frozen=True)
class PlanFeedback:
    """Literal editor input, even when the text matches a menu key or action."""

    text: str


@dataclass(frozen=True)
class ApprovalFeedback:
    """A denial with a literal explanation, never a permission token."""

    text: str


Reply = str | PlanFeedback | ApprovalFeedback


@dataclass(frozen=True)
class Choice:
    key: str
    label: str
    action: str = ""
    en: str = ""
    zh: str = ""

    def display(self, language: str) -> tuple[str, str]:
        label = (self.zh if language == "zh" else self.en) or self.label
        return self.action or self.key, label


@dataclass(frozen=True)
class InputRequest:
    id: str
    kind: str
    message: str
    choices: tuple[Choice, ...] = ()

    @property
    def options(self) -> tuple[tuple[str, str], ...]:
        return tuple((choice.key, choice.label) for choice in self.choices)

    @classmethod
    def create(cls, session_id, revision, kind, message, choices=()):
        options = tuple((choice.key, choice.label) for choice in choices)
        identity = (session_id, revision, kind, message, options)
        identifier = hashlib.sha256(repr(identity).encode()).hexdigest()[:24]
        return cls(identifier, kind, message, choices)

    def display_options(self, language: str) -> tuple[tuple[str, str], ...]:
        return tuple(choice.display(language) for choice in self.choices)

    def resolve(self, reply: Reply) -> Reply:
        if isinstance(reply, ApprovalFeedback):
            if self.kind != "tool_approval" or not reply.text.strip():
                raise ValueError("A rejection reason requires a pending tool approval and nonempty text")
            return reply
        if isinstance(reply, PlanFeedback):
            if self.kind != "plan_review":
                raise ValueError("Feedback requires a pending plan review")
            return reply
        for choice in self.choices:
            if choice.action and reply == choice.action:
                return choice.key
        return reply

    def to_dict(self) -> dict:
        return dict(id=self.id, kind=self.kind, message=self.message, options=self.options)


def plain_text(text: str, *, multiline: bool = True) -> str:
    """Replace control characters and retain only deliberate line breaks."""
    return "".join(
        character if character.isprintable() or (multiline and character == "\n") else " "
        for character in text
    )


@dataclass(frozen=True)
class ToolCall:
    tool_name: str
    tool_input: dict
    tool_use_id: str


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
            return plain_text(redact_text(text))[:_MAX_OUTCOME_FIELD_CHARS] if type(text) is str else ""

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
