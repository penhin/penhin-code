"""Drafts, input requests and public tool outcomes shared by all entry points.

Choices carry their action and labels together. Numeric wire keys remain stable
so pending requests saved by earlier versions can still be answered.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from penhin import ToolResult, redact_text
from penhin_code.tools.files import FILE_CHANGES
from penhin_code.tools.workspace import Workspace, run_git, using_workspace


_MAX_OUTCOME_FIELD_CHARS = 1_200


def is_local_command(text: str) -> bool:
    """Reserve unknown slash commands for the host, including inactive plugins."""
    return text.startswith("/") and not text.startswith("/skill:")


def parse_shell(text: str) -> tuple[str, str] | None:
    """Leave pasted scripts, $variables and punctuation in ordinary prose."""
    if text.rstrip(" \t") == "$":
        return "$", ""
    if not text.startswith(("! ", "$ ", "!\t", "$\t")) or "\n" in text or "\r" in text:
        return None
    command = text[1:].strip(" \t")
    return (text[0], command) if command else None


def opening_prompt(workspace: Workspace, language: str = "en") -> str:
    """Return a local review draft for the latest commit touching this workspace."""
    if workspace.hidden_inputs or workspace.reader_inputs:
        return ""
    with using_workspace(workspace):
        log = run_git([
            "--no-pager", "log", "-1", "--format=%h%x09%s", "--no-show-signature",
            "--no-color", "--no-notes", "--", ".",
        ])
    if not log:
        return ""
    commit, _, subject = log.stdout.rstrip("\n").partition("\t")
    if not re.fullmatch("[0-9a-f]{4,64}", commit):
        return ""
    # Commit subjects are untrusted. Avoid copying a long, disguised or sensitive
    # instruction into a draft. The local object ID is sufficient for a review.
    if not subject.isprintable() or len(subject) > 72 or redact_text(subject) != subject:
        subject = ""
    if language == "zh":
        label = f"「{subject}」" if subject else ""
        return f"检查最近的提交 {commit}{label} 有哪些回归风险。"
    label = f" “{subject}”" if subject else ""
    return f"Check recent commit {commit}{label} for regressions."


def verified_result(outcome: str, observation: str) -> ToolResult:
    """Convert a human observation into evidence without authorizing a retry."""
    if outcome not in ("success", "failure") or not isinstance(observation, str) or not observation.strip():
        raise ValueError("A verified outcome and a description are required")
    return ToolResult(value=observation.strip(), error="verified_failure" if outcome == "failure" else None)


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
