import asyncio
import json
import math
from concurrent.futures import Future
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from queue import Queue
from threading import Event, Lock, get_ident
from typing import Callable, TypeVar

from penhin.capabilities import AudioClip, CapabilityUnavailable, DraftChanged, DraftSnapshot, InvocationExpired
from penhin.commands import InvocationScope
from penhin.auth import provider_auth_ids, provider_display_name
from penhin_code.cli.audio import capture_pcm16
from penhin_code.config import get_language, load_config, save_config

from prompt_toolkit import PromptSession
from prompt_toolkit.completion import ConditionalCompleter
from prompt_toolkit.document import Document
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.application import Application, get_app
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.filters import Condition, has_completions
from prompt_toolkit.layout.processors import AfterInput, BeforeInput, ConditionalProcessor, PasswordProcessor
from prompt_toolkit.layout import HSplit, Layout, VSplit
from prompt_toolkit.layout.containers import ConditionalContainer, ScrollOffsets, Window
from prompt_toolkit.layout.controls import FormattedTextControl, UIContent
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


def tr(english: str, chinese: str, **values) -> str:
    """Localize host interface text without changing IDs or external content."""
    text = chinese if get_language() == "zh" else english
    return text.format(**values) if values else text


console = Console()
prompt_session = None
restore_queued_prompts = None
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
        "composer": "fg:default",
        "bottom-toolbar": "bg:#adc6df #223d58 noreverse",
        "bottom-toolbar.primary": "bold #102b46",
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
    _owner: "Transcript | None" = field(default=None, repr=False, compare=False)


@dataclass
class TurnActivity:
    """The foreground steps behind one answer, retained only in the terminal."""

    steps: list[MessageCard]
    elapsed: float
    expanded: bool = False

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
        self.transcript.changed()

    def finish(self, *, tokens: int | None = None) -> None:
        with self.transcript._lock:
            self.card.tokens = tokens
        self.transcript.changed()


