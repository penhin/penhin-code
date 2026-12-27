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
from penhin_code import config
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
    resumed, resumed_provider = make_runner(session_id=runner.core.id)
    choices = []
    answers = iter([first["output"], result["output"], ""])

    def select(message, options, **kwargs):
        choices.append(options)
        assert kwargs == {"initial_value": "", "group_by_prefix": False}
        return next(answers)

    monkeypatch.setattr(outputs.ui, "prompt_select", select)
    outputs.browse_outputs(resumed)

    assert choices[0] == (
        (first["output"], "Command 1 (Output)  pytest -q "),
        (result["output"], "Tool result 2"),
        ("", "Back"),
    )
    assert "command output" in display.messages
    assert "tool result" in display.messages
    assert not provider.requests
    assert not resumed_provider.requests
    assert runner.messages == []
    assert resumed.messages == []
    assert not display.errors


def test_no_saved_outputs_returns_without_prompting(monkeypatch, display):
    monkeypatch.setattr(outputs.ui, "prompt_select", lambda *_args, **_kwargs: pytest.fail("No saved output"))
    outputs.browse_outputs(object(), {"commands": [], "outputs": []})
    assert not display.messages
    assert not display.errors


def test_finished_turn_has_a_compact_report_without_claiming_success(display):
    command = "python3 - <<'PY'\n" + "print('large script')\n" * 100 + "PY"
    summary = {
        "status": "complete",
        "changes": [{"path": "summary.json", "operation": "created", "preexisting_change": False}],
        "commands": [{"command": command, "cancelled": False, "timeout": False, "returncode": 0}],
        "failures": [{"tool": "bash", "error": "earlier failure"}],
    }
    compact = outputs.report_text(summary)
    assert "Turn ended" in compact
    assert "summary.json" in compact
    assert "earlier failure" not in compact
    assert "large script" not in compact
    assert "/report" not in compact
    assert len(compact.splitlines()) <= 6


def test_summary_reports_only_actual_exit_codes_without_test_pipeline_notes(monkeypatch):
    monkeypatch.setattr(outputs.ui, "get_language", lambda: "zh")
    summary = {"commands": [
        {"returncode": 0, "test_pipeline": True},
        {"returncode": 0},
        {"returncode": 2},
    ]}
    report = outputs.report_text(summary)
    assert "命令：共 3 条记录，2 条退出码为 0" in report
    assert "测试管道" not in report and "无法确认" not in report
    assert len(report.splitlines()) == 2


def test_report_keeps_command_positions_and_only_lists_explicit_comparisons(display):
    commands = [
        {"returncode": 0},
        {"returncode": 0, "timeout": True, "edited_files": "unknown"},
        {"returncode": 0, "cancelled": True},
    ]
    commands.extend({"call_id": "duplicate", "returncode": 1, "edited_files": "changed"} for _ in range(6))
    report = outputs.report_text({"status": "complete", "commands_before_last_edit": 1, "commands": commands})
    assert report.splitlines() == [
        "Turn ended",
        "Commands: 9 recorded, 1 exited with code 0",
        "8 ran after the last built-in edit (0 exited with code 0)",
        "Edited files changed after …, #5, #6, #7, #8, #9.",
        "Could not compare edited files after #2.",
    ]


def test_legacy_cli_zero_count_includes_false_but_not_a_missing_code(display):
    report = outputs.report_text({"commands": [{"returncode": False}, {}]})
    assert "Commands: 2 recorded, 1 exited with code 0" in report


@pytest.mark.parametrize("offset", [-1, 2, True])
def test_invalid_edit_offset_does_not_establish_command_order(display, offset):
    report = outputs.report_text({
        "commands_before_last_edit": offset,
        "commands": [{"returncode": 0, "edited_files": "changed"}],
        "changes": [{"path": "note", "operation": "modified", "preexisting_change": None}],
    })
    assert report.splitlines()[-1] == "The order of file changes and commands is unknown."
    assert "#" not in report


def test_report_shows_first_five_changes_in_report_order_with_existing_work_marked(display):
    changes = [
        {"path": path, "operation": "modified", "preexisting_change": path == "z"}
        for path in ("z", "a", "c", "b", "d", "e", "f")
    ]
    report = outputs.report_text({"status": "complete", "changes": changes})
    assert report.splitlines()[1:] == [
        "modified: z (already modified before this task)",
        "modified: a", "modified: c", "modified: b", "modified: d",
        "… and 2 more files",
    ]


def test_report_distinguishes_command_order_and_current_file_contents(monkeypatch):
    monkeypatch.setattr(outputs.ui, "get_language", lambda: "zh")
    summary = {
        "status": "complete",
        "commands_before_last_edit": 1,
        "commands": [{"returncode": 0}],
    }
    assert "最后一次内置编辑后未运行命令" in outputs.report_text(summary)
    summary["commands"].extend([
        {"returncode": 0, "edited_files": "changed"},
        {"returncode": 1, "edited_files": "unknown"},
        {"returncode": 0, "edited_files": "same", "command": "echo help"},
    ])
    report = outputs.report_text(summary)
    assert "最后一次内置编辑后运行了 3 条命令，2 条退出码为 0" in report
    assert "命令 #2 结束后有变化" in report
    assert "无法比对命令 #3" in report
    assert "通过" not in report and "echo help" not in report
    external = {"commands": [{"returncode": 0}], "changes": [
        {"operation": "modified", "path": "config", "preexisting_change": False},
    ]}
    assert "无法确定文件变动与命令的先后顺序" in outputs.report_text(external)
    external["edit_outcomes"] = {}
    assert "无法确定文件变动与命令的先后顺序" not in outputs.report_text(external)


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
    from tests.terminal import screen_lines, until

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
