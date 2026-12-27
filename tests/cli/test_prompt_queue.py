import json
from threading import Event

import pytest
from prompt_toolkit.formatted_text import to_plain_text

from penhin_code.agent.session import Steering
from penhin_code.cli import ui
from penhin_code.cli.commands import CommandRouter
from penhin_code.cli.main import _PromptQueue
from penhin_code.tools import files
from tests.helpers import Provider, call, results, text
from tests.terminal import run_project, screen_lines, until


def test_restore_all_returns_pending_messages_in_submission_order() -> None:
    queue = _PromptQueue()
    queue.submit("first")
    queue.submit("second")

    assert queue.restore_all() == [
        ui.PendingPrompt("first", follow_up=True), ui.PendingPrompt("second", follow_up=True),
    ]
    assert queue.restore_all() == []


def test_close_prevents_queued_or_late_prompts_from_starting():
    queue = _PromptQueue()
    queue.submit("queued")
    queue.close()
    queue.submit("late")
    assert queue.next() is None


def test_removal_targets_only_the_selected_undelivered_entry():
    queue = _PromptQueue()
    updates = queue.start_task()
    queue.submit("duplicate")
    queue.submit("middle", follow_up=True)
    queue.submit("duplicate", follow_up=True)
    (sent, _), (middle, _), (last, _) = queue.snapshot()
    assert queue.remove(middle) == ui.PendingPrompt("middle", follow_up=True)
    assert updates.take() == ["duplicate"]
    queue.submit("duplicate", urgent=True)
    assert queue.remove(sent) is None
    assert queue.remove(middle) is None
    assert updates.has_urgent()
    assert queue.take_latest() == ui.PendingPrompt("duplicate")
    assert not updates.has_urgent()
    assert queue.snapshot() == [(last, ui.PendingPrompt("duplicate", follow_up=True))]
    assert queue.next() == "duplicate"
    assert queue.remove(last) is None
    assert queue.take_latest() is None


def test_last_recall_uses_submission_time_even_after_steering_moves_to_the_front():
    queue = _PromptQueue()
    queue.start_task()
    queue.submit("next", follow_up=True)
    queue.submit("late")
    queue.submit("/help")
    (first, _), (late, _), (command, _) = queue.snapshot()
    queue.finish_task(completed=True)
    assert queue.remove(first) == ui.PendingPrompt("next", follow_up=True)
    assert queue.take_latest() == ui.PendingPrompt("/help", follow_up=True)
    assert queue.remove(command) is None
    assert queue.remove(late) == ui.PendingPrompt("late", follow_up=True)


@pytest.mark.parametrize("last_key,expected", [
    ("\x1b\r", ["First", "Last revised"]),
    ("\r", ["Last revised", "First"]),
])
def test_cancel_middle_then_edit_latest_preserves_priority(tmp_path, monkeypatch, last_key, expected):
    release = Event()

    def hold(_):
        assert release.wait(8)
        return text("Reviewed")

    primary = Provider(hold, text("Next"), text("Finished"))

    async def scenario(terminal, pipe):
        pipe.send_text("Review\r")
        try:
            await until(lambda: primary.requests)
            pipe.send_text("First\x1b\rMiddle\x1b\rLast" + last_key + "/queue\r")
            await until(lambda: terminal._selection is not None)
            assert [label.split()[-1] for _, label in terminal._selection.options] == ["First", "Middle", "Last"]
            pipe.send_text("\x1b[B\r\x1b[A")
            await until(lambda: terminal.composer.text == "Last")
            pipe.send_text(" revised\r")
            await until(lambda: not terminal.composer.text)
        finally:
            release.set()
        await until(lambda: "Finished" in terminal.transcript.render())
        assert [request.messages[-1]["content"] for request in primary.requests] == ["Review", *expected]

    run_project(tmp_path, monkeypatch, primary, Provider(), scenario, mode="solo")


