"""Exercise terminal frames, input handling, and concurrent Tool Invocation cards."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from io import StringIO
from threading import Event, get_ident
from types import SimpleNamespace

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.vt100 import Vt100_Output

from penhin.cli import ui
from penhin.permissions import PERMISSION_CYCLE


@pytest.fixture
def runtime_status(monkeypatch):
    from penhin.runtime import runtime_manager

    context = SimpleNamespace(messages=[], runtime_envelope=None)
    runtime = SimpleNamespace(context_window=200_000, provider_id="deepseek", model="deepseek-v4-flash")
    monkeypatch.setattr(ui, "status_context", context)
    monkeypatch.setattr(runtime_manager, "current", lambda: runtime)
    monkeypatch.setattr(runtime_manager, "configured_provider", lambda: "openai")
    monkeypatch.setattr(runtime_manager, "status", lambda: SimpleNamespace(model="configured-but-not-active"))
    monkeypatch.setattr("penhin.infrastructure.config.get_permission_mode", lambda: "default")
    return context, runtime


@pytest.mark.parametrize("width", [48, 56, 80, 100])
@pytest.mark.parametrize("mode", PERMISSION_CYCLE)
def test_status_fits_one_line_with_permission_before_right_aligned_identity(runtime_status, monkeypatch, width, mode):
    monkeypatch.setattr("penhin.infrastructure.config.get_permission_mode", lambda: mode)
    line = ui._status_line(width)
    left = "0.0% · 0.0k / 200k"

    assert line.startswith(left)
    assert "\n" not in line
    assert ui._terminal_width(line) == width
    assert line.index(left) < line.index(f"permissions:{mode}") < line.index("deep")
    assert line.endswith("deepseek/v4-flash") or line.endswith("…")
    assert "sandbox:on" not in line


@pytest.mark.parametrize("width", [1, 12, 24, 32, 40])
def test_extremely_small_status_prioritizes_permissions(runtime_status, monkeypatch, width):
    monkeypatch.setattr("penhin.infrastructure.config.get_permission_mode", lambda: "full-access")
    line = ui._status_line(width)
    assert ui._terminal_width(line) <= width
    if width >= len("permissions:full-access"):
        assert "permissions:full-access" in line


def test_status_uses_live_root_settings_and_narrowed_child_receipt(runtime_status, monkeypatch):
    context, runtime = runtime_status
    context.runtime_envelope = SimpleNamespace(
        lifecycle="root-session", provider="old", model="old-model", permission_mode="default", sandbox=True,
    )
    monkeypatch.setattr("penhin.infrastructure.config.get_permission_mode", lambda: "auto-review")
    assert "permissions:auto-review" in ui._status_line(100)
    assert ui._status_line(100).endswith("deepseek/v4-flash")
    assert "sandbox:on" not in ui._status_line(100)

    context.runtime_envelope = SimpleNamespace(
        lifecycle="child-run", provider="openai", model="openai/test", permission_mode="restricted",
    )
    line = ui._status_line(100)
    assert "permissions:restricted" in line
    assert line.endswith("openai/test")


@pytest.mark.parametrize("mode", PERMISSION_CYCLE)
def test_status_reports_effective_policy_mode_including_auto_review_denials(runtime_status, mode):
    from penhin.tools.execution.approval import policy_for_runtime_mode

    context, _runtime = runtime_status
    context.policy = policy_for_runtime_mode(mode)
    assert f"permissions:{mode}" in ui._status_line(100)


def test_unicode_runtime_identity_uses_display_columns(runtime_status):
    _context, runtime = runtime_status
    runtime.provider_id = "模型"
    runtime.model = "模型/中文e\u0301" * 30
    line = ui._status_line(56)
    assert ui._terminal_width(line) == 56
    assert "permissions:default" in line
    assert line.endswith("…")


@pytest.mark.parametrize("width", [12, 24, 39, 60, 100])
def test_dialogue_borders_fit_and_preserve_unicode_content(width):
    transcript = ui.Transcript()
    content = "中文 e\u0301 " * 50
    transcript.add_message("agent", "A very long custom Agent name " * 5, content, tokens=12345)
    fragments = transcript.formatted(width)
    lines = "".join(text for _, text in fragments).splitlines()
    assert {ui._terminal_width(line) for line in lines if line} == {min(width, 60)}
    assert lines[0].startswith("╭") and lines[0].endswith("╮")
    assert lines[-2].startswith("╰") and lines[-2].endswith("╯")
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
        assert len(card.content) <= ui.MAX_TOOL_CARD_CHARS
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


async def until(predicate):
    async def poll():
        while not predicate():
            await asyncio.sleep(0.01)
    await asyncio.wait_for(poll(), 5)


def screen_lines(terminal):
    screen = terminal.app.renderer.last_rendered_screen
    if screen is None:
        return []
    return ["".join(row[x].char for x in sorted(row)) for _, row in sorted(screen.data_buffer.items())]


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
                    cards[-1].content = object()
                    terminal.app._redraw()
                    assert any("Rendering unavailable" in line for line in screen_lines(terminal))
                    terminal.add_message("agent", "Penhin", "中文 e\u0301 " * 20)
                    terminal.app._redraw()
                    lines = screen_lines(terminal)
                    assert any("╰" in line and "╯" in line for line in lines)
                    for line in lines:
                        if "╯" in line:
                            assert line.index("╯") == min(size[0].columns - 1, 60) - 1
                    pipe.send_text("\r")
                    await until(lambda: submitted[-1:] == [f"draft-{turn}"])
            with monkeypatch.context() as broken:
                def fail(*args, **kwargs):
                    raise RuntimeError("private rendering details")

                broken.setattr(terminal.transcript, "formatted", fail)
                broken.setattr(ui, "_status_line", fail)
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
