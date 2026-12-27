import asyncio
import json
import math
import subprocess
from bisect import bisect_right
from concurrent.futures import Future
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from queue import Queue
from threading import Event, Lock, Thread, get_ident
from time import monotonic
from typing import Callable, Protocol, TypeVar

from penhin import CancellationToken, redact_text
from penhin.capabilities import AudioClip, CapabilityUnavailable, DraftChanged, DraftSnapshot, InvocationExpired
from penhin.commands import InvocationScope
from penhin.auth import provider_auth_ids, provider_display_name
from penhin_code.agent.report import command_facts, file_facts
from penhin_code.cli.audio import capture_pcm16
from penhin_code.cli.completions import InlineCompletion, IssueCompletion
from penhin_code.cli.spelling import SpellingProcessor, dictionary
from penhin_code.cli.suggestions import EditorHints
from penhin_code.config import editor_options, get_language, load_config, save_config
from penhin_code.interaction import ApprovalFeedback, PlanFeedback, Reply, ToolOutcome

from prompt_toolkit import PromptSession
from prompt_toolkit.completion import ConditionalCompleter
from prompt_toolkit.document import Document
from prompt_toolkit.history import DummyHistory, InMemoryHistory
from prompt_toolkit.application import Application, get_app, run_in_terminal
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.formatted_text.utils import split_lines
from prompt_toolkit.key_binding import KeyBindings, merge_key_bindings
from prompt_toolkit.filters import Condition, has_completions
from prompt_toolkit.layout.processors import AfterInput, BeforeInput, ConditionalProcessor, PasswordProcessor
from prompt_toolkit.layout import DynamicContainer, HSplit, Layout, VSplit
from prompt_toolkit.layout.containers import ConditionalContainer, ScrollOffsets, Window, WindowAlign
from prompt_toolkit.layout.controls import FormattedTextControl, UIContent, UIControl
from prompt_toolkit.layout.dimension import Dimension
from prompt_toolkit.layout.menus import CompletionsMenuControl
from prompt_toolkit.keys import Keys
from prompt_toolkit.data_structures import Point
from prompt_toolkit.layout.margins import ScrollbarMargin
from prompt_toolkit.mouse_events import MouseButton, MouseEvent, MouseEventType
from prompt_toolkit.styles import Style
from prompt_toolkit.utils import get_cwidth
from prompt_toolkit.widgets import TextArea
from rich.columns import Columns
from rich.console import Console, Group
from rich.live import Live
from rich.markdown import Markdown
from rich.panel import Panel
from rich.text import Text

from penhin_code.cli.tool_preview import MAX_TOOL_CARD_LINES, terminal_text, tool_preview
from penhin_code.cli import local_shell, reply
from penhin_code.tools.files import FILE_CHANGES


def tr(english: str, chinese: str, **values) -> str:
    """Localize host interface text without changing IDs or external content."""
    text = chinese if get_language() == "zh" else english
    return text.format(**values) if values else text


console = Console()
prompt_session = None
status_context = None
active_terminal = None
LATEST_SCROLL = 1_000_000
MAX_CARD_WIDTH = 84  # 80 text columns plus the border and inset.
PENHIN_MARK = ("  ▄████▄", " ▐█ ◉ █▌", "  ▀█▁█▀")


def _configure_key_timeouts(app: Application) -> None:
    # A lone Escape waits twice: once for terminal bytes, once for a possible
    # Alt binding. Keep those waits short while preserving human-paced Emacs
    # sequences such as Ctrl-X Ctrl-X and complete Alt/arrow sequences.
    app.ttimeoutlen = 0.01
    default_timeout = app.timeoutlen

    def adjust_timeout(processor) -> None:
        pending = processor.key_buffer
        app.timeoutlen = (
            0.05 if len(pending) == 1 and pending[0].key == Keys.Escape
            else default_timeout
        )

    # prompt_toolkit fires this event before scheduling the next key timeout.
    app.key_processor.after_key_press += adjust_timeout


class PromptBack(KeyboardInterrupt):
    """Esc leaves one prompt; Ctrl-C and EOF abort the enclosing interaction."""


def _terminal_style(*, accent, mark, muted, border, success, warning, error, user="bg:default fg:default"):
    """Keep the terminal background and use the same roles throughout the transcript."""
    return Style.from_dict({
        "prompt": f"bold {accent}",
        "mark": f"bold {mark}",
        "prompt-label": muted,
        "user-message": user,
        "user-message.label": f"bold {accent}",
        "activity": muted,
        "heading": "bold",
        "border": border,
        "card-content": "fg:default",
        "pygments.keyword": f"bold {mark}",
        "pygments.name.function": accent,
        "pygments.literal.string": success,
        "pygments.literal.number": warning,
        "pygments.comment": f"{muted} italic",
        "composer": "fg:default",
        "bottom-toolbar": "bg:#adc6df #223d58 noreverse",
        "bottom-toolbar.primary": "bold #102b46",
        "bottom-toolbar.permission": "bold",
        "bottom-toolbar.permission.default": "#005c28",
        "bottom-toolbar.permission.auto-review": "#806700",
        "bottom-toolbar.permission.full-access": "#9c171b",
        "bottom-toolbar.warning": "bold #842c11",
        "success": success,
        "error": f"bold {error}",
        "warning": f"bold {warning}",
        "completion-menu": "bg:default fg:default noreverse",
        "completion-menu.completion": "bg:default fg:default noreverse",
        "completion-menu.completion.current": f"bg:default {accent} bold noreverse",
        "completion-menu.meta.completion": f"bg:default {muted} noreverse",
        "completion-menu.meta.completion.current": f"bg:default {accent} noreverse",
        "scrollbar.background": "bg:default",
        "scrollbar.button": f"bg:{border}",
        "scrollbar.arrow": f"{muted} nobold",
    })


THEMES = {
    "terminal": (("Terminal colors", "跟随终端"), _terminal_style(
        accent="ansicyan", mark="ansibrightblue", muted="fg:default", border="ansibrightblack",
        success="ansigreen", warning="ansiyellow", error="ansired",
    )),
    "dark": (("Dark background", "深色背景"), _terminal_style(
        accent="#67e8f9", mark="#3b82f6", muted="#94a3b8", border="#475569", user="bg:#1b2c42 #e0ecfa",
        success="#4ade80", warning="#fbbf24", error="#f87171",
    )),
    "light": (("Light background", "浅色背景"), _terminal_style(
        accent="#03647a", mark="#1d4ed8", muted="#475569", border="#94a3b8", user="bg:#e5f2fc #102b46",
        success="#15803d", warning="#92400e", error="#b91c1c",
    )),
}


_CARD_TITLES = {
    "system": ("System", "系统"),
    "mode": ("Mode", "工作模式"),
    "permissions": ("Permissions", "权限"),
    "model": ("Model", "模型"),
    "worker_model": ("Worker Model", "子 Agent 模型"),
    "question": ("Question", "问题"),
    "approval": ("Approval required", "等待审批"),
    "error": ("Error", "错误"),
    "warning": ("Warning", "警告"),
}

def current_theme() -> str:
    name = load_config().get("theme")
    return name if isinstance(name, str) and name in THEMES else "terminal"


def set_theme(name: str) -> None:
    _, style = THEMES[name]
    save_config({**load_config(), "theme": name})
    if active_terminal is not None:
        active_terminal.app.style = style
        active_terminal.app.invalidate()
    if prompt_session is not None:
        prompt_session.style = style


def _terminal_width(text: str) -> int:
    return get_cwidth(text)


def _fit_terminal_width(text: str, width: int) -> str:
    width = max(0, width)
    fitted: list[str] = []
    used = 0
    for character in text:
        character_width = _terminal_width(character)
        if used + character_width > width:
            break
        fitted.append(character)
        used += character_width
    return "".join(fitted) + " " * (width - used)


def _clip_terminal_width(text: str, width: int) -> str:
    if width <= 0:
        return ""
    if _terminal_width(text) <= width:
        return text
    return _fit_terminal_width(text, width - 1).rstrip() + "…"


def _wrap_terminal_width(text: str, width: int) -> list[str]:
    """Soft-wrap text by terminal display width without discarding characters."""
    if not text:
        return [""]
    lines: list[str] = []
    current: list[str] = []
    used = 0
    for character in text:
        character_width = _terminal_width(character)
        if current and used + character_width > width:
            lines.append("".join(current))
            current, used = [], 0
        current.append(character)
        used += character_width
    lines.append("".join(current))
    return lines


def _tool_card_content(name: str, tool_input: object) -> str:
    return tool_preview(tool_input, name=name)


def _card_header(width: int, title: str, *details: str, style: str) -> FormattedText:
    """Keep the sender visible and fit complete usage fields in the top border."""
    title = _clip_terminal_width(title, width - 10)
    prefix = f"╭──╴ {title} ╶"
    remaining = width - _terminal_width(prefix)
    # Only show complete fields, leaving a rule between the title and metadata.
    detail = next((item for item in details if _terminal_width(item) + 5 <= remaining), "")
    label = f" {detail} " if detail else ""
    line = "─" * (remaining - _terminal_width(label) - 2)
    return FormattedText([
        (style, prefix), ("class:border", line), ("class:prompt-label", label), ("class:border", "─╮"),
    ])


@dataclass(eq=False)
class MessageCard:
    """A user-visible terminal transcript event."""

    kind: str
    name: str
    content: str
    created_at: str = field(default_factory=lambda: datetime.now().strftime("%H:%M"))
    tokens: int | None = None
    status: str | None = None
    output: str = ""
    output_truncated: bool = False
    thread_id: str | None = None
    details: str | None = None
    activity: "TurnActivity | None" = None
    started: float | None = None
    elapsed: float = 0
    outcome: ToolOutcome = ToolOutcome()
    expanded: bool = False
    expanded_blocks: frozenset[int] = frozenset()
    log_page: "LogPage | None" = None
    _owner: "Transcript | None" = field(default=None, repr=False, compare=False)
    _layout: tuple | None = field(default=None, init=False, repr=False)

    def duration(self):
        return self.elapsed + (monotonic() - self.started if self.started is not None else 0)


@dataclass(frozen=True)
class LogPage:
    channel: str
    text: str
    offsets: tuple[int, ...]
    next_offset: int | None


@dataclass
class TurnActivity:
    """The foreground steps behind one answer, retained only in the terminal."""

    steps: list[MessageCard]
    elapsed: float
    expanded: bool = False
    reads: int = 0
    changed: int = 0
    commands: int = 0
    failures: int = 0
    line_counts: tuple[int, int] | None = None

    @classmethod
    def completed(cls, steps, elapsed, report):
        """Count once at completion. Keep localized labels responsive to language changes."""
        activity = cls(steps, elapsed)
        tools = [step for step in steps if step.kind == "tool"]
        activity.reads = len({step.outcome.read_path for step in tools if step.outcome.read_path})
        activity.failures = sum(step.status == "failed" for step in tools)
        if report is None:
            activity.commands = sum(step.name == "bash" for step in tools)
            return activity
        paths, activity.commands = report
        activity.changed = len(paths)
        edits = [step.outcome for step in tools if step.name in FILE_CHANGES and step.status == "done"]
        targets = [path for edit in edits for path in edit.edit_paths]
        # Count each edited path once and require agreement with the workspace report.
        if paths and len(paths) == len(targets) and paths == set(targets) and all(edit.line_counts for edit in edits):
            activity.line_counts = (
                sum(edit.line_counts[0] for edit in edits), sum(edit.line_counts[1] for edit in edits),
            )
        return activity

    @property
    def has_summary(self):
        return bool(self.reads or self.changed or self.commands or self.failures)

    def summary(self, width: int) -> FormattedText:
        compact = width < 36
        parts = []
        if self.reads:
            text = "1 file read" if self.reads == 1 else f"{self.reads} files read"
            label = tr(f"Read {self.reads}" if compact else text, f"读取 {self.reads} 个文件")
            parts.append([("class:activity", label)])
        if self.changed:
            text = "1 file changed" if self.changed == 1 else f"{self.changed} files changed"
            label = tr(f"Changed {self.changed}" if compact else text, f"变更 {self.changed} 个文件")
            parts.append([("class:activity", label)])
        if self.line_counts:
            added, removed = self.line_counts
            parts.append([("class:success", f"+{added}"), ("class:error", f" -{removed}")])
        if self.commands:
            text = "1 command" if self.commands == 1 else f"{self.commands} commands"
            label = tr(f"{self.commands} cmd" if compact else text, f"{self.commands} 条命令")
            parts.append([("class:activity", label)])
        if self.failures:
            parts.append([("class:warning", tr(f"{self.failures} failed", f"{self.failures} 次失败"))])
        parts.append([("class:activity", self.label(compact=True))])
        spans, used = [], 2
        for part in parts:
            size = sum(_terminal_width(text) for _, text in part)
            if spans:
                if used + 3 + size > width:
                    spans.append(("", "\n"))
                    used = 2
                else:
                    spans.append(("class:activity", " · "))
                    used += 3
            spans.extend(part)
            used += size
        return reply.wrap(spans, width)

    def label(self, *, compact: bool = False) -> str:
        elapsed = round(self.elapsed, 1)
        if self.elapsed < 0.1:
            duration = tr("<0.1s", "<0.1 秒")
        elif elapsed < 60:
            duration = tr(f"{elapsed:g}s", f"{elapsed:g} 秒")
        else:
            hours, rest = divmod(round(self.elapsed), 3600)
            minutes, seconds = divmod(rest, 60)
            if hours:
                duration = tr(f"{hours}h", f"{hours} 小时")
                if minutes:
                    duration += tr(f" {minutes}m", f" {minutes} 分")
            else:
                duration = tr(f"{minutes}m", f"{minutes} 分")
                if seconds:
                    duration += tr(f" {seconds}s", f" {seconds} 秒")
        return duration if compact else tr("Worked for {time}", "用时 {time}", time=duration)

    def header(self, width: int, name: str, *, latest: bool) -> FormattedText:
        title = tr("Activity", "执行过程") if self.expanded else name
        marker = "▾ " if self.expanded else "▸ "
        if not self.expanded and self.has_summary:
            elapsed = short = marker + tr("Activity", "执行过程")
        else:
            elapsed = marker + self.label()
            short = marker + self.label(compact=True)
        details = []
        if latest:
            action = tr("Collapse", "收起") if self.expanded else tr("Expand", "展开")
            details.extend((f"{elapsed}    {action} (Ctrl+O)", f"{elapsed}  (Ctrl+O)", f"{short}  (Ctrl+O)"))
        details.extend((elapsed, short))
        return _reply_header(width, title, *details, activity=True)


@dataclass
class CardStream:
    transcript: "Transcript"
    card: MessageCard

    def write(self, text: str) -> None:
        with self.transcript._lock:
            self.card.content += text
            if text:
                self.transcript._unread_replies.add(self.card)
        self.transcript.changed(stream=self.card)

    def finish(self, *, tokens: int | None = None) -> None:
        with self.transcript._lock:
            self.card.tokens = tokens
        self.transcript.changed()


