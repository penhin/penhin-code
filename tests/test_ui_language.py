"""Language changes and wide text must fit the terminal's real cell layout."""

import asyncio
from io import StringIO
from types import SimpleNamespace

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.data_structures import Size
from prompt_toolkit.formatted_text import to_plain_text
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.vt100 import Vt100_Output
from rich.console import Console

from penhin_code.cli import modules, ui
from penhin_code.cli.modules import handle_module_command


@pytest.fixture
def language(monkeypatch):
    value = ["en"]
    monkeypatch.setattr("penhin_code.cli.ui.get_language", lambda: value[0])
    return value


@pytest.fixture
def runtime_status(monkeypatch):
    from tests.helpers import display_session
    context = display_session()
    monkeypatch.setattr(ui, "status_context", context)
    yield context
    context.close()
    context.model.close()



@pytest.mark.parametrize("width", [40, 56, 100])
def test_english_footer_and_chinese_inline_choices_fit_display_columns(width, language, runtime_status):
    language[0] = "zh"
    primary, secondary = to_plain_text(ui._composer_status(width)).splitlines()
    assert secondary.startswith("  Approval" if width == 40 else "  Permissions: Approval")
    assert "0.0k/200k (0.0%)" in secondary
    assert ui.permission_label("default") == "默认权限"
    assert "Context" not in secondary
    assert ui._terminal_width(primary) == ui._terminal_width(secondary) == width

    terminal = ui.TerminalInterface(lambda _message: None)
    terminal._selection = ui.SelectionSurface(
        "继续操作？", (("yes", "确认并继续执行下一步" * 10), ("no", "取消")),
        ui.Queue(maxsize=1), scroll_position=0, inline=True,
    )
    rows = "".join(text for _style, text in terminal._inline_choices(width)).splitlines()
    assert len(rows) == 2
    assert rows[0].endswith("…")
    assert all(ui._terminal_width(line) <= width for line in rows)


def test_coordinator_preserves_a_short_model_name_at_40_columns(language, runtime_status, monkeypatch):
    language[0] = "zh"
    runtime_status.permission_mode = "auto-review"
    runtime_status.model.provider_id = "openai"
    runtime_status.model.model = "gpt-5.5"
    monkeypatch.setattr(ui, "status_context", SimpleNamespace(
        status=runtime_status.status, project=SimpleNamespace(active_count=3),
        mode="coordinator", model=runtime_status.model,
    ))
    line, details = to_plain_text(ui._composer_status(40)).splitlines()
    assert line.startswith("  Coordinator") and line.rstrip().endswith("openai/gpt-5.5")
    assert "Auto-review" in details
    assert ui._terminal_width(line) == ui._terminal_width(details) == 40


def test_login_recording_and_unavailable_hints_stay_english(language, monkeypatch):
    language[0] = "zh"
    status = SimpleNamespace(permission_mode="auto-review")
    context = SimpleNamespace(mode="solo", project=None, model=None, status=lambda: status)
    monkeypatch.setattr(ui, "status_context", context)
    terminal = ui.TerminalInterface(lambda _: None)
    try:
        assert to_plain_text(terminal._bottom_toolbar()).splitlines()[0].rstrip().endswith("/login to start")
        terminal._recording_stop = ui.Event()
        terminal._recording_seconds = 30
        lines = to_plain_text(terminal._bottom_toolbar()).splitlines()
        assert [line.strip() for line in lines] == ["Recording (30s limit)", "Finish (Enter)   Cancel (Esc)"]
        terminal._recording_stop = None
        monkeypatch.setattr(ui, "status_context", object())
        assert to_plain_text(terminal._bottom_toolbar()).strip() == "Runtime status unavailable"
    finally:
        terminal.close()


def test_footer_shows_known_usage_and_keys_for_the_current_input(monkeypatch):
    status = SimpleNamespace(
        permission_mode="default", provider="local", model="custom",
        estimated_input_tokens=1234, context_window=None,
    )
    context = SimpleNamespace(mode="solo", project=None, model=object(), status=lambda: status)
    monkeypatch.setattr(ui, "status_context", context)
    terminal = ui.TerminalInterface(lambda _: None)
    try:
        def details():
            return to_plain_text(terminal._bottom_toolbar()).splitlines()[-1].strip()

        assert details().endswith("1.2k · Token limit unknown")
        assert "%" not in details()
        terminal._waiting = "Waiting"
        assert details().endswith("Cancel (Esc)") and "Shift+Tab" not in to_plain_text(terminal._bottom_toolbar())
        terminal._waiting = None
        terminal._input_request = ui.Queue()
        assert details().endswith("Confirm (Enter)  Back (Esc)")
        terminal._input_request = None
        assert details().startswith("Permissions: Approval (Shift+Tab)")
        terminal._quiet_input = True
        assert not terminal._bottom_toolbar()
    finally:
        terminal.close()


