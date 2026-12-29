import asyncio
import json
import math
import sys
import threading
from types import ModuleType

import pytest
from penhin import (
    BudgetExceeded, Context, InterruptedTool, Plugin, ResourceBudget, ToolOutcomeUnknown, ToolWait, tool,
)

from tests.helpers import call, text


def set_watermark(runner, query=None, *, ratio=0.9, extra_system=""):
    """Choose a deterministic input waterline using the public budget estimate."""
    messages = runner.core.state.messages
    if query is not None:
        messages.append({"role": "user", "content": query})
    context = runner.control(lambda: runner.agent.transform_context(
        Context("", runner.agent.project_history(messages))
    ))
    runner.model.max_tokens = 64
    estimate = ResourceBudget().estimate_request(
        context.system + extra_system,
        context.messages,
        [item.descriptor() for item in runner.tools],
        context_window=None,
        max_tokens=runner.model.max_tokens,
    )
    runner.model.context_window = math.ceil(estimate.input_tokens / ratio) + 64
    return estimate.input_tokens


def tool_results(runner):
    return [
        block
        for message in runner.core.state.messages
        if isinstance(message["content"], list)
        for block in message["content"]
        if block.get("type") == "tool_result"
    ]


def install_plugin(runner, monkeypatch, plugin):
    module = ModuleType("compaction_plugin")
    module.create = lambda: plugin
    monkeypatch.setitem(sys.modules, module.__name__, module)
    runner.activate_plugin(f"{module.__name__}:create")


def test_compaction_receives_the_same_single_directory_listing_as_the_agent(tmp_path, make_runner):
    (tmp_path / "module_123.py").touch()
    runner, provider = make_runner(call("read", {"path": "."}), text("Inspected"), text("Summary"))
    runner.run("List files")
    runner.compact()
    transcript = provider.requests[-1].messages[0]["content"]
    assert transcript.count("module_123.py") == 1


def test_compact_command_summarizes_one_completed_turn(make_runner, monkeypatch):
    from penhin_code.cli.commands import handle_compact_command
    from penhin_code.cli import ui

    runner, provider = make_runner(text("long answer " * 1000), text("Concise summary"))
    runner.run("Investigate this task")
    errors = []
    monkeypatch.setattr(ui, "print_error", errors.append)
    monkeypatch.setattr(ui, "print_info", lambda _: None)

    handle_compact_command([], runner)

    assert errors == []
    assert len(provider.requests) == 2
    assert "Concise summary" in runner.messages[0]["content"]


def test_manual_compaction_preserves_unanswered_query_and_reloads(make_runner):
    def unavailable(_request):
        raise RuntimeError("temporarily unavailable")

    runner, provider = make_runner(
        text("long answer " * 1000), unavailable, text("Earlier task summary")
    )
    runner.run("first task")
    with pytest.raises(RuntimeError, match="temporarily unavailable"):
        runner.run("continue the unfinished task")
    assert runner.core.inspect().can_continue
    unfinished = runner.report.path.stem

    runner.compact()

    assert runner.messages[-1]["content"] == "continue the unfinished task"
    assert "continue the unfinished task" not in provider.requests[-1].messages[0]["content"]
    restored, restored_provider = make_runner(text("done"), session_id=runner.core.id)
    pending, = restored.conversation().messages(include_tasks=True)
    assert pending["report_id"] == unfinished
    assert restored.run().status == "complete"
    assert sum(
        item.get("content") == "continue the unfinished task"
        for item in restored.messages
    ) == 1
    assert len(restored_provider.requests) == 1


def test_summary_strips_provider_replay_from_text_only(make_runner, monkeypatch):
    runner, provider = make_runner(
        text("first answer " * 1000), text("second answer " * 1000),
        text("third answer " * 1000), text("summary"),
    )
    create = provider.create_message

    def with_replay(request):
        response = create(request)
        response.provider_data.update(opaque="signed replay " * 1000)
        return response

    monkeypatch.setattr(provider, "create_message", with_replay)
    for query in ("first", "second", "third"):
        runner.run(query)
    revision = runner.revision
    runner.compact()

    assert "signed replay" not in provider.requests[-1].messages[0]["content"]
    assert runner.core.store.load(runner.core.id, revision).messages[1]["provider_data"]


