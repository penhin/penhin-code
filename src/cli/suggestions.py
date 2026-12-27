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

from penhin_code.tools.workspace import Workspace, run_git, using_workspace

if TYPE_CHECKING:
    from penhin.models import LLMUsage
    from penhin_code.agent.session import Session


def opening_prompt(workspace: Workspace, language: str = "en") -> str:
    """Offer a local review of the latest commit touching this workspace."""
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
    """One terminal's display feedback and generation budget. Only known hashes persist."""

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
    ) -> Callable[[], Suggestions] | None:
        """Reserve at most one isolated request per completed turn, before starting a worker."""
        if not (follow_up or reminders) or self.calls >= self.MAX_CALLS or session.model is None:
            return None
        if self.input_tokens + self.output_tokens >= self.MAX_CALLS * (self.INPUT_TOKENS + self.OUTPUT_TOKENS):
            return None
        status = session.status()
        checkpoint = (status.session_id, status.revision)
        if not status.has_messages or status.status != "complete" or checkpoint == self._last:
            return None
        self._last = checkpoint
        if follow_up and self._skip:
            self._skip -= 1
            follow_up = False
        now = monotonic()
        if not (follow_up or reminders) or now < self._next_call:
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
        try:
            request = session.side_question(
                _question(follow_up, reminders, language), input_tokens=self.INPUT_TOKENS,
                output_tokens=self.OUTPUT_TOKENS, on_usage=self._record_usage,
            )
        except (ValueError, RuntimeError):
            return None
        if request.revision != status.revision:
            return None
        self.calls += 1
        self._next_call = now + self.COOLDOWN

        def generate() -> Suggestions:
            try:
                data = json.loads(request.answer())
            except Exception:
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
    """A hint belongs to one idle draft. Typing or switching invalidates late replies."""

    def __init__(self):
        self.policy = SuggestionPolicy()
        self.project = ""
        self.clear()

    def start(self, workspace: Workspace) -> None:
        from penhin_code.config import load_config

        self.project = hashlib.sha256(str(workspace.root).encode()).hexdigest()
        saved = load_config().get("known_reminders")
        known = saved.get(self.project) if isinstance(saved, dict) else None
        self.policy = SuggestionPolicy(known if isinstance(known, list) else ())

    def clear(self):
        self.ticket = object()
        self.prompt = self.reminder = ""
        self.expanded = self.opening = False

    def dismiss_prompt(self, *, accepted=False):
        if self.prompt and not self.opening:
            if accepted:
                self.policy.accepted()
            else:
                self.policy.ignored()
        self.ticket = object()
        self.prompt = ""

    def feedback(self, action, language):
        from penhin_code.config import load_config, save_config

        text = self.policy.feedback(self.reminder, action, language)
        if action == "known":
            config = load_config()
            saved = config.get("known_reminders")
            saved = saved.copy() if isinstance(saved, dict) else {}
            saved.pop(self.project, None)
            saved[self.project] = self.policy.known
            config["known_reminders"] = dict(list(saved.items())[-32:])
            save_config(config)
        self.reminder, self.expanded = "", False
        return text

    def request(self, session, options, language, *, opening=False):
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
        usage = session.report.summary().get("usage")
        return self.policy.prepare(
            session, follow_up=options["suggestions"], reminders=options["reminders"],
            language=language, usage=usage[-1] if usage else None,
        )
