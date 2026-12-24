from penhin_code.cli.tool_preview import MAX_TOOL_CARD_CHARS
import pytest
from collections import deque
from types import SimpleNamespace

from prompt_toolkit.formatted_text import to_plain_text
from prompt_toolkit.keys import Keys
from prompt_toolkit.mouse_events import MouseButton, MouseEvent, MouseEventType
from prompt_toolkit.data_structures import Point

from penhin_code.cli import ui


@pytest.mark.parametrize("closing", [True, False])
def test_auth_surface_cleanup_handles_concurrent_close_without_hiding_other_failures(monkeypatch, closing):
    terminal = ui.TerminalInterface(lambda _: pytest.fail("cleanup must not submit"))
    dispatch = terminal._ui.call

    def interrupt_dispatch(action):
        if closing:
            terminal.close()
            return dispatch(action)
        raise ui.CapabilityUnavailable("UI dispatcher unavailable")

    terminal.show_waiting("Waiting for authorization")
    monkeypatch.setattr(terminal._ui, "call", interrupt_dispatch)
    try:
        if closing:
            terminal.clear_temporary_surface()
            assert terminal._closed and terminal._waiting_interrupted.is_set()
            terminal.clear_temporary_surface()
        else:
            with pytest.raises(ui.CapabilityUnavailable, match="dispatcher unavailable"):
                terminal.clear_temporary_surface()
    finally:
        terminal.close()


@pytest.mark.parametrize("window,limit", [(200_000, "200k"), (1_048_576, "1M"), (1_000_000, "1M")])
def test_footer_reports_live_context_and_shortcuts_from_the_first_frame(monkeypatch, window, limit) -> None:
    from tests.helpers import display_session

    session = display_session(window=window)
    monkeypatch.setattr(ui, "status_context", session)
    try:
        for used, count in ((0, "0.0k"), (1_600, "1.6k"), (15_420, "15.4k")):
            session.context_usage["estimated_input_tokens"] = used
            primary, secondary = to_plain_text(ui._composer_status(80)).splitlines()
            assert ui._terminal_width(primary) == ui._terminal_width(secondary) == 80
            assert "Mode: Solo (Ctrl+T)" in primary
            assert primary.rstrip().endswith("deepseek/v4-flash")
            assert secondary.startswith("  Permissions: Approval (Shift+Tab)")
            assert secondary.rstrip().endswith(f"{count}/{limit} ({used / window:.1%})")
    finally:
        session.close()
        session.model.close()


def test_status_line_allows_starting_before_runtime_authentication(monkeypatch) -> None:
    from penhin import Session as CoreSession
    from penhin_code.agent.session import Session

    session = Session(CoreSession())
    monkeypatch.setattr(ui, "status_context", session)
    monkeypatch.setattr(ui, "get_language", lambda: "zh")
    monkeypatch.setattr("penhin_code.models.configured_provider", lambda: "")
    monkeypatch.delenv("MODEL_ID", raising=False)
    try:
        assert session.model is None
        assert session.status().context_window is None
        footer = to_plain_text(ui._composer_status(80))
        assert "/login" in footer and "unknown" not in footer and "128k" not in footer
        for width in range(15, 40):
            small = to_plain_text(ui._composer_status(width))
            assert all(ui._terminal_width(line) == width for line in small.splitlines())
            assert "…" not in small
            if width >= 21:
                assert "/login" in small
    finally:
        session.close()


def test_welcome_gives_the_workspace_priority_over_the_mark(monkeypatch) -> None:
    terminal = ui.TerminalInterface(lambda _: None)
    monkeypatch.setattr(ui, "active_terminal", terminal)
    workspace = "/home/projects/中文工作区/penhin-code"
    ui.print_welcome(version="1.0", api="DeepSeek", model="v4-flash", workspace=workspace)

    wide = to_plain_text(terminal.transcript.formatted(80))
    narrow = to_plain_text(terminal.transcript.formatted(40))
    assert ui.PENHIN_MARK[0] in wide and ui.PENHIN_MARK[0] not in narrow
    for text in (wide, narrow):
        title, model, path = text.strip().splitlines()
        assert "Penhin Code v1.0" in title
        assert "DeepSeek" in model and "v4-flash" in model
        assert path.endswith(workspace)


def test_welcome_keeps_three_rows_with_a_long_model_and_workspace(monkeypatch):
    from pathlib import Path

    terminal = ui.TerminalInterface(lambda _: None)
    monkeypatch.setattr(ui, "active_terminal", terminal)
    workspace = Path.home() / ("很长的父目录" * 9) / "penhin-code"
    ui.print_welcome(version="1.0", api="DeepSeek", model="中文模型" * 14, workspace=str(workspace))
    for width in (16, 24, 40):
        lines = to_plain_text(terminal.transcript.formatted(width)).strip().splitlines()
        assert len(lines) == 3 and lines[-1].endswith("penhin-code")
        assert lines[1].startswith("DeepSeek") and lines[1].endswith("…")
        assert all(ui._terminal_width(line) <= width for line in lines)
    assert str(workspace) in to_plain_text(terminal.transcript.formatted(220))