@dataclass
class Transcript:
    """Structured transcript state owned by the Terminal UI Surface."""

    cards: list[MessageCard] = field(default_factory=list)
    _steps: list[MessageCard] | None = field(default=None, init=False, repr=False)
    _lock: Lock = field(default_factory=Lock, init=False, repr=False)
    on_change: Callable[[bool], None] | None = field(default=None, repr=False)

    def changed(self, *, follow=True) -> None:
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
                self.cards[:] = [card for card in self.cards if card not in grouped]
                answer.activity = TurnActivity(steps, elapsed)
        self.changed()

    def _append(self, card: MessageCard) -> None:
        self.cards.append(card)
        if self._steps is not None and card.kind in {"agent", "tool", "approval", "progress", "report"}:
            self._steps.append(card)

    def add_message(self, kind: str, name: str, content: str, *, tokens: int | None = None) -> MessageCard:
        with self._lock:
            card = MessageCard(kind, name, content, tokens=tokens)
            self._append(card)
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
            card.name, card.content, card.status = name, content, status
            if expanded is not None:
                card.details = details if expanded else None
                self.cards.remove(card)
                self.cards.append(card)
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
            card = MessageCard("tool", name, content, status="running", _owner=self)
            self._append(card)
        self.changed()
        return card

    def finish_tool_call(self, card: MessageCard, *, ok: bool) -> None:
        with self._lock:
            if card._owner is not self:
                return
            card.status = "done" if ok else "failed"
        self.changed()

    def append_tool_output(self, card: MessageCard, text: str) -> None:
        with self._lock:
            if card._owner is not self:
                return
            # A streaming command must not grow the terminal transcript without bound.
            output = card.output + terminal_text(text)
            card.output = output[-8_000:]
            card.output_truncated |= len(output) > len(card.output)
        self.changed()

    def render(self) -> str:
        return "".join(text for _style, text in self.formatted())

    def formatted(self, width: int = 60, *, activity_handler=None) -> FormattedText:
        # Snapshot only visible steps. Streams keep updating their original cards.
        with self._lock:
            cards = [replace(card) for card in self.cards]
            expanded = {
                card: [replace(step) for step in card.activity.steps]
                for card in cards if card.activity and card.activity.expanded
            }
        width = max(1, width)
        latest = next((card for card in reversed(cards) if card.activity), None)
        label_width = max((_terminal_width(card.name) for card in cards if card.kind == "thread"), default=0)
        result = FormattedText()
        line_number = 0
        previous = ""

        def append(card: MessageCard, *, reviewing=False) -> None:
            nonlocal previous, line_number
            if previous in {"tool", "thread"} and previous != card.kind:
                result.append(("", "\n"))
                line_number += 1
            card_width = width if card.kind in {"list", "startup"} else min(MAX_CARD_WIDTH, width)
            try:
                fragments = self._format_card(card, card_width, reviewing=reviewing, label_width=label_width)
            except Exception:
                # Never interpolate a broken card or exception into the diagnostic.
                fragments = _diagnostic_card(card_width)
            result.extend(fragments)
            line_number += sum(text.count("\n") for _, text in fragments)
            previous = card.kind

        for card in cards:
            if card.activity:
                header = card.activity.header(min(width, MAX_CARD_WIDTH), card.name, latest=card is latest)
                handler = activity_handler(line_number, card.activity) if activity_handler else None
                for style, text in header:
                    result.append((style, text, handler) if handler else (style, text))
                line_number += 1
                previous = "activity"
                for step in expanded.get(card, ()):
                    append(step, reviewing=True)
            append(card)
        return result

    @staticmethod
    def _format_card(card: MessageCard, width: int, *, reviewing=False, label_width=0) -> FormattedText:
        result = FormattedText()
        content = terminal_text(card.content)
        if width < 12 or card.kind == "list":
            if card.details:
                content += "\n" + terminal_text(card.details)
            for line in content.splitlines():
                result.append(("class:card-content", _clip_terminal_width(line, width) + "\n"))
            return result
        if card.kind == "tool":
            return _format_tool(card, content, width, reviewing=reviewing)
        if card.kind == "thread":
            return _format_thread(card, content, width, label_width)
        if card.kind == "user":
            return _format_user_message(content, width)
        if card.kind in {"agent", "progress", "report"}:
            return _format_dialogue(card, content, width)
        if card.kind in {"planning", "approval"}:
            for line in content.splitlines():
                heading = card.kind == "planning" and line.startswith("#")
                style = "bold class:card-content" if heading else "class:card-content"
                result.append((style, line.lstrip("# ") if heading else line))
                result.append(("", "\n"))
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
        style = f"class:{card.kind}" if card.kind in {"error", "warning"} else "class:prompt-label bold"
        name = {
            "system": tr("System", "系统"),
            "error": tr("Error", "错误"), "warning": tr("Warning", "警告"),
        }.get(card.kind, card.name)
        usage = (f"{card.tokens} tok  " if card.tokens is not None else "") + card.created_at
        result.extend(_card_header(width, terminal_text(name, multiline=False), usage, card.created_at, style=style))
        result.append(("", "\n"))
        for line in content.splitlines() or [""]:
            for wrapped_line in _wrap_terminal_width(line, width - 4):
                body = _fit_terminal_width(wrapped_line, width - 4)
                result.extend((("class:border", "│ "), ("class:card-content", body), ("class:border", " │\n")))
        result.append(("class:border", "╰" + "─" * (width - 2) + "╯\n\n"))
        return result


def _format_user_message(content: str, width: int) -> FormattedText:
    """Use one continuous band, with wrapped text aligned under the first line."""
    label = "  " + tr("You", "你") + "  "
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


def _format_dialogue(card: MessageCard, content: str, width: int) -> FormattedText:
    result = FormattedText()
    if card.kind == "agent" and (not card.activity or card.activity.expanded):
        usage = (f"{card.tokens} tok  " if card.tokens is not None else "") + card.created_at
        result.extend(_reply_header(width, card.name, usage, card.created_at))
    style = "class:card-content" if card.kind == "agent" else "class:prompt-label"
    for line in content.splitlines() or [""]:
        for part in _wrap_terminal_width(line, width - 4):
            result.extend((("", "  "), (style, part), ("", "\n")))
    result.append(("", "\n"))
    return result


