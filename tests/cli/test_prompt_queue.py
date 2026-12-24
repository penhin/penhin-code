from penhin_code.cli.main import _PromptQueue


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
