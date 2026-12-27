"""Terminal cards show observed evidence and keep mouse actions local."""

import asyncio
from io import StringIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.data_structures import Size
from prompt_toolkit.formatted_text import to_plain_text
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.vt100 import Vt100_Output

from penhin_code.cli import main, reply, ui
from penhin_code.tools.workspace import Workspace
from tests.helpers import call, text
from tests.terminal import screen_lines, until


@pytest.mark.parametrize("width", [12, 24, 39, 60, 80])
def test_notices_and_markdown_respect_display_cells(width, monkeypatch):
    terminal = ui.TerminalInterface(lambda _: None)
    monkeypatch.setattr(ui, "active_terminal", terminal)
    ui.print_setting_change("mode", "Solo", "Coordinator")
    ui.print_setting_change("permissions", "Approval", "Auto-review")
    ui.print_setting_change("permissions", "Auto-review", "Full access")
    ui.print_setting_change("model", "DeepSeek", "GPT-5.4")
    for card in terminal.cards:
        card.created_at = "12:34"
    settings = terminal.transcript.formatted(width)
    lines = to_plain_text(settings).splitlines()
    if width >= 39:
        assert len(lines) == 4 and all(line.strip().startswith("◇ ") for line in lines)
        assert "Approval -> Auto-review" in lines[1]
        assert "Auto-review->Fullaccess" in lines[2].replace(" ", "")
    if width >= 60:
        assert all(line.endswith("12:34") for line in lines)
        assert ("class:warning", "Auto-review") in settings
        assert ("class:prompt-label", "Solo -> ") in settings
    ui.print_error("A long failure " * 5)
    ui.print_warning("Inspect the current revision")
    terminal.add_message("agent", "Penhin", """## 变更

**完成** *read* and `a.py`
1. 请看 [这里](src/cli/ui.py:12)
2. 修改 src/测试.py

```python
print("内容")
```

```diff
- old
+ new
```

&#27;[2J""")
    fragments = terminal.transcript.formatted(width)
    visible = to_plain_text(fragments)
    assert all(ui._terminal_width(line) <= width for line in visible.splitlines())
    assert not any(value in visible for value in ("**", "##", "`", "\x1b", "Rendering unavailable"))
    assert any("bold" in style and part == "完成" for style, part in fragments)
    assert any("pygments" in style for style, _ in fragments)
    assert any("underline" in style and part == "这里" for style, part in fragments)
    assert ("class:error", "- old") in fragments and ("class:success", "+ new") in fragments


def test_turn_uses_real_file_evidence_and_only_shows_confirmed_line_counts(tmp_path, make_runner, monkeypatch):
    (tmp_path / "one.py").write_text("old\n")
    (tmp_path / "two.py").write_text("pass\n")
    terminal = ui.TerminalInterface(lambda _: pytest.fail("unexpected prompt"))
    adapter = main.TerminalAgentAdapter()
    monkeypatch.setattr(ui, "active_terminal", terminal)
    runner, provider = make_runner(
        call("read", {"path": "one.py"}, "first") + call("read", {"path": "two.py"}, "second"),
        call("edit", {"path": "one.py", "old": "old", "new": "first\nsecond"}, "write"),
        text("**Done**"), on_event=adapter.emit, mode="full-access",
    )
    assert main.drive_session(runner, "change the file", adapter=adapter).status == "complete"
    visible = terminal.transcript.render()
    assert "2 files read · 1 file changed · +2 -1" in visible
    assert "one.py" not in visible and "passed" not in visible
    terminal.cards[-1].activity.expanded = True
    opened = terminal.transcript.render()
    assert "Read  one.py" in opened and "Read  two.py" in opened
    assert "Edit  one.py  +2 -1" in opened
    assert "snapshot_id" not in opened and "first\nsecond" not in opened
    assert len(provider.requests) == 3


