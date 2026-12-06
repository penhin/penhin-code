"""Portable input requests shared by terminal and JSON entry points.

Choices carry their action and labels together. Numeric wire keys remain stable
so pending requests saved by earlier versions can still be answered.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass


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

    def resolve(self, reply: str) -> str:
        for choice in self.choices:
            if choice.action and reply == choice.action:
                return choice.key
        return reply

    def to_dict(self) -> dict:
        return dict(id=self.id, kind=self.kind, message=self.message, options=self.options)
