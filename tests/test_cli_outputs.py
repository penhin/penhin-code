"""Saved output browsing stays local and follows real storage pagination."""

from types import SimpleNamespace
import asyncio
from io import StringIO

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.vt100 import Vt100_Output

from penhin_code.cli import outputs
from penhin_code.cli.commands.session import handle_changes_command
from penhin_code.infrastructure import config
from penhin_code.result import Result
from penhin_code.tools.workspace import Workspace


@pytest.fixture
def display(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "config.json")
    messages, errors = [], []
    monkeypatch.setattr(outputs.ui, "print_info", messages.append)
    monkeypatch.setattr(outputs.ui, "print_error", errors.append)
    monkeypatch.setattr(outputs.ui, "prompt_plan_choice", lambda *_: "")
    return SimpleNamespace(messages=messages, errors=errors)


def test_saved_unicode_output_pages_follow_returned_byte_offsets(
    tmp_path, monkeypatch, display
):
    workspace = Workspace(tmp_path)
    # The first page cuts inside a Chinese code point; the store advances safely.
    text = "开" * 6000 + "\nlast\x1b[2J\x07"
    reference = workspace.outputs.save(text)["output"]
    offsets, selections = [], []
    read = workspace.outputs.read

    def read_page(reference, *, offset):
        offsets.append(offset)
        return read(reference, offset=offset)

    def select(message, options):
        selections.append((message, options))
        return "next" if len(options) == 2 else ""

    monkeypatch.setattr(workspace.outputs, "read", read_page)
    monkeypatch.setattr(outputs.ui, "prompt_plan_choice", select)
    outputs.view_output(SimpleNamespace(workspace=workspace), reference)

    assert offsets == [0, 16002]
    assert selections == [
        ("Read more output", (("", "Back"), ("next", "Next page"))),
        ("End of saved output.", (("", "Back"),)),
    ]
    assert display.messages[1] + display.messages[3] == outputs.terminal_text(text)
    assert not display.errors


@pytest.mark.parametrize("cancel", ["back", "escape"])
def test_pagination_can_stop_without_reading_more(tmp_path, monkeypatch, display, cancel):
    workspace = Workspace(tmp_path)
    reference = workspace.outputs.save("a" * 18000)["output"]
    offsets = []
    read = workspace.outputs.read

    def read_page(reference, *, offset):
        offsets.append(offset)
        return read(reference, offset=offset)

    def select(*args, **kwargs):
        if cancel == "escape":
            raise KeyboardInterrupt()
        return ""

    monkeypatch.setattr(workspace.outputs, "read", read_page)
    monkeypatch.setattr(outputs.ui, "prompt_plan_choice", select)
    outputs.view_output(SimpleNamespace(workspace=workspace), reference)
    assert offsets == [0]
    assert not display.errors


@pytest.mark.parametrize(
    ("language", "empty_message", "error_prefix"),
    [
        ("en", "Saved output is empty.", "Unable to read saved output:"),
        ("zh", "已保存的输出为空。", "无法读取已保存的输出："),
    ],
)
def test_empty_and_unavailable_outputs_wait_for_back_without_another_page(
    tmp_path, monkeypatch, display, language, empty_message, error_prefix
):
    config.set_language(language)
    workspace = Workspace(tmp_path)
    reference = workspace.outputs.save("")["output"]
    runner = SimpleNamespace(workspace=workspace)
    choices = []

    def acknowledge(message, options):
        choices.append(options)
        return ""

    monkeypatch.setattr(outputs.ui, "prompt_plan_choice", acknowledge)

    outputs.view_output(runner, reference)
    outputs.view_output(runner, "output:" + "0" * 32)

    assert display.messages == [empty_message]
    assert len(display.errors) == 1
    assert display.errors[0].startswith(error_prefix)
    assert choices == [(("", "返回" if language == "zh" else "Back"),)] * 2


