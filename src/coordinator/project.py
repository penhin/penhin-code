"""Local project preferences, shared conventions and decisions read by topic."""

from __future__ import annotations

import hashlib
import os
import re
from contextlib import contextmanager
from pathlib import Path
from typing import Literal
from uuid import uuid4

from filelock import FileLock
from penhin import redact_text, tool
from penhin_code.atomic_io import atomic_write_text, local_state_path
from penhin_code.models import (
    effective_thinking_level,
    model_thinking_levels,
    validate_model,
)
from penhin_code.tools.workspace import target_path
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
    private_inputs: dict[str, str] = Field(default_factory=dict)


class ProjectState:
    """Readers see an atomic snapshot, including edits made in a different terminal."""

    def __init__(self, root: Path, directory: Path):
        self.root = root.resolve()
        key = hashlib.sha256(str(root.resolve()).encode()).hexdigest()[:20]
        self.path = directory / f".project-{key}.json"
        # One reentrant lock also protects nested settings reads during an assignment.
        self._lock = FileLock(self.path.with_suffix(".lock"), timeout=5)
        # Suggestions belong to this terminal only. They never enter the model's memory index.
        self.suggestions: dict[str, tuple[str, str, str | None]] = {}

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

    @classmethod
    def open_local(cls, root: Path, directory: Path) -> ProjectState:
        """Open workspace-local preferences without following redirected state files."""
        state = cls(root, directory)
        local_state_path(state.root, state.path)
        local_state_path(state.root, state.path.with_suffix(".lock"))
        return state

    @property
    def settings(self) -> ProjectSettings:
        # On Windows even opening the old name during an atomic replace can fail.
        with self._lock.acquire(poll_interval=0.005):
            return ProjectSettings.model_validate_json(self.path.read_bytes()) if self.path.exists() else ProjectSettings()

    @contextmanager
    def edit(self):
        # Other terminals and background tasks can update disjoint settings.
        with self._lock.acquire(poll_interval=0.005):
            previous = self.settings
            updated = previous.model_copy(deep=True)
            yield updated
            if updated != previous:
                atomic_write_text(self.path, updated.model_dump_json(indent=2), mode=0o600, shared_state=True)

    def remember_mode(
        self, mode: str, *, solo_id: str | None = None, coordinator_id: str | None = None,
    ) -> str | None:
        """Record a foreground selection and its route back to Solo in one edit."""
        if mode not in {"solo", "coordinator"}:
            raise ValueError("Choose solo or coordinator")
        with self.edit() as settings:
            settings.mode = mode
            if coordinator_id is not None:
                settings.coordinator_id = coordinator_id
            if solo_id is not None:
                settings.solo_id = solo_id
            return settings.solo_id

    def memory_index(self) -> dict:
        settings = self.settings
        if not settings.notes and not settings.topics:
            return {}
        return {"pinned": settings.notes, "topics": list(settings.topics)}

    def set_worker_model(self, selection: tuple[str, str, str | None] | None) -> None:
        """Store a checked worker preference without switching the foreground session."""
        if selection is not None:
            provider, model, level = selection
            model = model.strip()
            validate_model(provider, model)
            level = effective_thinking_level(provider, model_thinking_levels(provider, model), level)
            selection = provider, model, level
        with self.edit() as settings:
            settings.worker_model = selection

    def input_name(self, path: str) -> str:
        file = target_path(self.root, path)
        if file.name.lower() in {"agents.md", "skill.md"}:
            raise ValueError("Project instructions cannot be a private task input")
        return os.path.normcase(str(file.relative_to(self.root)))

    def restrict(self, path: str, *, release=False):
        name = self.input_name(path)
        with self.edit() as settings:
            if release:
                settings.private_inputs.pop(name, None)
            else:
                settings.private_inputs.setdefault(name, "")

    @staticmethod
    def _entry(note: str, topic: str):
        note = redact_text(note.strip())
        if not note:
            raise ValueError("Provide a project note")
        title = redact_text(" ".join(topic.split()))
        if topic and (not title or len(note) > MAX_DECISION_CHARS):
            raise ValueError(f"Give a topic and a decision of at most {MAX_DECISION_CHARS} characters")
        if len(note) > MAX_PINNED_CHARS or len(title) > MAX_TOPIC_INDEX_CHARS:
            raise ValueError("Project note is too long")
        return title, note

    def suggest(self, note: str, topic: str):
        title, note = self._entry(note, topic)
        settings = self.settings
        previous = settings.topics.get(title)
        if previous == note or (not title and note in settings.notes):
            return {"already_saved": True}
        pending = (title, note, previous)
        key = next((k for k, v in self.suggestions.items() if v == pending), None)
        if not key:
            if len(self.suggestions) >= 8:
                raise ValueError("Too many pending suggestions. Continue the task without saving.")
            key = uuid4().hex[:12]
            self.suggestions[key] = pending
        return {"saved": False, "pending": key, "message": "Only the user can accept via /memory. Continue work."}

    def decide(self, key: str, *, accept: bool):
        if key not in self.suggestions:
            raise ValueError("Unknown memory suggestion. Review /memory.")
        title, note, previous = self.suggestions[key]
        if accept:
            with self.edit() as settings:
                if title and settings.topics.get(title) != previous:
                    raise ValueError("Topic changed. Review /memory before replacing it.")
                self._save(settings, title, note)
        del self.suggestions[key]

    def remember(self, note: str, *, topic: str = ""):
        title, note = self._entry(note, topic)
        with self.edit() as settings:
            self._save(settings, title, note)

    @staticmethod
    def _save(settings, title, note):
        if title:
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
        self.suggestions.clear()