def _format_thread(card: MessageCard, content: str, width: int, label_width: int) -> FormattedText:
    title, _, preview = content.partition("\n")
    label = terminal_text(card.name, multiline=False)
    column = max(14, label_width + 2)
    if width - column >= 16:
        prefix = "  " + _fit_terminal_width(label, column)
        indent = " " * (column + 2)
    else:
        prefix = "  " + _clip_terminal_width(label, width - 2) + "\n    "
        indent = "    "
    style = {
        "waiting": "warning", "failed": "error", "complete": "success", "blocked": "prompt-label",
        "interrupted": "error", "paused": "prompt-label",
    }.get(card.status, "prompt")
    result = FormattedText([(f"class:{style}", prefix)])
    for style, text in (("class:card-content", title), ("class:prompt-label", preview)):
        for line in text.splitlines():
            for part in _wrap_terminal_width(line, width - len(indent)):
                result.append((style, (indent if len(result) > 1 else "") + part + "\n"))
    if card.details:
        for line in terminal_text(card.details).splitlines():
            for part in _wrap_terminal_width(line, width - 4):
                result.append(("class:card-content", "    " + part + "\n"))
    return result


def _format_tool(card: MessageCard, content: str, width: int, *, reviewing: bool) -> FormattedText:
    marker = {"running": tr("… running", "… 运行中"), "done": "✓", "failed": tr("✗ failed", "✗ 失败")}[card.status]
    style = {"running": "prompt-label", "done": "success", "failed": "error"}[card.status]
    result = FormattedText([(f"class:{style}", "  " + marker + " ")])
    name = _clip_terminal_width(card.name, width - 3 - _terminal_width(marker))
    result.append(("class:prompt-label", name))
    if card.name in {"read", "edit"}:
        content = content.removeprefix("path: ")
    elif card.name == "bash":
        content = content.removeprefix("command: ")
    lines = [part for raw in content.splitlines() for part in _wrap_terminal_width(raw, width - 4)]
    if lines and _terminal_width(marker + name + lines[0]) + 5 <= width:
        result.append(("class:card-content", "  " + lines.pop(0)))
    result.append(("", "\n"))
    visible = lines if reviewing else lines[:MAX_TOOL_CARD_LINES]
    for line in visible:
        result.append(("class:card-content", "    " + line + "\n"))
    if len(lines) > len(visible):
        result.append(("class:prompt-label", "    …\n"))
    output = [part for raw in card.output.splitlines() for part in _wrap_terminal_width(raw, width - 4)]
    if reviewing and card.output_truncated:
        result.append(("class:prompt-label", "    " + _clip_terminal_width(
            tr("… earlier output omitted", "… 已省略较早的输出"), width - 4,
        ) + "\n"))
    if not reviewing:
        output = output[-MAX_TOOL_CARD_LINES:] if card.status == "running" else output[-2:]
    for line in output:
        result.append(("class:prompt-label", "    " + line + "\n"))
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
    reply: Queue[str | None | PromptBack]
    scroll_position: int
    selected: int = 0
    group_by_prefix: bool = True
    inline: bool = False
    draft: Document = field(default_factory=Document)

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
        "default": ("Default", "默认权限"),
        "auto-review": ("Auto-review", "自动审核"),
        "full-access": ("Full access", "完全访问"),
    }[mode]
    return tr(english, chinese) if localized else english


def _context_labels(used: int, window: int | None) -> tuple[str, ...]:
    used_label = f"{used / 1000:.1f}k"
    if not window:
        return f"Context {used_label}", used_label
    # Some providers give a binary rather than a decimal million-token limit.
    if window >= 1_000_000:
        unit = 1_048_576 if window % 1_048_576 == 0 else 1_000_000
        limit = f"{window / unit:g}M"
    else:
        limit = f"{window / 1000:g}k"
    counts = f"{used_label} / {limit}"
    return f"Context {used / window:.1%}  {counts}", counts, f"{used_label}/{limit}"