def test_oversized_history_summary_requests_fit_model_budget(make_runner, monkeypatch):
    runner, provider = make_runner(
        *(text("answer " * 2000) for _ in range(3)),
        *(text("Decisions and remaining work") for _ in range(30)),
    )
    for query in ("first", "second", "third"):
        runner.run(query)
    runner.model.context_window = 3500
    runner.model.max_tokens = 64
    create = provider.create_message

    def bounded(request):
        ResourceBudget().check_request(
            request.system, request.messages, request.tools or [],
            context_window=runner.model.context_window, max_tokens=request.max_tokens,
        )
        return create(request)

    monkeypatch.setattr(provider, "create_message", bounded)
    runner.compact("Keep all decisions")

    assert len(provider.requests) > 4
    assert "Decisions and remaining work" in runner.messages[0]["content"]
    assert all("Keep all decisions" in request.system for request in provider.requests[3:])


@pytest.mark.parametrize("context_window", [None, 128_000, 12_000])
def test_summary_retains_configured_reasoning_output_budget(
    make_runner, monkeypatch, context_window,
):
    runner, provider = make_runner(
        text("long answer " * 5000), *(text("Short summary") for _ in range(20)),
    )
    runner.model.max_tokens = 8192
    runner.model.thinking_level = "high"
    runner.run("Investigate thoroughly")
    runner.model.context_window = context_window
    create = provider.create_message

    def bounded(request):
        ResourceBudget().check_request(
            request.system, request.messages, request.tools or [],
            context_window=context_window, max_tokens=request.max_tokens,
        )
        return create(request)

    monkeypatch.setattr(provider, "create_message", bounded)
    runner.compact()

    summaries = provider.requests[1:]
    assert summaries
    assert all(request.max_tokens == 8192 for request in summaries)
    assert all(request.thinking_level == "high" for request in summaries)
    if context_window == 12_000:
        assert len(summaries) > 1


@pytest.mark.parametrize("failure", ["exception", "empty"])
def test_failed_later_summary_chunk_preserves_entire_history(make_runner, failure):
    def fail(_request):
        if failure == "exception":
            raise ValueError("summary unavailable")
        return text("   ")

    runner, provider = make_runner(text("long answer " * 5000), text("partial summary"), fail)
    runner.run("Investigate thoroughly")
    runner.model.context_window = 3500
    runner.model.max_tokens = 64
    state = runner.core.state

    with pytest.raises(ValueError):
        runner.compact()

    assert len(provider.requests) == 3
    assert runner.core.state == state
    assert runner.report.summary().get("compactions", []) == []


def test_manual_compaction_cancel_drains_without_committing(make_runner):
    started, release = threading.Event(), threading.Event()

    def summarize(_request):
        started.set()
        assert release.wait(5)
        return text("summary")

    runner, _ = make_runner(text("long answer " * 1000), summarize)
    runner.run("Investigate this task")
    state = runner.core.state
    failures = []

    def compact():
        try:
            runner.compact()
        except BaseException as error:
            failures.append(error)

    worker = threading.Thread(target=compact)
    worker.start()
    try:
        assert started.wait(5)
        runner.cancel()
        worker.join(0.05)
        assert worker.is_alive()
    finally:
        release.set()
        worker.join(5)
    assert not worker.is_alive()
    assert len(failures) == 1 and isinstance(failures[0], asyncio.CancelledError)
    assert runner.core.state == state


def test_status_refreshes_current_context_and_compact_updates_it(make_runner, monkeypatch):
    from penhin_code.cli.providers import handle_status_command
    from penhin_code.cli.commands import handle_compact_command
    from penhin_code.cli import ui

    runner, provider = make_runner(text("long answer " * 1000), text("summary"))
    info = []
    monkeypatch.setattr(ui, "print_info", info.append)
    handle_status_command([], runner)
    assert any("Context:" in value for value in info)
    initial_tokens = runner.context_usage["estimated_input_tokens"]
    runner.run("Investigate this task")

    handle_status_command([], runner)
    before = runner.context_usage["estimated_input_tokens"]
    assert before > initial_tokens + 1000
    handle_compact_command(["Preserve decisions"], runner)

    assert runner.context_usage["estimated_input_tokens"] < before
    assert "Preserve decisions" in provider.requests[-1].system
    assert "input tokens" in info[-1] and "→" in info[-1]
    handle_status_command([], runner)
    assert any("Last model usage:" in value for value in info)
    assert any("Last compaction:" in value for value in info)