def test_help_and_status_each_render_as_one_card(monkeypatch) -> None:
    from penhin_code.cli import providers
    from penhin_code.cli.commands import CommandRouter

    terminal = ui.TerminalInterface(lambda _: None)
    monkeypatch.setattr(ui, "active_terminal", terminal)
    monkeypatch.setattr(providers, "build_status_lines", lambda _: ["Session", "", "Context"])
    router = CommandRouter()
    router.dispatch("/help")
    router.dispatch("/status")

    help_card, status_card = terminal.cards
    assert [line.split()[0] for line in help_card.content.splitlines()] == list(router.command_names)
    assert status_card.content == "Session\n\nContext"


def test_full_screen_transcript_keeps_structured_message_cards() -> None:
    terminal = ui.Transcript()

    terminal.add_message("user", "You", "Explain the change")
    stream = terminal.start_stream("DeepSeek")
    stream.write("I found the cause")
    stream.write(" in the terminal renderer.")
    stream.finish(tokens=42)
    terminal.add_message("system", "System", "Target changed")

    assert [(card.kind, card.name, card.content) for card in terminal.cards] == [
        ("user", "You", "Explain the change"),
        ("agent", "DeepSeek", "I found the cause in the terminal renderer."),
        ("system", "System", "Target changed"),
    ]
    assert terminal.cards[1].tokens == 42


def test_assistant_titles_share_the_theme_accent() -> None:
    transcript = ui.Transcript()
    for name in ("ChatGPT", "Claude Code", "Custom Agent"):
        transcript.add_message("agent", name, "done")
    assert [text.strip() for style, text in transcript.formatted() if style == "class:prompt"] == [
        "ChatGPT", "Claude Code", "Custom Agent",
    ]


def test_tool_call_card_uses_compact_tool_language() -> None:
    transcript = ui.Transcript()

    card = transcript.add_tool_call("read", {"path": "penhin/cli/ui.py"})
    transcript.finish_tool_call(card, ok=True)

    rendered = "".join(text for _style, text in transcript.formatted())
    assert rendered.splitlines() == ["  ✓ Read  penhin/cli/ui.py"]


def test_tool_call_card_redacts_sensitive_input_and_bounds_oversized_values() -> None:
    transcript = ui.Transcript()

    card = transcript.add_tool_call("bash", {"api_key": "do-not-show", "command": "x" * 2_000})

    assert "do-not-show" not in card.content
    assert "<redacted>" in card.content
    assert len(card.content) <= MAX_TOOL_CARD_CHARS
    assert card.content.endswith("…")


def test_tool_call_card_degrades_for_unrenderable_input() -> None:
    class BrokenString:
        def __str__(self):
            raise RuntimeError("no representation")

    card = ui.Transcript().add_tool_call("read", {"path": BrokenString()})

    assert card.content == "(input unavailable)"


def test_command_surface_filters_choices_without_mutating_transcript() -> None:
    surface = ui.SelectionSurface(
        "Choose a model",
        (("openai/gpt-5.6", "OpenAI - GPT-5.6"), ("deepseek/deepseek-v4", "DeepSeek - V4")),
        ui.Queue(maxsize=1),
        scroll_position=7,
    )

    assert surface.matching_options("deep") == [("deepseek/deepseek-v4", "DeepSeek - V4")]
    assert surface.scroll_position == 7


def test_user_band_and_reply_divider_keep_the_same_number_of_lines() -> None:
    transcript = ui.Transcript()
    transcript.add_message("user", "You", "你好\n测试")
    transcript.add_message("agent", "ChatGPT", "你好！有什么我可以帮你的吗？", tokens=2371)

    rendered = transcript.render()
    first, second, blank, header, answer, spacer = rendered.splitlines()
    assert first.rstrip() == "  You  你好"
    assert second.rstrip() == "       测试"
    assert ui._terminal_width(first) == ui._terminal_width(second) == 60
    assert header.startswith("  ChatGPT ─") and not blank and not spacer
    assert answer == "  你好！有什么我可以帮你的吗？"
    assert not any(char in rendered for char in "╭╮│╰╯")


def test_card_renderer_embeds_title_and_orders_token_before_time() -> None:
    transcript = ui.Transcript()
    card = transcript.add_message("agent", "ChatGPT", "Done", tokens=2371)
    card.created_at = "12:34"

    rendered = "".join(text for _style, text in transcript.formatted())
    header = rendered.splitlines()[0]

    assert header.startswith("  ChatGPT")
    assert header.index("2371 tok") < header.index("12:34")