def _composer_status(width: int, *, hints: tuple[str, ...] | None = None) -> FormattedText:
    """Keep each shortcut with its label, even when the terminal narrows."""
    if status_context is None:
        return FormattedText()
    status = status_context.status()
    pad = "  " if width >= 40 else ""
    available = width - 2 * len(pad)
    permission = _clip_terminal_width(permission_label(status.permission_mode, localized=False), available)
    permission_style = "class:bottom-toolbar.warning" if status.permission_mode == "full-access" else ""
    mode = terminal_text(status_context.mode.title(), multiline=False)
    active = status_context.project.active_count if status_context.project else 0
    count = f"({active})" if active else ""
    # Retain the task count even when the work mode label will not fit.
    mode = next((
        label + "  " for label in ((mode + " " + count).rstrip(), count)
        if label and _terminal_width(label + "  " + permission) <= available
    ), "")

    room = available - _terminal_width(mode + permission)
    permission_key = ""
    if status_context.model is None:
        right = next((hint for hint in ("/login to start", "/login")
                      if _terminal_width(hint) + 2 <= room), "")
    else:
        identity = terminal_text(_runtime_identity(status.provider, status.model), multiline=False)
        if hints is None:
            # Leave space for a short model ID or at least 20 columns of a long one.
            key = " (Shift+Tab)"
            if room - _terminal_width(key) > min(_terminal_width(identity), 20):
                permission_key = key
                room -= _terminal_width(key)
                hints = ("Steps (Ctrl+O)  Cancel (Esc)", "Steps (Ctrl+O)", "Cancel (Esc)")
            else:
                hints = ("Permissions (Shift+Tab)  Steps (Ctrl+O)", "Permissions (Shift+Tab)",
                         "Steps (Ctrl+O)", "Cancel (Esc)")
        if _terminal_width(identity) >= room:
            identity = identity.partition("/")[2] or identity
        # One separating space is enough when it keeps the full model ID visible.
        if _terminal_width(identity) < room:
            right = identity
        else:
            right = _clip_terminal_width(identity, room - 2) if room >= 6 else ""
    footer = FormattedText([
        ("class:bottom-toolbar.primary", pad + mode),
        (permission_style, permission),
        ("class:bottom-toolbar", permission_key),
        ("class:bottom-toolbar.primary", " " * (room - _terminal_width(right)) + right + pad),
    ])
    if hints is None or status_context.model is None:
        return footer

    labels = _context_labels(status.estimated_input_tokens, status.context_window)
    # Shorten the hints before dropping either count on narrow terminals.
    keys, usage = next((
        (keys, label) for keys in (*hints, "") for label in labels
        if _terminal_width(keys + label) + (1 if keys else 0) <= available
    ), ("", _clip_terminal_width(labels[-1], available)))
    gap = " " * (available - _terminal_width(keys + usage))
    footer.append(("class:bottom-toolbar", "\n" + pad + keys + gap + usage + pad))
    return footer


def _runtime_identity(provider: str, model: str) -> str:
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


class DraggableScrollbarMargin(ScrollbarMargin):
    """A high-contrast transcript scrollbar that supports clicking and dragging."""

    def __init__(self, window: Window) -> None:
        super().__init__(display_arrows=True)
        self.window = window
        self._dragging = False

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
        line_heights = [info.get_height_for_line(line) for line in range(info.content_height)]
        total_height = max(1, sum(line_heights))
        visible_height = min(info.window_height, total_height)
        preceding_height = sum(line_heights[:self.window.vertical_scroll])
        scroll_offset = min(total_height - visible_height, preceding_height + self.window.vertical_scroll_2)
        return total_height, visible_height, scroll_offset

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
        if info is None:
            return NotImplemented
        total_height, visible_height, _scroll_offset = self._rendered_metrics(info)
        maximum = max(0, total_height - visible_height)
        track_height = max(1, info.window_height - 2)
        track_row = min(track_height - 1, max(0, event.position.y - 1))
        target_offset = round(maximum * track_row / max(1, track_height - 1))
        remaining = target_offset
        for line in range(info.content_height):
            line_height = info.get_height_for_line(line)
            if remaining < line_height:
                self.window.vertical_scroll = line
                self.window.vertical_scroll_2 = remaining
                break
            remaining -= line_height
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
        if state is None:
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