def test_status_context_works_before_model_login(make_runner, monkeypatch):
    from penhin_code.cli.providers import handle_status_command
    from penhin_code.cli import ui

    runner, provider = make_runner(with_model=False)
    info = []
    monkeypatch.setattr(ui, "print_info", info.append)
    handle_status_command([], runner)
    assert any("Context:" in value and "tokens" in value for value in info)
    assert any("/login" in value for value in info)
    assert provider.requests == []


def test_compaction_uses_core_store_and_preserves_history(make_runner):
    runner, provider = make_runner(
        text("x" * 5000), text("y" * 5000), text("z" * 5000), text("Short summary")
    )
    for query in ("first", "second", "third"):
        runner.run(query)
    revision = runner.revision
    original = runner.messages
    runner.compact("Preserve API decisions")
    assert len(str(runner.messages)) < len(str(original))
    assert "Short summary" in runner.messages[0]["content"]
    assert (
        runner.core.store.load(runner.core.id, revision).messages
        == original
    )
    assert "Preserve API decisions" in provider.requests[-1].system


def test_auto_compaction_includes_new_query_and_reports_committed_projection(make_runner):
    events = []
    runner, provider = make_runner(
        text("x" * 8000), text("y" * 8000), text("summary"), text("done"),
        on_event=lambda kind, **data: events.append((kind, data)),
    )
    runner.run("first")
    runner.run("second")
    original = runner.core.state.messages
    set_watermark(runner, "new query " * 1000)

    assert runner.run("new query " * 1000).status == "complete"
    assert len(provider.requests) == 4
    assert "summary" in runner.messages[0]["content"]
    assert sum(
        message.get("content") == "new query " * 1000
        for message in runner.messages
    ) == 1
    compacted = [data for kind, data in events if kind == "context_compacted"]
    assert len(compacted) == 1
    assert compacted[0]["after_tokens"] < compacted[0]["before_tokens"]
    assert runner.report.summary()["compactions"] == compacted
    assert original[0]["content"] == "first"


def test_plugin_context_triggers_native_watermark(make_runner, monkeypatch):
    runner, provider = make_runner(
        text("x" * 8000), text("y" * 8000), text("summary"), text("done")
    )
    runner.run("first")
    runner.run("second")
    extra = "Plugin instructions. " * 1500
    final_tokens = set_watermark(runner, "continue", extra_system=extra)
    host_tokens = runner.context_usage["estimated_input_tokens"]
    assert host_tokens < (runner.model.context_window - 64) * 0.8 < final_tokens
    install_plugin(
        runner, monkeypatch,
        Plugin(
            "context", "1",
            transform_context=lambda context: Context(context.system + extra, context.messages),
        ),
    )

    assert runner.run("continue").status == "complete"
    assert len(provider.requests) == 4
    assert provider.requests[-1].system.endswith(extra)
    assert "summary" in runner.messages[0]["content"]


def test_compaction_keeps_the_active_solo_request_with_its_updates(make_runner):
    from penhin_code.agent.session import Steering

    runner, provider = make_runner(
        text("hidden " * 500), text("earlier " * 1300), text("later " * 1300),
        text("visible summary"), call("write", {"path": ".gitconfig", "content": "change"}),
        text("ASK_USER"), mode="auto-review",
    )
    for prompt in ("private", "first", "second"):
        runner.run(prompt)
    runner.force_snip_turns([1])
    set_watermark(runner, "Review the export")
    updates = Steering()
    updates.submit("Keep the names")
    updates.submit("Check quotes")
    with runner.steering(updates):
        assert runner.run("Review the export").status == "waiting"

    assert len(provider.requests) == 6 and len(runner.report.summary()["compactions"]) == 1
    assert "private" not in str(provider.requests[-3].messages)
    assert "private" not in str(runner.messages)
    review = json.loads(provider.requests[-1].messages[0]["content"])
    assert review["task"] == "Review the export\nKeep the names\nCheck quotes"
    restored, _ = make_runner(session_id=runner.core.id)
    prompts = [m for m in restored.conversation().messages(include_tasks=True) if m["role"] == "user"]
    assert [m["content"] for m in prompts] == ["Review the export", "Keep the names", "Check quotes"]
    assert prompts[0]["report_id"] == runner.report.path.stem
    assert prompts[1]["steering_id"] != prompts[2]["steering_id"]