@dataclass
class Transcript:
    """Structured transcript state owned by the Terminal UI Surface."""

    cards: list[MessageCard] = field(default_factory=list)
    _unread_replies: set[MessageCard] = field(default_factory=set, init=False, repr=False)
    _steps: list[MessageCard] | None = field(default=None, init=False, repr=False)
    _report: tuple[frozenset[str], int] | None = field(default=None, init=False, repr=False)
    _lock: Lock = field(default_factory=Lock, init=False, repr=False)
    on_change: Callable[[bool], None] | None = field(default=None, repr=False)
    _version: object = field(default_factory=object, init=False, repr=False)
    _stream: MessageCard | None = field(default=None, init=False, repr=False)
    _timed: bool = field(default=False, init=False, repr=False)

    def unread_replies(self, *, at_bottom: bool) -> int:
        """Count each answer once, even if its stream started before the reader scrolled up."""
        with self._lock:
            if at_bottom:
                self._unread_replies.clear()
            return len(self._unread_replies)

    def changed(self, *, follow=True, stream=None) -> None:
        # Only the last card can grow without moving any earlier rows.
        with self._lock:
            if stream is not None and self.cards and self.cards[-1] is stream:
                self._stream = stream
            else:
                self._version = object()
                self._stream = None
        callback = self.on_change
        if callback is not None:
            try:
                callback(follow)
            except Exception:
                # A repaint failure (including a loop closing concurrently)
                # must not lose the card handle or interrupt tool execution.
                return

    def begin_turn(self) -> None:
        with self._lock:
            self._steps = []
            self._report = None

    def record_summary(self, summary):
        with self._lock:
            paths = frozenset(change.path for change in file_facts(summary) or ())
            self._report = paths, len(command_facts(summary).rows)

    def finish_turn(self, elapsed: float | None) -> None:
        """Fold only a completed run. Queued input and worker updates stay independent."""
        with self._lock:
            steps, self._steps = self._steps, None
            if elapsed is None or not steps:
                return
            # The execution report arrives after the assistant's final text.
            report = steps.pop() if steps[-1].kind == "report" else None
            if steps and steps[-1].kind == "agent" and isinstance(steps[-1].content, str) and steps[-1].content.strip():
                answer = steps.pop()
                if report and (steps or "\n" in report.content):
                    steps.append(report)
                elif report:
                    self.cards.remove(report)
            elif report:
                answer = report
            else:
                return
            if steps:
                grouped = set(steps)
                self._unread_replies.difference_update(grouped)
                self.cards[:] = [card for card in self.cards if card not in grouped]
                answer.activity = TurnActivity.completed(steps, elapsed, self._report)
        self.changed()

    def _append(self, card: MessageCard) -> None:
        self.cards.append(card)
        if self._steps is not None and card.kind in {"agent", "tool", "approval", "question", "progress", "report"}:
            self._steps.append(card)

    def add_message(
        self, kind: str, name: str, content: str, *, tokens: int | None = None, status: str | None = None,
    ) -> MessageCard:
        with self._lock:
            card = MessageCard(kind, name, content, tokens=tokens, status=status)
            self._append(card)
            if kind == "agent" and content:
                self._unread_replies.add(card)
        self.changed()
        return card

    def start_stream(self, name: str) -> CardStream:
        return CardStream(self, self.add_message("agent", name, ""))

    def update_thread(self, identifier, name, content, status, *, details=None, expanded=None):
        """One live card per session. Expanding never changes the draft or input target."""
        with self._lock:
            card = next((item for item in reversed(self.cards) if item.thread_id == identifier), None)
            follow = card is None or expanded is not None
            if card is None:
                card = MessageCard("thread", name, content, status=status, thread_id=identifier)
                self.cards.append(card)
            elif expanded is not None and card.status == status and "\n" not in content:
                # A saved session lookup has no live progress or completion summary.
                content = card.content
            if status == "queued" or status == "running" and card.status in {"complete", "failed"}:
                card.elapsed = 0
            if status == "running" and card.started is None:
                card.started = monotonic()
            elif status != "running" and card.started is not None:
                card.elapsed, card.started = card.duration(), None
            card.name, card.content, card.status = name, content, status
            if expanded is not None:
                card.details = details if expanded else None
            elif card.details is not None and details is not None:
                card.details = details
        self.changed(follow=follow)

    def expanded(self, identifier: str) -> bool:
        with self._lock:
            return any(card.thread_id == identifier and card.details is not None for card in self.cards)

    def add_tool_call(self, name: str, tool_input: object) -> MessageCard:
        name = terminal_text(name[:100], multiline=False) if type(name) is str else tr("(tool unavailable)", "（工具不可用）")
        try:
            content = _tool_card_content(name, tool_input)
        except Exception:
            content = tr("(input unavailable)", "（无法显示输入）")
        with self._lock:
            card = MessageCard("tool", name, content, status="running", started=monotonic(), _owner=self)
            self._append(card)
        self.changed(stream=card)
        return card

    def finish_tool_call(self, card: MessageCard, *, ok: bool, detail=None) -> None:
        try:
            outcome = ToolOutcome.from_result(card.name, ok, detail)
        except Exception:
            outcome = ToolOutcome()
        with self._lock:
            if card._owner is not self:
                return
            card.status = "done" if ok else "failed"
            card.elapsed, card.started = card.duration(), None
            card.outcome = outcome
        self.changed()

    def append_tool_output(self, card: MessageCard, text: str) -> None:
        with self._lock:
            if card._owner is not self:
                return
            # A streaming command must not grow the terminal transcript without bound.
            output = card.output + terminal_text(text)
            card.output = output[-8_000:]
            card.output_truncated |= len(output) > len(card.output)
        self.changed(stream=card if card.started is not None else None)

    def render(self) -> str:
        return "".join(text for _style, text in self.formatted())

    def formatted(self, width: int = 60, *, activity_handler=None, action_handler=None, skip=None) -> FormattedText:
        # Snapshot only visible steps. Streams keep updating their original cards.
        with self._lock:
            cards = [*self.cards]
            expanded = {
                card: card.activity.steps
                for card in cards if card.activity and card.activity.expanded
            }
            snapshots = {card: replace(card) for card in cards}
            snapshots.update((step, replace(step)) for steps in expanded.values() for step in steps)
        self._timed = any(card.started is not None for original, card in snapshots.items() if original is not skip)
        language = get_language()
        width = max(1, width)
        latest = next((card for card in reversed(cards) if snapshots[card].activity), None)
        result = FormattedText()
        line_number = 0
        previous = ""

        def append(original: MessageCard, *, reviewing=False, group=None) -> None:
            nonlocal previous, line_number
            card = snapshots[original]

            def action(kind, value=None):
                return action_handler(original, kind, value) if action_handler else None

            separate = previous in {"tool", "thread"} and previous != card.kind
            if card.kind == "user" and result:
                # A compact notice ends with one newline. Replies already leave a blank row.
                separate = not "".join(part[1] for part in result[-2:]).endswith("\n\n")
            if separate:
                result.append(("", "\n"))
                line_number += 1
            if original is skip:
                return
            card_width = width if card.kind in {"list", "startup"} else min(MAX_CARD_WIDTH, width)
            try:
                if group:
                    count = len({snapshots[item].outcome.read_path for item in group})
                    text = tr(f"Read {count} files", f"读取 {count} 个文件") if count > 1 else tr(
                        f"Read 1 file {len(group)} times", f"重复读取 1 个文件 {len(group)} 次",
                    )
                    label = "  ✓ " + text + (" ▾" if card.expanded else " ▸")
                    fragments = _clickable([("class:success", _clip_terminal_width(label, width) + "\n")], action("toggle"))
                elif card.kind in {"agent", "user"}:
                    # Keep only the current layout of a reply. A streaming tail should
                    # not reparse, highlight and wrap every preceding message.
                    key = (card_width, language, action_handler, card.name, card.created_at,
                           card.content, card.tokens, card.expanded_blocks, card.activity,
                           card.activity.expanded if card.activity else False)
                    cached = original._layout
                    if cached is None or cached[0] != key:
                        fragments = self._format_card(card, card_width, action, reviewing=reviewing)
                        original._layout = (key, fragments)
                    else:
                        fragments = cached[1]
                else:
                    fragments = self._format_card(card, card_width, action, reviewing=reviewing)
            except Exception:
                # Never interpolate a broken card or exception into the diagnostic.
                fragments = _diagnostic_card(card_width)
            result.extend(fragments)
            line_number += sum(text.count("\n") for _, text, *_ in fragments)
            previous = card.kind

        index = 0
        while index < len(cards):
            original = cards[index]
            card = snapshots[original]
            index += 1
            if card.outcome.read_path:
                start = index - 1
                while index < len(cards) and snapshots[cards[index]].outcome.read_path:
                    index += 1
                if index > start + 1:
                    group = cards[start:index]
                    append(original, group=group)
                    if card.expanded:
                        for step in group:
                            append(step, reviewing=True)
                    continue
            if card.activity:
                header = card.activity.header(min(width, MAX_CARD_WIDTH), card.name, latest=original is latest)
                handler = activity_handler(line_number, card.activity) if activity_handler else None
                result.extend(_clickable(header, handler))
                line_number += 1
                previous = "activity"
                for step in expanded.get(original, ()):
                    append(step, reviewing=True)
            append(original)
        return result

    @staticmethod
    def _format_card(card: MessageCard, width: int, action, *, reviewing=False) -> FormattedText:
        result = FormattedText()
        content = terminal_text(card.content)
        if width < 12 or card.kind == "list":
            if card.details:
                content += "\n" + terminal_text(card.details)
            for line in content.splitlines():
                result.append(("class:card-content", _clip_terminal_width(line, width) + "\n"))
            return result
        if card.kind == "tool":
            return _format_tool(card, content, width, action, reviewing=reviewing)
        if card.kind == "thread":
            return _format_thread(card, content, width, action)
        if card.kind == "user":
            return _format_user_message(content, width, card.status)
        if card.kind == "aside":
            return _format_notice(card.name, content, "class:prompt-label", width)
        if card.kind in {"agent", "progress", "report"}:
            return _format_dialogue(card, content, width, action)
        if card.kind in {"mode", "permissions", "model", "worker_model"}:
            return _format_setting(card, content, width)
        if card.kind == "system" and "\n" not in content and _terminal_width(content) <= width - 4:
            gap = width - 4 - _terminal_width(content + card.created_at)
            stamp = " " * gap + card.created_at if gap >= 2 else ""
            return FormattedText([("class:prompt-label", "  ◇ " + content + stamp + "\n")])
        if card.kind in {"error", "warning", "approval", "question"}:
            title = tr(*_CARD_TITLES[card.kind])
            style = "class:warning" if card.kind != "error" else "class:error"
            if card.kind in {"approval", "question"} and card.status:
                title = tr("Approval", "审批") if card.kind == "approval" else title
                title += " · " + card.status
                style = "class:prompt-label"
            return _format_notice(title, content, style, width)
        if card.kind == "planning":
            for line in content.splitlines():
                heading = line.startswith("#")
                style = "bold class:card-content" if heading else "class:card-content"
                for part in _wrap_terminal_width(line.lstrip("# ") if heading else line, width):
                    result.append((style, part + "\n"))
            result.append(("", "\n"))
            return result
        if card.kind == "startup":
            lines = content.splitlines()
            mark_width = max(map(_terminal_width, PENHIN_MARK)) + 2
            show_mark = all(_terminal_width(line) + mark_width <= width for line in lines)
            for index, line in enumerate(lines):
                if show_mark:
                    color = "class:mark" if index == 1 else "class:prompt"
                    result.append((color, _fit_terminal_width(PENHIN_MARK[index], mark_width)))
                if index == len(lines) - 1 and _terminal_width(line) > width:
                    line = str(Path("…") / Path(line).name)
                style = "class:heading" if index == 0 else "class:prompt-label"
                result.append((style, _clip_terminal_width(line, width) + "\n"))
            result.append(("", "\n"))
            return result
        style = "class:prompt-label bold"
        name = tr(*_CARD_TITLES[card.kind]) if card.kind in _CARD_TITLES else card.name
        usage = (f"{card.tokens} tok  " if card.tokens is not None else "") + card.created_at
        result.extend(_card_header(width, terminal_text(name, multiline=False), usage, card.created_at, style=style))
        result.append(("", "\n"))
        for line in content.splitlines() or [""]:
            for wrapped_line in _wrap_terminal_width(line, width - 4):
                body = _fit_terminal_width(wrapped_line, width - 4)
                result.extend((("class:border", "│ "), ("class:card-content", body), ("class:border", " │\n")))
        result.append(("class:border", "╰" + "─" * (width - 2) + "╯\n\n"))
        return result


def _clickable(fragments, handler):
    if handler:
        return FormattedText([(style, text, handler) for style, text in fragments])
    return FormattedText(fragments)


def _format_setting(card: MessageCard, content: str, width: int) -> FormattedText:
    """Drop the timestamp, then shorten the label, before wrapping the values."""
    label, separator, values = content.partition("：" if "：" in content else ": ")
    if not separator:
        label, values = "", content
    label += separator
    prefix = "  ◇ " if width >= 42 else "◇ "
    available = width - _terminal_width(prefix)
    if _terminal_width(label + values) > available:
        label = label.replace(" Changed:", ":").replace("已切换：", "：")
    old, arrow, new = values.rpartition(" -> ")
    style = "class:prompt"
    if card.kind == "permissions":
        style = {
            "Approval": "class:success bold", "Auto-review": "class:warning", "Full access": "class:error",
        }.get(new, style)
    gap = available - _terminal_width(label + values + card.created_at)
    if _terminal_width(label + values) > available:
        if arrow and _terminal_width(label + old + "->" + new) <= available:
            arrow = "->"
        elif _terminal_width(values) <= available:
            label = label.rstrip() + "\n"
        elif arrow:
            arrow = "\n-> "
    spans = [("class:card-content", label), ("class:prompt-label", old + arrow), (style, new)]
    if gap >= 2:
        spans.append(("class:prompt-label", " " * gap + card.created_at))
    return reply.wrap(spans, width, prefix=("class:prompt-label", prefix))


def _format_notice(title: str, content: str, style: str, width: int, *, inline=True) -> FormattedText:
    lines = content.splitlines()
    if inline and len(lines) == 1 and _terminal_width(title + lines[0]) + 5 <= width:
        return reply.wrap([(style, title + "  "), ("class:card-content", content)], width, prefix=(style, " ┃ "))
    result = FormattedText()
    for index, line in enumerate([title, *lines]):
        body_style = style if not index else reply.diff_style(line)
        for part in _wrap_terminal_width(line, width - 3):
            result.extend(((style, " ┃ "), (body_style, part + "\n")))
    return result


def _format_user_message(content: str, width: int, delivery: str | None = None) -> FormattedText:
    """Use one continuous band, with wrapped text aligned under the first line."""
    name = tr("You", "你")
    if delivery == "steer":
        name = tr("Steer", "补充")
    elif delivery == "urgent":
        name = tr("Urgent", "优先纠偏")
    elif delivery == "queued":
        name = tr("Queued", "排队")
    label = "  " + name + "  "
    inset = _terminal_width(label)
    result = FormattedText()
    for line in content.splitlines() or [""]:
        for part in _wrap_terminal_width(line, width - inset - 2):
            result.append(("class:user-message.label", " " * inset if result else label))
            result.append(("class:user-message", _fit_terminal_width(part, width - inset) + "\n"))
    result.append(("", "\n"))
    return result