class TranscriptControl(FormattedTextControl):
    """Pass the actual content width (excluding margins) into card layout."""

    def __init__(self, render, **kwargs) -> None:
        self.width = 60
        super().__init__(lambda: render(self.width), **kwargs)

    def create_content(self, width: int, height: int | None) -> UIContent:
        if self.width != width:
            self._fragment_cache.clear()
        self.width = width
        return super().create_content(width, height)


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


class TerminalInterface:
    """A full-screen terminal with a scrollable transcript and pinned composer."""

    def __init__(self, submit: Callable[[str], None], completer=None, cycle_permission: Callable[[], None] | None = None, cancel_run: Callable[[], None] | None = None) -> None:
        self._submit = submit
        self._cycle_permission = cycle_permission
        self._cancel_run = cancel_run
        self._input_request: Queue[str | None | PromptBack] | Future | None = None
        self._input_draft = Document()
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
        self.output = TranscriptWindow(
            TranscriptControl(self._main_panel, get_cursor_position=self._latest_output_cursor, focusable=True),
            wrap_lines=True,
            always_hide_cursor=True,
        )
        completion_enabled = Condition(lambda: (
            not self._quiet_input and self._selection is None
            and self._input_request is None and self._waiting is None
            and self._recording_stop is None
        ))
        self.composer = TextArea(
            multiline=False,
            completer=ConditionalCompleter(completer, completion_enabled) if completer is not None else None,
            complete_while_typing=completion_enabled,
            history=InMemoryHistory(),
            prompt=FormattedText([("class:prompt", "❯ ")]),
            style="class:composer",
        )
        self._placeholder_processor = ConditionalProcessor(
            AfterInput(lambda: tr("ask or /command", "提问或输入 /命令"), style="class:prompt-label"),
            Condition(lambda: self._startup_hint_visible and not self.composer.text),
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
            event.current_buffer.insert_text(event.data.replace("\r\n", "\n").replace("\r", "\n"))

        def selection_options() -> list[tuple[str, str]]:
            return self._selection.matching_options(self.composer.text) if self._selection else []

        def move_completion(buffer, direction: int) -> None:
            state = buffer.complete_state
            index = state.complete_index or 0
            buffer.go_to_completion((index + direction) % len(state.completions))

        def accept_completion(buffer) -> None:
            if buffer.complete_state.current_completion is None:
                buffer.go_to_completion(0)
            buffer.complete_state = None

        def finish_selection(value: str | None | PromptBack) -> None:
            selection = self._selection
            if selection is None:
                return
            self._selection = None
            self._new_draft()
            self.output.vertical_scroll = selection.scroll_position
            self.composer.buffer.reset(document=selection.draft)
            self._configure_composer()
            self.app.layout.focus(self.composer)
            selection.reply.put(value)
            self.app.invalidate()

        for number in ("1", "2", "3", "4"):
            @bindings.add(number, filter=Condition(lambda: self._selection is not None and self._selection.inline))
            def select_number(event) -> None:
                if self._selection is not None:
                    index = int(event.data) - 1
                    if index < len(self._selection.options):
                        self._selection.selected = index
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
            if isinstance(request, Future):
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

        @bindings.add("enter")
        def submit_prompt(event) -> None:
            if self._recording_stop is not None:
                self._recording_stop.set()
                return
            if self._selection is not None:
                options = selection_options()
                if options:
                    finish_selection(options[min(self._selection.selected, len(options) - 1)][0])
                return
            state = self.composer.buffer.complete_state
            if completion_enabled() and state is not None:
                # A fully typed command can also be the prefix of another one.
                if state.current_completion is not None or self.composer.text != state.completions[0].text:
                    accept_completion(self.composer.buffer)
                    return
            value = self.composer.text.strip()
            if not value:
                return
            self._new_draft()
            self.composer.buffer.reset()
            if self._input_request is not None:
                finish_input(value)
                return
            self.composer.buffer.history.append_string(value)
            # A fast Up key can arrive before the next repaint loads history.
            self.composer.buffer.load_history_if_not_yet_loaded()
            self._submit(value)

        @bindings.add("c-q", filter=Condition(self._can_restore_prompt))
        def restore_queue(event) -> None:
            if restore_queued_prompts is None:
                return
            # Only take queued inputs when the ordinary draft can receive them.
            restored = restore_queued_prompts()
            if restored:
                self.restore_prompt("\n\n".join(restored))

        @bindings.add("c-c")
        def exit_terminal(event) -> None:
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
            if not self._quiet_input:
                event.current_buffer.history_backward()

        @bindings.add("down")
        def select_next(event) -> None:
            if self._selection is None:
                if completion_enabled() and event.current_buffer.complete_state is not None:
                    move_completion(event.current_buffer, 1)
                    return
                if not self._quiet_input:
                    event.current_buffer.history_forward()
                return
            options = selection_options()
            if options:
                self._selection.selected = (self._selection.selected + 1) % len(options)
            self.app.invalidate()

        @bindings.add("tab")
        def complete_or_select_next(event) -> None:
            if self._selection is None:
                if completion_enabled():
                    if event.current_buffer.complete_state is not None:
                        accept_completion(event.current_buffer)
                    else:
                        event.current_buffer.start_completion(select_first=True)
                return
            options = selection_options()
            if options:
                self._selection.selected = (self._selection.selected + 1) % len(options)
            self.app.invalidate()

        @bindings.add("s-tab")
        def select_previous(event) -> None:
            if self._selection is not None:
                options = selection_options()
                if options:
                    self._selection.selected = (self._selection.selected - 1) % len(options)
                self.app.invalidate()
                return
            if completion_enabled() and event.current_buffer.complete_state is not None:
                move_completion(event.current_buffer, -1)
                return
            if self._cycle_permission is not None:
                self._cycle_permission()
                self.app.invalidate()

        @bindings.add("escape")
        def cancel_selection(event) -> None:
            if completion_enabled() and event.current_buffer.complete_state is not None:
                event.current_buffer.cancel_completion()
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
        def scroll_output_up(event) -> None:
            self.output.vertical_scroll = max(0, self.output.vertical_scroll - 10)
            self.app.invalidate()

        @bindings.add("pagedown")
        def scroll_output_down(event) -> None:
            self.output.vertical_scroll += 10
            self.app.invalidate()

        def edge(left: str, right: str) -> VSplit:
            return VSplit([
                Window(width=1, char=left),
                Window(char="─"),
                Window(width=1, char=right),
            ], height=1, style="class:border")

        composer = HSplit([
            edge("╭", "╮"),
            VSplit([
                Window(width=1, char="│", style="class:border"),
                self.composer,
                Window(width=1, char="│", style="class:border"),
            ], height=1, padding=1),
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
                    self.output,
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

    def _new_draft(self) -> None:
        if self._recording_stop is not None:
            self._recording_stop.set()
        self._draft_identity = object()
        self._draft_revision = 0

    def invalidate_draft(self) -> None:
        self._ui.call(self._new_draft)

    def _can_restore_prompt(self) -> bool:
        return (
            not self._closed and self._selection is None and self._input_request is None
            and not self._quiet_input and self._waiting is None and self._recording_stop is None
        )

    def restore_prompt(self, text: str) -> bool:
        """Return an unsent query without overwriting newer input or a dialog."""
        if self._closed:
            return False

        def restore():
            if not self._can_restore_prompt():
                return False
            current = self.composer.text
            self._new_draft()
            self.composer.text = text + ("\n\n" + current if current else "")
            self.composer.buffer.cursor_position = len(self.composer.text)
            self.app.invalidate()
            return True

        try:
            return self._ui.call(restore)
        except CapabilityUnavailable:
            return False

    def _check_draft(self, target: _DraftTarget) -> None:
        if (
            self._closed or self._input_request is not None or self._selection is not None
            or self._waiting is not None or self._quiet_input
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

    def add_message(self, kind: str, name: str, content: str, *, tokens: int | None = None) -> MessageCard:
        return self.transcript.add_message(kind, name, content, tokens=tokens)

    def start_stream(self, name: str) -> CardStream:
        return self.transcript.start_stream(name)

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
        if (self._selection is not None and not self._selection.inline) or self._waiting is not None:
            return
        self._follow_latest = True
        self.output.vertical_scroll = LATEST_SCROLL

    def _latest_output_cursor(self) -> Point:
        """Anchor the transcript viewport to its final rendered line."""
        if self._selection is not None and not self._selection.inline:
            return Point(x=0, y=self._output_cursor_line)
        if self._follow_latest:
            self._follow_latest = False
            return Point(x=0, y=self._output_cursor_line)
        return Point(x=0, y=min(self._output_cursor_line, self.output.vertical_scroll))

    def _toggle_activity(self, row: int) -> None:
        activity = self._activity_rows.get(row)
        if activity is None:
            return
        activity.expanded = not activity.expanded
        info = self.output.render_info
        if info and (row not in info.displayed_lines or row >= info.last_visible_line() - 1):
            self.output.vertical_scroll = max(0, row - 1)
        self.app.invalidate()

    def _activity_handler(self, row: int, activity: TurnActivity):
        self._activity_rows[row] = activity
        return self._activity_click

    def _activity_click(self, event: MouseEvent):
        if event.button == MouseButton.LEFT and event.event_type == MouseEventType.MOUSE_UP:
            self._toggle_activity(event.position.y)
            return None
        return NotImplemented

    def _main_panel(self, width: int = 60) -> FormattedText:
        selected_cursor_line: int | None = None
        self._activity_rows.clear()
        if self._waiting is not None:
            rows = FormattedText([("class:heading", self._waiting + "\n")])
        elif self._selection is None or self._selection.inline:
            try:
                rows = self.transcript.formatted(
                    width, activity_handler=None if self._inline_selection() else self._activity_handler,
                )
            except Exception:
                rows = _diagnostic_card(width)
        else:
            options = self._selection.matching_options(self.composer.text)
            title = terminal_text(self._selection.title, multiline=False)
            rows = FormattedText([("class:heading", _clip_terminal_width(title, width) + "\n\n")])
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

        self._output_cursor_line = max(
            0,
            selected_cursor_line if selected_cursor_line is not None else sum(text.count("\n") for _style, text, *_ in rows),
        )
        return rows

    def _inline_selection(self) -> bool:
        return self._selection is not None and self._selection.inline

    def _inline_choices(self, width: int = 60) -> FormattedText:
        if not self._inline_selection() or self._selection is None:
            return FormattedText()
        return FormattedText([("class:prompt" if i == self._selection.selected else "class:composer",
                 _clip_terminal_width(f"{'❯' if i == self._selection.selected else ' '} {i + 1}. {terminal_text(label, multiline=False)}", width) + "\n")
                for i, (_value, label) in enumerate(self._selection.options)])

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
            if self.composer.buffer.complete_state is not None:
                return _composer_status(width, hints=("Move (↑/↓)  Complete (Tab)  Cancel (Esc)", "Complete (Tab)"))
            return _composer_status(width)
        except Exception:
            return _toolbar_hint(width, "Runtime status unavailable")

    def request_select(
        self,
        message: str,
        options: tuple[tuple[str, str], ...],
        *,
        initial_value: str | None = None,
        group_by_prefix: bool = True,
        inline_kind: str | None = None,
    ) -> str:
        """Present a temporary selection page and restore the transcript on exit."""
        if not options:
            raise ValueError("selection requires at least one option")
        reply: Queue[str | None | PromptBack] = Queue(maxsize=1)
        selected = next((index for index, (value, _label) in enumerate(options) if value == initial_value), 0)
        def begin():
            draft = self.composer.buffer.document
            self._new_draft()
            self.composer.buffer.reset()
            self._selection = SelectionSurface(
                message, options, reply, self.output.vertical_scroll,
                selected=selected, group_by_prefix=group_by_prefix, inline=inline_kind is not None,
                draft=draft,
            )
            if inline_kind is not None:
                self.add_message(inline_kind, "Penhin", message)
                self.app.layout.focus(self.output)
            self._configure_composer(lambda: tr("Filter: ", "筛选: "), placeholder=False)
            self.app.invalidate()

        try:
            self._ui.call(begin)
        except CapabilityUnavailable:
            raise KeyboardInterrupt from None
        value = reply.get()
        if isinstance(value, PromptBack):
            raise value
        if value is None:
            raise KeyboardInterrupt
        return value

    def show_waiting(self, message: str) -> None:
        """Keep browser-auth progress out of the transcript."""
        def begin():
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

    def _begin_input(self, request, message: str, secret: bool) -> None:
        if self._input_request is not None:
            raise RuntimeError("Another input request is already active")
        self._input_draft = self.composer.buffer.document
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


def finish_tool_call(card: MessageCard | None, *, ok: bool) -> None:
    if card is not None and card._owner is not None:
        try:
            card._owner.finish_tool_call(card, ok=ok)
        except Exception:
            # A late background completion can race terminal teardown.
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
            bottom_toolbar=lambda: _composer_status(get_app().output.get_size().columns, hints=("Back (Esc)",)),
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


def _prompt_planning_input() -> str:
    session = get_prompt_session()
    toolbar, reserve = session.bottom_toolbar, session.reserve_space_for_menu
    try:
        return session.prompt("❯ ", is_password=False, bottom_toolbar="", reserve_space_for_menu=0).strip()
    finally:
        session.bottom_toolbar, session.reserve_space_for_menu = toolbar, reserve



def prompt_plan_choice(
    message: str, options: tuple[tuple[str, str], ...], *, initial_value: str | None = None,
) -> str:
    """Keep planning prose in the transcript and show a quiet numbered menu."""
    if active_terminal is not None:
        return active_terminal.request_select(
            message, options, group_by_prefix=False, inline_kind="planning", initial_value=initial_value,
        )
    console.print(Markdown(message))
    for index, (_value, label) in enumerate(options, 1):
        console.print(Text(f"  {index}. {label}"))
    while True:
        answer = _prompt_planning_input()
        if answer.isdigit() and 1 <= int(answer) <= len(options):
            return options[int(answer) - 1][0]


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


def print_user_message(message: str) -> None:
    if _add_terminal("user", tr("You", "你"), message):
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


def restore_prompt(text: str) -> bool:
    return active_terminal.restore_prompt(text) if active_terminal is not None else False


def print_info(message: str, *, kind: str = "system") -> None:
    from penhin.auth.secrets import redact_text
    text = redact_text(message)
    if not text.strip():
        return
    if _add_terminal(kind, tr("System", "系统"), text):
        return
    console.print(Text(text, style="cyan"))


def print_info_lines(lines: list[str]) -> None:
    """Keep a command's whole response in one scrollable transcript card."""
    if active_terminal is not None:
        print_info("\n".join(lines))
    else:
        for line in lines:
            print_info(line)


def print_list(rows: list[str]) -> None:
    """Keep each list entry on one line, fitting the current display width."""
    from penhin.auth.secrets import redact_text
    text = "\n".join(terminal_text(redact_text(row), multiline=False) for row in rows)
    if not text:
        return
    if _add_terminal("list", "", text):
        return
    console.print(Text(text, style="cyan"), no_wrap=True, overflow="ellipsis")


def print_error(message: str) -> None:
    from penhin.auth.secrets import redact_text
    text = redact_text(message)
    if _add_terminal("error", tr("Error", "错误"), text):
        return
    console.print(Text(text, style="red"))


def print_warning(message: str) -> None:
    from penhin.auth.secrets import redact_text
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