def test_recall_latest_then_all_keeps_earlier_entries_first(tmp_path, monkeypatch):
    release = Event()

    def hold(_):
        assert release.wait(8)
        return text("Reviewed")

    primary = Provider(hold, text("Next"), text("Finished"))

    async def scenario(terminal, pipe):
        pipe.send_text("Review\r")
        try:
            await until(lambda: primary.requests)
            pipe.send_text("First\x1b\rLast\x1b\r\x1b[A")
            await until(lambda: terminal.composer.text == "Last")
            pipe.send_text(" revised\x11")
            await until(lambda: terminal.composer.text == "First\n\nLast revised")
            pipe.send_text("\r")
            await until(lambda: not terminal.composer.text)
        finally:
            release.set()
        await until(lambda: "Finished" in terminal.transcript.render())
        assert [request.messages[-1]["content"] for request in primary.requests] == ["Review", "First", "Last revised"]

    run_project(tmp_path, monkeypatch, primary, Provider(), scenario, mode="solo")


@pytest.mark.parametrize("delivery", ["urgent", "recalled", "ordinary"])
def test_only_pending_urgent_corrections_interrupt_search(tmp_path, monkeypatch, delivery):
    source = tmp_path / "src"
    source.mkdir()
    (source / "note.txt").write_text("old\n" * 500 + "last match\n")
    entered, release = Event(), Event()
    matching = files._matching_lines
    scanned = []

    def pause_scan(terms, lines, *args, **kwargs):
        def observe():
            for line in lines:
                if not scanned:
                    entered.set()
                    assert release.wait(8)
                scanned.append(line)
                yield line
        return matching(terms, observe(), *args, **kwargs)

    monkeypatch.setattr(files, "_matching_lines", pause_scan)
    query = {"path": "src", "query": "last match"}
    primary = Provider(call("read", query, "first"), call("read", query, "again"), text("Finished"))

    async def scenario(terminal, pipe):
        pipe.send_text("Search\r")
        try:
            await until(entered.is_set)
            pipe.send_text("Narrow the scope" + ("\r" if delivery == "ordinary" else "\x18\x13"))
            await until(lambda: "Narrow the scope" in terminal.transcript.render())
            label = "steer" if delivery == "ordinary" else "urgent"
            assert any(card.status == label and card.content == "Narrow the scope" for card in terminal.cards)
            if delivery == "recalled":
                pipe.send_text("\x11")
                await until(lambda: terminal.composer.text == "Narrow the scope")
        finally:
            release.set()
        await until(lambda: "Finished" in terminal.transcript.render())
        first, again = results(ui.status_context)
        assert "last match" in again["value"]["message"]
        messages = primary.requests[1].messages
        if delivery == "urgent":
            assert first["error"] == "search_interrupted" and first["value"]["meta"]["truncated"]
            assert "incomplete" in json.loads(messages[-2]["content"][0]["content"])["value"]["error"]
            assert not again["value"]["meta"].get("cached")
            assert scanned.count("last match\n") == 1
        else:
            assert first["error"] is None and again["value"]["meta"]["cached"]
        corrections = [m for m in messages if m["content"] == "Narrow the scope"]
        assert len(corrections) == (0 if delivery == "recalled" else 1)

    run_project(tmp_path, monkeypatch, primary, Provider(), scenario, mode="solo")


@pytest.mark.parametrize("query", [
    {"path": ".", "pattern": "*.txt"},
    {"path": ".", "pattern": "*.txt", "query": "match"},
    {"path": "note.txt", "query": "match"},
])
def test_urgent_correction_after_search_start_marks_incomplete(make_runner, tmp_path, query):
    (tmp_path / "note.txt").write_text("match")
    updates = Steering()

    def observe(kind, **data):
        if kind == "tool_started":
            updates.submit("Look elsewhere", urgent=True)

    session, provider = make_runner(call("read", query), text(), on_event=observe)
    with session.steering(updates):
        assert session.run("Search").status == "complete"
    result, = results(session)
    assert result["error"] == "search_interrupted" and not result["value"]["data"]["complete"]
    assert provider.requests[-1].messages[-1]["content"] == "Look elsewhere"


def test_urgent_correction_keeps_approved_call_but_skips_unstarted_operations(make_runner, tmp_path):
    batch = (call("write", {"path": "approved", "content": "yes"}, "first")
             + call("write", {"path": "superseded", "content": "no"}, "second"))
    session, provider = make_runner(batch, text("Done"))
    updates = Steering()
    with session.steering(updates):
        assert session.run("Prepare files").status == "waiting"
        updates.submit("Skip the second file", urgent=True)
        assert session.resume(session.input_request.id, "1").status == "complete"
    assert (tmp_path / "approved").read_text() == "yes"
    assert not (tmp_path / "superseded").exists()
    first, second = results(session)
    assert first["error"] is None and "not run" in second["value"]
    assert not session.report.user_declined()
    assert provider.requests[-1].messages[-1]["content"] == "Skip the second file"


