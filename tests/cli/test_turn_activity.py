"""Full-screen turns keep their evidence without rerunning a tool on expansion."""

import asyncio
import os
from io import StringIO

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.data_structures import Size
from prompt_toolkit.formatted_text import to_plain_text
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.vt100 import Vt100_Output

from penhin_code.cli import main, ui
from tests.helpers import call, text
from tests.terminal import screen_lines, until


@pytest.mark.parametrize("lang,elapsed,label", [
    ("zh", 0.01, "用时 <0.1 秒"),
    ("en", 0.05, "Worked for <0.1s"),
    ("zh", 1.23, "用时 1.2 秒"),
    ("en", 59.96, "Worked for 1m"),
    ("zh", 60, "用时 1 分"),
    ("en", 65.2, "Worked for 1m 5s"),
    ("zh", 3599.9, "用时 1 小时"),
    ("en", 3661, "Worked for 1h 1m"),
])
def test_duration_uses_at_most_two_units(monkeypatch, lang, elapsed, label):
    monkeypatch.setattr(ui, "get_language", lambda: lang)
    assert ui.TurnActivity([], elapsed).label() == label


def test_live_command_folds_after_answer_and_ignores_approval_time(make_runner, monkeypatch):
    terminal = ui.TerminalInterface(lambda _: pytest.fail("should not submit"))
    adapter = main.TerminalAgentAdapter()
    clock = iter((10, 12, 100, 103))
    monkeypatch.setattr(main, "monotonic", lambda: next(clock))
    seen = []

    def observe(kind, **payload):
        adapter.emit(kind, **payload)
        if kind == "tool_output":
            seen.append(terminal.transcript.render())

    runner, provider = make_runner(
        text("Checking now") + call("bash", {"command": "printf command-output"}),
        text("The check is complete"), on_event=observe,
    )
    monkeypatch.setattr(ui, "active_terminal", terminal)
    monkeypatch.setattr(ui, "status_context", runner)

    def approve(request):
        assert request.kind == "tool_approval"
        assert "Checking now" in terminal.transcript.render()
        assert "Ctrl+O" not in terminal.transcript.render()
        return "1"

    monkeypatch.setattr(adapter, "answer", approve)
    ui.print_user_message("Run the check")
    assert main.drive_session(runner, "Run the check", adapter=adapter).status == "complete"
    assert any("running" in line and line.count("command-output") == 2 for line in seen)
    closed = terminal.transcript.render()
    assert "Run the check" in closed and "The check is complete" in closed
    assert "1 command · 5s" in closed and "Ctrl+O" in closed
    header = next(line for line in closed.splitlines() if "Ctrl+O" in line)
    speaker = terminal.cards[-1].name
    assert header.startswith(f"  {speaker} ─") and "▸" in header
    assert not any(s in closed for s in ("Checking now", "command-output", "Turn ended", "tok"))
    terminal._main_panel()
    terminal._toggle_activity(next(iter(terminal._activity_rows)))
    opened = terminal.transcript.render()
    assert "Collapse (Ctrl+O)" in opened
    assert opened.count("command-output") == 2
    assert "  Activity ─" in opened and f"  {speaker} ─" in opened
    assert "Checking now" in opened and "Commands: 1 recorded" in opened
    assert opened.count("The check is complete") == 1
    assert len(provider.requests) == 2
    assert len(runner.report.summary()["commands"]) == 1


def test_stopped_run_is_not_folded_into_a_later_turn():
    transcript = ui.Transcript()
    transcript.begin_turn()
    failed = transcript.add_tool_call("bash", {"command": "earlier-command"})
    transcript.finish_tool_call(failed, ok=False)
    transcript.finish_turn(None)
    transcript.begin_turn()
    step = transcript.add_tool_call("read", {"path": "private-path"})
    transcript.finish_tool_call(step, ok=True)
    transcript.add_message("user", "You", "queued question")
    transcript.update_thread("other", "Running", "other work", "running")
    transcript.add_message("warning", "Warning", "save error")
    transcript.add_message("agent", "Penhin", "final reply")
    transcript.finish_turn(3)
    rendered = transcript.render()
    assert "private-path" not in rendered
    assert all(s in rendered for s in ("earlier-command", "queued question", "other work", "save error", "final reply"))