def test_oversized_task_can_still_summarize_earlier_input_before_steering(make_runner):
    from penhin_code.agent.session import Steering

    runner, provider = make_runner(text("Original instructions"), text("done"))
    prompt = "Inspect the output. " * 1400
    set_watermark(runner, prompt, ratio=1.09)
    updates = Steering()
    updates.submit("Only inspect")
    updates.submit("Check quotes")
    with runner.steering(updates):
        assert runner.run(prompt).status == "complete"
    assert len(provider.requests) == 2
    assert "Original instructions" in runner.messages[0]["content"]
    assert [m["content"] for m in runner.messages[1:3]] == ["Only inspect", "Check quotes"]


def test_auto_compaction_never_summarizes_hidden_turns(make_runner):
    runner, provider = make_runner(
        text("secret " * 1500), text("x" * 8000), text("y" * 8000),
        text("visible summary"), text("done"),
    )
    for query in ("hidden request", "visible", "latest"):
        runner.run(query)
    latest = runner.report.path.stem
    runner.force_snip_turns([1])
    set_watermark(runner, "continue")

    assert runner.run("continue").status == "complete"
    assert len(provider.requests) == 5
    assert "hidden request" not in str(provider.requests[-2].messages)
    assert "hidden request" not in str(runner.core.state.messages)
    assert runner.core.state.metadata["snipped_turns"] == []
    ids = [m.get("report_id") for m in runner.conversation().messages(include_tasks=True) if m["role"] == "user"]
    assert ids == [latest, runner.report.path.stem]
    restored, _ = make_runner(text("ok"), session_id=runner.core.id)
    restored.run("continue")
    assert [m.get("report_id") for m in restored.conversation().messages(include_tasks=True)
            if m["role"] == "user"] == [*ids, restored.report.path.stem]


def test_reloaded_hidden_turns_skip_both_summary_and_request(make_runner):
    runner, _ = make_runner(text("private answer"), text("visible answer " * 500))
    runner.run("private request")
    runner.run("public request")
    runner.force_snip_turns([1])
    restored, provider = make_runner(text("public summary"), text(), session_id=runner.core.id)
    restored.compact()
    restored.run("continue")
    assert len(provider.requests) == 2
    assert "public request" in str(provider.requests[0].messages)
    assert "public summary" in str(provider.requests[1].messages)
    assert all("private request" not in str(r.messages) and "private answer" not in str(r.messages)
               for r in provider.requests)


def test_plugin_unknown_outcome_uses_existing_recovery_after_restart(make_runner, monkeypatch):
    writes = []

    @tool
    def send():
        """Simulate a write that lost its response."""
        writes.append("sent")
        raise ToolOutcomeUnknown()

    runner, provider = make_runner(call("notify__send", {}), mode="full-access")
    install_plugin(runner, monkeypatch, Plugin("notify", "1", (send,)))
    with pytest.raises(InterruptedTool):
        runner.run("send")
    assert len(provider.requests) == 1
    restored, after = make_runner(text(), session_id=runner.core.id)
    assert restored.snapshot()["executing"] == "call-1"
    assert restored.recovery_info() is not None
    restored.resolve("call-1", "confirmed sent")
    assert restored.run().status == "complete"
    assert "confirmed sent" in str(after.requests[0].messages)
    assert writes == ["sent"]


@pytest.mark.parametrize("legacy", [False, True])
def test_hidden_cleanup_preserves_identical_visible_turn_and_allows_new_snips(
    make_runner, monkeypatch, legacy,
):
    runner, provider = make_runner(
        text("same answer"), text("same answer"), text("latest"), text("done")
    )
    runner.run("same request")
    runner.run("same request")
    runner.force_snip_turns([1])
    set_watermark(runner, "continue")
    if legacy:
        runner.update_metadata(snipped_generation=None)
    update = runner.update_metadata

    def fail_cleanup(**values):
        if values.get("snipped_turns") == []:
            raise OSError("metadata cleanup failed")
        update(**values)

    monkeypatch.setattr(runner, "update_metadata", fail_cleanup)
    with pytest.raises(OSError, match="metadata cleanup failed"):
        runner.run("continue")
    # The retained copy occupies the removed copy's index and has identical
    # content; the committed generation keeps it visible before cleanup retries.
    assert len(runner.messages) == 4
    assert all(not message.get("_meta", {}).get("snipped") for message in runner.messages)
    monkeypatch.setattr(runner, "update_metadata", update)
    runner.force_snip_turns([1])
    assert all(message.get("_meta", {}).get("snipped") for message in runner.messages[:2])
    runner.model.context_window = 128_000
    assert runner.run("another request").status == "complete"
    assert "same request" not in str(provider.requests[-1].messages)


