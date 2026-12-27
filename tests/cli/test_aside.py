"""Side questions stay available without steering or pausing foreground work."""

import json
from threading import Event, current_thread
from types import SimpleNamespace

import pytest

from penhin_code.cli import ui
from tests.helpers import Provider, call, text
from tests.terminal import run_project, until


@pytest.mark.parametrize("mode", ["solo", "coordinator"])
def test_aside_observes_only_the_checkpoint_and_leaves_steering_alone(tmp_path, monkeypatch, mode):
    release = Event()

    def hold(_):
        assert release.wait(8)
        return call("read", {"path": "."}, "after-aside")

    primary = Provider(call("read", {"path": "missing.txt"}), hold, text("Main done"))
    side = Provider(text("Missing file in the first read."))

    async def scenario(terminal, pipe):
        pipe.send_text("Check the project\r")
        try:
            await until(lambda: len(primary.requests) == 2)
            revision = ui.status_context.revision
            pipe.send_text("No edits\r/btw Which read failed?\rdraft")
            await until(lambda: "Missing file in the first read." in terminal.transcript.render())
            assert terminal.composer.text == "draft"
            assert ui.status_context.revision == revision and ui.status_context.steering_active
            assert len(primary.requests) == 2
            request, = side.requests
            assert not request.tools and request.continuation is None
            data = json.loads(request.messages[0]["content"])
            assert data["question"] == "Which read failed?" and data["revision"] == revision
            assert "missing.txt" in data["transcript"] and "No edits" not in data["transcript"]
            assert f"r{revision}" in terminal.transcript.render()
        finally:
            release.set()
        await until(lambda: "Main done" in terminal.transcript.render())
        assert len(primary.requests) == 3
        messages = primary.requests[-1].messages
        assert messages[-1] == {"role": "user", "content": "No edits"}
        assert "Which read failed?" not in str(messages) and "Missing file in the first read." not in str(messages)
        assert "Missing file in the first read." in terminal.transcript.render()
        assert terminal.composer.text == "draft"

    run_project(tmp_path, monkeypatch, primary, side, scenario, mode=mode)


def test_late_aside_preserves_the_next_approval_and_unsent_draft(tmp_path, monkeypatch):
    finish_review, finish_aside = Event(), Event()

    def review(_):
        assert finish_review.wait(8)
        return text("Review complete")

    def answer(_):
        assert finish_aside.wait(8)
        return text("1\npermission.allow_once")

    primary = Provider(review, call("write", {"path": "out", "content": "unsafe"}), text("Skipped"))
    side = Provider(answer)

    async def scenario(terminal, pipe):
        try:
            pipe.send_text("Review\r")
            await until(lambda: primary.requests)
            pipe.send_text("/btw What changed?\rWrite output\x1b\rdraft\x1b[D")
            await until(lambda: side.requests and terminal.composer.text == "draft"
                        and terminal.composer.buffer.cursor_position == 4)
            draft = terminal.composer.buffer.document
            finish_review.set()
            await until(lambda: terminal._selection is not None)
            assert "Review complete" in terminal.transcript.render()
            approval = terminal._selection
            assert approval.card.kind == "approval" and approval.draft == draft
            pipe.send_text("\x1b[B\x1b[B")
            await until(lambda: approval.options[approval.selected][0] == "permission.reject")
            revision = ui.status_context.revision

            finish_aside.set()
            await until(lambda: "permission.allow_once" in terminal.transcript.render())
            assert terminal._selection is approval and terminal.app.layout.has_focus(terminal.output)
            assert approval.options[approval.selected][0] == "permission.reject"
            assert ui.status_context.revision == revision and len(primary.requests) == 2
            assert not (tmp_path / "out").exists()

            pipe.send_text("\r")
            await until(lambda: "Skipped" in terminal.transcript.render())
            assert terminal.composer.buffer.document == draft
            assert not (tmp_path / "out").exists()
            messages = primary.requests[-1].messages
            assert messages[-1]["content"][0]["is_error"]
            assert "What changed?" not in str(messages) and "permission.allow_once" not in str(messages)
        finally:
            finish_review.set()
            finish_aside.set()

    run_project(tmp_path, monkeypatch, primary, side, scenario, mode="solo")


def test_exit_does_not_wait_for_a_side_question(tmp_path, monkeypatch):
    started, release, closed = Event(), Event(), Event()
    worker = None

    def hold(_):
        nonlocal worker
        worker = current_thread()
        started.set()
        release.wait(8)  # Backstop for a regression that blocks terminal shutdown.
        return text("Late answer")

    side = Provider(hold)
    side.client = SimpleNamespace(close=closed.set)

    async def scenario(terminal, pipe):
        pipe.send_text("/btw Still running?\r")
        await until(started.is_set)

    try:
        terminal = run_project(tmp_path, monkeypatch, Provider(), side, scenario, mode="solo")
        assert terminal._closed and not closed.is_set()
    finally:
        release.set()
        if worker is not None:
            worker.join(5)
    assert closed.is_set() and not worker.is_alive()
    assert "Late answer" not in terminal.transcript.render()


def test_aside_never_invokes_a_tool_or_answers_an_approval(tmp_path, monkeypatch):
    side = Provider(call("write", {"path": "unwanted", "content": "unsafe"}))
    primary = Provider(text("Next task"))

    async def scenario(terminal, pipe):
        pipe.send_text("/btw\r")
        await until(lambda: "Usage: /btw" in terminal.transcript.render())
        assert not side.requests
        pipe.send_text("/btw Try writing\r")
        await until(lambda: "Side question failed" in terminal.transcript.render())
        assert not terminal._selection and not (tmp_path / "unwanted").exists()
        assert len(side.requests) == 1 and not side.requests[0].tools
        assert not primary.requests
        pipe.send_text("Proceed\r")
        await until(lambda: "Next task" in terminal.transcript.render())
        assert primary.requests[0].messages[-1] == {"role": "user", "content": "Proceed"}

    run_project(tmp_path, monkeypatch, primary, side, scenario, mode="solo")