def test_clicks_toggle_group_code_and_task_without_touching_composer(monkeypatch):
    opened = []

    def load(identifier):
        opened.append(identifier)
        return "Earlier conversation"

    async def exercise(pipe):
        terminal = ui.TerminalInterface(lambda _: pytest.fail("unexpected prompt"), thread_details=load)
        t = terminal.transcript
        t.update_thread("worker", "◉ Running", "Inspect login\nRunning tests", "running")
        for path in ("one.py", "two.py"):
            card = t.add_tool_call("read", {"path": path})
            t.finish_tool_call(card, ok=True, detail={"data": {"path": path, "snapshot_id": "opaque"}})
        code = "\n".join(f"row_{i} = {i}" for i in range(15))
        t.add_message("agent", "Penhin", f"```python\n{code}\n```\n\n[src](src/ui.py#L10)")
        monkeypatch.setattr(ui, "status_context", SimpleNamespace(workspace=object()))
        launch = Mock()
        monkeypatch.setattr(reply, "open_file", launch)
        task = asyncio.create_task(terminal.app.run_async(set_exception_handler=False))

        async def click(label):
            await until(lambda: any(label in row for row in screen_lines(terminal)))
            y, row = next((y, row) for y, row in enumerate(screen_lines(terminal), 1) if label in row)
            x = ui._terminal_width(row.partition(label)[0]) + 1
            pipe.send_text(f"\x1b[<0;{x};{y}M\x1b[<0;{x};{y}m")

        try:
            await until(lambda: terminal.app.is_running)
            pipe.send_text("草稿")
            await until(lambda: terminal.composer.text == "草稿")
            assert "row_14" not in t.render() and "one.py" not in t.render()
            await click("Read 2 files")
            await until(lambda: "one.py" in t.render())
            await click("Inspect login")
            await until(lambda: "Earlier conversation" in t.render())
            assert opened == ["worker"] and terminal.cards[0].thread_id == "worker"
            await click("15 lines")
            await until(lambda: "row_14" in t.render())
            await click("Collapse")
            await until(lambda: "row_14" not in t.render())
            await click("Inspect login")
            await until(lambda: not t.expanded("worker"))
            await click("src")
            await until(lambda: launch.called)
            launch.assert_called_once_with(ui.status_context.workspace, "src/ui.py#L10")
            assert terminal.composer.text == "草稿"
            assert terminal.app.layout.current_control is terminal.composer.control
        finally:
            terminal.app.exit()
            await asyncio.wait_for(task, 5)
            terminal.close()

    with create_pipe_input() as pipe:
        output = Vt100_Output(StringIO(), lambda: Size(rows=38, columns=80))
        with create_app_session(input=pipe, output=output):
            asyncio.run(exercise(pipe))


def test_file_clicks_are_limited_to_workspace_files(tmp_path, monkeypatch):
    workspace = Workspace(tmp_path / "project")
    workspace.root.mkdir()
    source = workspace.root / "example.py"
    source.write_text("hello")
    (workspace.root / ".env.test").write_text("private")
    (tmp_path / "outside.py").write_text("outside")
    (workspace.root / "link.py").symlink_to(tmp_path / "outside.py")
    launch = Mock()
    monkeypatch.setattr(reply.shutil, "which", lambda _: "/usr/bin/code")
    monkeypatch.setattr(reply.subprocess, "run", launch)
    reply.open_file(workspace, "example.py:3:2")
    assert launch.call_args.args[0] == ["/usr/bin/code", "--goto", f"{source}:3:2"]
    for target in ("../outside.py", ".env.test", "link.py", "missing.py", "https://example.com", "-test.py"):
        with pytest.raises(ValueError):
            reply.open_file(workspace, target)
    assert launch.call_count == 1


def test_failed_command_pages_saved_log_without_rerunning_it(tmp_path, monkeypatch):
    workspace = Workspace(tmp_path)
    monkeypatch.setattr(ui, "status_context", SimpleNamespace(workspace=workspace))
    log = workspace.outputs.save("a" * 15999 + "界last line")
    terminal = ui.TerminalInterface(lambda _: pytest.fail("unexpected prompt"))
    t = terminal.transcript
    card = t.add_tool_call("bash", {"command": "python -m pytest -q"})
    t.append_tool_output(card, "streamed output\n2 failed, 3 passed")
    t.finish_tool_call(card, ok=False, detail={"data": {"returncode": 1, "stdout_output": log}})
    assert "Command failed · Exit code 1" in t.render() and "2 failed, 3 passed" in t.render()
    assert "Saved output" in t.render() and log["output"] not in t.render()

    async def read_page(label):
        rows = t.formatted(action_handler=lambda original, kind, value: (original, kind, value))
        args = next(handler for _, part, *rest in rows if label in part for handler in rest)
        await terminal._load_card(*args)

    asyncio.run(read_page("Saved output"))
    assert card.log_page.text.endswith("界") and "Next page" in t.render()
    asyncio.run(read_page("Next page"))
    assert "last line" in t.render() and "Next page" not in t.render()
    asyncio.run(read_page("Previous page"))
    assert card.log_page.text.endswith("界")
    assert len(terminal.cards) == 1