def test_card_renderer_wraps_long_reply_without_dropping_text() -> None:
    transcript = ui.Transcript()
    reply = "x" * 130
    transcript.add_message("agent", "ChatGPT", reply)

    fragments = transcript.formatted()
    body_lines = [text.rstrip() for style, text in fragments if style == "class:card-content"]

    assert len(body_lines) == 3
    assert "".join(body_lines) == reply


@pytest.mark.parametrize("theme", ui.THEMES)
def test_theme_keeps_terminal_background_and_distinguishes_errors(theme) -> None:
    from prompt_toolkit.styles import merge_styles
    from prompt_toolkit.styles.defaults import default_ui_style

    style = merge_styles([default_ui_style(), ui.THEMES[theme][1]])
    attrs = style.get_attrs_for_style_str
    for role in ("composer", "card-content", "completion-menu"):
        assert attrs("class:" + role).bgcolor in ("", "default")
    assert not attrs("class:bottom-toolbar").reverse
    assert attrs("class:bottom-toolbar").bgcolor == "adc6df"
    assert attrs("class:bottom-toolbar").color == "223d58"
    assert attrs("class:bottom-toolbar.warning").color == "842c11"
    assert attrs("class:user-message.label").bold
    assert attrs("class:prompt").color == attrs("class:completion-menu.completion.current").color
    assert len({attrs("class:" + role).color for role in ("success", "warning", "error")}) == 3


def test_empty_info_does_not_create_a_system_card(monkeypatch) -> None:
    terminal = ui.TerminalInterface(lambda _message: None)
    monkeypatch.setattr(ui, "active_terminal", terminal)

    ui.print_info("")

    assert terminal.cards == []


def test_error_and_warning_use_distinct_diagnostic_cards(monkeypatch) -> None:
    terminal = ui.TerminalInterface(lambda _message: None)
    monkeypatch.setattr(ui, "active_terminal", terminal)

    ui.print_error("request failed")
    ui.print_warning("using cached result")

    assert [(card.kind, card.name) for card in terminal.cards] == [("error", "Error"), ("warning", "Warning")]
    headers = [(style, text) for style, text in terminal.transcript.formatted() if text == " ┃ "]
    assert [style for style, _ in headers] == ["class:error", "class:warning"]


def test_terminal_structured_output_uses_indented_labels_without_json_braces(monkeypatch) -> None:
    terminal = ui.TerminalInterface(lambda _message: None)
    monkeypatch.setattr(ui, "active_terminal", terminal)

    ui.print_json({"main": {"enabled": True, "retry_after": 12}})

    assert terminal.cards[-1].content == "main\n  enabled: true\n  retry_after: 12"


def test_terminal_follows_the_latest_transcript_content() -> None:
    terminal = ui.TerminalInterface(lambda _message: None)
    terminal.output.vertical_scroll = 0

    terminal.add_message("agent", "ChatGPT", "new reply")

    assert terminal.output.vertical_scroll == ui.LATEST_SCROLL


def test_terminal_scrolls_to_the_latest_rendered_line() -> None:
    terminal = ui.TerminalInterface(lambda _message: None)
    terminal.add_message("agent", "ChatGPT", "\n".join(f"line {index}" for index in range(30)))

    content = terminal.output.content.create_content(width=60, height=100)
    terminal.output._scroll(content, width=60, height=10)

    assert content.cursor_position.y == content.line_count - 1
    assert terminal.output.vertical_scroll > 0


def test_terminal_keeps_following_the_bottom_when_a_resize_redraw_has_no_new_message() -> None:
    terminal = ui.TerminalInterface(lambda _message: None)
    terminal.add_message("agent", "Penhin", "status\n" * 30)
    window = terminal.output
    window._scroll(window.content.create_content(60, 10), width=60, height=10)
    window.render_info = SimpleNamespace(vertical_scroll=window.vertical_scroll, bottom_visible=True)
    resized = window.content.create_content(width=40, height=6)
    window._scroll(resized, width=40, height=6)
    assert window.vertical_scroll + 6 >= resized.line_count


def test_terminal_keeps_a_manual_transcript_scroll_position() -> None:
    terminal = ui.TerminalInterface(lambda _message: None)
    terminal.add_message("agent", "ChatGPT", "\n".join(f"line {index}" for index in range(30)))
    initial = terminal.output.content.create_content(width=60, height=100)
    terminal.output._scroll(initial, width=60, height=10)

    previous = terminal.output.vertical_scroll
    terminal.output.vertical_scroll -= 10
    after_manual_scroll = terminal.output.content.create_content(width=60, height=100)
    terminal.output._scroll(after_manual_scroll, width=60, height=10)

    assert terminal.output.vertical_scroll == previous - 10


