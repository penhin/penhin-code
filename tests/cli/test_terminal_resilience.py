"""Exercise terminal frames, input handling, and concurrent Tool Invocation cards."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from io import StringIO
from threading import Event, get_ident

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.data_structures import Size
from prompt_toolkit.formatted_text import to_plain_text
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.vt100 import Vt100_Output

from tests.terminal import screen_lines, until
from penhin_code.cli import ui
from penhin_code.cli.tool_preview import MAX_TOOL_CARD_CHARS


@pytest.fixture
def runtime_status(monkeypatch):
    from tests.helpers import display_session
    context = display_session()
    monkeypatch.setattr(ui, "status_context", context)
    yield context, context.model
    context.close()
    context.model.close()



@pytest.mark.parametrize("width", [40, 51, 52, 63, 64, 80, 100])
@pytest.mark.parametrize("mode,label,color", [
    ("default", "Approval", "005c28"),
    ("auto-review", "Auto-review", "806700"),
    ("full-access", "Full access", "9c171b"),
])
def test_footer_pairs_mode_and_permissions_with_right_aligned_model_and_usage(runtime_status, width, mode, label, color):
    runtime_status[0].set_permission_mode(mode, persist=False)
    footer = ui._composer_status(width)
    primary, secondary = to_plain_text(footer).splitlines()
    assert primary.startswith("  Mode: Solo" if width >= 52 else "  Solo")
    assert primary.endswith("    deepseek/v4-flash  ")
    assert secondary.startswith(("  Permissions: " if width >= 52 else "  ") + label)
    assert ("Solo (Ctrl+T)" in primary) == (width >= 64)
    assert (f"{label} (Shift+Tab)" in secondary) == (width >= 64)
    assert secondary.endswith("0.0k/200k (0.0%)  ")
    assert ui._terminal_width(primary) == ui._terminal_width(secondary) == width
    assert "Sandbox" not in secondary
    style = next(style for style, text in footer if text.strip() == label)
    for _, theme in ui.THEMES.values():
        attrs = theme.get_attrs_for_style_str(style)
        toolbar = theme.get_attrs_for_style_str("class:bottom-toolbar")
        assert attrs.bgcolor == toolbar.bgcolor and not attrs.reverse
        assert attrs.color == color


@pytest.mark.parametrize("width", [1, 12, 24, 32, 40])
def test_extremely_small_status_prioritizes_permissions(runtime_status, width):
    runtime_status[0].set_permission_mode("full-access", persist=False)
    line, details = to_plain_text(ui._composer_status(width)).splitlines()
    assert ui._terminal_width(line) == ui._terminal_width(details) == width
    if width >= len("Full access"):
        assert "Full access" in details


def test_status_uses_live_session_settings(runtime_status):
    assert "Approval" in to_plain_text(ui._composer_status(100))
    runtime_status[0].set_permission_mode("auto-review", persist=False)
    primary, secondary = to_plain_text(ui._composer_status(100)).splitlines()
    assert "Auto-review" in secondary
    assert primary.endswith("deepseek/v4-flash  ")


@pytest.mark.parametrize("mode", ["default", "auto-review", "full-access"])
@pytest.mark.parametrize("width", [40, 52, 64])
def test_permission_padding_preserves_full_context_usage(runtime_status, mode, width):
    context, _runtime = runtime_status
    context.permission_mode = mode
    context.context_usage["estimated_input_tokens"] = 200_000
    secondary = to_plain_text(ui._composer_status(width)).splitlines()[-1]
    assert secondary.endswith("200.0k/200k (100.0%)  ")
    assert ui._terminal_width(secondary) == width


def test_unicode_runtime_identity_uses_display_columns(runtime_status):
    _context, runtime = runtime_status
    runtime.provider_id = "模型"
    runtime.model = "模型/中文e\u0301" * 30
    primary, secondary = to_plain_text(ui._composer_status(56)).splitlines()
    assert ui._terminal_width(primary) == ui._terminal_width(secondary) == 56
    assert "Approval" in secondary
    assert primary.endswith("…  ")


@pytest.mark.parametrize("width", [12, 24, 39, 60, 100])
def test_unframed_dialogue_fits_and_preserves_unicode_content(width):
    transcript = ui.Transcript()
    content = "中文 e\u0301 " * 50
    transcript.add_message("agent", "A very long custom Agent name " * 5, content, tokens=12345)
    fragments = transcript.formatted(width)
    lines = "".join(text for _, text in fragments).splitlines()
    assert all(ui._terminal_width(line) <= min(width, 84) for line in lines)
    assert lines[0].startswith("  A very")
    assert not any("│" in line for line in lines)
    # Padding may introduce whitespace, but wrapping must retain every glyph.
    body = "".join(text for style, text in fragments if style == "class:card-content")
    assert body.replace(" ", "") == content.replace(" ", "")


def test_tool_preview_bounds_work_and_never_calls_arbitrary_representations():
    class Unprintable:
        def __str__(self):
            pytest.fail("Tool previews must not invoke arbitrary __str__")

        def __repr__(self):
            pytest.fail("Tool previews must not invoke arbitrary __repr__")

    cycle = []
    cycle.append(cycle)
    inputs = [
        {"path": Unprintable()}, {Unprintable(): "value"}, {"data": {1, 2}},
        {"deep": cycle}, {"many": [None] * 100_000}, {"large": "x" * 1_000_000},
        "{malformed json", None,
    ]
    for value in inputs:
        transcript = ui.Transcript()
        card = transcript.add_tool_call("tool\x1b[2J\r\n" * 50, value)
        assert len(card.content) <= MAX_TOOL_CARD_CHARS
        assert len(card.content.splitlines()) <= ui.MAX_TOOL_CARD_LINES
        assert "\x1b" not in card.name and "\n" not in card.name
        for width in (24, 39, 60):
            rendered = "".join(text for _, text in transcript.formatted(width))
            assert len(rendered.splitlines()) <= ui.MAX_TOOL_CARD_LINES + 3
            assert all(ui._terminal_width(line) <= width for line in rendered.splitlines())


def test_tool_preview_redacts_before_truncation_and_removes_controls(monkeypatch):
    from penhin.auth import secrets

    monkeypatch.setattr(secrets, "_secret_values", set())
    secrets.register_secret("private-token-value")
    card = ui.Transcript().add_tool_call("bash", {
        "nested": [{"password": "never-print-me", "authorization": "never-print-this"}],
        "command": "\x1b[2J\r\x00\t" + "x" * 1050 + "private-token-value" * 10,
    })
    assert "never-print" not in card.content
    assert "private-token" not in card.content
    assert "<redacted>" in card.content
    assert not any(character in card.content for character in "\x1b\r\x00\t")
    assert card.content.endswith("…")


def test_one_broken_card_degrades_without_hiding_other_dialogue():
    transcript = ui.Transcript()
    transcript.add_message("user", "You", "before")
    card = transcript.add_tool_call("read", {"path": "file.py"})
    card.content = object()
    transcript.add_message("agent", "Penhin", "after")
    rendered = transcript.render()
    assert "before" in rendered and "after" in rendered
    assert "Rendering unavailable" in rendered


def test_failed_preview_and_repaint_keep_a_completable_diagnostic_card(monkeypatch):
    terminal = ui.TerminalInterface(lambda _: None)
    monkeypatch.setattr(ui, "active_terminal", terminal)

    def fail(*args, **kwargs):
        raise RuntimeError("secret detail must not be shown")

    monkeypatch.setattr(ui, "_tool_card_content", fail)
    monkeypatch.setattr(terminal.app, "invalidate", fail)
    card = ui.start_tool_call("read", {"path": "file.py"})
    ui.finish_tool_call(card, ok=False)

    assert card.content == "(input unavailable)"
    assert card.status == "failed"
    assert "secret detail" not in terminal.transcript.render()


def test_late_tool_and_stream_updates_stay_with_the_original_surface(monkeypatch):
    old = ui.TerminalInterface(lambda _: None)
    monkeypatch.setattr(ui, "active_terminal", old)
    monkeypatch.setattr(ui, "status_context", None)
    card = ui.start_tool_call("read", {"path": "original.py"})
    stream = ui.AssistantStream(terminal_stream=old.start_stream("Penhin"))
    ui.deactivate_terminal()

    new = ui.TerminalInterface(lambda _: None)
    monkeypatch.setattr(ui, "active_terminal", new)
    monkeypatch.setattr(old.app, "invalidate", lambda: pytest.fail("closed surface refreshed"))
    monkeypatch.setattr(new.app, "invalidate", lambda: pytest.fail("unrelated surface refreshed"))
    ui.finish_tool_call(card, ok=False)
    stream.write("late text")
    stream.finish(tokens=3)
    assert card.status == "failed"
    assert old.cards[-1].content == "late text"
    assert new.cards == []


@pytest.mark.parametrize("columns", [40, 56, 100])
def test_grouped_selection_filter_and_reverse_navigation_keep_highlight_visible(columns, runtime_status):
    async def exercise(pipe):
        submitted, cycles = [], []
        terminal = ui.TerminalInterface(submitted.append, cycle_permission=lambda: cycles.append(1))
        terminal.app.ttimeoutlen = 0.01
        task = asyncio.create_task(terminal.app.run_async(set_exception_handler=False))
        options = tuple((f"provider-{i // 10}/model-{i}", f"Model {i:02d}") for i in range(50))
        choice = None
        try:
            await until(lambda: terminal.app.is_running)
            choice = asyncio.create_task(asyncio.to_thread(terminal.request_select, "Choose model", options, initial_value=options[-1][0]))
            await until(lambda: any("› Model 49" in line for line in screen_lines(terminal)))
            pipe.send_text("\x1b[A" * 30)
            await until(lambda: any("› Model 19" in line for line in screen_lines(terminal)))
            pipe.send_text("Model 03")
            await until(lambda: any("› Model 03" in line for line in screen_lines(terminal)))
            assert terminal._selection.selected == 0
            pipe.send_text("no match")
            await until(lambda: any("No matching choices" in line for line in screen_lines(terminal)))
            pipe.send_text("\x15provider-3")
            await until(lambda: any("› Model 30" in line for line in screen_lines(terminal)))
            pipe.send_text("\x1b[Z")
            await until(lambda: any("› Model 39" in line for line in screen_lines(terminal)))
            # Tool completions must not drag the selection viewport to the bottom.
            await asyncio.to_thread(terminal.add_tool_call, "read", {"path": "background"})
            await until(lambda: any("› Model 39" in line for line in screen_lines(terminal)))
            assert cycles == []
            pipe.send_text("\r")
            assert await asyncio.wait_for(choice, 5) == options[39][0]
            assert terminal.app.layout.current_control is terminal.composer.control
            pipe.send_text("\x1b[Zordinary z and s\r")
            await until(lambda: submitted == ["ordinary z and s"])
            assert cycles == [1]
        finally:
            terminal._cancel_requests()
            terminal.app.exit()
            await asyncio.wait_for(task, 5)
            if choice is not None:
                await asyncio.gather(choice, return_exceptions=True)

    with create_pipe_input() as pipe:
        output = Vt100_Output(StringIO(), lambda: Size(rows=18, columns=columns))
        with create_app_session(input=pipe, output=output):
            asyncio.run(exercise(pipe))


def test_transcript_pages_follow_viewport_and_leave_draft_alone(runtime_status):
    size = [Size(rows=12, columns=44)]

    async def exercise(pipe):
        terminal = ui.TerminalInterface(lambda _: pytest.fail("Navigation submitted a draft"))
        window = terminal.output
        task = asyncio.create_task(terminal.app.run_async(set_exception_handler=False))
        try:
            await until(lambda: terminal.app.is_running)
            terminal.add_message("list", "Log", "\n".join(f"line {i}" for i in range(200)))
            pipe.send_text("draft\x1b[D")
            await until(lambda: window.vertical_scroll > 0 and terminal.composer.document.cursor_position == 4)
            draft = terminal.composer.document
            for rows in (12, 80):
                size[0] = Size(rows=rows, columns=44)
                terminal.app._redraw()
                height = window.render_info.window_height
                bottom = window.vertical_scroll
                pipe.send_text("\x1b[5~")
                await until(lambda: window.render_info.vertical_scroll < bottom)
                assert window.vertical_scroll == bottom - height // 2
                assert "Ctrl+PgDn" in screen_lines(terminal)[height]
                pipe.send_text("\x1b[6~")
                await until(lambda: window.render_info.bottom_visible)
                assert window.vertical_scroll == bottom
                assert "Ctrl+PgDn" not in screen_lines(terminal)[height]
            pipe.send_text("\x1b[5;5~")
            await until(lambda: window.render_info.top_visible)
            assert "line 0" in screen_lines(terminal)[0]
            pipe.send_text("\x1b[5~\x1b[6~\x1b[6~")
            await until(lambda: window.render_info.vertical_scroll > 0)
            assert window.vertical_scroll == 2 * (height // 2)
            pipe.send_text("\x1b[6;5~")
            await until(lambda: window.render_info.bottom_visible)
            assert terminal.composer.document == draft
            size[0] = Size(rows=12, columns=44)
            terminal.composer.buffer.reset()
            pipe.send_text("?")
            await until(lambda: any("Alt+/" in line for line in screen_lines(terminal)))
            assert any("Esc close" in line for line in screen_lines(terminal))
            assert any("Ctrl+PgUp/PgDn" in line for line in screen_lines(terminal))
            assert window.render_info.window_height > 0
        finally:
            terminal.app.exit()
            await asyncio.wait_for(task, 5)

    with create_pipe_input() as pipe:
        output = Vt100_Output(StringIO(), lambda: size[0])
        with create_app_session(input=pipe, output=output):
            asyncio.run(exercise(pipe))


def test_reading_hint_counts_replies_once_and_click_resumes_following(runtime_status, monkeypatch):
    monkeypatch.setattr(ui, "get_language", lambda: "zh")

    async def exercise(pipe):
        terminal = ui.TerminalInterface(lambda _: pytest.fail("A click submitted the draft"))
        task = asyncio.create_task(terminal.app.run_async(set_exception_handler=False))
        try:
            await until(lambda: terminal.app.is_running)
            stream = terminal.start_stream("Penhin")
            stream.write("earlier\n" * 40)
            await until(lambda: terminal.output.render_info.vertical_scroll > 0)
            pipe.send_text("草稿\x1b[5~")
            await until(lambda: not terminal.output.render_info.bottom_visible)
            height = terminal.output.render_info.window_height
            previous = screen_lines(terminal)[:height]
            stream.write("more")
            stream.write(" text")
            stream.finish()
            await until(lambda: "1 条新回复" in screen_lines(terminal)[height])
            terminal._begin_selection("Menu", (("one", "First"), ("two", "Second")))
            await until(lambda: "Menu" in screen_lines(terminal)[0])
            assert not any("新回复" in row for row in screen_lines(terminal))
            terminal.transcript.begin_turn()
            terminal.add_message("agent", "Penhin", "intermediate")
            terminal.add_tool_call("read", {"path": "notes"})
            terminal.add_message("agent", "Penhin", "final answer")
            terminal.transcript.finish_turn(1)
            pipe.send_text("\x1b")
            await until(lambda: terminal._selection is None and "草稿" in screen_lines(terminal)[height + 1])
            assert "2 条新回复" in screen_lines(terminal)[height]
            assert screen_lines(terminal)[:height] == previous
            # Click the indicator on the existing border, using one-based terminal coordinates.
            x = screen_lines(terminal)[height].index("↓") + 1
            pipe.send_text(f"\x1b[<0;{x};{height + 1}M\x1b[<0;{x};{height + 1}m")
            await until(lambda: terminal.output.render_info.bottom_visible)
            assert "新回复" not in screen_lines(terminal)[height]
            terminal.add_message("agent", "Penhin", "latest reply")
            await until(lambda: any("latest reply" in line for line in screen_lines(terminal)))
            pipe.send_text("\x1b[5~")
            await until(lambda: not terminal.output.render_info.bottom_visible)
            assert "新回复" not in screen_lines(terminal)[height]
            assert terminal.composer.text == "草稿"
        finally:
            terminal.app.exit()
            await asyncio.wait_for(task, 5)

    with create_pipe_input() as pipe:
        output = Vt100_Output(StringIO(), lambda: Size(rows=14, columns=40))
        with create_app_session(input=pipe, output=output):
            asyncio.run(exercise(pipe))


def test_repeated_concurrent_lifecycles_streaming_resize_and_render_failure(runtime_status, monkeypatch):
    size = [Size(rows=24, columns=100)]

    async def exercise(pipe):
        submitted = []
        terminal = ui.TerminalInterface(submitted.append)
        monkeypatch.setattr(ui, "active_terminal", terminal)
        task = asyncio.create_task(terminal.app.run_async(set_exception_handler=False))
        main_thread = get_ident()
        refresh_threads = []
        apply_refresh = terminal._apply_transcript_refresh

        def record_refresh():
            refresh_threads.append(get_ident())
            apply_refresh()

        monkeypatch.setattr(terminal, "_apply_transcript_refresh", record_refresh)
        gate = Event()
        stream = None

        def tool_work(index):
            card = ui.start_tool_call("read", {"path": f"file-{index}", "content": "中文" * 2000})
            stream.write(f"part {index} ")
            assert gate.wait(5)
            ui.finish_tool_call(card, ok=index % 2 == 0)
            return card

        try:
            await until(lambda: terminal.app.is_running)
            with ThreadPoolExecutor(max_workers=5) as executor:
                for turn in range(12):
                    gate.clear()
                    size[0] = Size(rows=24, columns=(40, 56, 100)[turn % 3])
                    terminal.add_message("user", "You", f"question {turn}")
                    stream = terminal.start_stream("Penhin")
                    futures = [executor.submit(tool_work, turn * 5 + index) for index in range(5)]
                    try:
                        await until(lambda: sum(card.status == "running" for card in terminal.cards) == 5)
                        terminal.app._redraw()
                        lines = screen_lines(terminal)
                        assert any("running" in line for line in lines)
                        assert all(ui._terminal_width(line) <= size[0].columns for line in lines)
                        assert terminal.app.layout.current_control is terminal.composer.control
                        pipe.send_text(f"draft-{turn}")
                        await until(lambda: terminal.composer.text == f"draft-{turn}")
                    finally:
                        gate.set()
                    cards = await asyncio.gather(*(asyncio.wrap_future(future) for future in futures))
                    assert all(card.status in {"done", "failed"} for card in cards)
                    stream.finish(tokens=turn)
                    # Simulate a card rendering failure, then verify the next
                    # dialogue and ordinary input still render and work.
                    # Futures return in submission order, but workers append
                    # cards in execution order. Break the last visible card.
                    terminal.cards[-1].content = object()
                    terminal.app._redraw()
                    assert any("Rendering unavailable" in line for line in screen_lines(terminal))
                    terminal.add_message("agent", "Penhin", "中文 e\u0301 " * 20)
                    terminal.app._redraw()
                    lines = screen_lines(terminal)
                    transcript = lines[:terminal.output.render_info.window_height]
                    assert any("中文" in line for line in transcript)
                    assert all(ui._terminal_width(line) <= size[0].columns for line in transcript)
                    pipe.send_text("\r")
                    await until(lambda: submitted[-1:] == [f"draft-{turn}"])
            with monkeypatch.context() as broken:
                def fail(*args, **kwargs):
                    raise RuntimeError("private rendering details")

                broken.setattr(terminal.transcript, "formatted", fail)
                broken.setattr(ui, "_composer_status", fail)
                terminal.app._redraw()
                lines = screen_lines(terminal)
                assert any("Rendering unavailable" in line for line in lines)
                assert any("Runtime status unavailable" in line for line in lines)
                pipe.send_text("still usable\r")
                await until(lambda: submitted[-1:] == ["still usable"])
            assert len([card for card in terminal.cards if card.kind == "tool"]) == 60
            assert refresh_threads and set(refresh_threads) == {main_thread}
            assert terminal.app.layout.current_control is terminal.composer.control
        finally:
            gate.set()
            terminal.close()
            terminal.app.exit()
            await asyncio.wait_for(task, 5)

    with create_pipe_input() as pipe:
        output = Vt100_Output(StringIO(), lambda: size[0])
        with create_app_session(input=pipe, output=output):
            asyncio.run(exercise(pipe))
