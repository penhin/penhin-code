"""Double Escape can withdraw only a still-unanswered foreground message."""

from threading import Event

import pytest

from penhin import SessionConflict
from penhin_code.agent.session import open_session
from penhin_code.cli import ui
from tests.helpers import Provider, call, text
from tests.terminal import run_project, until


@pytest.mark.parametrize("second_escape", ["running", "paused"])
def test_withdraw_before_first_text_keeps_history_and_draft(tmp_path, monkeypatch, second_escape):
    release = Event()

    def hold(_):
        assert release.wait(8)
        return text("Cancelled response")

    primary = Provider(text("Earlier answer"), hold, text("Revised answer"))

    async def scenario(terminal, pipe):
        session = ui.status_context
        pipe.send_text("Earlier request\r")
        await until(lambda: "Earlier answer" in terminal.transcript.render() and not session.steering_active)
        before = session.core.state
        try:
            pipe.send_text("Too soon\rdraft")
            await until(lambda: len(primary.requests) == 2 and terminal.composer.text == "draft")
            pipe.send_text("\x1b\x1b" if second_escape == "running" else "\x1b")
            await until(lambda: session.cancellation.cancelled)
        finally:
            release.set()
        if second_escape == "paused":
            await until(lambda: terminal._selection is not None)
            pipe.send_text("\x1b")
        await until(lambda: not session.steering_active)
        assert terminal.composer.text == "Too soon\n\ndraft"
        restored = open_session(tmp_path, before.id).state
        assert restored.messages == before.messages and restored.metadata == before.metadata
        assert restored.revision > before.revision and not session.unfinished
        pipe.send_text("\x1b[A\x1b[A\x05 revised\r")
        await until(lambda: "Revised answer" in terminal.transcript.render())
        assert primary.requests[-1].messages[-1]["content"] == "Too soon revised"
        assert terminal.composer.text == "draft"
        assert len(primary.requests) == 3

    run_project(tmp_path, monkeypatch, primary, Provider(), scenario, mode="solo")


@pytest.mark.parametrize("case", ["streamed", "tool", "concurrent", "workspace"])
def test_withdraw_does_not_discard_partial_output_or_concurrent_changes(make_runner, tmp_path, case):
    def stop(_):
        if case == "workspace":
            (tmp_path / "new.txt").write_text("concurrent")
        session.cancel()
        return text("Not delivered")

    responses = [call("read", {"path": "."}), stop] if case == "tool" else [stop]
    session, provider = make_runner(*responses)
    if case == "streamed":
        def stream(request, callback):
            callback("Partial response")
            return provider.create_message(request)
        provider.stream_message = stream
    assert session.run("Inspect").status == "cancelled"
    before = session.core.state
    if case == "concurrent":
        other = open_session(tmp_path, before.id)
        other.update_metadata(name="Updated elsewhere")
        with pytest.raises(SessionConflict):
            session.retract_unanswered("Inspect")
        assert open_session(tmp_path, before.id).state == other.state
    else:
        assert not session.retract_unanswered("Inspect")
    assert session.core.state == before and session.unfinished


def test_withdraw_rechecks_report_published_after_the_last_checkpoint(make_runner, tmp_path):
    def cancel(_):
        original.cancel()
        return text()

    original, _ = make_runner(cancel)
    assert original.run("Inspect").status == "cancelled"
    assert original.report.summary()["changes"] == []
    before = original.core.state

    def stop_again(_):
        (tmp_path / "later.txt").write_text("keep")
        continued.cancel()
        return text()

    continued, _ = make_runner(stop_again, session_id=before.id)
    assert continued.run().status == "cancelled"
    assert continued.revision == before.revision
    assert continued.report.summary()["changes"][0]["path"] == "later.txt"
    published = continued.report.path.read_bytes()
    assert not original.retract_unanswered("Inspect")
    assert open_session(tmp_path, before.id).state == before
    assert continued.report.path.read_bytes() == published