def test_stream_follows_only_while_reading_the_bottom() -> None:
    terminal = ui.TerminalInterface(lambda _message: None)
    stream = terminal.start_stream("Penhin")
    stream.write("line\n" * 40)
    window = terminal.output
    window._scroll(window.content.create_content(60, 10), width=60, height=10)
    bottom = window.vertical_scroll
    window.render_info = SimpleNamespace(vertical_scroll=bottom, bottom_visible=True)

    window.vertical_scroll = 4  # A drag just before the next frame.
    stream.write("more")
    assert window.vertical_scroll == 4
    window.render_info = SimpleNamespace(vertical_scroll=4, bottom_visible=False)
    stream.write(" text")
    assert window.vertical_scroll == 4

    window.vertical_scroll = bottom
    window.render_info = SimpleNamespace(vertical_scroll=bottom, bottom_visible=True)
    stream.write(" end")
    assert window.vertical_scroll == ui.LATEST_SCROLL
    window.render_info = SimpleNamespace(vertical_scroll=4, bottom_visible=False)
    window.vertical_scroll = 4
    terminal.add_message("user", "You", "next turn")
    assert window.vertical_scroll == ui.LATEST_SCROLL


def test_transcript_scrollbar_click_moves_the_viewport() -> None:
    terminal = ui.TerminalInterface(lambda _message: None)
    terminal.output.render_info = SimpleNamespace(content_height=34, window_height=10, get_height_for_line=lambda _line: 1)
    scrollbar = terminal.output.right_margins[0]

    scrollbar._mouse_handler(MouseEvent(Point(x=0, y=8), MouseEventType.MOUSE_DOWN, MouseButton.LEFT, frozenset()))

    assert terminal.output.vertical_scroll > 0


def test_drag_reuses_wrapped_line_offsets_and_recomputes_on_resize():
    terminal = ui.TerminalInterface(lambda _: None)
    window = terminal.output
    seen = []
    heights = [1, 3, 2, 2, 1, 3, 4]

    def measure(line):
        seen.append(line)
        return heights[line]

    info = SimpleNamespace(content_height=len(heights), window_height=6, window_width=50,
                           get_height_for_line=measure)
    window.render_info = info
    window.scrollbar.create_margin(info, width=1, height=6)
    for event, y in [(MouseEventType.MOUSE_DOWN, 1), (MouseEventType.MOUSE_MOVE, 2)]:
        window.scrollbar._mouse_handler(MouseEvent(Point(0, y), event, MouseButton.LEFT, frozenset()))
    assert (window.vertical_scroll, window.vertical_scroll_2) == (1, 2)
    assert len(seen) == len(heights)
    info.window_width = 100
    heights[:] = [1] * len(heights)
    window.scrollbar.create_margin(info, width=1, height=6)
    assert len(seen) == 2 * len(heights)


def test_scrolling_keeps_history_layout_and_streaming_only_formats_changed_replies(monkeypatch):
    terminal = ui.TerminalInterface(lambda _: None)
    calls = []
    render = ui.reply.render

    def counted(content, *args):
        calls.append(content)
        return render(content, *args)

    monkeypatch.setattr(ui.reply, "render", counted)
    control = terminal.output.content
    for i in range(75):
        terminal.add_message("agent", "Penhin", f"**第 {i} 条**")
    first = control.create_content(60, 12)
    assert len(calls) == 75
    for line in (40, 15, 3):
        terminal.output.vertical_scroll = line
        view = control.create_content(60, 12)
        assert view.cursor_position.y == line
        assert view.get_line(line) == first.get_line(line)
    assert len(calls) == 75
    stream = terminal.start_stream("Penhin")
    stream.write("new")
    control.create_content(60, 12)
    stream.write(" reply")
    control.create_content(60, 12)
    assert calls[75:] == ["new", "new reply"]
    control.create_content(35, 12)
    assert len(calls) == 77 + 76


def test_stream_reuses_measured_history_and_reflows_after_an_interleaved_message(monkeypatch):
    terminal = ui.TerminalInterface(lambda _: None)
    window = terminal.output
    terminal.add_message("user", "You", "一段历史消息\n" * 50)
    tool = terminal.add_tool_call("bash", {"command": "pwd"})
    terminal.finish_tool_call(tool, ok=True)
    stream = terminal.start_stream("Penhin")
    measured = []

    def draw(width):
        measured.clear()
        content = window.content.create_content(width, 12)
        info = SimpleNamespace(
            ui_content=content, content_height=content.line_count, window_width=width,
            window_height=12, get_height_for_line=lambda i: measured.append(i) or 1,
        )
        window.scrollbar.create_margin(info, width=1, height=12)
        actual = "\n".join(to_plain_text(content.get_line(i)) for i in range(content.line_count))
        assert actual == to_plain_text(terminal.transcript.formatted(width))
        assert window.scrollbar._offsets[-1] == content.line_count
        return actual

    stream.write("**一段")
    draw(60)
    assert measured[0] == 0
    stream.write("新回复**\n第二行")
    draw(60)
    assert measured[0] > 50
    draw(34)
    assert measured[0] == 0
    monkeypatch.setattr(ui, "get_language", lambda: "zh")
    draw(34)
    assert measured[0] == 0
    terminal.add_message("system", "System", "插入消息")
    stream.write("末尾")
    stream.finish(tokens=12)
    text = draw(34)
    assert text.index("末尾") < text.index("插入消息")
    assert "12 tok" in text