def _reply_header(width: int, name: str, *details: str, activity: bool = False) -> FormattedText:
    """Share the answer's divider with its timing or usage, without adding a row."""
    if width < 12:
        return FormattedText([("class:activity", _clip_terminal_width(details[-1], width) + "\n")])
    available = width - 4
    reserve = min(available // 2, _terminal_width(details[-1]) + 2) if activity else 0
    name = _clip_terminal_width(terminal_text(name, multiline=False), available - reserve)
    space = available - _terminal_width(name)
    detail = next((text for text in details if _terminal_width(text) + 4 <= space), "")
    if activity and not detail:
        detail = _clip_terminal_width(details[-1], space - 2)
    gap = space - _terminal_width(detail)
    rule = " " + "─" * (gap - 2) + " " if gap >= 4 else " " * gap
    return FormattedText([
        ("class:prompt", "  " + name), ("class:border", rule),
        ("class:activity" if activity else "class:prompt-label", detail + "\n"),
    ])


def _format_dialogue(card: MessageCard, content: str, width: int, action) -> FormattedText:
    result = FormattedText()
    if card.kind == "agent" and (not card.activity or card.activity.expanded):
        usage = (f"{card.tokens} tok  " if card.tokens is not None else "") + card.created_at
        result.extend(_reply_header(width, card.name, usage, card.created_at))
    if card.kind == "agent" and content:
        try:
            result.extend(reply.render(content, width - 2, card.expanded_blocks, action, tr))
        except Exception:
            # An incomplete Markdown construct or lexer must not hide the answer.
            result.extend(reply.wrap([("class:card-content", content)], width - 2))
    else:
        for line in content.splitlines() or [""]:
            result.extend(reply.wrap([("class:prompt-label", line)], width - 2))
    if card.activity and card.activity.has_summary and not card.activity.expanded:
        result.extend(_clickable(card.activity.summary(width), action("activity")))
    result.append(("", "\n"))
    return result


def _format_thread(card: MessageCard, content: str, width: int, action) -> FormattedText:
    title, _, preview = content.partition("\n")
    marker, _, status = terminal_text(card.name, multiline=False).partition(" ")
    if not status:
        marker, status = "◉", marker
    if not preview:
        preview = status
    elif card.status in {"failed", "interrupted", "waiting"}:
        preview = status + " · " + preview
    style = {
        "waiting": "class:warning", "approval": "class:warning", "failed": "class:error",
        "interrupted": "class:error", "paused": "class:prompt-label", "blocked": "class:prompt-label",
        "complete": "class:prompt-label",
    }.get(card.status, "class:prompt")
    elapsed = card.duration()
    clock = f"{elapsed:.0f}s" if elapsed or card.started is not None else ""
    clock = clock.rjust(7) if width >= 36 else ""
    prefix = "  " + marker + " "
    space = width - _terminal_width(prefix + clock)
    column = min(space // 2, 28)
    if card.status in {"waiting", "approval"} and _terminal_width(preview) > space - column:
        preview = tr("Approval", "等待审批") if card.status == "approval" else tr("Needs input", "等待答复")
    title_style = style + " bold" if card.status in {"failed", "interrupted", "waiting", "approval"} else "class:heading"
    row = [(style, prefix)]
    if space >= 22:
        row.append((title_style, _fit_terminal_width(_clip_terminal_width(title, column - 2), column)))
        row.append((style, _fit_terminal_width(_clip_terminal_width(preview, space - column), space - column)))
        row.append(("class:prompt-label", clock + "\n"))
    else:
        row.append((title_style, _clip_terminal_width(title, space) + "\n"))
        row.append((style, "    " + _clip_terminal_width(preview, width - 4) + "\n"))
    result = _clickable(row, action("thread"))
    if card.details:
        if _terminal_width(title) > column - 2:
            result.extend(reply.wrap([("class:heading", title)], width, prefix=("", "    ")))
        for line in terminal_text(card.details).splitlines():
            for part in _wrap_terminal_width(line, width - 4):
                result.append(("class:card-content", "    " + part + "\n"))
    return result


def _format_tool(card: MessageCard, content: str, width: int, action, *, reviewing: bool) -> FormattedText:
    outcome = card.outcome
    failed = card.status == "failed"
    running = card.status == "running"
    show_all = card.expanded or reviewing
    if card.name == "read" or card.name in FILE_CHANGES:
        content = content.removeprefix("path: ")
        if outcome.edit_paths:
            content = ", ".join(outcome.edit_paths)
        elif card.name in FILE_CHANGES:
            content = ", ".join(
                line.removeprefix("  - path: ") for line in content.splitlines() if line not in {"edits", "creates"}
            )
    elif card.name == "bash":
        content = content.removeprefix("command: ")
    if failed:
        title = tr("Command failed", "命令失败") if card.name == "bash" else tr(
            "{name} failed", "{name} 失败", name=card.name,
        )
        if outcome.reason == "timeout":
            title = tr("Command timed out", "命令超时")
        elif outcome.exit_code is not None:
            title += tr(" · Exit code {code}", " · 退出码 {code}", code=outcome.exit_code)
        error = outcome.error.strip()
        lines = [content]
        if error and error not in card.output:
            lines.append(error)
        if outcome.hint and outcome.hint not in error:
            lines.append(outcome.hint)
        result = _format_notice(title, "\n".join(lines), "class:error", width, inline=False)
    else:
        # The shell can exit with zero after an earlier command failed.
        shell_exit = card.name == "bash" and outcome.exit_code is not None
        marker = "○" if shell_exit else "✓"
        if running:
            marker = "◉"
        name = {"read": "Read", "edit": "Edit", "write": "Write", "bash": "Bash"}.get(card.name, card.name)
        marker_style = "class:prompt-label" if shell_exit or running else "class:success"
        header = [(marker_style, "  " + marker + " "), ("class:prompt-label", name)]
        suffix = []
        if shell_exit:
            suffix.append(("class:prompt-label", tr(
                "  Shell exit {code}", "  Shell 退出码 {code}", code=outcome.exit_code,
            )))
        if outcome.line_counts:
            added, removed = outcome.line_counts
            suffix = [("class:success", f"  +{added}"), ("class:error", f" -{removed}")]
        if running:
            suffix.append(("class:prompt-label", tr("  running", "  运行中")))
        if running or card.name == "bash":
            suffix.append(("class:prompt-label", f" {card.duration():.1f}s"))
        # The compact line is a preview. Expanding a turn always shows the
        # complete bounded input, even when it wraps onto several lines.
        if not show_all:
            available = width - sum(_terminal_width(text) for _, text in suffix) - 6
            if available < 4:
                suffix = []
                available = width - 6
            header[1] = (header[1][0], _clip_terminal_width(name, available))
            room = available - _terminal_width(header[1][1])
            content = _clip_terminal_width(" ".join(content.splitlines()), room)
        spans = [*header, ("class:card-content", "  " + content), *suffix]
        result = _clickable(reply.wrap(spans, width, prefix=("", "")), action("toggle") if not reviewing else None)

    output = [part for raw in card.output.splitlines() for part in _wrap_terminal_width(raw, width - 4)]
    if show_all and card.output_truncated:
        result.append(("class:prompt-label", "    " + _clip_terminal_width(
            tr("… earlier output omitted", "… 已省略较早的输出"), width - 4,
        ) + "\n"))
    can_expand = len(output) > 2 or card.output_truncated
    if not show_all:
        output = output[-MAX_TOOL_CARD_LINES:] if running else output[-2:]
    for line in output:
        result.append(("class:error" if failed else "class:prompt-label", (" ┃ " if failed else "    ") + line + "\n"))
    if failed and not reviewing and can_expand:
        label = tr("▾ Hide output", "▾ 收起输出") if card.expanded else tr("▸ View output", "▸ 查看输出")
        result.extend(_clickable(reply.wrap([("class:prompt-label", label)], width), action("toggle")))
    if outcome.logs and (failed or show_all):
        result.extend(_format_logs(card, width, action))
    return result


def _format_logs(card: MessageCard, width: int, action) -> FormattedText:
    page = card.log_page
    result = FormattedText()
    for channel, ref, truncated in card.outcome.logs:
        opened = page and page.channel == channel
        label = "▾ " if opened else "▸ "
        label += tr("Saved output", "已保存的输出") if channel == "stdout" else tr("Saved errors", "已保存的错误")
        if truncated:
            label += tr(" (truncated)", "（已截断）")
        result.extend(_clickable(reply.wrap([("class:prompt-label", label)], width),
                                 action("log", None if opened else (channel, ref, (0,)))))
        if opened:
            for line in page.text.splitlines():
                result.extend(reply.wrap([("class:card-content", line)], width, prefix=("", "    ")))
            if len(page.offsets) > 1:
                label = tr("‹ Previous page", "‹ 上一页")
                result.extend(_clickable(reply.wrap([("class:prompt", label)], width),
                                         action("log", (channel, ref, page.offsets[:-1]))))
            if page.next_offset is not None:
                label = tr("Next page ›", "下一页 ›")
                result.extend(_clickable(reply.wrap([("class:prompt", label)], width),
                                         action("log", (channel, ref, (*page.offsets, page.next_offset)))))
    return result


def _diagnostic_card(width: int) -> FormattedText:
    return FormattedText([
        ("class:prompt-label", _clip_terminal_width(line, width) + "\n")
        for line in (tr("╭─ diagnostic", "╭─ 诊断"), tr("│ Rendering unavailable", "│ 无法显示内容"), tr("╰─ failed", "╰─ 失败"), "")
    ])


@dataclass
class SelectionSurface:
    """A temporary, keyboard-first page displayed in place of the transcript."""

    title: str
    options: tuple[tuple[str, str], ...]
    reply: Queue[Reply | None | PromptBack]
    scroll_position: int
    selected: int = 0
    group_by_prefix: bool = True
    inline: bool = False
    number_prefix: str = ""
    draft: Document = field(default_factory=Document)
    card: MessageCard | None = None
    on_select: Callable[[str], None] | None = None
    details: str = ""

    def matching_options(self, query: str) -> list[tuple[str, str]]:
        normalized = "" if self.inline else query.casefold()
        options = [option for option in self.options if not normalized or normalized in option[0].casefold() or normalized in option[1].casefold()]
        self.selected = max(0, min(self.selected, len(options) - 1))
        return options


def configure_status(context=None) -> None:
    global status_context
    status_context = context


def _toolbar_hint(width: int, *variants: str) -> FormattedText:
    padding = "  " if width >= 40 else ""
    available = width - 2 * len(padding)
    text = next((value for value in variants if _terminal_width(value) <= available), variants[-1])
    return FormattedText([("class:bottom-toolbar", padding + _clip_terminal_width(text, available))])


def permission_label(mode: str, *, localized: bool = True) -> str:
    english, chinese = {
        "default": ("Approval", "默认权限"),
        "auto-review": ("Auto-review", "自动审核"),
        "full-access": ("Full access", "完全访问"),
    }[mode]
    return tr(english, chinese) if localized else english


def _context_labels(used: int, window: int | None) -> tuple[str, ...]:
    if not window:
        return (f"{used / 1000:.1f}k · Token limit unknown", f"{used / 1000:.1f}k")
    # Model catalogs use both decimal and binary units for million-token windows.
    if window >= 1_000_000:
        unit = 1_048_576 if window % 1_048_576 == 0 else 1_000_000
        limit = f"{window / unit:g}M"
    else:
        limit = f"{window / 1000:g}k"
    percent = f"{used / window:.1%}"
    usage = f"{used / 1000:.1f}k/{limit}"
    return f"{usage} ({percent})", usage, percent


def _composer_status(width: int, *, shortcuts: bool = True, hints: tuple[str, ...] = ()) -> FormattedText:
    """Pair work mode and permissions with the current model and its context."""
    if status_context is None:
        return FormattedText()
    padding = "  " if width >= 40 else ""
    available = width - 2 * len(padding)
    gap = 4 if width >= 40 else 2
    # Keep the layout stable as the permission changes and usage grows to 100%.
    mode_label = "Mode: " if width >= 52 else ""
    permission_prefix = "Permissions: " if width >= 52 else ""
    shortcuts = shortcuts and not hints
    mode_hint = " (Ctrl+T)" if shortcuts and width >= 64 else ""
    permission_hint = " (Shift+Tab)" if shortcuts and width >= 64 else ""

    status = status_context.status()
    work_mode = _clip_terminal_width(status_context.mode.title(), available)
    project = status_context.project
    active = project.active_count if project else 0
    tasks = f"   {active} active" if active else ""
    if status_context.model is None:
        identity = "/login to start" if available >= 32 else "/login"
    else:
        identity = terminal_text(runtime_identity(status.provider, status.model), multiline=False)
    room = available - _terminal_width(mode_label + work_mode + mode_hint) - gap
    if tasks and _terminal_width(tasks + identity) > room:
        count = f" ({active})"
        tasks = count if _terminal_width(count) <= room else ""
    if _terminal_width(tasks + identity) > room and status_context.model is not None and "/" in identity:
        identity = identity.split("/", 1)[1]
    identity = _clip_terminal_width(identity, room - _terminal_width(tasks))
    tasks = _fit_terminal_width(tasks, room + gap - _terminal_width(identity))

    mode = status.permission_mode
    badge = _clip_terminal_width(permission_label(mode, localized=False), available)
    room = available - _terminal_width(permission_prefix + badge + permission_hint)
    labels = hints
    if not hints and status_context.model is not None:
        labels = _context_labels(status.estimated_input_tokens, status.context_window)
    context = next((item for item in labels if _terminal_width(item) <= room - gap), "")
    return FormattedText([
        ("", padding + mode_label),
        ("class:bottom-toolbar.primary", work_mode),
        ("", mode_hint + tasks),
        ("class:bottom-toolbar.primary", identity + padding),
        ("", "\n" + padding + permission_prefix),
        (f"class:bottom-toolbar.permission.{mode}", badge),
        ("", permission_hint + " " * (room - _terminal_width(context)) + context + padding),
    ])


def runtime_identity(provider: str, model: str) -> str:
    """Keep the provider explicit while removing a redundant provider model prefix."""
    if provider == "not configured" and model == "not configured":
        return "not configured"
    short_model = model
    slash_prefix = f"{provider}/"
    if short_model.startswith(slash_prefix):
        short_model = short_model[len(slash_prefix):]
    dash_prefix = f"{provider}-"
    if short_model.startswith(dash_prefix):
        short_model = short_model[len(dash_prefix):]
    return f"{provider}/{short_model}"


@dataclass(eq=False)
class _PanelRows:
    """One indexed frame. Completed rows can be shared by successive frames."""

    history: list
    tail: list

    def __len__(self):
        return len(self.history) + len(self.tail)

    def __getitem__(self, index):
        if index < len(self.history):
            return self.history[index]
        return self.tail[index - len(self.history)]

    def __call__(self, index):
        # The control handles mouse callbacks separately from the screen text.
        return [(part[0], part[1]) for part in self[index]]


class DraggableScrollbarMargin(ScrollbarMargin):
    """A high-contrast transcript scrollbar that supports clicking and dragging."""

    def __init__(self, window: Window) -> None:
        super().__init__(display_arrows=True)
        self.window = window
        self._dragging = False
        self._layout = None
        self._offsets = [0]

    def create_margin(self, window_render_info, width: int, height: int):
        total_height, visible_height, scroll_offset = self._rendered_metrics(window_render_info)
        maximum_offset = max(0, total_height - visible_height)
        if maximum_offset == 0:
            return []
        track_height = max(0, height - 2)
        thumb_height = max(1, round(track_height * visible_height / total_height))
        thumb_top = round((track_height - thumb_height) * scroll_offset / maximum_offset)

        fragments = [("class:scrollbar.arrow", self.up_arrow_symbol), ("class:scrollbar", "\n")]
        for row in range(track_height):
            style = "class:scrollbar.button" if thumb_top <= row < thumb_top + thumb_height else "class:scrollbar.background"
            fragments.extend(((style, " ", self._mouse_handler), ("", "\n")))
        fragments.append(("class:scrollbar.arrow", self.down_arrow_symbol))
        return fragments

    def _rendered_metrics(self, info) -> tuple[int, int, int]:
        # The control reuses its line lookup until the layout changes. Window
        # height and cursor changes don't affect wrapping.
        content = getattr(info, "ui_content", None)
        rows = content.get_line if content is not None else info
        width = getattr(info, "window_width", None)
        key = (rows, width, info.content_height)
        if self._layout != key:
            if (self._layout and width == self._layout[1] and isinstance(rows, _PanelRows)
                    and rows.history is getattr(self._layout[0], "history", None)):
                offsets = self._offsets
                del offsets[len(rows.history) + 1:]
            else:
                offsets = [0]
            for line in range(len(offsets) - 1, info.content_height):
                offsets.append(offsets[-1] + info.get_height_for_line(line))
            self._layout, self._offsets = key, offsets
        total_height = max(1, self._offsets[-1])
        visible_height = min(info.window_height, total_height)
        preceding_height = self._offsets[min(self.window.vertical_scroll, info.content_height)]
        scroll_offset = min(total_height - visible_height, preceding_height + self.window.vertical_scroll_2)
        return total_height, visible_height, scroll_offset

    def _seek(self, offset: int) -> None:
        line = min(len(self._offsets) - 2, bisect_right(self._offsets, offset) - 1)
        self.window.vertical_scroll = line
        self.window.vertical_scroll_2 = offset - self._offsets[line]

    def page(self, direction: int) -> None:
        info = self.window.render_info
        if info is None or not info.content_height:
            return
        total, visible, offset = self._rendered_metrics(info)
        step = max(1, visible // 2)
        self._seek(max(0, min(total - visible, offset + direction * step)))

    def _mouse_handler(self, event: MouseEvent):
        if event.event_type in {MouseEventType.SCROLL_UP, MouseEventType.SCROLL_DOWN}:
            return self.window._mouse_handler(event)
        if event.event_type == MouseEventType.MOUSE_DOWN:
            self._dragging = True
        elif event.event_type == MouseEventType.MOUSE_UP:
            self._dragging = False
            return None
        elif event.event_type != MouseEventType.MOUSE_MOVE or not self._dragging:
            return NotImplemented

        info = self.window.render_info
        if info is None or not info.content_height:
            return NotImplemented
        total_height, visible_height, _scroll_offset = self._rendered_metrics(info)
        maximum = max(0, total_height - visible_height)
        track_height = max(1, info.window_height - 2)
        track_row = min(track_height - 1, max(0, event.position.y - 1))
        self._seek(round(maximum * track_row / max(1, track_height - 1)))
        return None


class TranscriptWindow(Window):
    """A transcript window that routes mouse events from its scrollbar margin."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.scrollbar = DraggableScrollbarMargin(self)
        self.right_margins = [self.scrollbar]

    def _write_to_screen_at_index(self, screen, mouse_handlers, write_position, parent_style, erase_bg) -> None:
        super()._write_to_screen_at_index(screen, mouse_handlers, write_position, parent_style, erase_bg)

        margin_x = write_position.xpos + write_position.width - 1

        def handle_margin_event(event: MouseEvent):
            return self.scrollbar._mouse_handler(
                MouseEvent(
                    position=Point(x=0, y=event.position.y - write_position.ypos),
                    event_type=event.event_type,
                    button=event.button,
                    modifiers=event.modifiers,
                )
            )

        mouse_handlers.set_mouse_handler_for_range(
            x_min=margin_x,
            x_max=margin_x + 1,
            y_min=write_position.ypos,
            y_max=write_position.ypos + write_position.height,
            handler=handle_margin_event,
        )


class CommandMenuControl(CompletionsMenuControl):
    """Keep descriptions in a single column next to the command names."""

    def create_content(self, width: int, height: int) -> UIContent:
        state = get_app().current_buffer.complete_state
        if state is None or not state.completions:
            return UIContent()
        names = [item.display_text.removeprefix("/") for item in state.completions]
        name_width = min(max(_terminal_width(name) for name in names), max(0, (width - 5) // 2))

        def line(index: int):
            item = state.completions[index]
            selected = index == (state.complete_index or 0)
            suffix = ".current" if selected else ""
            name = _clip_terminal_width(names[index], name_width)
            description = _clip_terminal_width(" ".join(item.display_meta_text.split()), width - name_width - 8)
            return [
                (f"class:completion-menu.completion{suffix}", ("  › " if selected else "    ") + _fit_terminal_width(name, name_width)),
                (f"class:completion-menu.meta.completion{suffix}", "  " + description),
            ]

        return UIContent(get_line=line, line_count=len(state.completions), cursor_position=Point(0, state.complete_index or 0))


class TranscriptControl(UIControl):
    """Index a panel once and let prompt_toolkit fetch only the rows in view."""

    def __init__(self, render, *, cursor=None, cache_key=None, render_stream=None) -> None:
        self.render = render
        self.cursor = cursor
        self.cache_key = cache_key
        self.render_stream = render_stream
        self._key = None
        self._stream_key = None
        self._lines = _PanelRows([], [])

    def is_focusable(self) -> bool:
        return self.cursor is not None

    def preferred_height(self, width, max_available_height, wrap_lines, get_line_prefix):
        if self.cursor is None:  # Inline choices already fit one row per option.
            return min(max_available_height, self.create_content(width, None).line_count)
        return None

    def create_content(self, width: int, height: int | None) -> UIContent:
        version, stream = self.cache_key() if self.cache_key else (None, None)
        key = (width, version, stream)
        if version is None or key != self._key:
            panel = self.render(width, skip=stream) if stream else self.render(width)
            history = list(split_lines(panel))
            if stream:
                history.pop()  # The stream starts on the trailing empty row.
            self._lines = _PanelRows(history, [])
            self._stream_key = None
            self._key = key
        if stream:
            tick = int(monotonic() * 10) if stream.started is not None else None
            current = (stream.content, stream.output, stream.output_truncated, tick)
            if current != self._stream_key:
                tail = list(split_lines(self.render_stream(width, stream)))
                self._lines = _PanelRows(self._lines.history, tail)
                self._stream_key = current
        return UIContent(
            get_line=self._lines, line_count=len(self._lines),
            cursor_position=self.cursor(len(self._lines) - 1) if self.cursor else Point(0, 0),
        )

    def mouse_handler(self, mouse_event: MouseEvent):
        x, y = mouse_event.position
        if 0 <= y < len(self._lines):
            for part in self._lines[y]:
                x -= len(part[1])
                if x < 0:
                    return part[2](mouse_event) if len(part) > 2 else NotImplemented
        return NotImplemented


_T = TypeVar("_T")


class _UiDispatcher:
    """Reject pending requests on close, without waiting for the UI event loop."""

    def __init__(self, loop: Callable) -> None:
        self._loop = loop
        self._owner = get_ident()
        self._lock = Lock()
        self._pending: set[Future] = set()
        self._closed = False

    def submit(self, action: Callable[[], _T]) -> Future[_T]:
        future: Future[_T] = Future()
        with self._lock:
            if self._closed:
                future.set_exception(CapabilityUnavailable("Terminal is closed"))
                return future
            self._pending.add(future)

        def execute():
            with self._lock:
                self._pending.discard(future)
                if future.done() or not future.set_running_or_notify_cancel():
                    return
            try:
                future.set_result(action())
            except BaseException as error:
                future.set_exception(error)

        if get_ident() == self._owner:
            execute()
        else:
            loop = self._loop()
            try:
                if loop is None or loop.is_closed():
                    raise CapabilityUnavailable("Terminal input is not running")
                loop.call_soon_threadsafe(execute)
            except (RuntimeError, CapabilityUnavailable) as error:
                with self._lock:
                    self._pending.discard(future)
                    if not future.done():
                        future.set_exception(error)
        return future

    def call(self, action: Callable[[], _T]) -> _T:
        return self.submit(action).result()

    async def acall(self, action: Callable[[], _T]) -> _T:
        return await asyncio.wrap_future(self.submit(action))

    def close(self) -> None:
        with self._lock:
            self._closed = True
            pending, self._pending = self._pending, set()
            for future in pending:
                if not future.done():
                    future.set_exception(CapabilityUnavailable("Terminal is closed"))


@dataclass(frozen=True)
class _DraftTarget:
    identity: object
    session: object | None
    session_identity: object | None


class _BoundDraftEditor:
    def __init__(self, terminal: "TerminalInterface", target: _DraftTarget, scope: InvocationScope):
        self._terminal, self._target, self._scope = terminal, target, scope

    def _check(self) -> None:
        self._scope.check()
        self._terminal._check_draft(self._target)

    async def read(self) -> DraftSnapshot:
        def read():
            self._check()
            return DraftSnapshot(self._terminal.composer.text, self._terminal._draft_revision)

        return await self._terminal._ui.acall(read)

    async def replace(self, text: str, *, expected_revision: int) -> None:
        def replace():
            self._check()
            if self._terminal._draft_revision != expected_revision:
                raise DraftChanged("The draft changed; your text was kept")
            self._terminal.composer.text = text
            self._terminal._draft_revision = max(
                self._terminal._draft_revision, expected_revision + 1,
            )
            self._terminal.composer.buffer.cursor_position = len(text)
            self._terminal.app.invalidate()

        await self._terminal._ui.acall(replace)


class _BoundAudioInput:
    """One invocation and original draft, with an independent recording overlay."""

    def __init__(self, terminal, target, scope):
        self._terminal, self._target, self._scope = terminal, target, scope

    def _check(self):
        self._scope.check()
        self._terminal._check_draft(self._target)

    @staticmethod
    async def _finish_recording(task, stop=None):
        """Do not release a device's owner while its native worker is still running."""
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError as cancelled:
            if stop is not None:
                stop.set()
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            try:
                task.result()
            except (asyncio.CancelledError, InvocationExpired):
                pass
            except BaseException as error:
                # Cancellation still invalidated the invocation, but a device cleanup
                # failure must remain visible to the user instead of looking successful.
                raise error from cancelled
            raise

    async def record(self, *, max_seconds: float = 30.0) -> AudioClip:
        if (
            isinstance(max_seconds, bool) or not isinstance(max_seconds, (int, float))
            or not math.isfinite(max_seconds) or not 0 < max_seconds <= 60
        ):
            raise ValueError("Recording duration must be a finite number in (0, 60] seconds")
        if int(max_seconds * 16000) < 1:
            raise ValueError("Recording duration must allow at least one PCM16 sample")
        stop = Event()

        def begin():
            self._check()
            if self._terminal._recording_stop is not None:
                raise CapabilityUnavailable("Another recording is already active")
            self._terminal._recording_stop = stop
            self._terminal._recording_seconds = max_seconds
            self._terminal.app.invalidate()

        def finish():
            if self._terminal._recording_stop is stop:
                self._terminal._recording_stop = None
                self._terminal.app.invalidate()

        try:
            await self._terminal._ui.acall(begin)
            task = asyncio.create_task(asyncio.to_thread(capture_pcm16, max_seconds, stop, self._scope))
            clip = await self._finish_recording(task, stop)
        finally:
            stop.set()
            cleanup = asyncio.wrap_future(self._terminal._ui.submit(finish))
            try:
                await self._finish_recording(cleanup)
            except CapabilityUnavailable:
                # A closed UI has already invalidated all bound targets.
                pass
        await self._terminal._ui.acall(self._check)
        return clip


def _paste_text(data: str) -> str:
    return data.replace("\r\n", "\n").replace("\r", "\n")


def _feedback_type(options: tuple[tuple[str, str], ...]):
    for key, _ in options:
        if key == "permission.reject":
            return ApprovalFeedback
        if key == "plan.revise":
            return PlanFeedback
    return None


def _choice_label(key: str, label: str) -> str:
    if key == "permission.reject":
        label += tr(" · type to give a reason", " · 可直接输入理由")
    return terminal_text(label, multiline=False)


@dataclass(frozen=True)
class PendingPrompt:
    text: str
    follow_up: bool = False


class PendingInputs(Protocol):
    """Operations available to the editor, without exposing worker internals."""

    @property
    def size(self) -> int: ...

    def snapshot(self) -> list[tuple[int, PendingPrompt]]: ...
    def remove(self, identifier: int) -> PendingPrompt | None: ...
    def take_latest(self) -> PendingPrompt | None: ...
    def restore_all(self) -> list[PendingPrompt]: ...


@dataclass
class _RecalledDraft:
    """Keep delivery boundaries separate from the editor's plain text."""

    prompts: list[PendingPrompt]
    draft: Document | None

    @property
    def text(self) -> str:
        parts = [prompt.text for prompt in self.prompts]
        if self.draft is not None:
            parts.append(self.draft.text)
        return "\n\n".join(parts)

    def edit(self, document: Document) -> bool:
        # A paste may itself contain blank lines and slash commands. Track the
        # edited part by its unchanged neighbours, never by parsing new text.
        before, after = self.text, document.text
        delta = len(after) - len(before)
        start = 0
        for index, prompt in enumerate(self.prompts):
            end = start + len(prompt.text)
            if start <= document.cursor_position <= end + delta:
                if before[:start] != after[:start] or before[end:] != after[end + delta:]:
                    return False
                self.prompts[index] = replace(prompt, text=after[start:end + delta])
                return True
            start = end + 2
        if self.draft is not None and document.cursor_position >= start and before[:start] == after[:start]:
            self.draft = Document(after[start:], document.cursor_position - start)
            return True
        return False


class TerminalInterface:
    """A full-screen terminal with a scrollable transcript and pinned composer."""

    def __init__(
        self, submit: Callable[[str], None], completer=None,
        cycle_permission: Callable[[], None] | None = None,
        cancel_run: Callable[[], None] | None = None,
        *, cycle_mode: Callable[[], None] | None = None,
        follow_up: Callable[[str], None] | None = None,
        urgent: Callable[[str], None] | None = None,
        thread_details: Callable[[str], str] | None = None,
        prompt_queue: PendingInputs | None = None,
    ) -> None:
        self._submit = submit
        self._prompt_queue = prompt_queue
        self._shell_cancel: CancellationToken | None = None
        self._command_draft: Document | None = None
        self._quick_help = False
        self._issue_pending = None
        self._spelling = SpellingProcessor()
        self._options = editor_options()
        self.hints = EditorHints()
        self._complete_on_arrival = None
        self._thread_details = thread_details
        self._cycle_permission = cycle_permission
        self._cancel_run = cancel_run
        self._input_request: Queue[str | None | PromptBack] | SelectionSurface | Future | None = None
        self._input_draft = Document()
        self._recalled: _RecalledDraft | None = None
        self._before_merge: _RecalledDraft | None = None
        self._input_request_lock = Lock()
        self._quiet_input = False
        self._startup_hint_visible = True
        self._transcript_changed = Event()
        self._closed = False
        self._draft_identity = object()
        self._draft_revision = 0
        self._recording_stop: Event | None = None
        self._recording_seconds = 0
        self._selection: SelectionSurface | None = None
        self._waiting: str | None = None
        self._waiting_cancelled = False
        self._waiting_interrupted = Event()
        self._output_cursor_line = 0
        self._follow_latest = False
        self._activity_rows: dict[int, TurnActivity] = {}
        self.transcript = Transcript(on_change=self._refresh_transcript)
        self._transcript_window = TranscriptWindow(
            TranscriptControl(self._main_panel, cursor=self._latest_output_cursor,
                              cache_key=self._panel_key, render_stream=self._stream_panel),
            wrap_lines=True,
            always_hide_cursor=True,
        )
        # A short menu can fit entirely on screen while the reader is far
        # from the end of the conversation. Keep their viewports independent.
        self._temporary_window = TranscriptWindow(
            TranscriptControl(self._main_panel, cursor=lambda _: Point(0, self._output_cursor_line)),
            wrap_lines=True, always_hide_cursor=True,
        )
        completion_enabled = Condition(lambda: (
            not self._quiet_input and self._selection is None
            and self._input_request is None and self._waiting is None
            and self._recording_stop is None
        ))
        self.composer = TextArea(
            read_only=Condition(lambda: self._shell_cancel is not None),
            completer=ConditionalCompleter(completer, completion_enabled) if completer is not None else None,
            complete_while_typing=completion_enabled,
            history=InMemoryHistory(),
            prompt=FormattedText([("class:prompt", "❯ ")]),
            style="class:composer",
        )
        self._placeholder_processor = ConditionalProcessor(
            AfterInput(self._placeholder, style="class:prompt-label"),
            Condition(lambda: (self._startup_hint_visible or bool(self.hints.prompt)) and not self.composer.text),
        )
        self._configure_composer()
        bindings = KeyBindings()
        preview_active = completion_enabled & Condition(lambda: (
            self.composer.buffer.complete_state is not None
            and self.composer.buffer.complete_state.current_completion is not None
        ))

        @bindings.add(Keys.Any, filter=preview_active)
        def replace_completion_preview(event) -> None:
            event.current_buffer.cancel_completion()
            event.current_buffer.insert_text(event.data * event.arg)

        @bindings.add(Keys.BracketedPaste, filter=preview_active)
        def paste_over_completion_preview(event) -> None:
            event.current_buffer.cancel_completion()
            event.current_buffer.insert_text(_paste_text(event.data))

        reviewing = Condition(lambda: (
            self._inline_selection() and _feedback_type(self._selection.options) is not None
        ))

        @bindings.add(Keys.Any, filter=reviewing)
        @bindings.add(Keys.BracketedPaste, filter=reviewing)
        def edit_feedback(event) -> None:
            paste = event.key_sequence[-1].key == Keys.BracketedPaste
            if not paste and not event.data.isprintable():
                return
            # Change focus synchronously: later keys in this same read belong
            # to the feedback editor, never the normal prompt or approval menu.
            selection, self._selection = self._selection, None
            self._begin_input(selection, "", False, draft=selection.draft)
            rejecting = _feedback_type(selection.options) is ApprovalFeedback
            prompt = tr("Reject ❯ ", "拒绝并说明 ❯ ") if rejecting else tr("Revise ❯ ", "修订 ❯ ")
            self._configure_composer(prompt, placeholder=False)
            self.app.layout.focus(self.composer)
            text = _paste_text(event.data) if paste else event.data
            self.composer.buffer.insert_text(selection.number_prefix + text)

        def selection_options() -> list[tuple[str, str]]:
            self._selection.number_prefix = ""
            return self._selection.matching_options(self.composer.text)

        def move_completion(buffer, direction: int) -> None:
            state = buffer.complete_state
            if not state.completions:
                return
            index = state.complete_index or 0
            buffer.go_to_completion((index + direction) % len(state.completions))

        def accept_completion(buffer) -> None:
            if buffer.complete_state.current_completion is None:
                buffer.go_to_completion(0)
            item = buffer.complete_state.current_completion
            buffer.complete_state = None
            if isinstance(item, IssueCompletion):
                self._resolve_issue(item)

        def complete_on_arrival(buffer):
            state = buffer.complete_state
            if state is None and self._complete_on_arrival is not None and self.app.loop is not None:
                # A cancelled lookup fires once more before prompt_toolkit
                # starts the next lookup. Preserve a Tab for that next draft.
                def clear_unused():
                    if buffer.complete_state is None:
                        self._complete_on_arrival = None
                self.app.loop.call_soon(clear_unused)
            if self._complete_on_arrival is not None and state and state.completions:
                target, self._complete_on_arrival = self._complete_on_arrival, None
                if completion_enabled() and buffer.document == target == state.original_document:
                    if isinstance(state.completions[0], InlineCompletion):
                        accept_completion(buffer)
                    else:
                        # Tab reopens a dismissed slash menu in preview mode.
                        buffer.go_to_completion(0)

        self.composer.buffer.on_completions_changed += complete_on_arrival

        def finish_selection(value: str | None | PromptBack) -> None:
            selection = self._selection
            if selection is None:
                return
            if selection.card is not None and selection.card.kind in {"approval", "question"}:
                label = next((label for key, label in selection.options if key == value), tr("Cancelled", "已取消"))
                selection.card.status = terminal_text(label, multiline=False)
            self._selection = None
            self._new_draft()
            if selection.inline:
                self.output.vertical_scroll = selection.scroll_position
            self.composer.buffer.reset(document=selection.draft)
            self._configure_composer()
            self.app.layout.focus(self.composer)
            if selection.on_select is None:
                selection.reply.put(value)
            elif isinstance(value, str):
                selection.on_select(value)
            self.app.invalidate()

        self._finish_selection = finish_selection

        for number in ("1", "2", "3", "4"):
            @bindings.add(number, filter=Condition(lambda n=number: (
                self._inline_selection() and int(n) <= len(self._selection.options)
                and not self._selection.number_prefix
            )))
            def select_number(event) -> None:
                self._selection.selected = int(event.data) - 1
                if reviewing():
                    # A single digit selects an option, but "1. ..." is prose.
                    self._selection.number_prefix = event.data
                self.app.invalidate()

        def finish_input(value: str | None | PromptBack) -> None:
            request, self._input_request = self._input_request, None
            if request is None:
                return
            self._quiet_input = False
            self._new_draft()
            self.composer.buffer.reset(document=self._input_draft)
            self._input_draft = Document()
            self._configure_composer()
            if isinstance(request, SelectionSurface):
                feedback_type = _feedback_type(request.options)
                if feedback_type is ApprovalFeedback and request.card is not None:
                    request.card.status = tr("Rejected", "已拒绝") if isinstance(value, str) else tr("Cancelled", "已取消")
                    self.transcript.changed(follow=False)
                request.reply.put(feedback_type(value) if isinstance(value, str) else value)
            elif isinstance(request, Future):
                if not request.done():
                    request.set_result(value)
            else:
                request.put(value)
            self.app.invalidate()

        def cancel_input_request(request) -> None:
            if self._input_request is request:
                finish_input(None)

        self._cancel_input_request = cancel_input_request

        def cancel_requests() -> None:
            finish_selection(None)
            finish_input(None)

        self._cancel_requests = cancel_requests

        @bindings.add("?", filter=completion_enabled & Condition(lambda: (
            self._quick_help or not self.composer.text and self._command_draft is None
        )))
        def quick_help(event) -> None:
            if self._quick_help:
                self._quick_help = False
            else:
                event.current_buffer.insert_text("?")
                self._quick_help = True

        @bindings.add("escape", "/", filter=completion_enabled)
        def temporary_command(event) -> None:
            if self._command_draft is not None:
                self._restore_command_draft()
                return
            buffer = event.current_buffer
            buffer.cancel_completion()
            self._command_draft = buffer.document
            self._new_draft()
            buffer.reset()
            buffer.insert_text("/")

        @bindings.add("escape", "$", filter=completion_enabled)
        def shell_over_draft(event):
            event.current_buffer.cancel_completion()
            self._offer_shell("$", "", keep_draft=True)

        has_reminder = completion_enabled & Condition(lambda: bool(self.hints.reminder))
        visible_reminder = has_reminder & Condition(lambda: self.hints.expanded or not self.composer.text)

        @bindings.add("escape", "r", filter=has_reminder)
        def toggle_reminder(event):
            self.hints.expanded = not self.hints.expanded

        @bindings.add("escape", "k", filter=visible_reminder)
        @bindings.add("escape", "i", filter=visible_reminder)
        @bindings.add("escape", "d", filter=visible_reminder)
        def handle_reminder(event):
            action = {"k": "known", "i": "quote", "d": "dismiss"}[event.key_sequence[-1].data]
            try:
                if text := self.hints.feedback(action, get_language()):
                    event.current_buffer.insert_text(text)
            except OSError as error:
                print_error(str(error))

        @bindings.add("c-x", "c-s", filter=completion_enabled)
        @bindings.add("c-x", "enter")
        @bindings.add("escape", "enter")
        @bindings.add("enter")
        def submit_prompt(event) -> None:
            if self._shell_cancel is not None:
                return
            if self._quick_help:
                self._quick_help = False
                return
            immediate = event.key_sequence[-1].key == Keys.ControlS
            if immediate and (
                not getattr(status_context, "steering_active", False) or self._recalled or self._command_draft is not None
                or self.composer.text.lstrip().startswith(("/", "!", "$")) or self.composer.text.strip() in {"q", "quit", "exit"}
            ):
                return
            queue_later = len(event.key_sequence) == 2 and not immediate
            if queue_later and not self._can_restore_prompt():
                return
            if self._recording_stop is not None:
                self._recording_stop.set()
                return
            if self._selection is not None:
                options = selection_options()
                if options:
                    finish_selection(options[min(self._selection.selected, len(options) - 1)][0])
                return
            state = self.composer.buffer.complete_state
            if completion_enabled() and state is not None and state.completions:
                # A fully typed command can also be the prefix of another one.
                first = state.completions[0]
                if state.current_completion is not None or (
                    not isinstance(first, InlineCompletion) and self.composer.text != first.text
                ):
                    accept_completion(self.composer.buffer)
                    return
            value = self.composer.text.strip()
            if not value:
                return
            if self._input_request is not None:
                finish_input(value)
                return
            # Recalled prompts are submitted independently. Check every edited
            # entry before sending any of them, including later items in a batch.
            recalled = self._recalled if self._command_draft is None else None
            entries = recalled.prompts if recalled else [PendingPrompt(value)]
            for entry in entries:
                candidate = entry.text.strip()
                if shell := local_shell.parse_shell(candidate):
                    if len(entries) != 1:
                        print_error(tr("Run local commands separately. Nothing sent.", "请单独执行本地命令。整组消息均未发送。"))
                    else:
                        self._offer_shell(*shell)
                    return
                if candidate.startswith(("! ", "$ ", "!\t", "$\t")):
                    print_error(tr("Use a single line for a local command. Nothing sent.", "本地命令须为单行。消息未发送。"))
                    return
            if self._command_draft is not None:
                if value.startswith("/") and value != "/":
                    self._restore_command_draft()
                    self._submit(value)
                return
            self._recalled = None
            self._before_merge = None
            self._new_draft()
            self.composer.buffer.reset(document=recalled.draft if recalled else None)
            for prompt in entries:
                if not (text := prompt.text.strip()):
                    continue
                self.composer.buffer.history.append_string(text)
                if immediate and urgent is not None and not text.startswith("/") and not recalled:
                    urgent(text)
                elif (queue_later or prompt.follow_up) and follow_up is not None:
                    follow_up(text)
                else:
                    self._submit(text)
            # A fast Up key can arrive before the next repaint loads history.
            self.composer.buffer.load_history_if_not_yet_loaded()

        @bindings.add("escape", "up")
        @bindings.add("c-q")
        def restore_queue(event) -> None:
            if self._prompt_queue is None or not self._can_restore_prompt() or self._command_draft is not None:
                return
            # Only take queued inputs when the ordinary draft can receive them.
            restored = self._prompt_queue.restore_all()
            if restored:
                self.restore_prompt(restored, prepend=True)

        undo_merge = completion_enabled & Condition(lambda: self._before_merge is not None and self._command_draft is None)

        @bindings.add("c-_", filter=undo_merge, save_before=lambda _: False)
        @bindings.add("c-x", "c-u", filter=undo_merge, save_before=lambda _: False)
        def undo_recalled_edit(event) -> None:
            event.current_buffer.undo()
            # Only undo may restore the original boundaries. Pasting identical
            # text into a cleared prompt must not reactivate multiple commands.
            if event.current_buffer.text == self._before_merge.text:
                self._recalled, self._before_merge = self._before_merge, None

        @bindings.add("c-c")
        def exit_terminal(event) -> None:
            if self._shell_cancel is not None:
                self._shell_cancel.cancel()
                return
            self._waiting_cancelled = False
            self._waiting_interrupted.set()
            self._cancel_requests()
            self.app.exit()

        @bindings.add("up")
        def recall_previous(event) -> None:
            if self._selection is not None:
                selection_options()
                self._selection.selected = max(0, self._selection.selected - 1)
                self.app.invalidate()
                return
            if completion_enabled() and event.current_buffer.complete_state is not None:
                move_completion(event.current_buffer, -1)
                return
            if completion_enabled() and self._prompt_queue is not None and self._command_draft is None and not self.composer.text:
                if (item := self._prompt_queue.take_latest()) is not None:
                    self.restore_prompt([item])
                    return
            if self._quiet_input or self._recalled:
                event.current_buffer.cursor_up()
            else:
                event.current_buffer.auto_up()

        @bindings.add("down")
        def select_next(event) -> None:
            if self._selection is None:
                if completion_enabled() and event.current_buffer.complete_state is not None:
                    move_completion(event.current_buffer, 1)
                    return
                if self._quiet_input or self._recalled:
                    event.current_buffer.cursor_down()
                else:
                    event.current_buffer.auto_down()
                return
            options = selection_options()
            if options:
                self._selection.selected = (self._selection.selected + 1) % len(options)
            self.app.invalidate()

        @bindings.add("tab")
        def complete_or_select_next(event) -> None:
            if self._selection is None:
                if completion_enabled():
                    if self.hints.prompt and not event.current_buffer.text:
                        prompt = self.hints.prompt
                        self.hints.dismiss_prompt(accepted=True)
                        event.current_buffer.insert_text(prompt)
                    elif has_completions():
                        accept_completion(event.current_buffer)
                    else:
                        self._complete_on_arrival = event.current_buffer.document
                        if event.current_buffer.complete_state is None:
                            event.current_buffer.start_completion()
                return
            options = selection_options()
            if options:
                self._selection.selected = (self._selection.selected + 1) % len(options)
            self.app.invalidate()

        def command_active(buffer):
            return self._command_draft is not None or (
                buffer.text.startswith("/") and not any(c.isspace() for c in buffer.text)
            )

        @bindings.add("c-t", filter=completion_enabled)
        def switch_work_mode(event) -> None:
            if cycle_mode is not None and event.current_buffer.complete_state is None and not command_active(event.current_buffer):
                cycle_mode()

        @bindings.add("s-tab")
        def select_previous(event) -> None:
            if self._selection is not None:
                options = selection_options()
                if options:
                    self._selection.selected = (self._selection.selected - 1) % len(options)
                self.app.invalidate()
                return
            if not completion_enabled():
                return
            if event.current_buffer.complete_state is not None:
                move_completion(event.current_buffer, -1)
                return
            if self._complete_on_arrival is not None or self._issue_pending is not None or command_active(event.current_buffer):
                return
            if self._cycle_permission is not None:
                self._cycle_permission()
                self.app.invalidate()

        @bindings.add("escape")
        def cancel_selection(event) -> None:
            if self._shell_cancel is not None:
                self._shell_cancel.cancel()
            elif completion_enabled() and self._quick_help:
                self._quick_help = False
                event.current_buffer.reset()
            elif completion_enabled() and self._command_draft is not None:
                self._restore_command_draft()
            elif completion_enabled() and (event.current_buffer.complete_state is not None
                                           or self._complete_on_arrival is not None or self._issue_pending is not None):
                self._complete_on_arrival = self._issue_pending = None
                event.current_buffer.cancel_completion()
            elif has_reminder() and (self.hints.expanded or not self.composer.text):
                self.hints.feedback("dismiss", get_language())
            elif self.hints.prompt and completion_enabled():
                self.hints.dismiss_prompt()
            elif self._selection is not None:
                finish_selection(PromptBack())
            elif self._input_request is not None:
                finish_input(PromptBack())
            elif self._waiting is not None:
                self._waiting_cancelled = True
                self._waiting_interrupted.set()
                self.clear_temporary_surface()
            elif self._cancel_run is not None:
                self._cancel_run()

        def composer_changed(buffer) -> None:
            self._draft_revision += 1
            self._quick_help = False
            self._issue_pending = None
            self._complete_on_arrival = None
            self.hints.dismiss_prompt()
            if self._recalled and self._command_draft is None and self._input_request is None and self._selection is None:
                if not buffer.text or not self._recalled.edit(buffer.document):
                    self._before_merge, self._recalled = self._recalled, None
            if buffer.text:
                self._startup_hint_visible = False
            if self._selection is not None and not self._selection.inline:
                self._selection.selected = 0
            self.app.invalidate()

        self.composer.buffer.on_text_changed += composer_changed

        @bindings.add("c-o", filter=completion_enabled)
        def toggle_last_activity(event) -> None:
            if self._activity_rows:
                self._toggle_activity(next(reversed(self._activity_rows)))

        @bindings.add("pageup")
        @bindings.add("pagedown")
        @bindings.add("c-pageup")
        @bindings.add("c-pagedown")
        def scroll_output(event) -> None:
            if self.output is not self._transcript_window:
                return
            key = event.key_sequence[-1].key
            self._follow_latest = False
            if key == Keys.ControlPageDown:
                self._jump_to_latest()
            elif key == Keys.ControlPageUp:
                self.output.vertical_scroll = self.output.vertical_scroll_2 = 0
            else:
                self.output.scrollbar.page(-1 if key == Keys.PageUp else 1)

        def edge(left: str, right: str, content=None) -> VSplit:
            return VSplit([
                Window(width=1, char=left),
                Window(content, char="─", align=WindowAlign.CENTER, ignore_content_width=True, ignore_content_height=True),
                Window(width=1, char=right),
            ], height=1, style="class:border")

        composer = HSplit([
            edge("╭", "╮", FormattedTextControl(self._reading_hint)),
            VSplit([
                Window(width=1, char="│", style="class:border"),
                self.composer,
                Window(width=1, char="│", style="class:border"),
            ], height=lambda: min(5, self.composer.document.line_count), padding=1),
            edge("╰", "╯"),
        ])
        status = Window(
            FormattedTextControl(self._bottom_toolbar),
            height=Dimension(min=1, max=2), dont_extend_height=True,
            style="class:bottom-toolbar",
        )
        completion_menu = ConditionalContainer(
            HSplit([
                Window(height=1),
                Window(
                    CommandMenuControl(), height=Dimension(min=1, max=5),
                    dont_extend_height=True, always_hide_cursor=True,
                    scroll_offsets=ScrollOffsets(top=1, bottom=1), style="class:completion-menu",
                ),
                Window(height=1),
            ]),
            filter=completion_enabled & has_completions,
        )
        self.app = Application(
            layout=Layout(
                HSplit([
                    DynamicContainer(lambda: self.output),
                    ConditionalContainer(
                        Window(FormattedTextControl(self._reminder_text), wrap_lines=True, dont_extend_height=True),
                        filter=visible_reminder,
                    ),
                    ConditionalContainer(
                        Window(FormattedTextControl(self._help_text), wrap_lines=True, dont_extend_height=True),
                        filter=Condition(lambda: self._quick_help),
                    ),
                    ConditionalContainer(Window(TranscriptControl(self._inline_choices), wrap_lines=True, dont_extend_height=True),
                                         filter=Condition(self._inline_selection)),
                    ConditionalContainer(composer, filter=Condition(lambda: not self._inline_selection())),
                    completion_menu,
                    ConditionalContainer(status, filter=Condition(lambda: not self._inline_selection() and not self._quiet_input)),
                ]),
                focused_element=self.composer,
            ),
            key_bindings=bindings,
            style=THEMES[current_theme()][1],
            full_screen=True,
            refresh_interval=0.25,
            mouse_support=True,
            before_render=lambda _app: self._apply_transcript_refresh(),
        )
        _configure_key_timeouts(self.app)
        self._ui = _UiDispatcher(lambda: self.app.loop)

    @property
    def output(self) -> TranscriptWindow:
        if self._waiting is not None or (self._selection is not None and not self._selection.inline):
            return self._temporary_window
        return self._transcript_window

    def _new_draft(self) -> None:
        self.hints.clear()
        self._complete_on_arrival = None
        self._quick_help = False
        self._issue_pending = None
        if self._recording_stop is not None:
            self._recording_stop.set()
        self._draft_identity = object()
        self._draft_revision = 0

    def invalidate_draft(self) -> None:
        self._ui.call(self._new_draft)

    def _placeholder(self):
        if self.hints.prompt:
            return _clip_terminal_width("Tab · " + self.hints.prompt, self.app.output.get_size().columns - 8)
        return tr("ask or /command · ? help", "提问或输入 /命令 · ? 帮助")

    def _reminder_text(self):
        if self.hints.expanded:
            actions = tr("Alt+i quote · Alt+k already known · Alt+d dismiss", "Alt+i 引用 · Alt+k 已知 · Alt+d 关闭")
            return FormattedText([("class:composer", "  " + self.hints.reminder + "\n"), ("class:prompt-label", "  " + actions)])
        title = tr("  Alt+r · Possible omission · ", "  Alt+r · 可能遗漏 · ")
        return FormattedText([("class:prompt-label", _clip_terminal_width(
            title + self.hints.reminder, self.app.output.get_size().columns - 1,
        ))])

    def start_editor(self, session, *, opening):
        self.hints.start(session.workspace)
        if self._options["spelling"]:
            self.refresh_editor_options()
        if opening:
            self.suggest(session, opening=True)

    def refresh_editor_options(self):
        options = editor_options()
        try:
            words = dictionary() if options["spelling"] else None
        except (ImportError, ValueError, OSError):
            words = None

        def apply():
            self._options = options
            self._spelling.words = words
            self.hints.clear()
            self.app.invalidate()

        self._ui.submit(apply)

    def suggest(self, session, *, opening=False):
        """Only prepare a request for a completed, idle turn with an empty draft."""
        revision = session.revision
        identity = session.interaction_identity

        def idle():
            return (
                self._can_restore_prompt() and not self.composer.text and self._command_draft is None
                and not session.steering_active and session.interaction_identity is identity
                and revision == session.revision and not (self._prompt_queue and self._prompt_queue.size)
            )

        def begin():
            if not idle():
                return
            self.hints.clear()
            ticket = self.hints.ticket
            job = self.hints.request(session, self._options, get_language(), opening=opening)
            if not job:
                return

            def display(result):
                if self.hints.ticket is ticket and idle():
                    self.hints.opening = opening
                    self.hints.prompt, self.hints.reminder = result.prompt, result.reminder
                    self.app.invalidate()

            def generate():
                result = job()
                self._ui.submit(lambda: display(result))

            Thread(target=generate, name="penhin-suggestion", daemon=True).start()

        self._ui.submit(begin)

    def _help_text(self):
        size = self.app.output.get_size()
        hints = tr(
            "Esc close · ? literal · Alt+/ keep draft · / commands · Tab complete · "
            "PgUp/PgDn half page · Ctrl+PgUp/PgDn first/latest · "
            "Enter send · Alt+Enter queue · ↑ edit latest · /queue cancel one · "
            "/status session · /btw side question · Ctrl+X Ctrl+S urgent · "
            "! local · $ evidence · :emoji · #issue · /settings editor hints",
            "Esc 关闭 · 再按 ? 输入问号 · Alt+/ 暂存草稿 · / 命令 · Tab 补全 · "
            "PgUp/PgDn 翻半屏 · Ctrl+PgUp/PgDn 开头或最新 · "
            "Enter 发送 · Alt+Enter 排队 · ↑ 改回最近一条 · /queue 取消单条 · "
            "/status 查看状态 · /btw 旁问 · Ctrl+X Ctrl+S 优先纠偏 · "
            "! 本地 · $ 证据 · :表情 · #议题 · /settings editor 提示",
        )
        # Reserve the composer, both status rows and one transcript row.
        lines = []
        for hint in hints.split(" · "):
            if _terminal_width(hint) + 2 > size.columns:
                continue
            if lines and _terminal_width(lines[-1] + " · " + hint) <= size.columns:
                lines[-1] += " · " + hint
            elif len(lines) < max(1, size.rows - 6):
                lines.append("  " + hint)
            else:
                break
        return FormattedText([("class:prompt-label", "\n".join(lines))])

    def _restore_command_draft(self):
        if self._command_draft is not None:
            draft, self._command_draft = self._command_draft, None
            self._new_draft()
            self.composer.buffer.reset(document=draft)

    def _offer_shell(self, prefix, command, *, keep_draft=False):
        """Local commands are explicit terminal actions, never queued or replayed."""
        session = status_context

        def blocked():
            if (session is None or session.busy or session.steering_active or session.unfinished
                    or self._prompt_queue and self._prompt_queue.size or session.project and session.project.active_count):
                return tr("Wait for all tasks to finish before using the shell.", "请等所有任务完成后再使用 Shell。")
            try:
                restricted = session.memory_state and session.memory_state.settings.private_inputs
            except (ValueError, OSError):
                return tr("Cannot verify workspace access.", "暂时无法核实工作区权限。")
            if session.planning.active or session.member or restricted:
                return tr("Shell unavailable in planning or restricted sessions.", "规划中或受限会话不能运行 Shell。")
            return local_shell.shell_preflight(session.workspace, command)

        def confirm(choice):
            if choice != "run":
                return
            if reason := blocked():
                print_error(reason)
                return
            if self._command_draft is not None:
                self._restore_command_draft()
            elif not keep_draft:
                draft = self._recalled.draft if self._recalled else None
                self._recalled = self._before_merge = None
                self.composer.buffer.reset(document=draft)
            self._new_draft()
            self._shell_cancel = CancellationToken()
            self._waiting = tr("Running local command…", "正在运行本地命令…")
            self.app.layout.focus(self.output)
            self.app.create_background_task(self._run_shell(session, command, prefix == "$"))

        if reason := blocked():
            print_error(reason)
            return
        if not command:
            action = tr("Trust this workspace and open shell · exit to return", "信任此工作区并打开 Shell · exit 返回")
        elif prefix == "$":
            action = tr("Run and insert result in draft", "运行并把结果放入草稿")
        else:
            action = tr("Run locally outside the conversation", "仅在本地运行，不写入对话")
        self._begin_selection(
            tr("Local shell · no sandbox", "本机 Shell · 无沙箱隔离"),
            (("cancel", tr("Cancel", "取消")), ("run", action)),
            group_by_prefix=False, on_select=confirm,
            details=str(session.workspace.root) + "\n" + (redact_text(command) or "$"),
        )

    async def _run_shell(self, session, command, include):
        cancellation = self._shell_cancel
        draft = self.composer.document
        try:
            if not command:
                await run_in_terminal(lambda: session.control(
                    lambda: local_shell.interactive_shell(session.workspace)
                ), in_executor=True)
                return
            result = await asyncio.to_thread(session.control, lambda: local_shell.run_local_command(
                session.workspace, command, cancellation,
            ))
        except asyncio.CancelledError:
            cancellation.cancel()
            return
        except (OSError, RuntimeError, ValueError) as error:
            print_error(redact_text(str(error)))
            return
        finally:
            self._shell_cancel = self._waiting = None
            self.composer.buffer.reset(document=draft)
            self.app.layout.focus(self.composer)
            self.app.invalidate()
        if include and result.evidence:
            buffer = self.composer.buffer
            buffer.cursor_position = len(buffer.text)
            buffer.insert_text(("\n\n" if buffer.text else "") + result.evidence)
        else:
            self._begin_selection(
                tr("Local shell · outside conversation", "本机 Shell · 未写入对话"),
                (("return", tr("Return to draft", "返回草稿")),),
                group_by_prefix=False, on_select=lambda _: None, details=result.display,
            )

    def _resolve_issue(self, item: IssueCompletion) -> None:
        # Accept the URL immediately. Never paste a late answer into a new
        # draft, a moved cursor, a password prompt or a different session.
        document = self.composer.document
        ticket = self._issue_pending = object()

        def apply(text):
            if self._issue_pending is not ticket:
                return
            self._issue_pending = None
            if text != item.text and self.composer.document == document and self._can_restore_prompt():
                before = document.text_before_cursor[:-len(item.text)] + text
                self.composer.buffer.document = Document(before + document.text_after_cursor, len(before))
            self.app.invalidate()

        def fetch():
            result = item.fetch()
            self._ui.submit(lambda: apply(result))

        Thread(target=fetch, name="penhin-issue", daemon=True).start()

    def _close_local_menu(self):
        if self._selection is not None and self._selection.on_select is not None:
            self._finish_selection(None)

    def choose_pending(self):
        queue = self._prompt_queue
        rows = queue.snapshot() if queue is not None else []
        if not rows:
            print_info(tr("No pending messages.", "没有待发送的消息。"))
            return

        def remove(key):
            item = queue.remove(int(key))
            if item is None:
                print_info(tr("Already delivered or recalled.", "该消息已送达或已取回。"))
            else:
                print_info(tr("Cancelled pending message #{key}.", "已取消待发送消息 #{key}。", key=key))

        def label(key, item):
            kind = tr("Queued", "排队") if item.follow_up else tr("Steer", "纠偏")
            return f"#{key}  {kind}  " + " ".join(redact_text(item.text).split())

        options = tuple((str(key), label(key, item)) for key, item in rows)
        self._begin_selection(
            tr("Cancel a pending message · Esc to keep all", "选择要取消的消息 · Esc 保留全部"),
            options, group_by_prefix=False, on_select=remove,
        )

    def _can_restore_prompt(self) -> bool:
        return (
            not self._closed and self._selection is None and self._input_request is None
            and not self._quiet_input and self._waiting is None and self._recording_stop is None
        )

    def restore_prompt(self, text: str | list[PendingPrompt], *, prepend=False) -> bool:
        """Return an unsent query without overwriting newer input or a dialog."""
        if self._closed:
            return False

        def restore():
            self._close_local_menu()
            if not self._can_restore_prompt():
                return False
            self._restore_command_draft()
            prompts = [PendingPrompt(text)] if isinstance(text, str) else text
            current = self._recalled or _RecalledDraft([], self.composer.document if self.composer.text else None)
            # Pausing can return the foreground query first, then the rest
            # of its queue. Both belong ahead of the original unsent draft.
            merged = prompts + current.prompts if prepend else current.prompts + prompts
            self._recalled = _RecalledDraft(merged, current.draft)
            self._before_merge = None
            self._new_draft()
            self.composer.buffer.reset(document=Document(self._recalled.text))
            self.app.invalidate()
            return True

        try:
            return self._ui.call(restore)
        except CapabilityUnavailable:
            return False

    def _check_draft(self, target: _DraftTarget) -> None:
        if (
            self._closed or self._input_request is not None or self._selection is not None
            or self._waiting is not None or self._quiet_input or self._command_draft is not None
        ):
            raise CapabilityUnavailable("An ordinary editable draft is not available")
        if target.identity is not self._draft_identity or (
            target.session is not None and target.session.interaction_identity is not target.session_identity
        ):
            raise CapabilityUnavailable("The original draft was submitted or its session changed")

    def capture_draft(self, session=None) -> _DraftTarget:
        def capture():
            target = _DraftTarget(self._draft_identity, session, session.interaction_identity if session else None)
            self._check_draft(target)
            return target

        return self._ui.call(capture)

    def bind_draft(self, target: _DraftTarget, scope) -> _BoundDraftEditor:
        return _BoundDraftEditor(self, target, scope)

    def bind_audio(self, target: _DraftTarget, scope) -> _BoundAudioInput:
        return _BoundAudioInput(self, target, scope)

    def _configure_composer(self, prompt: str | Callable[[], str] = "❯ ", *, placeholder: bool = True, secret: bool = False) -> None:
        processors = self.composer.control.input_processors = []
        if secret:
            processors.append(PasswordProcessor())
        if placeholder:
            processors.append(self._spelling)
            processors.append(self._placeholder_processor)
        else:
            self._startup_hint_visible = False
        processors.append(BeforeInput(lambda: FormattedText([("class:prompt", prompt() if callable(prompt) else prompt)])))

    def run(self, *, on_start=None) -> None:
        try:
            self.app.run(pre_run=on_start)
        finally:
            self.close()
            self._cancel_requests()

    def close(self) -> None:
        if self._shell_cancel is not None:
            self._shell_cancel.cancel()
        self._prompt_queue = None
        self._closed = True
        self._waiting_interrupted.set()
        self._new_draft()
        self._recording_stop = None
        self._ui.close()
        self._cancel_requests()
        self.transcript.on_change = None

    def append(self, text: str) -> None:
        self.add_message("system", tr("System", "系统"), text.rstrip())

    @property
    def cards(self) -> list[MessageCard]:
        return self.transcript.cards

    def add_message(
        self, kind: str, name: str, content: str, *, tokens: int | None = None, status: str | None = None,
    ) -> MessageCard:
        return self.transcript.add_message(kind, name, content, tokens=tokens, status=status)

    def start_stream(self, name: str) -> CardStream:
        return self.transcript.start_stream(name)

    def show_aside(self, question: str, snapshot) -> None:
        """Update one independent card without moving focus or joining the active turn."""
        title = tr("Aside · r{revision}", "旁问 · r{revision}", revision=snapshot.revision)
        if snapshot.truncated:
            title += tr(" · recent messages only", " · 已截取最近记录")
        card = self.add_message("aside", title, redact_text(question))
        stream = CardStream(self.transcript, card)

        def answer():
            try:
                result = snapshot.answer()
            except Exception as error:
                result = tr("Side question failed: {error}", "旁问失败：{error}", error=error)
            self._ui.submit(lambda: stream.write("\n" + redact_text(result)))

        # Application.run drains asyncio's executor before the foreground task
        # can be cancelled. An independent connection must never hold up exit.
        Thread(target=answer, name="penhin-aside", daemon=True).start()

    def add_tool_call(self, name: str, tool_input: object) -> MessageCard:
        return self.transcript.add_tool_call(name, tool_input)

    def finish_tool_call(self, card: MessageCard, *, ok: bool) -> None:
        self.transcript.finish_tool_call(card, ok=ok)

    def _refresh_transcript(self, follow=True) -> None:
        if self._closed:
            return
        if follow:
            self._transcript_changed.set()
            if not self.app.is_running:
                self._apply_transcript_refresh()
        # invalidate is prompt_toolkit's thread-safe, coalesced repaint API.
        self.app.invalidate()

    def _apply_transcript_refresh(self) -> None:
        if not self._transcript_changed.is_set():
            return
        self._transcript_changed.clear()
        if self.output is not self._transcript_window:
            return
        info = self.output.render_info
        # An incoming token can race with a scroll event before the next draw.
        # Keep the reader's place until they return to the bottom or submit input.
        if (info is not None and not self._inline_selection() and self.cards
                and self.cards[-1].kind in {"agent", "tool", "thread", "progress", "report", "aside"}
                and (not info.bottom_visible or self.output.vertical_scroll < info.vertical_scroll)):
            return
        self._jump_to_latest()

    def _jump_to_latest(self) -> None:
        self._follow_latest = True
        self.output.vertical_scroll = LATEST_SCROLL
        self.output.vertical_scroll_2 = 0

    def _reading_hint(self) -> FormattedText:
        info = self.output.render_info
        if info is None or self._waiting is not None or self._selection is not None or self._quiet_input:
            return FormattedText()
        count = self.transcript.unread_replies(at_bottom=info.bottom_visible)
        if info.bottom_visible:
            return FormattedText()
        label = tr("Latest", "回到最新")
        if count:
            label = tr("1 new reply" if count == 1 else f"{count} new replies", f"{count} 条新回复")
        variants = (f" ↓ {label} · Ctrl+PgDn ", f" ↓ {label} ", f" ↓ {count} " if count else " ↓ ")
        text = next((s for s in variants if _terminal_width(s) <= info.window_width - 1), "↓")
        return FormattedText([("class:prompt-label", text, self._click_latest)])

    def _click_latest(self, event: MouseEvent):
        if event.button == MouseButton.LEFT and event.event_type == MouseEventType.MOUSE_UP:
            self._jump_to_latest()
            return None
        return NotImplemented

    def _latest_output_cursor(self, last_line: int) -> Point:
        """Anchor the transcript viewport to its final rendered line."""
        # A resize or composer redraw can shorten the viewport without a new message.
        # Preserve bottom anchoring across those frames unless the reader scrolled up.
        info = self.output.render_info
        if self._follow_latest or (info is not None and info.bottom_visible
                                   and self.output.vertical_scroll >= info.vertical_scroll):
            self._follow_latest = False
            return Point(x=0, y=last_line)
        return Point(x=0, y=min(last_line, self.output.vertical_scroll))

    def _toggle_activity(self, row: int) -> None:
        activity = self._activity_rows.get(row)
        if activity is None:
            return
        activity.expanded = not activity.expanded
        info = self.output.render_info
        if info and (row not in info.displayed_lines or row >= info.last_visible_line() - 1):
            self.output.vertical_scroll = max(0, row - 1)
        self.transcript.changed(follow=False)

    def _activity_handler(self, row: int, activity: TurnActivity):
        self._activity_rows[row] = activity
        return self._activity_click

    def _activity_click(self, event: MouseEvent):
        if event.button == MouseButton.LEFT and event.event_type == MouseEventType.MOUSE_UP:
            self._toggle_activity(event.position.y)
            return None
        return NotImplemented

    def _card_handler(self, card, kind, value):
        def click(event: MouseEvent):
            if event.button != MouseButton.LEFT or event.event_type != MouseEventType.MOUSE_UP:
                return NotImplemented
            if self._selection or self._quiet_input or self._closed:
                return None
            if kind == "code":
                card.expanded_blocks ^= {value}
            elif kind == "toggle":
                card.expanded = not card.expanded
            elif kind == "activity":
                row = next((row for row, item in self._activity_rows.items() if item is card.activity), -1)
                self._toggle_activity(row)
                return None
            elif kind == "thread" and card.details is not None:
                card.details = None
            elif kind == "log" and value is None:
                card.log_page = None
            else:
                self.app.create_background_task(self._load_card(card, kind, value))
            self.transcript.changed(follow=False)
            return None
        return click

    async def _load_card(self, card, kind, value):
        """Do slow reads outside the input loop. Opening a card never submits a prompt."""
        try:
            if kind == "thread" and self._thread_details:
                loading = tr("Loading…", "加载中…")
                card.details = loading
                self.transcript.changed(follow=False)
                details = await asyncio.to_thread(self._thread_details, card.thread_id)
                with self.transcript._lock:
                    if card.details is loading:
                        card.details = details
            elif kind == "file" and status_context:
                await asyncio.to_thread(reply.open_file, status_context.workspace, value)
            elif kind == "log" and status_context:
                channel, reference, offsets = value
                previous = card.log_page
                page = await asyncio.to_thread(status_context.workspace.outputs.read, reference, offset=offsets[-1])
                if not page.ok:
                    raise ValueError
                if card.log_page is previous:
                    card.log_page = LogPage(channel, terminal_text(page.message), offsets, page.data["next_offset"])
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            if kind == "thread":
                card.details = tr("Session details unavailable", "无法读取会话详情")
            elif not self._closed:
                message = tr("Saved output unavailable", "无法读取已保存的输出")
                if kind == "file":
                    message = tr(
                        "Cannot open {file}. Check the workspace path and VS Code's code command.",
                        "无法打开 {file}。请检查工作区路径和 VS Code 的 code 命令。", file=value,
                    )
                self.add_message("warning", tr("Warning", "警告"), message)
        if not self._closed:
            self.transcript.changed(follow=False)

    def _panel_key(self):
        tick = int(monotonic() * 10) if self.transcript._timed else None
        version = (self.transcript._version, get_language(), self._inline_selection(), tick)
        return version, self.transcript._stream

    def _stream_panel(self, width, card):
        def action(kind, value=None):
            return None if self._inline_selection() else self._card_handler(card, kind, value)

        try:
            return Transcript._format_card(replace(card), min(width, MAX_CARD_WIDTH), action)
        except Exception:
            return _diagnostic_card(width)

    def _main_panel(self, width: int = 60, *, skip=None) -> FormattedText:
        selected_cursor_line: int | None = None
        if self._waiting is not None:
            rows = FormattedText([("class:heading", self._waiting + "\n")])
        elif self._selection is None or self._selection.inline:
            self._activity_rows.clear()
            try:
                rows = self.transcript.formatted(
                    width, activity_handler=None if self._inline_selection() else self._activity_handler,
                    action_handler=None if self._inline_selection() else self._card_handler,
                    skip=skip,
                )
            except Exception:
                rows = _diagnostic_card(width)
        else:
            options = self._selection.matching_options(self.composer.text)
            title = terminal_text(self._selection.title, multiline=False)
            rows = FormattedText([("class:heading", _clip_terminal_width(title, width) + "\n\n")])
            if self._selection.details:
                for line in terminal_text(self._selection.details).splitlines():
                    for part in _wrap_terminal_width(line, width):
                        rows.append(("class:composer", part + "\n"))
                rows.append(("", "\n"))
            if not options:
                rows.append(("class:prompt-label", _clip_terminal_width(tr("No matching choices", "没有匹配选项"), width) + "\n"))
            last_provider = ""
            for index, (value, label) in enumerate(options):
                provider = value.partition("/")[0] if self._selection.group_by_prefix else ""
                if provider and provider != last_provider:
                    rows.append(("class:prompt-label", "\n" + _clip_terminal_width(terminal_text(provider, multiline=False), width) + "\n"))
                    last_provider = provider
                marker = "› " if index == self._selection.selected else "  "
                style = "class:completion-menu.completion.current" if index == self._selection.selected else "class:composer"
                if index == self._selection.selected:
                    selected_cursor_line = sum(text.count("\n") for _style, text, *_ in rows)
                label = terminal_text(label, multiline=False)
                rows.append((style, _clip_terminal_width(marker + label, width) + "\n"))

        self._output_cursor_line = selected_cursor_line or 0
        return rows

    def _inline_selection(self) -> bool:
        return self._selection is not None and self._selection.inline

    def _inline_choices(self, width: int = 60) -> FormattedText:
        if not self._inline_selection() or self._selection is None:
            return FormattedText()
        return FormattedText([("class:prompt" if i == self._selection.selected else "class:composer",
                 _clip_terminal_width(f"{'❯' if i == self._selection.selected else ' '} {i + 1}. {_choice_label(key, label)}", width) + "\n")
                for i, (key, label) in enumerate(self._selection.options)])

    def _bottom_toolbar(self) -> FormattedText:
        """Keep status and keyboard hints in English across interface languages."""
        if self._inline_selection() or self._quiet_input:
            return FormattedText()
        width = self.app.output.get_size().columns
        if self._recording_stop is not None:
            recording = f"Recording ({self._recording_seconds:g}s limit)"
            return FormattedText([
                ("class:bottom-toolbar.warning", _clip_terminal_width("  " + recording, width) + "\n"),
                *_toolbar_hint(width, "Finish (Enter)   Cancel (Esc)", "Cancel (Esc)", "Cancel"),
            ])
        if self._selection is not None:
            keys = "Confirm (Enter)   Back (Esc)"
            move = "Move (↑/↓)   " + keys
            return _toolbar_hint(width, move + "   type to filter", move, keys, "Back (Esc)", "Back")
        try:
            if self._waiting is not None:
                return _composer_status(width, hints=("Cancel (Esc)",))
            if self._input_request is not None:
                return _composer_status(width, hints=("Confirm (Enter)  Back (Esc)", "Back (Esc)"))
            if self._command_draft is not None:
                return _toolbar_hint(width, "Command (Enter)   Return to draft (Esc)", "Back (Esc)")
            if self._issue_pending is not None:
                return _toolbar_hint(width, "Fetching issue…   Send link (Enter)", "Fetching issue…")
            if self.composer.buffer.complete_state is not None and self.composer.buffer.complete_state.completions:
                return _composer_status(width, hints=("Move (↑/↓)  Complete (Tab)  Cancel (Esc)", "Complete (Tab)"))
            if self._recalled:
                count = sum(bool(p.text.strip()) for p in self._recalled.prompts)
                keep = "  Keep draft" if self._recalled.draft else ""
                return _toolbar_hint(width, f"Resend {count} (Enter){keep}", f"Resend {count}")
            if "\n" in self.composer.text:
                action = "Run as one command" if self.composer.text.startswith("/") else "Send as one message"
                return _toolbar_hint(width, f"{action} (Enter)", action)
            if getattr(status_context, "steering_active", False):
                return _composer_status(width, hints=(
                    "Steer (Enter)  Urgent (Ctrl+X Ctrl+S)  Queue (Alt+Enter)  Stop (Esc)",
                    "Steer (Enter)  Queue (Alt+Enter)  Stop (Esc)",
                    "Enter / Alt+Enter / Esc", "Stop (Esc)",
                ))
            return _composer_status(width, shortcuts=self._can_restore_prompt())
        except Exception:
            return _toolbar_hint(width, "Runtime status unavailable")

    def _begin_selection(self, message, options, *, selected=0, group_by_prefix=True, inline_kind=None, on_select=None, details=""):
        # An incoming approval takes priority over a transient local menu.
        self._close_local_menu()
        draft = self.composer.buffer.document
        self._new_draft()
        self.composer.buffer.reset()
        self._selection = SelectionSurface(
            message, options, Queue(maxsize=1), self.output.vertical_scroll,
            selected=selected, group_by_prefix=group_by_prefix, inline=inline_kind is not None,
            draft=draft, on_select=on_select, details=details,
        )
        if inline_kind is not None:
            self._selection.card = self.add_message(inline_kind, "Penhin", message)
            self.app.layout.focus(self.output)
        self._configure_composer(lambda: tr("Filter: ", "筛选: "), placeholder=False)
        self.app.invalidate()
        return self._selection

    def request_select(
        self,
        message: str,
        options: tuple[tuple[str, str], ...],
        *,
        initial_value: str | None = None,
        group_by_prefix: bool = True,
        inline_kind: str | None = None,
    ) -> Reply:
        """Present a temporary selection page and restore the transcript on exit."""
        if not options:
            raise ValueError("selection requires at least one option")
        selected = next((index for index, (value, _label) in enumerate(options) if value == initial_value), 0)

        try:
            selection = self._ui.call(lambda: self._begin_selection(
                message, options, selected=selected, group_by_prefix=group_by_prefix, inline_kind=inline_kind,
            ))
        except CapabilityUnavailable:
            raise KeyboardInterrupt from None
        value = selection.reply.get()
        if isinstance(value, PromptBack):
            raise value
        if value is None:
            raise KeyboardInterrupt
        return value

    def show_waiting(self, message: str) -> None:
        """Keep browser-auth progress out of the transcript."""
        def begin():
            self._close_local_menu()
            self._new_draft()
            self._waiting_cancelled = False
            self._waiting_interrupted.clear()
            self._waiting = message
            self.app.invalidate()

        self._ui.call(begin)

    def wait_temporary(self, seconds: float) -> None:
        """Pause an auth polling loop until its deadline, Esc, or shutdown."""
        if self._waiting_interrupted.wait(seconds):
            if self._waiting_cancelled:
                raise PromptBack
            raise KeyboardInterrupt

    def clear_temporary_surface(self) -> None:
        def clear():
            if self._waiting is not None and isinstance(self._input_request, Future):
                self._cancel_input_request(self._input_request)
            self._waiting = None
            self.app.invalidate()

        if not self._closed:
            try:
                self._ui.call(clear)
            except CapabilityUnavailable:
                # Close may reject the dispatch after the check above; it has
                # already rejected pending input and interrupted auth waits.
                if not self._closed:
                    raise

    @property
    def temporary_surface_cancelled(self) -> bool:
        return self._waiting_cancelled

    def _begin_input(self, request, message: str, secret: bool, *, draft: Document | None = None) -> None:
        self._close_local_menu()
        if self._input_request is not None:
            raise RuntimeError("Another input request is already active")
        self._input_draft = draft if draft is not None else self.composer.document
        self._new_draft()
        self._input_request = request
        self._quiet_input = not message
        self.composer.buffer.reset()
        suffix = tr(" (hidden)", "（隐藏输入）") if secret else ""
        self._configure_composer(f"{message}{suffix}: " if message else "❯ ", placeholder=False, secret=secret)
        self.app.invalidate()

    @staticmethod
    def _input_value(value) -> str:
        if isinstance(value, PromptBack):
            raise value
        if value is None:
            raise KeyboardInterrupt
        return value

    def request_input(self, message: str, *, secret: bool = False) -> str:
        """Request a value through the pinned composer from a command worker."""
        with self._input_request_lock:
            request: Queue[str | None | PromptBack] = Queue(maxsize=1)

            try:
                self._ui.call(lambda: self._begin_input(request, message, secret))
            except CapabilityUnavailable:
                raise KeyboardInterrupt from None
            return self._input_value(request.get())

    async def request_input_async(self, message: str, *, secret: bool = False) -> str:
        """Allow browser completion to race user input without a blocked thread."""
        request = Future()
        try:
            self._ui.call(lambda: self._begin_input(request, message, secret))
            return self._input_value(await asyncio.wrap_future(request))
        except CapabilityUnavailable:
            raise KeyboardInterrupt from None
        finally:
            if not self._closed:
                try:
                    self._ui.call(lambda: self._cancel_input_request(request))
                except CapabilityUnavailable:
                    pass  # Terminal shutdown already releases its pending input.


def activate_terminal(terminal: TerminalInterface, context) -> None:
    global active_terminal
    active_terminal = terminal
    configure_status(context)


def deactivate_terminal() -> None:
    global active_terminal
    if active_terminal is not None:
        active_terminal.close()
    active_terminal = None
    configure_status()


def _append_terminal(text: str) -> bool:
    if active_terminal is None:
        return False
    active_terminal.append(text)
    return True


def _add_terminal(kind: str, name: str, text: str, *, tokens: int | None = None) -> bool:
    if active_terminal is None:
        return False
    active_terminal.add_message(kind, name, text, tokens=tokens)
    return True


def start_tool_call(name: str, tool_input: object) -> MessageCard | None:
    terminal = active_terminal
    if terminal is None:
        console.print(Text(f"{tr('tool', '工具')}  {name}", style="bold cyan"))
        content = _tool_card_content(name, tool_input)
        if content and content != "(no input)":
            console.print(Text(content, style="dim"))
        return None
    try:
        return terminal.add_tool_call(name, tool_input)
    except Exception:
        # Transcript rendering is observability only; tool execution must continue.
        return None


def finish_tool_call(card: MessageCard | None, *, ok: bool, detail=None) -> None:
    if card is not None and card._owner is not None:
        try:
            card._owner.finish_tool_call(card, ok=ok, detail=detail)
        except Exception:
            # A late completion can race terminal teardown.
            return


def append_tool_output(card: MessageCard | None, text: str) -> None:
    if card is not None and card._owner is not None:
        card._owner.append_tool_output(card, text)
    elif active_terminal is None:
        console.print(Text(terminal_text(text)), end="")


def _request_terminal_input(message: str, *, secret: bool = False) -> str | None:
    if active_terminal is None:
        return None
    return active_terminal.request_input(message, secret=secret)


def clear_temporary_surface() -> None:
    if active_terminal is not None:
        active_terminal.clear_temporary_surface()


def temporary_surface_cancelled() -> bool:
    return active_terminal is not None and active_terminal.temporary_surface_cancelled


def get_prompt_session() -> PromptSession:
    global prompt_session
    if prompt_session is None:
        bindings = KeyBindings()

        @bindings.add("escape")
        def go_back(event):
            event.app.exit(exception=PromptBack())

        prompt_session = PromptSession(
            key_bindings=bindings,
            bottom_toolbar=lambda: _composer_status(get_app().output.get_size().columns, shortcuts=False),
            reserve_space_for_menu=8,
            complete_while_typing=True,
            style=THEMES[current_theme()][1],
        )
        _configure_key_timeouts(prompt_session.app)
    return prompt_session



async def prompt_text_async(message: str) -> str:
    if active_terminal is not None:
        return (await active_terminal.request_input_async(message)).strip()
    value = await get_prompt_session().prompt_async(f"{message}: ", is_password=False)
    return value.strip()


def prompt_secret(message: str) -> str:
    terminal_value = _request_terminal_input(message, secret=True)
    if terminal_value is not None:
        return terminal_value.strip()
    return get_prompt_session().prompt(f"{message}: ", is_password=True).strip()


def prompt_text(message: str) -> str:
    terminal_value = _request_terminal_input(message)
    if terminal_value is not None:
        return terminal_value.strip()
    if not message:
        return _prompt_planning_input()
    return get_prompt_session().prompt(f"{message}: ", is_password=False).strip()


def prompt_confirm(message: str, default: bool = False) -> bool:
    suffix = tr("[Y/n]", "[Y 是/n 否]") if default else tr("[y/N]", "[y 是/N 否]")
    terminal_value = _request_terminal_input(f"{message} {suffix}")
    answer = (
        terminal_value
        if terminal_value is not None
        else get_prompt_session().prompt(f"{message} {suffix} ", is_password=False)
    ).strip().lower()
    return answer in ({"", "y", "yes", "是", "确认"} if default else {"y", "yes", "是", "确认"})


def _prompt_planning_input(*, strip: bool = True) -> str:
    session = get_prompt_session()
    toolbar, reserve = session.bottom_toolbar, session.reserve_space_for_menu
    try:
        value = session.prompt("❯ ", is_password=False, bottom_toolbar="", reserve_space_for_menu=0)
        return value.strip() if strip else value
    finally:
        session.bottom_toolbar, session.reserve_space_for_menu = toolbar, reserve


def _prompt_review_input(feedback_type) -> Reply:
    """In the line prompt, even a pasted menu number is literal feedback."""
    session = get_prompt_session()
    original = session.key_bindings
    bindings = KeyBindings()
    pasted = False

    @bindings.add(Keys.BracketedPaste)
    def paste_feedback(event) -> None:
        nonlocal pasted
        pasted = True
        event.current_buffer.insert_text(_paste_text(event.data))

    session.key_bindings = merge_key_bindings([original, bindings]) if original else bindings
    # A recalled reason such as a pasted "1" must never become a menu key.
    history = session.default_buffer.history
    session.default_buffer.history = DummyHistory()
    try:
        value = _prompt_planning_input(strip=False)
        if (pasted or value != value.strip()) and value.strip():
            return feedback_type(value.strip())
        return value.strip()
    finally:
        session.default_buffer.history = history
        session.key_bindings = original


def prompt_plan_choice(
    message: str, options: tuple[tuple[str, str], ...], *, initial_value: str | None = None,
) -> str | PlanFeedback:
    """Keep planning prose in the transcript and show a quiet numbered menu."""
    if active_terminal is not None:
        return active_terminal.request_select(
            message, options, group_by_prefix=False, inline_kind="planning", initial_value=initial_value,
        )
    return prompt_numbered_choice(Markdown(message), options)


def prompt_numbered_choice(message: str | Markdown, options: tuple[tuple[str, str], ...]) -> Reply:
    console.print(Text(message) if isinstance(message, str) else message)
    for index, (key, label) in enumerate(options, 1):
        console.print(Text(f"  {index}. {_choice_label(key, label)}"))
    feedback_type = _feedback_type(options)
    numbered = {str(index): key for index, (key, _) in enumerate(options, 1)}
    while True:
        answer = _prompt_review_input(feedback_type) if feedback_type else _prompt_planning_input()
        if not isinstance(answer, str):
            return answer
        if answer in numbered:
            return numbered[answer]
        if answer and feedback_type:
            return feedback_type(answer)


def prompt_select(
    message: str,
    options: tuple[tuple[str, str], ...],
    *,
    initial_value: str | None = None,
    group_by_prefix: bool = True,
) -> str:
    if active_terminal is not None:
        return active_terminal.request_select(
            message,
            options,
            initial_value=initial_value,
            group_by_prefix=group_by_prefix,
        )
    else:
        console.print(message, style="cyan")
        for index, (_value, label) in enumerate(options, 1):
            console.print(f"  {index}. {label}")
        console.print()
        answer = get_prompt_session().prompt(tr("Choose (number or search): ", "选择（编号或搜索）: "), is_password=False).strip()
    try:
        index = int(answer) - 1
    except ValueError:
        query = answer.casefold()
        exact = [value for value, label in options if query in {value.casefold(), label.casefold()}]
        if len(exact) == 1:
            return exact[0]
        matches = [value for value, label in options if query and (query in value.casefold() or query in label.casefold())]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise ValueError(tr("ambiguous selection; enter a more specific search or its number", "多个选项匹配，请输入更具体的关键词或编号"))
        raise ValueError(tr("invalid selection", "无效选项"))
    if 0 <= index < len(options):
        return options[index][0]
    raise ValueError(tr("invalid selection", "无效选项"))


def print_welcome(*, version: str, api: str, model: str, workspace: str) -> None:
    """Show the Penhin mark beside the version, model and workspace."""
    title = f"Penhin Code v{version}"
    lines = (title, f"{api}  {model}", workspace)
    if _add_terminal("startup", "Penhin", "\n".join(terminal_text(line, multiline=False) for line in lines)):
        return
    mark = Text()
    for index, line in enumerate(PENHIN_MARK):
        mark.append(line + "\n", style="bold blue" if index == 1 else "bold cyan")
    details = Text.assemble((model, "bold"), (f"  API: {api}\n", "dim"), (workspace, "dim"))
    console.print()
    console.print(Columns([mark, Group(Text(title, style="bold"), details)], padding=(0, 2), expand=False))
    console.print()


def _message_panel(title: str, text: str, color: str) -> Panel:
    return Panel(
        Text(text, style="white", no_wrap=False, overflow="fold"),
        title=Text(title, style=f"bold {color}"),
        title_align="left",
        border_style=color,
        padding=(0, 1),
        expand=True,
    )


@dataclass
class AssistantStream:
    chunks: list[str] = field(default_factory=list)
    live: Live | None = None
    terminal_stream: CardStream | None = None

    def start(self) -> None:
        if active_terminal is not None:
            provider = status_context.status().provider if status_context is not None else "penhin"
            name = provider_display_name(provider) if provider in provider_auth_ids() else "Penhin"
            if getattr(status_context, "mode", None) == "coordinator":
                name = "Coordinator"
            self.terminal_stream = active_terminal.start_stream(name)
            return
        console.print()
        self.live = Live(_message_panel("Penhin", "", "green"), console=console, refresh_per_second=12, transient=False)
        self.live.start()

    def write(self, text: str) -> None:
        self.chunks.append(text)
        if self.terminal_stream is not None:
            self.terminal_stream.write(text)
            return
        if self.live is not None:
            self.live.update(_message_panel("Penhin", "".join(self.chunks), "green"))

    def finish(self, *, tokens: int | None = None) -> None:
        if self.terminal_stream is not None:
            self.terminal_stream.finish(tokens=tokens)
            return
        if self.live is not None:
            self.live.stop()
            self.live = None
        elif active_terminal is not None:
            active_terminal.append("\n")


def start_assistant_message() -> AssistantStream:
    stream = AssistantStream()
    stream.start()
    return stream


def finish_stream(stream: AssistantStream | None = None, *, tokens: int | None = None) -> None:
    if stream is not None:
        stream.finish(tokens=tokens)
        return
    if not _append_terminal("\n"):
        console.print()


def print_user_message(message: str, *, delivery: str | None = None) -> None:
    if active_terminal is not None:
        active_terminal.add_message("user", tr("You", "你"), message, status=delivery)
        return
    console.print()
    console.print(_message_panel(tr("You", "你"), message, "cyan"))


def print_auth_url(url: str, instructions: str = "") -> None:
    if active_terminal is not None:
        active_terminal.show_waiting(tr(
            "Waiting for browser authorization…\n\nBrowser opened. Press Esc to cancel.\n",
            "等待浏览器授权…\n\n已打开浏览器，按 Esc 取消。\n",
        ) + (instructions or tr("Complete authorization in your browser.", "请在浏览器中完成授权。")))
        return
    if _append_terminal(
        tr("\nOpen this link to continue authentication:\n", "\n打开以下链接继续授权:\n")
        + f"{url}\n" + tr("Ctrl/Cmd+click to open, or copy it into a browser.\n", "Ctrl/Cmd+点击打开，或将链接复制到浏览器。\n")
        + f"{instructions}\n"
    ):
        return
    console.print()
    console.print(Text(tr("Open this link to continue authentication:", "打开以下链接继续授权:"), style="bold cyan"))
    link = Text(url, style="bright_blue")
    link.stylize(f"link {url}")
    console.print(link)
    console.print(Text(tr("Ctrl/Cmd+click to open, or copy it into a browser.", "Ctrl/Cmd+点击打开，或将链接复制到浏览器。"), style="dim"))
    if instructions:
        console.print(Text(instructions, style="yellow"))
    console.print()


def print_device_code(verification_uri: str, user_code: str) -> None:
    if active_terminal is not None:
        active_terminal.show_waiting(tr("Waiting for device authorization…\n\nCode: {code}", "等待设备授权…\n\n验证码: {code}", code=user_code))
        return
    if _append_terminal(
        tr("\nOpen this link to continue authentication:\n", "\n打开以下链接继续授权:\n")
        + f"{verification_uri}\n" + tr("Enter code: {code}\n", "输入验证码: {code}\n", code=user_code)
    ):
        return
    console.print()
    console.print(Text(tr("Open this link to continue authentication:", "打开以下链接继续授权:"), style="bold cyan"))
    link = Text(verification_uri, style="bright_blue")
    link.stylize(f"link {verification_uri}")
    console.print(link)
    console.print(Text(tr("Enter code: {code}", "输入验证码: {code}", code=user_code), style="bold yellow"))
    console.print()


def restore_prompt(text: str | list[PendingPrompt]) -> bool:
    return active_terminal.restore_prompt(text) if active_terminal is not None else False


def print_info(message: str, *, kind: str = "system") -> None:
    text = redact_text(message)
    if not text.strip():
        return
    if _add_terminal(kind, tr(*_CARD_TITLES.get(kind, _CARD_TITLES["system"])), text):
        return
    console.print(Text(text, style="cyan"))


def print_setting_change(kind: str, previous: str, current: str) -> None:
    title = tr(*_CARD_TITLES[kind])
    if current == previous:
        message = tr("{title}: {value}", "{title}：{value}", title=title, value=current)
    else:
        message = tr(
            "{title} Changed: {old} -> {new}", "{title}已切换：{old} -> {new}",
            title=title, old=previous, new=current,
        )
    print_info(message, kind=kind)


def print_info_lines(lines: list[str]) -> None:
    """Keep a command's whole response in one scrollable transcript card."""
    if active_terminal is not None:
        print_info("\n".join(lines))
    else:
        for line in lines:
            print_info(line)


def print_list(rows: list[str]) -> None:
    """Keep each list entry on one line, fitting the current display width."""
    text = "\n".join(terminal_text(redact_text(row), multiline=False) for row in rows)
    if not text:
        return
    if _add_terminal("list", "", text):
        return
    console.print(Text(text, style="cyan"), no_wrap=True, overflow="ellipsis")


def print_error(message: str) -> None:
    text = redact_text(message)
    if _add_terminal("error", tr("Error", "错误"), text):
        return
    console.print(Text(text, style="red"))


def print_warning(message: str) -> None:
    text = redact_text(message)
    if _add_terminal("warning", tr("Warning", "警告"), text):
        return
    console.print(Text(text, style="yellow"))


def format_terminal_data(data: object, *, indent: int = 0) -> str:
    """Render structured command results as readable labels instead of JSON."""
    prefix = " " * indent
    if isinstance(data, dict):
        lines: list[str] = []
        for key, value in data.items():
            if isinstance(value, (dict, list)):
                lines.append(f"{prefix}{key}")
                lines.append(format_terminal_data(value, indent=indent + 2))
            else:
                lines.append(f"{prefix}{key}: {format_terminal_data(value)}")
        return "\n".join(lines)
    if isinstance(data, list):
        lines = []
        for value in data:
            if isinstance(value, (dict, list)):
                lines.append(f"{prefix}-")
                lines.append(format_terminal_data(value, indent=indent + 2))
            else:
                lines.append(f"{prefix}- {format_terminal_data(value)}")
        return "\n".join(lines)
    if data is True:
        return "true"
    if data is False:
        return "false"
    if data is None:
        return "null"
    return str(data)


def print_json(data: object) -> None:
    if _add_terminal("system", tr("System", "系统"), format_terminal_data(data)):
        return
    console.print_json(json.dumps(data, ensure_ascii=False, indent=2))