def test_localized_card_names_keep_role_styles(language, monkeypatch):
    language[0] = "zh"
    terminal = ui.TerminalInterface(lambda _message: None)
    monkeypatch.setattr(ui, "active_terminal", terminal)
    ui.print_user_message("请求")
    ui.print_info("信息")
    ui.print_error("错误内容")
    ui.print_warning("警告内容")

    assert [card.name for card in terminal.cards] == ["你", "系统", "错误", "警告"]
    assert {"class:user-message", "class:error", "class:warning"} <= {
        style for style, _ in terminal.transcript.formatted()
    }
    assert terminal.transcript.render().startswith("  你  请求")
    language[0] = "en"
    rendered = terminal.transcript.render()
    assert rendered.startswith("  You  请求")
    assert "◇ 信息" in rendered and "╴ System ╶" not in rendered
    assert "┃ Error  错误内容" in rendered and "┃ Warning  警告内容" in rendered


@pytest.mark.parametrize("locale,label", [("zh", "你"), ("en", "You")])
@pytest.mark.parametrize("width", [12, 40, 80, 120])
def test_role_band_wraps_by_display_width_and_keeps_speaker_after_folding(language, locale, label, width):
    language[0] = locale
    transcript = ui.Transcript()
    question = "窄屏测试e\u0301" * 8
    transcript.add_message("user", "You", question)
    transcript.begin_turn()
    tool = transcript.add_tool_call("read", {"path": "ui.py"})
    transcript.finish_tool_call(tool, ok=True)
    transcript.add_message("agent", "DeepSeek", "可以。")
    transcript.finish_turn(4.5)
    fragments = transcript.formatted(width)
    content = [text.rstrip("\n") for style, text in fragments if style == "class:user-message"]
    assert "".join(part.rstrip() for part in content) == question
    lines = "".join(text for _, text in fragments).splitlines()
    assert lines[0].startswith(f"  {label}  ")
    assert all(ui._terminal_width(line) == min(width, ui.MAX_CARD_WIDTH) for line in lines[:len(content)])
    assert all(ui._terminal_width(line) <= width for line in lines)
    if width >= 40:
        header = lines[len(content) + 1]
        assert header.startswith("  DeepSeek ─") and "Ctrl+O" in header
        assert lines[len(content) + 2] == "  可以。"


@pytest.mark.parametrize("columns", [40, 56, 100])
def test_existing_terminal_renders_language_changes_and_chinese_borders(columns, language, runtime_status, monkeypatch):
    async def exercise():
        terminal = ui.TerminalInterface(lambda _message: None)
        monkeypatch.setattr(ui, "active_terminal", terminal)
        task = asyncio.create_task(terminal.app.run_async(set_exception_handler=False))
        try:
            await until(lambda: any("ask or /command" in line for line in screen_lines(terminal)))
            footer = screen_lines(terminal)[-2:]
            assert footer[-1].startswith("  Approval" if columns == 40 else "  Permissions: Approval")
            language[0] = "zh"
            ui.print_info("中文消息和 e\u0301 组合字符 " * 8)
            terminal.app.invalidate()
            await until(lambda: any("提问或输入 /命令" in line for line in screen_lines(terminal)))
            lines = screen_lines(terminal)
            assert lines[-2:] == footer
            assert any("╴ 系统 ╶" in line for line in lines)
            assert all(ui._terminal_width(line) <= columns for line in lines)
            transcript = lines[:terminal.output.render_info.window_height]
            card_lines = [line for line in transcript if "╴ 系统 ╶" in line or line.startswith(("│ ", "╰─"))]
            assert all(ui._fit_terminal_width(line, min(ui.MAX_CARD_WIDTH, columns - 1)).endswith(("╮", "│", "╯")) for line in card_lines)
            language[0] = "en"
            terminal.app.invalidate()
            await until(lambda: any("ask or /command" in line for line in screen_lines(terminal)))
            assert screen_lines(terminal)[-2:] == footer
            assert any("╴ System ╶" in line for line in screen_lines(terminal))
        finally:
            terminal.app.exit()
            await asyncio.wait_for(task, 5)

    with create_pipe_input() as pipe:
        output = Vt100_Output(StringIO(), lambda: Size(rows=24, columns=columns))
        with create_app_session(input=pipe, output=output):
            asyncio.run(exercise())