def test_running_command_refreshes_elapsed_time_and_output_without_rerendering_history(monkeypatch):
    now = 10.0
    monkeypatch.setattr(ui, "monotonic", lambda: now)
    terminal = ui.TerminalInterface(lambda _: None)
    terminal.add_message("user", "You", "run tests")
    tool = terminal.add_tool_call("bash", {"command": "python -m pytest"})
    control = terminal.output.content
    panels = []
    render = control.render

    def counted(*args, **kwargs):
        panels.append(1)
        return render(*args, **kwargs)

    def draw():
        view = control.create_content(90, 12)
        return "\n".join(to_plain_text(view.get_line(i)) for i in range(view.line_count))

    monkeypatch.setattr(control, "render", counted)
    assert "0.0s" in draw()
    now += 1.5
    assert "1.5s" in draw()
    terminal.transcript.append_tool_output(tool, "test output")
    assert "test output" in draw()
    assert len(panels) == 1
    terminal.finish_tool_call(tool, ok=True)
    now += 5
    assert "1.5s" in draw() and len(panels) == 2


def test_transcript_scrollbar_forwards_wheel_events() -> None:
    terminal = ui.TerminalInterface(lambda _message: None)
    terminal.output.vertical_scroll = 14
    terminal.output.render_info = SimpleNamespace(
        content_height=34,
        window_height=10,
        cursor_position=Point(x=0, y=14),
        configured_scroll_offsets=SimpleNamespace(top=0, bottom=0),
    )
    scrollbar = terminal.output.right_margins[0]

    scrollbar._mouse_handler(MouseEvent(Point(x=0, y=5), MouseEventType.SCROLL_DOWN, MouseButton.NONE, frozenset()))

    assert terminal.output.vertical_scroll == 15


def test_transcript_scrollbar_uses_rendered_height_for_thumb_size() -> None:
    terminal = ui.TerminalInterface(lambda _message: None)
    scrollbar = terminal.output.right_margins[0]

    class RenderInfo:
        content_height = 40
        window_height = 10
        displayed_lines = list(range(10))
        vertical_scroll = 10

        @staticmethod
        def get_height_for_line(_line: int) -> int:
            return 3

    fragments = scrollbar.create_margin(RenderInfo(), width=1, height=10)
    thumb_rows = [index for index, (style, text, *_rest) in enumerate(fragments) if text == " " and "scrollbar.button" in style]

    assert len(thumb_rows) == 1


def test_transcript_scrollbar_is_hidden_while_every_row_fits() -> None:
    terminal = ui.TerminalInterface(lambda _: None)
    info = SimpleNamespace(content_height=3, window_height=6, get_height_for_line=lambda _: 2)
    scrollbar = terminal.output.scrollbar
    assert scrollbar.create_margin(info, width=1, height=6) == []
    info.window_height = 5
    assert scrollbar.create_margin(info, width=1, height=5)


def test_down_arrow_moves_forward_through_composer_history() -> None:
    terminal = ui.TerminalInterface(lambda _message: None)
    buffer = terminal.composer.buffer
    buffer._working_lines = deque(["first", "second", ""])
    buffer.working_index = 2
    event = SimpleNamespace(current_buffer=buffer)

    terminal.app.key_bindings.get_bindings_for_keys((Keys.Up,))[-1].handler(event)
    terminal.app.key_bindings.get_bindings_for_keys((Keys.Down,))[-1].handler(event)

    assert buffer.text == ""


def test_shift_tab_cycles_permissions_outside_selection_pages() -> None:
    calls = []
    terminal = ui.TerminalInterface(lambda _message: None, cycle_permission=lambda: calls.append("cycle"))
    event = SimpleNamespace(current_buffer=terminal.composer.buffer)

    terminal.app.key_bindings.get_bindings_for_keys((Keys.BackTab,))[-1].handler(event)

    assert calls == ["cycle"]