@pytest.mark.parametrize(("summary", "count"), [
    (None, 1),
    ({}, 0),
    ({"commands": []}, 0),
    ({"commands": [{}, {}]}, 2),
])
def test_turn_counts_bash_steps_only_without_a_summary(summary, count):
    history = ui.Transcript()
    history.begin_turn()
    step = history.add_tool_call("bash", {"command": "check"})
    history.finish_tool_call(step, ok=False)
    if summary is not None:
        history.record_summary(summary)
    answer = history.add_message("agent", "Penhin", "Done")
    history.finish_turn(1)
    assert answer.activity.commands == count
    assert answer.activity.failures == 1


@pytest.mark.parametrize(("paths", "removed", "counts"), [
    (["b", "a"], 1, (4, 1)),
    (["a", "b"], None, None),
    (["a", "external"], 1, None),
    ([], 1, None),
])
def test_turn_counts_batch_lines_once_only_for_matching_net_changes(paths, removed, counts):
    history = ui.Transcript()
    history.begin_turn()
    batch = history.add_tool_call("edit", {"edits": [{"path": "a"}, {"path": "b"}]})
    history.finish_tool_call(batch, ok=True, detail={
        "data": {"change_set": [{"path": "a"}, {"path": "b"}]},
        "meta": {"lines_added": 4, "lines_removed": removed},
    })
    history.record_summary({"changes": [{"path": path} for path in paths]})
    answer = history.add_message("agent", "Penhin", "Done")
    history.finish_turn(1)
    assert answer.activity.changed == len(paths)
    assert answer.activity.line_counts == counts


def test_repeated_edits_do_not_inflate_the_turn_diff_or_imply_passing_tests():
    history = ui.Transcript()
    history.begin_turn()
    for name in ("write", "edit"):
        edit = history.add_tool_call(name, {"path": "same.py", "content": "file-body", "snapshot_id": "internal"})
        history.finish_tool_call(edit, ok=True, detail={
            "data": {"path": "same.py"}, "meta": {"lines_added": 4, "lines_removed": 1},
        })
    command = history.add_tool_call("bash", {"command": "echo hello"})
    history.finish_tool_call(command, ok=True, detail={"data": {"returncode": 0}})
    history.record_summary({"changes": [{"path": "same.py"}], "commands": [{"returncode": 0}]})
    answer = history.add_message("agent", "Penhin", "Done")
    history.finish_turn(3)
    closed = history.render()
    assert "1 file changed · 1 command · 3s" in closed
    assert "+8" not in closed and "passed" not in closed
    answer.activity.expanded = True
    assert history.render().count("+4 -1") == 2
    assert "file-body" not in history.render() and "internal" not in history.render()


def test_worker_elapsed_stops_while_waiting_and_when_complete(monkeypatch):
    history = ui.Transcript()
    clock = [5]
    monkeypatch.setattr(ui, "monotonic", lambda: clock[0])

    def publish(status, label, message=""):
        history.update_thread("id", label, "Login" + message, status)

    publish("running", "◉ Running", "\nChecking routes")
    clock[0] = 9
    assert "4s" in history.render()
    publish("approval", "◇ Awaiting approval")
    clock[0] = 45
    assert "4s" in history.render() and "Awaiting approval" in history.render()
    publish("running", "◉ Running")
    clock[0] = 48
    publish("complete", "● Turn ended", "\nFixed redirect")
    clock[0] = 500
    assert len(history.cards) == 1 and "Fixed redirect" in history.render()
    assert "7s" in history.render()


@pytest.mark.parametrize("width", [16, 40, 80])
def test_user_messages_have_one_blank_row_after_previous_content(monkeypatch, width):
    transcript = ui.Transcript()
    monkeypatch.setattr(ui, "active_terminal", transcript)
    ui.print_user_message("first")
    ui.print_info("Ready")
    ui.print_user_message("notice")
    ui.print_setting_change("mode", "Solo", "Coordinator")
    ui.print_user_message("mode")
    ui.print_info("a longer message that wraps\nsecond line")
    ui.print_user_message("box")
    transcript.add_message("agent", "Penhin", "Done")
    ui.print_user_message("reply")
    ui.print_user_message("queued")
    lines = to_plain_text(transcript.formatted(width)).splitlines()
    assert "first" in lines[0]
    for message in ("notice", "mode", "box", "reply", "queued"):
        row = next(i for i, line in enumerate(lines) if line.rstrip().endswith(message))
        assert lines[row - 1] == "" and lines[row - 2].strip()


def test_zero_exit_bash_shows_only_the_reported_shell_exit():
    transcript = ui.Transcript()
    card = transcript.add_tool_call("bash", {"command": "pytest | tail"})
    transcript.finish_tool_call(card, ok=True, detail={
        "data": {"returncode": 0}, "meta": {"code": "ok"},
    })
    rendered = transcript.render()
    assert "Shell exit 0" in rendered
    assert "Command failed" not in rendered and "✓" not in rendered