@pytest.mark.parametrize("width", [40, 56, 100])
@pytest.mark.parametrize("description", ["语音输入：录音并转换成可编辑文本" * 8, "Record audio and transcribe into your editable draft " * 8])
def test_selection_keeps_long_labels_on_one_display_line(width, description):
    terminal = ui.TerminalInterface(lambda _message: None)
    terminal._selection = ui.SelectionSurface(
        "增强能力 Enhancement modules " * 8,
        (("voice", "voice  " + description), ("next", "next  下一个模块")),
        ui.Queue(maxsize=1),
        scroll_position=0,
        group_by_prefix=False,
    )

    rendered = "".join(text for _style, text in terminal._main_panel(width))
    lines = rendered.splitlines()

    assert len(lines) == 4
    assert lines[2].startswith("› voice")
    assert lines[2].endswith("…")
    assert all(ui._terminal_width(line) <= width for line in lines)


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


@pytest.mark.parametrize("locale", ["en", "zh"])
@pytest.mark.parametrize("long_labels", [False, True])
def test_busy_coordinator_keeps_both_status_rows_below_the_input_after_resize(
    locale, long_labels, language, runtime_status, monkeypatch,
):
    language[0] = locale
    runtime_status.permission_mode = "auto-review"
    runtime_status.context_usage["estimated_input_tokens"] = 15_420
    project = SimpleNamespace(active_count=128 if long_labels else 3)
    if long_labels:
        runtime_status.model.provider_id = "很长的服务商名称" * 10
        runtime_status.model.model = "中文模型e\u0301🚀" * 24 + "\nother"
        runtime_status.permission_mode = "full-access"
    monkeypatch.setattr(ui, "status_context", SimpleNamespace(
        status=runtime_status.status, project=project, mode="coordinator", model=runtime_status.model,
    ))
    size = [Size(rows=16, columns=80)]

    async def exercise(pipe):
        terminal = ui.TerminalInterface(lambda _: pytest.fail("A resize must not submit a draft"))
        task = asyncio.create_task(terminal.app.run_async(set_exception_handler=False))
        try:
            await until(lambda: terminal.app.is_running)
            pipe.send_text("未发送")
            for width in (80, 40, 24, 39, 56, 100, 40, 80):
                size[0] = Size(rows=16, columns=width)
                terminal.app.invalidate()
                await until(lambda: terminal.output.render_info.window_width == width - 1
                            and "未发送" in screen_lines(terminal)[-4])
                assert terminal.output.render_info.window_height == 11
                top, draft, bottom, footer, details = screen_lines(terminal)[-5:]
                assert top == "╭" + "─" * (width - 2) + "╮"
                assert draft.startswith("│ ❯ 未发送") and bottom == "╰" + "─" * (width - 2) + "╯"
                assert f"({project.active_count})" in footer or f"{project.active_count} active" in footer
                assert "Coordinator" in footer
                if long_labels:
                    assert "Full access" in details
                    if width >= 56:
                        assert "中文模型" in footer and "…" in footer
                else:
                    assert "Auto-review" in details
                    if width >= 40:
                        assert footer.rstrip().endswith("deepseek/v4-flash")
                assert "200k" in details
                assert all(row.count("(") == row.count(")") for row in (footer, details))
                assert ("(Ctrl+T)" in footer) == (width >= 64)
                assert ("(Shift+Tab)" in details) == (width >= 64)
                if width >= 80:
                    assert details.rstrip().endswith("15.4k/200k (7.7%)")
                    assert footer.startswith("  Mode: Coordinator (Ctrl+T)")
                    assert details.startswith("  Permissions: ")
                assert all(ui._terminal_width(line) == width for line in (top, draft, bottom, footer, details))
        finally:
            terminal.app.exit()
            await asyncio.wait_for(task, 5)

    with create_pipe_input() as pipe:
        output = Vt100_Output(StringIO(), lambda: size[0])
        with create_app_session(input=pipe, output=output):
            asyncio.run(exercise(pipe))