@pytest.mark.parametrize("columns", [40, 100])
def test_slash_menu_renders_and_handles_keyboard_without_submitting_or_changing_permissions(columns, monkeypatch, tmp_path):
    import asyncio
    from io import StringIO
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.data_structures import Size
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output.vt100 import Vt100_Output
    from penhin_code.cli.commands import CommandRouter, LocalCommandCompleter
    from penhin_code.skills import SkillLoader

    skill = tmp_path / "skills" / "review" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: review\ndescription: Review code changes\n---\nReview the diff.\n")
    monkeypatch.setattr("penhin_code.cli.commands.load_skill", SkillLoader(tmp_path / "skills"))
    from tests.helpers import display_session
    monkeypatch.setattr(ui, "status_context", display_session())

    async def until(predicate):
        async def poll():
            while not predicate():
                await asyncio.sleep(0.01)
        await asyncio.wait_for(poll(), 2)

    async def exercise(pipe):
        submitted, permissions = [], []
        terminal = ui.TerminalInterface(
            submitted.append, LocalCommandCompleter(CommandRouter()), lambda: permissions.append("cycle"),
            cycle_mode=lambda: pytest.fail("Ctrl+T must not switch modes during completion"),
        )
        buffer = terminal.composer.buffer
        task = asyncio.create_task(terminal.app.run_async(set_exception_handler=False))

        def screen_text():
            screen = terminal.app.renderer.last_rendered_screen
            if screen is None:
                return ""
            return "\n".join("".join(row[x].char for x in sorted(row)) for _, row in sorted(screen.data_buffer.items()))

        try:
            await until(lambda: terminal.app.is_running)
            await until(lambda: "ask or /command" in screen_text())
            pipe.send_text("x")
            await until(lambda: buffer.text == "x")
            pipe.send_text("\x15")
            await until(lambda: buffer.text == "")
            await until(lambda: "ask or /command" not in screen_text())
            pipe.send_text("/")
            await until(lambda: buffer.complete_state is not None)
            candidates = [item.text for item in buffer.complete_state.completions]
            labels = [name.removeprefix("/") for name in candidates]
            # Exercise the rendered application, not just its completion provider.
            await until(lambda: labels[0] in screen_text() and labels[1] in screen_text())
            lines = screen_text().splitlines()
            composer_row = next(i for i, line in enumerate(lines) if "❯" in line)
            menu_row = next(i for i, line in enumerate(lines) if labels[0] in line)
            status_row = next(i for i, line in enumerate(lines) if line.lstrip().startswith(("Solo", "Mode: Solo")))
            assert composer_row < menu_row < status_row
            assert "Complete (Tab)" in lines[status_row + 1]
            assert "Shift+Tab" not in lines[status_row]
            assert menu_row - (composer_row + 1) - 1 == status_row - (menu_row + 4) - 1 == 1
            assert lines[menu_row].startswith("  › " + labels[0])
            assert buffer.text == "/"
            assert candidates[0] not in lines[menu_row]
            description = buffer.complete_state.completions[0].display_meta_text
            for index, item in enumerate(buffer.complete_state.completions):
                assert lines[menu_row + index].rstrip().endswith(item.display_meta_text)
            assert not any(f"/{len(candidates)})" in line for line in lines)
            if columns == 100:
                assert lines[menu_row].rstrip().endswith(description)
                start = lines[menu_row].index(description)
                assert start == 6 + max(len(label) for label in labels)
                assert lines[menu_row + 1].index(buffer.complete_state.completions[1].display_meta_text) == start
            from prompt_toolkit.styles import merge_styles
            from prompt_toolkit.styles.defaults import default_ui_style
            effective_style = merge_styles([default_ui_style(), terminal.app.style])
            for style in ("completion-menu", "completion-menu.completion.current", "completion-menu.meta.completion"):
                attrs = effective_style.get_attrs_for_style_str(f"class:{style}")
                assert attrs.bgcolor == "default"
                assert not attrs.reverse
            pipe.send_text("\t")
            await until(lambda: buffer.complete_state is None and buffer.text == candidates[0])
            assert submitted == []
            pipe.send_text("\x15/")
            await until(lambda: buffer.complete_state is not None)
            pipe.send_text("\x1b[B")
            await until(lambda: buffer.complete_state.complete_index == 1)
            pipe.send_text("\t")
            await until(lambda: buffer.complete_state is None and buffer.text == candidates[1])
            assert submitted == []
            pipe.send_text("\x15/")
            await until(lambda: buffer.complete_state is not None)
            pipe.send_text("\x1b[B\x1b[B")
            await until(lambda: buffer.complete_state.complete_index == 2)
            pipe.send_text("\x1b[A")
            await until(lambda: buffer.complete_state.complete_index == 1)
            pipe.send_text("\x14\x1b[B\x1b[Z")
            await until(lambda: buffer.complete_state.complete_index == 1)
            pipe.send_text("\x1b[B" * (len(candidates) - 2))
            await until(lambda: buffer.complete_state.complete_index == len(candidates) - 1)
            await until(lambda: labels[-1] in screen_text())
            assert permissions == []
            pipe.send_text("\x1b")
            await until(lambda: buffer.complete_state is None and buffer.text == "/")
            await until(lambda: labels[0] not in screen_text())
            assert terminal.cards == []
            pipe.send_text("\t")
            await until(lambda: buffer.complete_state is not None and buffer.complete_state.complete_index == 0)
            pipe.send_text("\x1b[B" * candidates.index("/help"))
            await until(lambda: buffer.text == "/help")
            pipe.send_text("a")
            await until(lambda: buffer.text == "/a")
            pipe.send_text("\x15/hlp")
            await until(lambda: buffer.complete_state is not None and buffer.complete_state.original_document.text == "/hlp")
            assert buffer.complete_state.completions[0].text == "/help"
            pipe.send_text("\t")
            await until(lambda: buffer.text == "/help" and buffer.complete_state is None)
            pipe.send_text("\x1b[200~x\x1b[201~")
            await until(lambda: buffer.text == "/helpx")
            pipe.send_text("\x15/")
            await until(lambda: buffer.text == "/")
            pipe.send_text("pla")
            await until(lambda: buffer.complete_state is not None and buffer.complete_state.original_document.text == "/pla")
            assert [item.text for item in buffer.complete_state.completions] == ["/plan"]
            pipe.send_text("\r")
            await until(lambda: buffer.text == "/plan" and buffer.complete_state is None)
            assert submitted == []
            pipe.send_text("x")
            await until(lambda: buffer.text == "/planx")
            pipe.send_text("\x7f")
            await until(lambda: buffer.text == "/plan")
            pipe.send_text("\r")
            await until(lambda: submitted == ["/plan"])
            await until(lambda: "ask or /command" not in screen_text())
            pipe.send_text("\x1b[Z")
            await until(lambda: permissions == ["cycle"])
            pipe.send_text("\x1b[A")
            await until(lambda: buffer.text == "/plan")
            pipe.send_text("\x15ordinary /text")
            await until(lambda: buffer.text == "ordinary /text")
            await asyncio.sleep(0.1)
            assert buffer.complete_state is None
            pipe.send_text("\x15/skill:rev")
            await until(lambda: buffer.complete_state is not None)
            await until(lambda: "skill:review" in screen_text())
            assert "Skill" in screen_text()
            pipe.send_text("\r")
            await until(lambda: buffer.text == "/skill:review" and buffer.complete_state is None)
            await until(lambda: "Skill" not in screen_text())
            pipe.send_text(" inspect changes\r")
            await until(lambda: submitted[-1] == "/skill:review inspect changes")
            assert terminal.cards == []
        finally:
            terminal.app.exit()
            await asyncio.wait_for(task, 2)

    with create_pipe_input() as pipe:
        output = Vt100_Output(StringIO(), lambda: Size(rows=24, columns=columns))
        with create_app_session(input=pipe, output=output):
            asyncio.run(exercise(pipe))