def test_browser_uses_persisted_report_outputs_and_never_invokes_model(
    make_runner, monkeypatch, display
):
    runner, provider = make_runner()
    first = runner.workspace.outputs.save("command output")
    empty = runner.workspace.outputs.save("")
    result = runner.workspace.outputs.save("tool result")
    runner.report.start()
    runner.report.record("commands", {
        "command": "pytest\n-q\x07", "outputs": [first, empty],
    })
    runner.report.record("outputs", first)  # Duplicate references have one menu entry.
    runner.report.record("outputs", result)
    resumed, resumed_provider = make_runner(session_id=runner.session.core.id)
    choices = []
    answers = iter([first["output"], result["output"], ""])

    def select(message, options, **kwargs):
        choices.append(options)
        assert kwargs == {"initial_value": "", "group_by_prefix": False}
        return next(answers)

    monkeypatch.setattr(outputs.ui, "prompt_select", select)
    outputs.browse_outputs(resumed)

    assert choices[0] == (
        (first["output"], "Command 1 · Output · pytest -q "),
        (result["output"], "Tool result 2"),
        ("", "Back"),
    )
    assert "command output" in display.messages
    assert "tool result" in display.messages
    assert not provider.requests
    assert not resumed_provider.requests
    assert runner.session.messages == []
    assert resumed.session.messages == []
    assert not display.errors


def test_no_saved_outputs_returns_without_prompting(monkeypatch, display):
    monkeypatch.setattr(outputs.ui, "prompt_select", lambda *_args, **_kwargs: pytest.fail("No saved output"))
    outputs.browse_outputs(object(), {"commands": [], "outputs": []})
    assert not display.messages
    assert not display.errors


def test_browser_cancel_does_not_read_output(monkeypatch, display):
    def cancel(*args, **kwargs):
        raise EOFError()

    monkeypatch.setattr(outputs.ui, "prompt_select", cancel)
    outputs.browse_outputs(object(), {"outputs": [{"output": "unused"}]})
    assert not display.messages
    assert not display.errors


def test_output_failure_removes_terminal_controls(monkeypatch, display):
    store = SimpleNamespace(read=lambda *_args, **_kwargs: Result.failure("missing\x1b\x07"))
    outputs.view_output(SimpleNamespace(workspace=SimpleNamespace(outputs=store)), "unused")
    assert display.errors == ["Unable to read saved output: missing  "]


def test_terminal_keeps_page_and_navigation_visible_until_back(tmp_path, monkeypatch):
    from tests.test_terminal_resilience import screen_lines, until

    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "config.json")
    workspace = Workspace(tmp_path)
    reference = workspace.outputs.save("first page\nlast page")["output"]
    read = workspace.outputs.read
    monkeypatch.setattr(
        workspace.outputs, "read",
        lambda reference, *, offset: read(reference, offset=offset, limit=10),
    )

    async def exercise(pipe):
        terminal = outputs.ui.TerminalInterface(lambda _: None)
        monkeypatch.setattr(outputs.ui, "active_terminal", terminal)
        app = asyncio.create_task(terminal.app.run_async(set_exception_handler=False))
        viewer = None
        try:
            await until(lambda: terminal.app.is_running)
            viewer = asyncio.create_task(asyncio.to_thread(
                outputs.view_output, SimpleNamespace(workspace=workspace), reference,
            ))
            await until(lambda: "Next page" in "\n".join(screen_lines(terminal)))
            screen = "\n".join(screen_lines(terminal))
            assert "first page" in screen
            assert "1. Back" in screen
            assert terminal._selection.inline
            assert terminal._selection.options[terminal._selection.selected][0] == ""

            pipe.send_text("2\r")
            await until(lambda: "End of saved output." in "\n".join(screen_lines(terminal)))
            screen = "\n".join(screen_lines(terminal))
            assert "last page" in screen
            assert "1. Back" in screen
            assert not viewer.done()
            assert terminal._selection.options == (("", "Back"),)
            pipe.send_text("\r")
            await asyncio.wait_for(viewer, 5)
        finally:
            terminal._cancel_requests()
            terminal.app.exit()
            await asyncio.wait_for(app, 5)
            if viewer is not None:
                await asyncio.gather(viewer, return_exceptions=True)

    with create_pipe_input() as pipe:
        output = Vt100_Output(StringIO(), lambda: Size(rows=24, columns=80))
        with create_app_session(input=pipe, output=output):
            asyncio.run(exercise(pipe))