@pytest.mark.parametrize("recalled", [False, True])
def test_urgent_correction_during_auto_review_is_checked_before_writing(make_runner, tmp_path, recalled):
    updates = Steering()

    def review(_):
        updates.submit("Only inspect", urgent=True)
        if recalled:
            assert updates.take() == ["Only inspect"]
        return text("ALLOW")

    session, provider = make_runner(
        call("write", {"path": ".gitconfig", "content": "new"}), review, text(), mode="auto-review",
    )
    with session.steering(updates):
        assert session.run("Update .gitconfig").status == "complete"
    assert (tmp_path / ".gitconfig").exists() == recalled
    assert len(session.report.summary()["reviews"]) == 1
    assert (provider.requests[-1].messages[-1]["content"] == "Only inspect") == (not recalled)


def test_commands_skills_and_earlier_prompts_stay_outside_the_current_task():
    queue = _PromptQueue()
    queue.submit("already queued")
    updates = queue.start_task()
    queue.submit("/mode solo")
    queue.submit("/skill:review check")
    queue.submit("latest requirement")
    assert updates.take() == ["latest requirement"]
    queue.submit("arrived after the final response")
    assert queue.finish_task(completed=True) == []
    assert queue.restore_all() == [
        ui.PendingPrompt(text, follow_up=True) for text in (
            "arrived after the final response", "already queued", "/mode solo", "/skill:review check",
        )
    ]


@pytest.mark.parametrize("mode,key,recall", [
    ("solo", "\x1b\r", False), ("coordinator", "\x18\r", False), ("solo", "\x1b\r", True),
])
def test_enter_steers_before_queued_work(tmp_path, monkeypatch, mode, key, recall):
    release = Event()

    def inspect(_):
        assert release.wait(5)
        return call("read", {"path": "."})

    primary = Provider(inspect, text("Review finished"), text("Next task finished"))
    worker = Provider()

    async def scenario(terminal, pipe):
        pipe.send_text("Inspect the project\r")
        try:
            await until(lambda: primary.requests)
            assert "Alt+Enter" in to_plain_text(terminal._bottom_toolbar())
            pipe.send_text("Check tests later" + key + "Skip database changes\r")
            await until(lambda: "Skip database changes" in terminal.transcript.render())
            assert "Steer  Skip database changes" in terminal.transcript.render()
            assert "Queued  Check tests later" in terminal.transcript.render()
            if recall:
                pipe.send_text("\x11")
                await until(lambda: terminal.composer.text == "Skip database changes\n\nCheck tests later")
                pipe.send_text("\r")
                await until(lambda: not terminal.composer.text)
            assert len(primary.requests) == 1
        finally:
            release.set()
        await until(lambda: len(primary.requests) >= 2)
        first, second = primary.requests[:2]
        assert first.messages[-1]["content"] == "Inspect the project"
        assert second.messages[-1] == {"role": "user", "content": "Skip database changes"}
        assert second.messages[-2]["content"][0]["type"] == "tool_result"
        assert "Check tests later" not in str(second.messages)
        await until(lambda: len(primary.requests) >= 3)
        third = primary.requests[2]
        assert third.messages[-2]["content"] == text("Review finished")
        assert third.messages[-1]["content"] == "Check tests later"
        await until(lambda: "Next task finished" in terminal.transcript.render())
        assert len(primary.requests) == 3 and not worker.requests

    run_project(tmp_path, monkeypatch, primary, worker, scenario, mode=mode)