def test_secret_prompt_interruption_does_not_mask_later_input(monkeypatch) -> None:
    calls = []

    class Session:
        def prompt(self, _message, **kwargs):
            calls.append(kwargs.get("is_password"))
            if kwargs.get("is_password"):
                raise KeyboardInterrupt
            return "visible input"

    monkeypatch.setattr(ui, "prompt_session", Session())

    with pytest.raises(KeyboardInterrupt):
        ui.prompt_secret("API key")

    assert ui.prompt_text("Model") == "visible input"
    assert calls == [True, False]


def test_select_accepts_a_unique_search_term(monkeypatch) -> None:
    class Session:
        def prompt(self, _message, **_kwargs):
            return "pro"

    monkeypatch.setattr(ui, "prompt_session", Session())

    assert ui.prompt_select("Model", (
        ("deepseek-v4-pro", "DeepSeek V4 Pro"),
        ("deepseek-v4-flash", "DeepSeek V4 Flash"),
    )) == "deepseek-v4-pro"


def test_select_rejects_an_ambiguous_search_term(monkeypatch) -> None:
    class Session:
        def prompt(self, _message, **_kwargs):
            return "deepseek"

    monkeypatch.setattr(ui, "prompt_session", Session())

    with pytest.raises(ValueError, match="ambiguous"):
        ui.prompt_select("Model", (
            ("deepseek-v4-pro", "DeepSeek V4 Pro"),
            ("deepseek-v4-flash", "DeepSeek V4 Flash"),
        ))


def test_selection_surface_replaces_status_with_keyboard_help() -> None:
    terminal = ui.TerminalInterface(lambda _message: None)
    terminal._selection = ui.SelectionSurface(
        "Session tree",
        (("entry", "entry"),),
        ui.Queue(maxsize=1),
        scroll_position=0,
    )

    assert "Move (↑/↓)   Confirm (Enter)   Back (Esc)   type to filter" in to_plain_text(terminal._bottom_toolbar())