@pytest.mark.parametrize("language", ["en", "zh"])
def test_changes_opens_browser_only_after_selecting_saved_output(
    monkeypatch, display, language
):
    config.set_language(language)
    summary = {"outputs": [{"output": "saved", "saved_bytes": 5}]}
    runner = SimpleNamespace(report=SimpleNamespace(summary=lambda: summary))
    opened, offers = [], []

    def choose(message, options):
        assert display.messages  # Print the report before offering navigation.
        offers.append(options)
        return "outputs"

    monkeypatch.setattr(outputs.ui, "prompt_plan_choice", choose)
    monkeypatch.setattr(outputs, "browse_outputs", lambda *args: opened.append(args))
    handle_changes_command([], SimpleNamespace(runner=runner))

    assert opened == [(runner, summary)]
    assert offers == [(
        ("", "返回" if language == "zh" else "Back"),
        ("outputs", "查看已保存输出" if language == "zh" else "View saved output"),
    )]


@pytest.mark.parametrize("cancel", [EOFError, KeyboardInterrupt])
def test_changes_cancel_keeps_report_without_opening_outputs(monkeypatch, display, cancel):
    summary = {"outputs": [{"output": "saved", "saved_bytes": 5}]}
    runner = SimpleNamespace(report=SimpleNamespace(summary=lambda: summary))

    def choose(*_):
        raise cancel()

    monkeypatch.setattr(outputs.ui, "prompt_plan_choice", choose)
    monkeypatch.setattr(outputs, "browse_outputs", lambda *_: pytest.fail("Cancelled"))
    handle_changes_command([], SimpleNamespace(runner=runner))
    assert display.messages
    assert not display.errors


def test_changes_without_saved_output_returns_after_report(monkeypatch, display):
    summary = {
        "status": "complete",
        "commands": [{
            "command": "true", "cancelled": False, "timeout": False, "returncode": 0,
            "outputs": [{"bytes": 0}],
        }],
    }
    runner = SimpleNamespace(report=SimpleNamespace(summary=lambda: summary))
    monkeypatch.setattr(outputs.ui, "prompt_plan_choice", lambda *_: pytest.fail("No output"))
    monkeypatch.setattr(outputs, "browse_outputs", lambda *_: pytest.fail("No output"))
    handle_changes_command([], SimpleNamespace(runner=runner))
    assert display.messages == ["Task: complete\nCommand [exit 0]: true"]
    assert not display.errors


def test_terminal_changes_report_stays_visible_and_back_reads_nothing(
    tmp_path, monkeypatch, make_runner
):
    from tests.test_terminal_resilience import screen_lines, until

    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "config.json")
    runner, provider = make_runner()
    saved = runner.workspace.outputs.save("evidence")
    runner.report.start()
    runner.report.record("changes", {
        "path": "note.txt", "operation": "modified", "preexisting_change": False,
    })
    runner.report.record("outputs", saved)
    monkeypatch.setattr(
        runner.workspace.outputs, "read", lambda *_args, **_kwargs: pytest.fail("Back must not read output"),
    )

    async def exercise(pipe):
        terminal = outputs.ui.TerminalInterface(lambda _: None)
        monkeypatch.setattr(outputs.ui, "active_terminal", terminal)
        app = asyncio.create_task(terminal.app.run_async(set_exception_handler=False))
        command = None
        try:
            await until(lambda: terminal.app.is_running)
            command = asyncio.create_task(asyncio.to_thread(
                handle_changes_command, [], runner.session,
            ))
            await until(lambda: "View saved output" in "\n".join(screen_lines(terminal)))
            screen = "\n".join(screen_lines(terminal))
            assert "modified: note.txt" in screen
            assert "1. Back" in screen
            assert terminal._selection.inline
            assert terminal._selection.options[terminal._selection.selected][0] == ""
            assert not command.done()
            pipe.send_text("\r")
            await asyncio.wait_for(command, 5)
            assert not provider.requests
            assert runner.session.messages == []
        finally:
            terminal._cancel_requests()
            terminal.app.exit()
            await asyncio.wait_for(app, 5)
            if command is not None:
                await asyncio.gather(command, return_exceptions=True)

    with create_pipe_input() as pipe:
        output = Vt100_Output(StringIO(), lambda: Size(rows=24, columns=80))
        with create_app_session(input=pipe, output=output):
            asyncio.run(exercise(pipe))