@pytest.mark.parametrize("command,reverse,draft", [
    ("/help", False, ""), ("/status", False, ""), ("/status", True, ""),
    ("/status", False, "unfinished draft"),
])
def test_recalled_command_and_task_are_resubmitted_once_in_order(tmp_path, monkeypatch, command, reverse, draft):
    release = Event()

    def hold(_):
        assert release.wait(5)
        return text("Finished")

    primary = Provider(hold, text("Checked"), text("Done"))
    commands = []
    dispatch = CommandRouter.dispatch

    def record(self, prompt, context):
        commands.append((prompt, len(primary.requests)))
        return dispatch(self, prompt, context)

    monkeypatch.setattr(CommandRouter, "dispatch", record)

    async def scenario(terminal, pipe):
        pipe.send_text("Inspect\r")
        try:
            await until(lambda: primary.requests)
            entries = [command + ("\x1b\r" if command == "/status" else "\r"), "Check tests\x1b\r"]
            if reverse:
                entries.reverse()
            pipe.send_text("".join(entries) + draft + "\x11")
            await until(lambda: "Check tests" in terminal.composer.text)
        finally:
            release.set()
        await until(lambda: "Finished" in terminal.transcript.render() and not ui.status_context.steering_active)
        assert not commands and len(primary.requests) == 1
        pipe.send_text("\r")
        await until(lambda: "Check tests" not in terminal.composer.text)
        assert terminal.composer.text == draft
        # The next ordinary paste must stay one message, even with a command on its own line.
        pasted = "Sentinel test\n\n/status"
        pipe.send_text(f"\x15\x1b[200~{pasted}\x1b[201~\x1b\r")
        await until(lambda: primary.requests[-1].messages[-1]["content"] == pasted)
        assert commands == [(command, 2 if reverse else 1)]
        assert [request.messages[-1]["content"] for request in primary.requests] == [
            "Inspect", "Check tests", pasted,
        ]

    run_project(tmp_path, monkeypatch, primary, Provider(), scenario, mode="solo")


def test_steering_waits_for_explicit_approval_and_clarification(tmp_path, monkeypatch):
    release = Event()

    def ask(_):
        assert release.wait(5)
        return (
            call("write", {"path": "secret.txt", "content": "Do not write"}, "write")
            + call("ask_user", {"questions": [{"question": "Which project?"}]}, "question")
        )

    primary = Provider(ask, text("Reviewed"))

    async def scenario(terminal, pipe):
        pipe.send_text("Review\r")
        try:
            await until(lambda: primary.requests)
            pipe.send_text("1\rOnly review\rmy draft")
            await until(lambda: terminal.composer.text == "my draft")
        finally:
            release.set()
        await until(lambda: terminal._selection is not None)
        pipe.send_text("\x1b\r\x1b[B")
        await until(lambda: terminal._selection is not None and terminal._selection.selected == 1)
        assert not (tmp_path / "secret.txt").exists()
        pipe.send_text("\x1b[B\r")
        await until(lambda: terminal._input_request is not None)
        pipe.send_text("Project\x1b\r A")
        await until(lambda: terminal.composer.text == "Project A")
        pipe.send_text("\r")
        await until(lambda: "Reviewed" in terminal.transcript.render())
        assert not (tmp_path / "secret.txt").exists()
        assert terminal.composer.text == "my draft"
        assert len(primary.requests) == 2
        batch, one, correction = primary.requests[-1].messages[-3:]
        denied, answer = batch["content"]
        assert denied["is_error"] and "Project A" in answer["content"]
        assert one["content"] == "1" and correction["content"] == "Only review"

    run_project(tmp_path, monkeypatch, primary, Provider(), scenario, mode="solo")


def test_recalled_inputs_survive_approval_and_keep_their_delivery(tmp_path, monkeypatch):
    ask, finish = Event(), Event()

    def propose_write(_):
        assert ask.wait(5)
        return call("write", {"path": "note.txt", "content": "Do not write"})

    def after_denial(_):
        assert finish.wait(5)
        return text("Reviewed")

    primary = Provider(propose_write, after_denial, text("Corrected"), text("Checked"))

    async def scenario(terminal, pipe):
        pipe.send_text("Review\r")
        try:
            await until(lambda: primary.requests)
            pipe.send_text("Only review\rCheck tests\x1b\rdraft\x11")
            await until(lambda: terminal.composer.text == "Only review\n\nCheck tests\n\ndraft")
            ask.set()
            await until(lambda: terminal._selection is not None)
            pipe.send_text("\x11\x1b[B\x1b[B\r")
            await until(lambda: len(primary.requests) == 2)
            assert primary.requests[1].messages[-1]["content"][0]["is_error"]
            assert terminal.composer.text == "Only review\n\nCheck tests\n\ndraft"
            pipe.send_text("\r")
            await until(lambda: terminal.composer.text == "draft")
        finally:
            ask.set()
            finish.set()
        await until(lambda: "Checked" in terminal.transcript.render())
        assert [r.messages[-1]["content"] for r in primary.requests[2:]] == ["Only review", "Check tests"]
        assert primary.requests[3].messages[-2]["content"] == text("Corrected")
        assert terminal.composer.text == "draft"
        assert not (tmp_path / "note.txt").exists()

    run_project(tmp_path, monkeypatch, primary, Provider(), scenario, mode="solo")