def test_selection_viewport_follows_the_selected_option() -> None:
    terminal = ui.TerminalInterface(lambda _message: None)
    options = tuple((f"model-{index}", f"Model {index}") for index in range(30))
    terminal._selection = ui.SelectionSurface(
        "Choose a model",
        options,
        ui.Queue(maxsize=1),
        scroll_position=0,
        group_by_prefix=False,
    )

    terminal._selection.selected = 25
    content = terminal.output.content.create_content(width=60, height=100)
    terminal.output._scroll(content, width=60, height=10)

    assert terminal.output.vertical_scroll > 0
    assert content.cursor_position.y == 27

    scrolled_position = terminal.output.vertical_scroll
    terminal = ui.TerminalInterface(lambda _message: None)
    terminal._selection = ui.SelectionSurface(
        "Choose a model",
        options,
        ui.Queue(maxsize=1),
        scroll_position=0,
        selected=0,
        group_by_prefix=False,
    )
    terminal.output.vertical_scroll = scrolled_position
    top_content = terminal.output.content.create_content(width=60, height=100)
    terminal.output._scroll(top_content, width=60, height=10)

    assert top_content.cursor_position.y == 2
    assert terminal.output.vertical_scroll <= top_content.cursor_position.y
    assert top_content.cursor_position.y < terminal.output.vertical_scroll + 10


@pytest.mark.parametrize("answer_text", ["保留 API", "/plan"])
def test_planning_choice_switches_to_blank_composer_and_returns_free_text(monkeypatch, answer_text):
    import asyncio
    from io import StringIO
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output.vt100 import Vt100_Output
    from prompt_toolkit.data_structures import Size
    from penhin_code.cli.commands import CommandRouter, LocalCommandCompleter

    async def exercise(pipe, output):
        terminal = ui.TerminalInterface(
            lambda _: pytest.fail("planning input submitted as a new task"), LocalCommandCompleter(CommandRouter()),
        )
        monkeypatch.setattr(ui, "active_terminal", terminal)
        task = asyncio.create_task(terminal.app.run_async())
        try:
            choice = asyncio.create_task(asyncio.to_thread(ui.prompt_plan_choice, "修改范围？", (("1", "局部"), ("2", "统一"), ("3", "替换"), ("4", "其它"))))
            await asyncio.sleep(0.15)
            assert "修改范围？" in terminal.transcript.render()
            rendered = output.getvalue()
            assert "其它" in rendered
            assert "type to filter" not in rendered
            assert "Filter:" not in rendered
            pipe.send_text("4\r")
            assert await asyncio.wait_for(choice, 2) == "4"
            answer = asyncio.create_task(asyncio.to_thread(ui.prompt_text, ""))
            await asyncio.sleep(0.15)
            composer_content = terminal.composer.control.create_content(width=100, height=1)
            visible = "".join(fragment[1] for fragment in composer_content.get_line(0))
            assert visible.strip() == "❯"
            assert terminal.composer.text == ""
            pipe.send_text(answer_text)
            await asyncio.sleep(0.15)
            assert terminal.composer.buffer.complete_state is None
            pipe.send_text("\r")
            assert await asyncio.wait_for(answer, 2) == answer_text
        finally:
            terminal.app.exit()
            await task

    output = StringIO()
    with create_pipe_input() as pipe:
        with create_app_session(input=pipe, output=Vt100_Output(output, lambda: Size(rows=24, columns=100))):
            asyncio.run(exercise(pipe, output))


def test_quitting_terminal_releases_pending_planning_input():
    import asyncio
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    async def exercise(pipe):
        terminal = ui.TerminalInterface(lambda _: None)
        app_task = asyncio.create_task(terminal.app.run_async())

        def request():
            try:
                terminal.request_input("")
            except KeyboardInterrupt:
                return "cancelled"

        answer = asyncio.create_task(asyncio.to_thread(request))
        await asyncio.sleep(0.15)
        pipe.send_text("\x03")
        assert await asyncio.wait_for(answer, 2) == "cancelled"
        await asyncio.wait_for(app_task, 2)

    with create_pipe_input() as pipe:
        with create_app_session(input=pipe, output=DummyOutput()):
            asyncio.run(exercise(pipe))


def test_blank_fallback_input_hides_and_restores_shared_status(monkeypatch):
    from io import StringIO
    from prompt_toolkit import PromptSession
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output.vt100 import Vt100_Output
    from prompt_toolkit.data_structures import Size

    output = StringIO()
    with create_pipe_input() as pipe:
        with create_app_session(input=pipe, output=Vt100_Output(output, lambda: Size(rows=24, columns=100))):
            session = PromptSession(bottom_toolbar="STATUS-MUST-BE-HIDDEN")
            monkeypatch.setattr(ui, "prompt_session", session)
            monkeypatch.setattr(ui, "active_terminal", None)
            from threading import Timer
            timer = Timer(0.15, lambda: pipe.send_text("custom answer\r"))
            timer.start()
            assert ui.prompt_text("") == "custom answer"
            assert "STATUS-MUST-BE-HIDDEN" not in output.getvalue()
            assert session.bottom_toolbar == "STATUS-MUST-BE-HIDDEN"
