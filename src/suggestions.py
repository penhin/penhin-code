"""Optional, draft-only suggestions from local work or a completed conversation."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from time import monotonic
from typing import TYPE_CHECKING, Literal

from penhin import redact_text
from penhin_code.interaction import opening_prompt
from penhin_code.tools.workspace import Workspace

if TYPE_CHECKING:
    from penhin.models import LLMUsage
    from penhin_code.agent.session import Session


@dataclass(frozen=True)
class Suggestions:
    prompt: str = ""
    reminder: str = ""


def _fingerprint(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text).casefold().rstrip(".。!?！？")
    return hashlib.sha256(" ".join(normalized.split()).encode()).hexdigest()


def _plain(value: object, limit: int) -> str:
    if not isinstance(value, str) or len(value) > limit or not value.isprintable():
        return ""
    value = value.strip()
    if value.startswith(("/", "!", "$")) or value.casefold() in {"q", "quit", "exit"} or redact_text(value) != value:
        return ""
    return value


def _question(follow_up: bool, reminders: bool, language: str) -> str:
    instructions = [
        "Use only the latest completed exchange. Return just a JSON object with optional single-line strings.",
        "Avoid generic advice, secrets, commands and requests for permission. Return {} if nothing is useful.",
        "Write in Chinese." if language == "zh" else "Write in English.",
    ]
    if follow_up:
        instructions.append(
            'For "prompt", predict one concrete next question the user would ask in their own voice. '
            'Keep it under 160 characters and specific to unfinished work or a decision.'
        )
    if reminders:
        instructions.append(
            'For "reminder", name one important trade-off or limitation missing from the last reply. '
            'Keep it under 320 characters and include the supporting evidence.'
        )
    return " ".join(instructions)


class SuggestionPolicy:
    """Feedback and generation budget for one workspace. Only known hashes persist."""

    MAX_CALLS = 8
    COOLDOWN = 60
    INPUT_TOKENS = 2048
    OUTPUT_TOKENS = 512
    MAX_KNOWN = 64

    def __init__(self, known: Iterable[str] = ()):
        self.known = tuple(dict.fromkeys(
            key for key in known if isinstance(key, str) and re.fullmatch("[0-9a-f]{64}", key)
        ))[-self.MAX_KNOWN:]
        self.calls = self.acceptances = 0
        self.metered = self.input_tokens = self.output_tokens = 0
        self._ignored = self._skip = 0
        self._generated: set[tuple[str, int]] = set()
        self._last = None
        self._next_call = 0.0

    def ignored(self) -> None:
        """Count a visible prompt once when the user chooses to do something else."""
        self._ignored = min(4, self._ignored + 1)
        self._skip = (1 << (self._ignored - 1)) - 1

    def accepted(self) -> None:
        self.acceptances += 1
        self._ignored = self._skip = 0

    def _record_usage(self, usage: LLMUsage) -> None:
        self.input_tokens += usage.input_tokens
        self.output_tokens += usage.output_tokens
        self.metered += 1

    def feedback(
        self, reminder: str, action: Literal["known", "dismiss", "quote"], language: str = "en",
    ) -> str:
        """Return a draft only for explicit quotation. Dismissal lasts for one display."""
        reminder = _plain(reminder, 320)
        if not reminder:
            return ""
        if action == "known":
            key = _fingerprint(reminder)
            if key not in self.known:
                self.known = (*self.known, key)[-self.MAX_KNOWN:]
        elif action == "quote":
            if language == "zh":
                return f"请说明这条提醒的依据和影响：「{reminder}」"
            return f"Explain the evidence and implications of this reminder: “{reminder}”"
        return ""

    def prepare(
        self, session: Session, *, follow_up: bool = False, reminders: bool = False,
        language: str = "en", usage: dict | None = None,
        on_usage: Callable[[LLMUsage], None] | None = None,
    ) -> Callable[[], Suggestions] | None:
        """Reserve at most one isolated request per completed turn, before starting a worker."""
        if type(follow_up) is not bool or type(reminders) is not bool:
            raise ValueError("Expected explicit boolean suggestion options")
        if not (follow_up or reminders) or self.calls >= self.MAX_CALLS or session.model is None:
            return None
        if self.input_tokens + self.output_tokens >= self.MAX_CALLS * (self.INPUT_TOKENS + self.OUTPUT_TOKENS):
            return None
        status = session.status()
        checkpoint = (status.session_id, status.revision)
        if not status.has_messages or status.status != "complete":
            return None
        if checkpoint == self._last or checkpoint in self._generated:
            return None
        now = monotonic()
        if now < self._next_call:
            return None
        self._last = checkpoint
        if follow_up and self._skip:
            self._skip -= 1
            follow_up = False
        if not (follow_up or reminders):
            return None
        # An omitted cache metric means the provider doesn't report it.
        usage = usage or {}
        if usage.get("cache_read_input_tokens") == 0:
            return None
        used = max(
            status.estimated_input_tokens, usage.get("context_tokens") or 0,
            (usage.get("input_tokens") or 0) + (usage.get("output_tokens") or 0),
        )
        if status.context_window and used >= status.context_window * 0.85:
            return None

        def metered(usage: LLMUsage) -> None:
            self._record_usage(usage)
            if on_usage is not None:
                on_usage(usage)

        try:
            request = session.side_question(
                _question(follow_up, reminders, language), input_tokens=self.INPUT_TOKENS,
                output_tokens=self.OUTPUT_TOKENS, on_usage=metered,
            )
        except (ValueError, RuntimeError):
            return None
        if request.revision != status.revision:
            return None
        self._generated.add(checkpoint)
        self.calls += 1
        self._next_call = now + self.COOLDOWN

        def generate() -> Suggestions:
            try:
                data = json.loads(request.answer())
            except Exception:  # noqa: BLE001 - a failed optional provider must not interrupt editing
                return Suggestions()
            if not isinstance(data, dict):
                return Suggestions()
            prompt = _plain(data.get("prompt"), 160) if follow_up else ""
            reminder = _plain(data.get("reminder"), 320) if reminders else ""
            if reminder and _fingerprint(reminder) in self.known:
                reminder = ""
            return Suggestions(prompt, reminder)

        return generate


class EditorHints:
    """Workspace-scoped suggestions. Presentation and draft ownership stay with the client."""

    def __init__(self):
        self.policy = SuggestionPolicy()
        self.project = ""

    def start(self, workspace: Workspace) -> None:
        from penhin_code.config import load_config

        self.project = hashlib.sha256(str(workspace.root).encode()).hexdigest()
        saved = load_config().get("known_reminders")
        known = saved.get(self.project) if isinstance(saved, dict) else None
        self.policy = SuggestionPolicy(known if isinstance(known, list) else ())

    def reminder_feedback(self, reminder: str, action: Literal["known", "dismiss", "quote"], language: str) -> str:
        from penhin_code.config import load_config, save_config

        text = self.policy.feedback(reminder, action, language)
        if action == "known":
            config = load_config()
            saved = config.get("known_reminders")
            saved = saved.copy() if isinstance(saved, dict) else {}
            saved.pop(self.project, None)
            saved[self.project] = self.policy.known
            config["known_reminders"] = dict(list(saved.items())[-32:])
            save_config(config)
        return text

    def request(
        self, session: Session, options: dict[str, bool], language: str, *, opening: bool = False,
        on_usage: Callable[[LLMUsage], None] | None = None,
    ) -> Callable[[], Suggestions] | None:
        if opening:
            if not options["opening"] or session.status().has_messages:
                return None

            def recent_work():
                try:
                    if session.memory_state and session.memory_state.settings.private_inputs:
                        return Suggestions()
                    return Suggestions(opening_prompt(session.workspace, language))
                except (ValueError, OSError):
                    return Suggestions()

            return recent_work
        if not (options["suggestions"] or options["reminders"]):
            return None
        records = session.report.summary().get("usage")
        usage = records[-1] if isinstance(records, list) and records and isinstance(records[-1], dict) else None
        return self.policy.prepare(
            session, follow_up=options["suggestions"], reminders=options["reminders"],
            language=language, usage=usage, on_usage=on_usage,
        )

    def generate_once(
        self, session: Session, *, expected_revision: int, follow_up: bool = False, reminders: bool = False,
        language: str = "en", on_usage: Callable[[LLMUsage], None] | None = None,
    ) -> dict[str, str | int | bool]:
        """An explicit, metered request against the exact displayed checkpoint.

        No automatic editor preferences are read or written by this operation.
        Each enabled result is optional and may only be inserted by the user.
        """
        if type(follow_up) is not bool or type(reminders) is not bool or not (follow_up or reminders):
            raise ValueError("Choose a follow-up or reminder before generating suggestions")
        project = hashlib.sha256(str(session.workspace.root).encode()).hexdigest()
        if language not in ("en", "zh") or self.project != project:
            raise ValueError("Unexpected language or workspace")

        def generate():
            if session.steering_active or session.status().status != "complete":
                raise ValueError("Finish the current task before requesting suggestions")
            options = {"suggestions": follow_up, "reminders": reminders}
            job = self.request(session, options, language, on_usage=on_usage)
            result = job() if job else Suggestions()
            return {
                "prompt": result.prompt, "reminder": result.reminder,
                "quote": self.policy.feedback(result.reminder, "quote", language),
                "requested": bool(job), "calls": self.policy.calls, "metered": self.policy.metered,
                "tokens": self.policy.input_tokens + self.policy.output_tokens,
            }

        return session.control_at_checkpoint(expected_revision, generate)
