from threading import Event

import pytest
from prompt_toolkit.formatted_text import to_plain_text

from penhin_code.cli.main import _PromptQueue
from tests.helpers import Provider, call, text
from tests.terminal import run_project, until


def test_restore_all_returns_pending_messages_in_submission_order() -> None:
    queue = _PromptQueue()
    queue.submit("first")
    queue.submit("second")

    assert queue.restore_all() == ["first", "second"]
    assert queue.restore_all() == []


def test_close_prevents_queued_or_late_prompts_from_starting():
    queue = _PromptQueue()
    queue.submit("queued")
    queue.close()
    queue.submit("late")
    assert queue.next() is None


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
        "arrived after the final response", "already queued", "/mode solo", "/skill:review check",
    ]


@pytest.mark.parametrize("mode,key", [("solo", "\x1b\r"), ("coordinator", "\x18\r")])
def test_enter_steers_before_queued_work(tmp_path, monkeypatch, mode, key):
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
            assert len(primary.requests) == 1
        finally:
            release.set()
        await until(lambda: len(primary.requests) >= 3)
        first, second, third = primary.requests[:3]
        assert first.messages[-1]["content"] == "Inspect the project"
        assert second.messages[-1] == {"role": "user", "content": "Skip database changes"}
        assert second.messages[-2]["content"][0]["type"] == "tool_result"
        assert "Check tests later" not in str(second.messages)
        assert third.messages[-2]["content"] == text("Review finished")
        assert third.messages[-1]["content"] == "Check tests later"
        await until(lambda: "Next task finished" in terminal.transcript.render())
        assert len(primary.requests) == 3 and not worker.requests

    run_project(tmp_path, monkeypatch, primary, worker, scenario, mode=mode)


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
        else:
            await until(lambda: "Finished" in terminal.transcript.render())
        await until(lambda: terminal._selection is None)
        assert terminal.composer.text == "Skip edits\n\nCheck tests\n\ndraft"
        assert len(primary.requests) == 1

    run_project(tmp_path, monkeypatch, primary, Provider(), scenario, mode="solo")