@pytest.mark.parametrize("kind", ["permission", "tool"])
def test_resume_compacts_after_result_without_replaying_query_or_tool(
    make_runner, monkeypatch, kind,
):
    effects = []

    @tool
    def effect():
        """Perform one recorded operation."""
        effects.append("executed")
        return ToolWait("reply needed") if kind == "tool" else "done"

    runner, provider = make_runner(
        text("x" * 8000), text("y" * 8000), call("once__effect", {}),
        text("summary"), text("done"),
        mode="full-access" if kind == "tool" else "default",
    )
    install_plugin(runner, monkeypatch, Plugin("once", "1", (effect,)))
    runner.run("first")
    runner.run("second")
    assert runner.run("perform once").status == "waiting"
    request = runner.input_request
    set_watermark(runner)

    assert runner.resume(request.id, "answered" if kind == "tool" else "1").status == "complete"
    assert effects == ["executed"]
    assert len(provider.requests) == 5
    assert len(tool_results(runner)) == 1
    assert sum(message.get("content") == "perform once" for message in runner.messages) == 1
    assert runner.core.inspect().can_accept_query
    with pytest.raises(ValueError, match="stale"):
        runner.resume(request.id, "1")


@pytest.mark.parametrize("failure", ["exception", "empty", "larger"])
def test_failed_auto_summary_keeps_sendable_history(make_runner, failure):
    def summarize(_request):
        if failure == "exception":
            raise ValueError("summary unavailable")
        return text("" if failure == "empty" else "z" * 100_000)

    events = []
    runner, provider = make_runner(
        text("x" * 8000), text("y" * 8000), summarize, text("done"),
        on_event=lambda kind, **data: events.append(kind),
    )
    runner.run("first")
    runner.run("second")
    original = runner.core.state.messages
    set_watermark(runner, "continue")

    assert runner.run("continue").status == "complete"
    assert runner.core.state.messages[:len(original)] == original
    assert len(provider.requests) == 4
    assert "context_compacted" not in events


def test_hard_budget_failure_keeps_query_and_suppresses_same_failed_summary(make_runner):
    def unavailable(_request):
        raise ValueError("summary unavailable")

    runner, provider = make_runner(
        text("x" * 8000), text("y" * 8000), unavailable, text("done")
    )
    runner.run("first")
    runner.run("second")
    set_watermark(runner, "continue", ratio=1.1)

    for query in ("continue", None):
        with pytest.raises(BudgetExceeded):
            runner.run(query)
    assert len(provider.requests) == 3
    assert runner.core.inspect().can_continue
    assert sum(message.get("content") == "continue" for message in runner.messages) == 1
    runner.model.context_window = 128_000
    assert runner.run().status == "complete"
    assert len(provider.requests) == 4


def test_manual_noop_keeps_revision_and_waiting_request_blocks_compaction(make_runner):
    runner, provider = make_runner(text("done"), call("bash", {"command": "true"}))
    state = runner.core.state
    with pytest.raises(ValueError, match="No completed history"):
        runner.compact()
    assert runner.core.state == state
    runner.run("short")
    assert runner.run("wait").status == "waiting"
    state = runner.core.state
    with pytest.raises(ValueError, match="Answer the pending request"):
        runner.compact()
    assert runner.core.state == state
    assert len(provider.requests) == 2


