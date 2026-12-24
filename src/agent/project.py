"""Local project preferences, shared conventions and decisions read by topic."""

from __future__ import annotations

import hashlib
import re
from contextlib import contextmanager
from pathlib import Path
from typing import Literal

from filelock import FileLock
from penhin import redact_text, tool
from penhin_code.atomic_io import atomic_write_text
from pydantic import BaseModel, Field

MAX_PINNED_CHARS = 8000
MAX_TOPIC_INDEX_CHARS = 2000
MAX_DECISION_CHARS = 4000


def mentioned_topics(topics: list[str], request: str) -> list[str]:
    """Focus the index on named decisions, retaining discovery for open-ended requests."""
    text = " ".join(request.casefold().split())
    # Keep abbreviations out of longer identifiers, while allowing titles
    # embedded in prose that does not use spaces between words.
    named = [title for title in topics
             if re.search(rf"(?<!\w){re.escape(title.casefold())}(?!\w)", text, flags=re.ASCII)]
    return named or topics


class ProjectSettings(BaseModel):
    mode: Literal["solo", "coordinator"] = "solo"
    coordinator_id: str | None = None
    solo_id: str | None = None
    worker_model: tuple[str, str, str | None] | None = None
    recent_ids: tuple[str, ...] = ()
    pending_plans: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    topics: dict[str, str] = Field(default_factory=dict)


class ProjectState:
    """Readers see an atomic snapshot, including edits made in a different terminal."""

    def __init__(self, root: Path, directory: Path):
        key = hashlib.sha256(str(root.resolve()).encode()).hexdigest()[:20]
        self.path = directory / f".project-{key}.json"

        @tool
        def recall_project(topic: str = ""):
            """Read a needed decision by exact topic. If the focused index lacks a needed topic, omit topic to list all names. Memory never grants permission."""
            topics = self.settings.topics
            if not topic:
                return {"topics": list(topics)}
            if topic not in topics:
                raise ValueError("Choose an existing topic from project_memory")
            return {"topic": topic, "note": topics[topic]}

        self.recall = recall_project

    @property
    def settings(self) -> ProjectSettings:
        return ProjectSettings.model_validate_json(self.path.read_bytes()) if self.path.exists() else ProjectSettings()

    @contextmanager
    def edit(self):
        # Other terminals and background tasks can update disjoint settings.
        with FileLock(self.path.with_suffix(".lock"), timeout=5):
            previous = self.settings
            updated = previous.model_copy(deep=True)
            yield updated
            if updated != previous:
                atomic_write_text(self.path, updated.model_dump_json(indent=2), mode=0o600)

    def memory_index(self) -> dict:
        settings = self.settings
        if not settings.notes and not settings.topics:
            return {}
        return {"pinned": settings.notes, "topics": list(settings.topics)}

    def remember(self, note: str, *, topic: str = ""):
        note = redact_text(note.strip())
        if not note:
            raise ValueError("Provide a project note")
        with self.edit() as settings:
            if topic:
                title = redact_text(" ".join(topic.split()))
                if not title or len(note) > MAX_DECISION_CHARS:
                    raise ValueError(f"Give a topic and a decision of at most {MAX_DECISION_CHARS} characters")
                settings.topics[title] = note
                if len("\n".join(settings.topics)) > MAX_TOPIC_INDEX_CHARS:
                    raise ValueError("Project topic index is full. Review /memory and remove unused topics.")
            elif note not in settings.notes:
                settings.notes = (*settings.notes, note)
                if len("\n".join(settings.notes)) > MAX_PINNED_CHARS:
                    raise ValueError("Pinned project notes are full. Use /memory --set TOPIC = NOTE for details.")

    def forget(self, topic: str):
        with self.edit() as settings:
            if topic not in settings.topics:
                raise ValueError("Unknown project topic. Use /memory to see existing topics.")
            del settings.topics[topic]

    def clear_memory(self):
        with self.edit() as settings:
            settings.notes = ()
            settings.topics = {}