def test_chinese_selection_renders_one_row_per_option_after_resize(language, runtime_status):
    language[0] = "zh"
    size = [Size(rows=18, columns=100)]

    async def exercise(pipe):
        terminal = ui.TerminalInterface(lambda _message: None)
        terminal.app.ttimeoutlen = 0.01
        task = asyncio.create_task(terminal.app.run_async(set_exception_handler=False))
        options = tuple((f"module-{i:02d}", f"module-{i:02d}  " + "录音并转换为可编辑的文本" * 12) for i in range(30))
        choice = None

        def select():
            try:
                return terminal.request_select("增强能力", options, initial_value="module-29", group_by_prefix=False)
            except KeyboardInterrupt:
                return None

        try:
            await until(lambda: terminal.app.is_running)
            choice = asyncio.create_task(asyncio.to_thread(select))
            for width in (100, 40, 56, 100):
                size[0] = Size(rows=18, columns=width)
                terminal.app.invalidate()
                await until(lambda: terminal.output.render_info is not None
                            and terminal.output.render_info.window_width == width - 1
                            and any("› module-29" in line for line in screen_lines(terminal)))
                info = terminal.output.render_info
                assert all(info.get_height_for_line(line) == 1 for line in range(info.content_height))
                assert any("筛选:" in line for line in screen_lines(terminal))
                assert "Confirm (Enter)   Back (Esc)" in screen_lines(terminal)[-1]
                assert all(ui._terminal_width(line) <= width for line in screen_lines(terminal))
            language[0] = "en"
            terminal.app.invalidate()
            await until(lambda: any("Filter:" in line for line in screen_lines(terminal)))
            assert any("Back (Esc)" in line for line in screen_lines(terminal))
            pipe.send_text("\x1b[A")
            await until(lambda: any("› module-28" in line for line in screen_lines(terminal)))
            pipe.send_text("module-03")
            await until(lambda: any("› module-03" in line for line in screen_lines(terminal)))
            pipe.send_text("\r")
            assert await asyncio.wait_for(choice, 5) == "module-03"
        finally:
            terminal._cancel_requests()
            terminal.app.exit()
            await asyncio.wait_for(task, 5)
            if choice is not None:
                await asyncio.gather(choice, return_exceptions=True)

    with create_pipe_input() as pipe:
        output = Vt100_Output(StringIO(), lambda: size[0])
        with create_app_session(input=pipe, output=output):
            asyncio.run(exercise(pipe))


@pytest.mark.parametrize("locale", ["en", "zh"])
def test_standalone_module_list_has_one_output_line_at_40_columns(locale, language, monkeypatch):
    language[0] = locale
    output = StringIO()
    monkeypatch.setattr(ui, "active_terminal", None)
    monkeypatch.setattr(ui, "console", Console(file=output, width=40))

    assert modules.main(["list"]) == 0

    lines = output.getvalue().splitlines()
    assert len(lines) == 1
    assert lines[0].startswith("voice-input  ")
    assert ui._terminal_width(lines[0]) <= 40
    if locale == "en":
        assert lines[0].endswith("…")
    else:
        assert lines[0] == "voice-input  将语音转写到草稿"


@pytest.mark.parametrize("locale", ["en", "zh"])
def test_module_list_stays_borderless_and_one_line_per_entry_after_resize(locale, language, runtime_status, monkeypatch):
    language[0] = locale
    size = [Size(rows=18, columns=100)]
    context = SimpleNamespace(
        capability_status=lambda: [{"name": "custom-中文-extension", "enabled": True}],
    )

    async def exercise():
        terminal = ui.TerminalInterface(lambda _message: None)
        monkeypatch.setattr(ui, "active_terminal", terminal)
        task = asyncio.create_task(terminal.app.run_async(set_exception_handler=False))
        try:
            await until(lambda: terminal.app.is_running)
            handle_module_command(["list"], context)
            for width in (100, 40, 56, 100):
                size[0] = Size(rows=18, columns=width)
                terminal.app.invalidate()
                await until(lambda: terminal.output.render_info is not None
                            and terminal.output.render_info.window_width == width - 1
                            and any(line.startswith("custom-中文-extension") for line in screen_lines(terminal)))
                info = terminal.output.render_info
                assert info.content_height == 3  # Two entries and the final newline.
                assert all(info.get_height_for_line(line) == 1 for line in range(info.content_height))
                lines = screen_lines(terminal)
                assert len([line for line in lines if line.startswith(("voice-input", "custom-中文-extension"))]) == 2
                assert not any("╭" in line or "╰" in line for line in lines[:info.window_height])
                assert all(ui._terminal_width(line) <= width for line in lines)
                if width == 40:
                    assert any("…" in line for line in lines if line.startswith("custom-中文-extension"))
                elif width == 100:
                    expected = "Extension installed in this environment" if locale == "en" else "当前环境中已安装的扩展"
                    assert any(expected in line for line in lines)
        finally:
            terminal.app.exit()
            await asyncio.wait_for(task, 5)

    with create_pipe_input() as pipe:
        output = Vt100_Output(StringIO(), lambda: size[0])
        with create_app_session(input=pipe, output=output):
            asyncio.run(exercise())