def test_compaction_store_failure_preserves_history_and_emits_no_success(
    make_runner, monkeypatch,
):
    events = []
    runner, provider = make_runner(
        text("x" * 8000), text("y" * 8000), text("z" * 8000), text("summary"),
        on_event=lambda kind, **data: events.append(kind),
    )
    for query in ("first", "second", "third"):
        runner.run(query)
    state = runner.core.state
    save = runner.core.store.save

    def fail_candidate(candidate, *, expected_revision):
        if candidate.messages[0].get("_meta", {}).get("compaction_summary"):
            raise OSError("disk full")
        return save(candidate, expected_revision=expected_revision)

    monkeypatch.setattr(runner.core.store, "save", fail_candidate)
    with pytest.raises(OSError, match="disk full"):
        runner.compact()
    assert runner.core.state == state
    assert "context_compacted" not in events
    assert len(provider.requests) == 4


def test_auto_save_failure_after_approval_retains_completed_result(
    make_runner, monkeypatch, tmp_path,
):
    runner, provider = make_runner(
        text("x" * 8000), text("y" * 8000),
        call("bash", {"command": "echo once >> count.txt"}),
        text("summary"), text("summary"), text("done"),
    )
    runner.run("first")
    runner.run("second")
    assert runner.run("perform once").status == "waiting"
    request = runner.input_request
    set_watermark(runner)
    save = runner.core.store.save

    def fail_candidate(candidate, *, expected_revision):
        if candidate.messages[0].get("_meta", {}).get("compaction_summary"):
            raise OSError("disk full")
        return save(candidate, expected_revision=expected_revision)

    monkeypatch.setattr(runner.core.store, "save", fail_candidate)
    with pytest.raises(OSError, match="disk full"):
        runner.resume(request.id, "1")
    assert runner.core.inspect().can_continue
    assert len(tool_results(runner)) == 1
    assert (tmp_path / "count.txt").read_text().splitlines() == ["once"]
    monkeypatch.setattr(runner.core.store, "save", save)
    assert runner.run().status == "complete"
    assert len(tool_results(runner)) == 1
    assert (tmp_path / "count.txt").read_text().splitlines() == ["once"]
    assert len(provider.requests) == 6


def test_cancel_auto_compaction_drains_summary_and_keeps_query(make_runner):
    started, release = threading.Event(), threading.Event()

    def summarize(_request):
        started.set()
        assert release.wait(5)
        return text("summary")

    events = []
    runner, provider = make_runner(
        text("x" * 8000), text("y" * 8000), summarize, text("summary"), text("done"),
        on_event=lambda kind, **data: events.append(kind),
    )
    runner.run("first")
    runner.run("second")
    original = runner.core.state.messages
    set_watermark(runner, "continue")
    results = []
    worker = threading.Thread(target=lambda: results.append(runner.run("continue")))
    worker.start()
    try:
        assert started.wait(5)
        runner.cancel()
        worker.join(0.05)
        assert worker.is_alive()
        assert runner.core.inspect().status == "running"
    finally:
        release.set()
        worker.join(5)
    assert not worker.is_alive()
    assert results[0].status == "cancelled"
    assert runner.core.state.messages[:len(original)] == original
    assert "context_compacted" not in events
    assert runner.run().status == "complete"
    assert sum(message.get("content") == "continue" for message in runner.messages) == 1
    assert len(provider.requests) == 5


def test_planning_submission_stays_correlated_after_compaction_and_cleanup_failure(
    make_runner, monkeypatch, tmp_path,
):
    runner, _ = make_runner(
        text("x" * 8000), text("y" * 8000), text("summary"), text("done")
    )
    runner.run("first")
    runner.run("second")
    reply = "Approved plan reply"
    runner.update_metadata(
        planning_submission={"message_count": len(runner.messages), "query": reply}
    )
    set_watermark(runner, reply)
    update = runner.update_metadata

    def fail_cleanup(**values):
        if values.get("planning_submission", True) is None:
            raise OSError("metadata cleanup failed")
        update(**values)

    monkeypatch.setattr(runner, "update_metadata", fail_cleanup)
    with pytest.raises(OSError, match="metadata cleanup failed"):
        runner.run()
    restored, provider = make_runner(session_id=runner.core.id)
    assert restored.core.state.metadata["planning_submission"]
    monkeypatch.setattr(runner, "update_metadata", update)
    assert restored.run().status == "complete"
    assert restored.core.state.metadata["planning_submission"] is None
    assert sum(message.get("content") == reply for message in restored.messages) == 1
    assert provider.requests == []