@pytest.mark.parametrize("key", ["\x11", "\x1b[1;3A", "\x1b"])
def test_recall_and_cancel_restore_both_kinds_of_unsent_input(tmp_path, monkeypatch, key):
    release = Event()

    def hold(_):
        assert release.wait(5)
        return text("Finished")

    primary = Provider(hold)

    async def scenario(terminal, pipe):
        pipe.send_text("Inspect\r")
        try:
            await until(lambda: primary.requests)
            pipe.send_text("Skip edits\rCheck tests\x1b\rdraft" + key)
            await until(lambda: terminal.composer.text == "Skip edits\n\nCheck tests\n\ndraft")
        finally:
            release.set()
        if key == "\x1b":
            await until(lambda: terminal._selection is not None)
            pipe.send_text("\r")
            await until(lambda: terminal._selection is None and not ui.status_context.steering_active)
            # Resubmitting while still paused must not rotate the first input to the end.
            pipe.send_text("\r")
            await until(lambda: terminal._selection is not None)
            pipe.send_text("\r")
            await until(lambda: "Check tests" in terminal.composer.text)
        else:
            await until(lambda: "Finished" in terminal.transcript.render())
        await until(lambda: terminal._selection is None)
        assert terminal.composer.text == "Skip edits\n\nCheck tests\n\ndraft"
        assert len(primary.requests) == 1

    run_project(tmp_path, monkeypatch, primary, Provider(), scenario, mode="solo")


def test_editing_recalled_entries_preserves_delivery_and_the_separate_draft(tmp_path, monkeypatch):
    primary = Provider(text("Checked"))

    async def scenario(terminal, pipe):
        terminal.composer.text = "draft"
        terminal.composer.buffer.cursor_position = len("draft")
        terminal.restore_prompt([ui.PendingPrompt("/help"), ui.PendingPrompt("old", follow_up=True)])
        await until(lambda: "/help" in "\n".join(screen_lines(terminal)))
        pipe.send_text("\x01\x7f")
        await until(lambda: terminal.composer.text == "/help\n\nold\ndraft")
        assert "one command" in to_plain_text(terminal._bottom_toolbar())
        pipe.send_text("\x1f\x05")
        await until(lambda: terminal.composer.text == "/help\n\nold\n\ndraft")
        assert "Resend 2" in to_plain_text(terminal._bottom_toolbar())
        pipe.send_text("!\x1b[A\x1b[A\x05\x1b[200~ text\n\n/status\x1b[201~\r")
        await until(lambda: "Checked" in terminal.transcript.render())
        assert primary.requests[0].messages[-1]["content"] == "old text\n\n/status"
        assert terminal.composer.text == "draft!"
        assert len(primary.requests) == 1

    run_project(tmp_path, monkeypatch, primary, Provider(), scenario, mode="solo")


@pytest.mark.parametrize("undo", [True, False])
def test_only_undo_restores_cut_message_boundaries(tmp_path, monkeypatch, undo):
    primary = Provider(text("Received"))
    batch = "Question\n\n/status\n\ndraft"

    async def scenario(terminal, pipe):
        terminal.composer.text = "draft"
        terminal.restore_prompt([ui.PendingPrompt("Question"), ui.PendingPrompt("/status")])
        pipe.send_text("\x00\x1b[1;5H\x17")  # Select to start, then cut.
        await until(lambda: terminal.composer.text == "")
        pipe.send_text("\x18\x15" if undo else f"\x1b[200~{batch}\x1b[201~")
        await until(lambda: terminal.composer.text == batch)
        pipe.send_text("\r")
        await until(lambda: "Received" in terminal.transcript.render())
        assert primary.requests[0].messages[-1]["content"] == ("Question" if undo else batch)
        assert terminal.composer.text == ("draft" if undo else "")

    run_project(tmp_path, monkeypatch, primary, Provider(), scenario, mode="solo")