def test_no_extra_report_or_empty_toggle_for_plain_chat(make_runner, monkeypatch):
    adapter = main.TerminalAgentAdapter()
    runner, _ = make_runner(text("hello"), on_event=adapter.emit)
    terminal = ui.TerminalInterface(lambda _: None)
    monkeypatch.setattr(ui, "active_terminal", terminal)
    monkeypatch.setattr(ui, "status_context", runner)
    main.drive_session(runner, "hi", adapter=adapter)
    assert [card.kind for card in terminal.cards] == ["agent"]
    assert "hello" in terminal.transcript.render()
    assert "Ctrl+O" not in terminal.transcript.render()


def test_invalid_edit_is_counted_without_rendering_unvalidated_input(tmp_path, make_runner, monkeypatch):
    terminal = ui.TerminalInterface(lambda _: None)
    monkeypatch.setattr(ui, "active_terminal", terminal)
    adapter = main.TerminalAgentAdapter()
    runner, _ = make_runner(
        call("edit", {"path": "a", "old": "a", "new_string": "private replacement"}),
        text("Could not edit"), on_event=adapter.emit,
    )
    main.drive_session(runner, "edit", adapter=adapter)
    assert "1 failed" in terminal.transcript.render()
    terminal.cards[-1].activity.expanded = True
    opened = terminal.transcript.render()
    assert "Invalid arguments" in opened and "edit" in opened
    assert "private replacement" not in opened and not (tmp_path / "a").exists()


@pytest.mark.skipif(os.name != "posix", reason="POSIX shell exit status syntax")
def test_shell_exit_does_not_certify_the_earlier_command(make_runner, monkeypatch):
    terminal = ui.TerminalInterface(lambda _: None)
    monkeypatch.setattr(ui, "active_terminal", terminal)
    adapter = main.TerminalAgentAdapter()
    runner, _ = make_runner(
        call("bash", {"command": '(exit 2); echo "exit=$?"'}),
        text("The check failed"), on_event=adapter.emit, mode="full-access",
    )
    main.drive_session(runner, "check", adapter=adapter)
    assert runner.report.summary()["commands"][0]["returncode"] == 0
    terminal.cards[-1].activity.expanded = True
    opened = terminal.transcript.render()
    assert "exit=2" in opened and "Shell exit 0" in opened and "✓ Bash" not in opened


def test_edit_activity_shows_targets_instead_of_snapshots_or_old_source():
    transcript = ui.Transcript()
    card = transcript.add_tool_call("edit", {
        "edits": [{"path": "ui.py", "snapshot_id": "internal", "old": "old code\n" * 30, "new": "changes"}],
        "creates": [{"path": "test_time.py", "content": "test content"}],
    })
    transcript.finish_tool_call(card, ok=True)
    visible = transcript.render()
    assert "ui.py" in visible and "test_time.py" in visible
    assert not any(value in visible for value in ("internal", "old code", "test content"))


def test_expanded_command_retains_bounded_output_beyond_live_preview():
    transcript = ui.Transcript()
    transcript.begin_turn()
    tool = transcript.add_tool_call("bash", {"command": "check"})
    transcript.append_tool_output(tool, "\n".join(f"result-{i}" for i in range(20)))
    assert "result-19" in transcript.render() and "result-0" not in transcript.render()
    transcript.finish_tool_call(tool, ok=True)
    answer = transcript.add_message("agent", "Penhin", "All checked")
    transcript.finish_turn(65)
    assert "result-" not in transcript.render()
    answer.activity.expanded = True
    assert "result-0" in transcript.render() and "result-19" in transcript.render()


def test_report_save_error_remains_visible_when_activity_is_folded(monkeypatch):
    terminal = ui.TerminalInterface(lambda _: None)
    monkeypatch.setattr(ui, "active_terminal", terminal)
    transcript = terminal.transcript
    transcript.begin_turn()
    tool = transcript.add_tool_call("bash", {"command": "build-command"})
    transcript.finish_tool_call(tool, ok=True)
    transcript.add_message("agent", "Penhin", "Done")
    main.TerminalAgentAdapter().emit(
        "run_summary", summary={"status": "complete", "save_error": "disk unavailable"}
    )
    transcript.finish_turn(2)
    assert "disk unavailable" in transcript.render() and "build-command" not in transcript.render()


@pytest.mark.parametrize("width", [40, 80])
def test_task_status_columns_align_and_keep_detail_text(width):
    transcript = ui.Transcript()
    transcript.update_thread("a", "◇ Waiting for an answer", "Review", "waiting")
    transcript.update_thread("b", "◉ Running", "Tests\nReading logs", "running",
                             expanded=True, details="Long output " * 8)
    rendered = to_plain_text(transcript.formatted(width))
    lines = rendered.splitlines()
    assert all(ui._terminal_width(line) <= width for line in lines)
    name_columns = [ui._terminal_width(line.split(name)[0]) for name in ("Review", "Tests")
                    for line in lines if name in line]
    assert len(name_columns) == 2 and name_columns[0] == name_columns[1]
    assert rendered.replace("\n", "").replace(" ", "").count("Longoutput") == 8


def test_narrow_screen_shows_command_before_approval_then_folds_it(make_runner, monkeypatch):
    adapter = main.TerminalAgentAdapter()
    runner, provider = make_runner(call("bash", {"command": "printf check-this"}), text("Verified"), on_event=adapter.emit)

    async def exercise(pipe):
        terminal = ui.TerminalInterface(lambda _: pytest.fail("unexpected prompt"))
        monkeypatch.setattr(ui, "active_terminal", terminal)
        monkeypatch.setattr(ui, "status_context", runner)
        task = asyncio.create_task(terminal.app.run_async(set_exception_handler=False))
        try:
            await until(lambda: terminal.app.is_running)
            pipe.send_text("preserve me")
            await until(lambda: terminal.composer.text == "preserve me")
            run = asyncio.create_task(asyncio.to_thread(main.drive_session, runner, "check", adapter=adapter))
            await until(lambda: terminal._selection is not None)
            assert terminal._selection.inline
            await until(lambda: "printf check-this" in "\n".join(screen_lines(terminal)))
            assert len(provider.requests) == 1
            pipe.send_text("1\r")
            assert (await asyncio.wait_for(run, 5)).status == "complete"
            await until(lambda: "Ctrl+O" in "\n".join(screen_lines(terminal)))
            assert "check-this" not in terminal.transcript.render()
            assert terminal.composer.text == "preserve me"
            pipe.send_text("\x0f")
            await until(lambda: "printf check-this" in terminal.transcript.render())
            assert len(provider.requests) == 2
        finally:
            terminal.close()
            terminal.app.exit()
            await asyncio.wait_for(task, 5)

    with create_pipe_input() as pipe:
        output = Vt100_Output(StringIO(), lambda: Size(rows=18, columns=40))
        with create_app_session(input=pipe, output=output):
            asyncio.run(exercise(pipe))


def test_keyboard_and_mouse_toggle_separate_turns_without_touching_draft(monkeypatch):
    monkeypatch.setattr(ui, "get_language", lambda: "zh")

    async def exercise(pipe):
        terminal = ui.TerminalInterface(lambda _: pytest.fail("toggle submitted a draft"))
        history = terminal.transcript
        for n in (1, 2):
            history.add_message("user", "你", f"问题 {n}")
            history.begin_turn()
            card = history.add_tool_call("read", {"path": f"file-{n}.py"})
            history.finish_tool_call(card, ok=True)
            history.add_message("agent", "Penhin", f"回答 {n}")
            history.finish_turn(n)
        task = asyncio.create_task(terminal.app.run_async(set_exception_handler=False))
        try:
            await until(lambda: any("用时 2 秒" in row for row in screen_lines(terminal)))
            pipe.send_text("草稿\x0f")
            await until(lambda: any("file-2.py" in row for row in screen_lines(terminal)))
            assert "file-1.py" not in history.render()
            first = next(i for i, row in enumerate(screen_lines(terminal), 1) if "用时 1 秒" in row)
            pipe.send_text(f"\x1b[<0;3;{first}M\x1b[<0;3;{first}m")
            await until(lambda: "file-1.py" in history.render())
            assert "file-2.py" in history.render()
            pipe.send_text("\x0f")
            await until(lambda: "file-2.py" not in history.render())
            assert "file-1.py" in history.render()
            assert terminal.composer.text == "草稿"
            assert terminal.app.layout.current_control is terminal.composer.control
        finally:
            terminal.app.exit()
            await asyncio.wait_for(task, 5)

    with create_pipe_input() as pipe:
        output = Vt100_Output(StringIO(), lambda: Size(rows=24, columns=60))
        with create_app_session(input=pipe, output=output):
            asyncio.run(exercise(pipe))
