"""Host behavior through the real Penhin execution and persistence contracts."""

import asyncio
import json
from pathlib import Path
import sys
from types import ModuleType

import pytest
from penhin import Plugin, SessionConflict, tool

from penhin_code.agent.session import Session, Steering, open_session
from penhin_code.interaction import ApprovalFeedback
from penhin_code.tools.shell import bash

from tests.helpers import call, results, text


def test_offline_model_identifies_unexpected_requests_before_crossing_async_boundary(make_runner):
    runner, provider = make_runner(text())
    runner.run("just one request")
    # Exercise the provider synchronously so a regression fails instead of hanging pytest.
    with pytest.raises(AssertionError, match="No scripted model response for request 2"):
        provider.create_message(provider.requests[0])


def test_steering_follows_the_whole_tool_batch_and_survives_reopening(make_runner, tmp_path):
    updates = Steering()

    def on_event(kind, **data):
        if kind == "tool_finished" and data["call"].tool_use_id == "first":
            updates.submit("Leave the database alone")
            updates.submit("Only review the CLI")

    batch = call("read", {"path": "."}, "first") + call("read", {"path": "."}, "second")
    runner, provider = make_runner(batch, call("read", {"path": "."}, "third"), text(), on_event=on_event)
    with runner.steering(updates):
        assert runner.run("Review the project").status == "complete"
    expected = [
        {"role": "user", "content": "Leave the database alone"},
        {"role": "user", "content": "Only review the CLI"},
    ]
    first, second, third = provider.requests
    assert first.messages[-1]["content"] == "Review the project"
    assert second.messages[-2:] == expected
    assert [b["tool_use_id"] for b in second.messages[-3]["content"]] == ["first", "second"]
    assert third.messages[:len(second.messages)] == second.messages
    saved = open_session(tmp_path, runner.core.id).state.messages
    assert saved[3:5] == expected
    assert len(saved) == 8


def test_steering_a_text_reply_keeps_declined_calls_in_the_same_task(make_runner):
    updates = Steering()
    command = {"command": "printf example"}

    def final_response(_):
        updates.submit("Explain the refusal")
        return text("Not executed")

    runner, provider = make_runner(
        call("bash", command, "denied"), final_response, call("bash", command, "retry"), text("Explained")
    )
    with runner.steering(updates):
        assert runner.run("Check the command").status == "waiting"
        result = runner.resume(runner.input_request.id, "4")
    assert result.text == "Explained"
    assert provider.requests[2].messages[-1]["content"] == "Explain the refusal"
    assert [item["error"] for item in results(runner)] == ["permission_denied", "permission_denied"]
    assert updates.take() == []


def test_steering_is_identified_only_after_the_checkpoint_and_before_the_next_response(make_runner):
    updates = Steering()
    events = []

    def observe(kind, **data):
        if kind == "tool_finished":
            updates.submit("Also check names")
            updates.submit("Also check names")
        if kind == "steering_applied":
            assert [m["content"] for m in runner.messages[-2:]] == ["Also check names"] * 2
            events.append(data["ids"])

    def finish(_):
        assert events == [(1, 2)]
        return text("Finished")

    runner, _ = make_runner(call("read", {"path": "."}), finish, on_event=observe)
    with runner.steering(updates):
        assert runner.run("Inspect").status == "complete"
    assert events == [(1, 2)]


def test_hidden_updates_cannot_lend_their_id_to_identical_text(make_runner):
    updates = Steering()
    identifiers = iter(["a" * 32, "b" * 32])

    def correct(_):
        updates.submit("Keep the old names", identifier=next(identifiers))
        return text("Checking")

    runner, _ = make_runner(correct, correct, text("Done"), text("New task"))
    with runner.steering(updates):
        assert runner.run("Review").status == "complete"
    runner.run("Keep the old names")

    def prompts():
        return [
            (m["content"], m.get("steering_id"))
            for m in runner.conversation().messages(include_tasks=True) if m["role"] == "user"
        ]

    assert prompts() == [
        ("Review", None), ("Keep the old names", "a" * 32),
        ("Keep the old names", "b" * 32), ("Keep the old names", None),
    ]
    runner.force_snip_turns([2])
    assert prompts() == [("Review", None), ("Keep the old names", "b" * 32), ("Keep the old names", None)]
    runner.force_snip_turns([1])
    assert prompts() == [("Keep the old names", None), ("Keep the old names", None)]


def test_missing_or_unverified_steering_evidence_keeps_plain_user_messages(make_runner):
    updates = Steering()
    updates.submit("Only inspect")
    runner, _ = make_runner(text("Reviewed"))
    with runner.steering(updates):
        assert runner.run("Check").status == "complete"
    path = runner.report.path
    record = json.loads(path.read_text(encoding="utf-8"))
    batch, = record["steering"]
    for changes in [
        {"steering": None}, {"steering": [{**batch, "offset": 1}]},
        {"steering": [{**batch, "fingerprint": "0" * 64}]},
        {"steering": [{**batch, "ids": ["bad"]}]},
        {"identity": None}, {"save_error": "incomplete"},
    ]:
        path.write_text(json.dumps({**record, **changes}), encoding="utf-8")
        messages = list(runner.conversation().messages(include_tasks=True))
        assert [m["content"] for m in messages if m["role"] == "user"] == ["Check", "Only inspect"]
        assert not any("steering_id" in m for m in messages), changes


@pytest.mark.parametrize("failure", ["disk_full", "cancel_after_save"])
def test_interrupted_steering_retains_exactly_one_copy(make_runner, monkeypatch, failure):
    updates = Steering()
    published = []
    runner, provider = make_runner(call("read", {"path": "."}), text("continued"))
    save = runner.core.store.save

    def interrupt_update(state, **kwargs):
        correction = state.messages and state.messages[-1]["content"] == "Only review"
        if correction and failure == "disk_full":
            updates.submit("Also check documentation")
            raise OSError("disk full")
        save(state, **kwargs)
        if correction:
            runner.cancel()

    def observe(kind, **data):
        if kind == "tool_finished":
            updates.submit("Only review", urgent=True)
        elif kind == "steering_applied":
            published.extend(data["ids"])

    runner.on_event = observe
    monkeypatch.setattr(runner.core.store, "save", interrupt_update)
    with runner.steering(updates):
        if failure == "disk_full":
            with pytest.raises(OSError, match="disk full"):
                runner.run("Review")
            assert updates.has_urgent()
            assert updates.take() == ["Only review", "Also check documentation"]
        else:
            assert runner.run("Review").status == "cancelled"
            assert updates.take() == []
    assert published == ([1] if failure == "cancel_after_save" else [])
    assert len(provider.requests) == 1 and len(results(runner)) == 1
    assert runner.run().text == "continued"
    corrections = [m for m in provider.requests[-1].messages if m["content"] == "Only review"]
    assert len(corrections) == (1 if failure == "cancel_after_save" else 0)
    assert len(results(runner)) == 1


def test_directory_page_reaches_model_once_and_history_retains_paths(make_runner, tmp_path):
    paths = [f"module_{index:03}.py" for index in range(201)]
    for path in paths:
        (tmp_path / path).touch()
    runner, provider = make_runner(call("read", {"path": ".", "limit": 200}), text(), text())
    runner.run("List files")
    runner.run("Check again")
    raw = provider.requests[1].messages[-1]["content"][0]["content"]
    page = json.loads(raw)["value"]
    assert page["message"].splitlines() == paths[:200]
    assert raw.count(paths[123]) == 1
    assert page["data"]["next_offset"] == 201 and page["data"]["total_count"] == 201
    assert not page["data"]["complete"]
    assert results(runner)[0]["value"]["data"]["paths"] == paths[:200]
    assert provider.requests[2].messages[:len(provider.requests[1].messages)] == provider.requests[1].messages


def test_long_directory_pages_keep_their_cursor_and_every_path(make_runner, tmp_path):
    paths = ["文" * 64 + f"_{index:03}.py" for index in range(230)]
    for path in paths:
        (tmp_path / path).touch()
    seen = []

    def more(request):
        visible = json.loads(request.messages[-1]["content"][0]["content"])["value"]
        seen.extend(visible["message"].splitlines())
        if visible["data"]["complete"]:
            return text()
        return call("read", {"path": ".", "offset": visible["data"]["next_offset"]}, f"at-{len(seen)}")

    runner, _ = make_runner(call("read", {"path": "."}), *([more] * 4))
    assert runner.run("Read every path").status == "complete"
    assert seen == paths
    assert [p for page in results(runner) for p in page["value"]["data"]["paths"]] == paths
    assert not runner.report.summary().get("outputs")


def test_read_preview_keeps_snapshot_and_continuation_without_host_bookkeeping(make_runner, tmp_path):
    (tmp_path / "note").write_text("first\nlast")
    runner, provider = make_runner(call("read", {"path": "note", "limit": 1}), text())
    runner.run("Read the first line")
    stored = results(runner)[0]["value"]
    visible = json.loads(provider.requests[-1].messages[-1]["content"][0]["content"])["value"]
    assert visible["message"] == "1: first"
    assert visible["data"]["snapshot_id"] == stored["data"]["snapshot_id"]
    assert visible["data"]["next_offset"] == 2 and not visible["data"]["complete"]
    assert stored["data"]["evidence_ref"] and stored["data"]["omitted_ranges"]
    assert {"evidence_ref", "omitted_ranges"}.isdisjoint(visible["data"])
    assert "ok" not in visible and "error" not in visible


@pytest.mark.parametrize("pattern", ["A", '"\\', "\t"])
def test_read_can_finish_a_single_oversized_line_on_the_same_snapshot(make_runner, tmp_path, pattern):
    path = tmp_path / "line.txt"
    original = pattern * (60_000 // len(pattern)) + "END"
    path.write_text(original)
    args = {"path": path.name, "line_numbers": False}

    pages = []

    def continue_read(request):
        raw = request.messages[-1]["content"][0]["content"]
        page = json.loads(raw)["value"]
        pages.append(page)
        if page["data"]["complete"]:
            assert page["data"]["next_offset"] is None
            return text()
        if len(pages) == 1:
            path.write_text("changed outside the session")
        return call("read", {**args, "offset": page["data"]["next_offset"],
                             "snapshot_id": page["data"]["snapshot_id"]}, f"page-{len(pages)}")

    runner, _ = make_runner(call("read", args), *([continue_read] * 6))
    assert runner.run("Read through the end").status == "complete"
    assert "".join(page["message"] for page in pages) == original
    assert len({page["data"]["snapshot_id"] for page in pages}) == 1
    assert len(results(runner)) == len(pages) > 1


def test_search_reports_a_clipped_match_without_losing_its_path_and_line(tmp_path, make_runner):
    (tmp_path / "items").write_text("header\n" + '"' * 60_000 + "END")
    runner, provider = make_runner(call("read", {"path": ".", "query": "END"}), text())
    runner.run("Locate END")
    page = json.loads(provider.requests[-1].messages[-1]["content"][0]["content"])["value"]
    assert page["message"].startswith("items:2:")
    assert page["truncated"] and page["data"]["narrow_query_to_continue"]
    assert "query" not in page["data"]
    assert results(runner)[0]["value"]["data"]["query"] == "END"


def test_rereading_a_page_with_line_numbers_shows_the_requested_format(make_runner, tmp_path):
    line = "Hello world, one line here"
    (tmp_path / "notes").write_text((line + "\n") * 16)
    runner, provider = make_runner(
        call("read", {"path": "notes", "line_numbers": False}, "plain"),
        call("read", {"path": "notes", "line_numbers": True}, "numbered"),
        text(),
    )
    assert runner.run("Read the notes again with line numbers.").status == "complete"
    visible = json.loads(provider.requests[-1].messages[-1]["content"][0]["content"])
    assert visible["value"]["message"].splitlines() == [f"{i}: {line}" for i in range(1, 17)]


def test_invalid_edit_gives_model_the_exact_fields_without_changing_history(make_runner):
    runner, provider = make_runner(
        call("edit", {"path": "note.txt", "old": "a", "new_string": "b"}), text(),
    )
    assert runner.run("change the note").status == "complete"
    recorded, = results(runner)
    projected = json.loads(provider.requests[-1].messages[-1]["content"][0]["content"])
    assert recorded["error"] == projected["error"] == "invalid_arguments"
    assert "new_string" in projected["value"]
    assert "path, snapshot_id, old, new" in projected["value"]
    assert "path, snapshot_id, old, new" not in recorded["value"]


def test_rejected_edit_preflight_keeps_the_same_result_in_later_requests(make_runner):
    runner, provider = make_runner(
        call("edit", {"path": "missing.txt", "old": "a", "new": "b"}, "edit-1"),
        call("read", {"path": "."}, "read-1"),
        text(),
    )
    assert runner.run("fix the note").status == "complete"
    recorded = results(runner)[0]
    assert recorded["error"] == "permission_denied"
    assert recorded["value"]["meta"]["origin"] == "edit_preflight"

    first = provider.requests[1].messages
    projected = json.loads(first[-1]["content"][0]["content"])
    assert projected["error"] == "invalid_edit"
    assert projected["value"] == recorded["value"]
    assert projected["value"]["meta"]["next_step"]
    assert provider.requests[2].messages[:len(first)] == first


def test_rejected_command_distinguishes_user_decision_from_policy(make_runner):
    runner, provider = make_runner(call("bash", {"command": "printf hello"}), text())
    assert runner.run("greet").status == "waiting"
    assert runner.resume(runner.input_request.id, "4").status == "complete"
    projected = json.loads(provider.requests[-1].messages[-1]["content"][0]["content"])
    assert projected["error"] == "permission_denied"
    assert "user declined" in projected["value"] and "retry" in projected["value"]
    assert "did not run" in projected["value"]
    assert results(runner)[0]["value"] is None
    assert runner.report.summary()["commands"] == []


@pytest.mark.parametrize("mode", ["default", "full-access"])
def test_updating_an_obsolete_expectation_keeps_evidence_and_ends_the_turn(make_runner, tmp_path, mode):
    (tmp_path / "report.py").write_text('label = "Turn ended"\n')
    (tmp_path / "test_report.py").write_text(
        'from report import label\n\ndef test_label():\n    assert label == "Success"\n'
    )
    command = {"command": f'"{Path(sys.executable).as_posix()}" -m pytest -q --color=no test_report.py'}
    runner, provider = make_runner(
        call("bash", command, "before"),
        call("edit", {"path": "test_report.py", "old": "Success", "new": "Turn ended"}, "update"),
        call("bash", command, "after"),
        text("Updated the expectation."),
        mode=mode,
    )
    result = runner.run("Update the stale test for the new neutral end-of-turn message.")
    if mode == "default":
        for _ in range(3):
            assert result.status == "waiting"
            result = runner.resume(runner.input_request.id, "1")

    assert result.status == "complete" and result.text == "Updated the expectation."
    assert len(provider.requests) == 4
    report = runner.report.summary()
    assert [item["returncode"] for item in report["commands"]] == [1, 0]
    failure, = report["failures"]
    assert failure["error"] == "command_failed"
    assert "test_report.py::test_label" in failure["detail"]["message"]


def test_longer_timeout_can_recover_after_two_timeouts(make_runner):
    command = f'"{Path(sys.executable).as_posix()}" -c "import time; time.sleep(0.3)"'
    runner, _ = make_runner(
        *(call("bash", {"command": command, "timeout_seconds": limit}, f"try{i}")
          for i, limit in enumerate((0.05, 0.1, 5))),
        text(), mode="full-access",
    )
    assert runner.run("Retry the slow command with a longer timeout.").status == "complete"
    assert [item["error"] for item in results(runner)] == ["timeout", "timeout", None]
    assert len(runner.report.summary()["commands"]) == 3


def test_declined_command_cannot_prompt_again_in_the_same_turn(make_runner):
    command = {"command": "printf nope"}
    runner, _ = make_runner(call("bash", command, "a"), call("bash", command, "b"),
                            call("bash", {**command, "timeout_seconds": 30}, "longer"), text(),
                            call("bash", command, "c"), text())
    assert runner.run("greet").status == "waiting"
    assert runner.resume(runner.input_request.id, "4").status == "complete"
    assert runner.report.summary()["commands"] == []
    assert [item["error"] for item in results(runner)] == ["permission_denied"] * 3
    assert runner.run("now run it").status == "waiting"


@pytest.mark.parametrize("first, retry", [
    ("pwd && touch denied", "touch denied"),
    ("touch denied", "touch denied && pwd"),
    ("pwd && touch denied", "git status; touch denied"),
])
def test_declined_command_cannot_be_repackaged_in_a_simple_chain(make_runner, tmp_path, first, retry):
    runner, _ = make_runner(
        call("bash", {"command": first}, "first"),
        call("bash", {"command": retry, "tail_lines": 5}, "retry"),
        call("bash", {"command": "pwd"}, "allowed"),
        text(),
    )
    assert runner.run("check").status == "waiting"
    assert runner.resume(runner.input_request.id, "4").status == "complete"
    assert [item["error"] for item in results(runner)] == ["permission_denied", "permission_denied", None]
    assert not (tmp_path / "denied").exists()


def test_timeout_preserves_output_without_prescribing_or_replaying_a_retry(make_runner):
    runner, provider = make_runner(
        call("bash", {"command": f'"{sys.executable}" -c "import time; time.sleep(2)"', "timeout_seconds": 0.05}), text(),
    )
    assert runner.run("wait").status == "waiting"
    assert runner.resume(runner.input_request.id, "1").status == "complete"
    recorded, = results(runner)
    projected = json.loads(provider.requests[-1].messages[-1]["content"][0]["content"])
    assert projected["error"] == "timeout"
    assert "Timeout" in projected["value"]["stderr"]
    assert projected["value"]["returncode"] == recorded["value"]["data"]["returncode"]
    assert "verbose output" not in str(projected)
    assert len(runner.report.summary()["commands"]) == 1


def test_write_previews_creation_and_replacement_and_returns_current_snapshots(tmp_path, make_runner):
    def replace(request):
        result = json.loads(request.messages[-1]["content"][0]["content"])
        change, = result["value"]["data"]["change_set"]
        assert change["operation"] == "created"
        return call("write", {"path": "note", "content": "second\n",
                              "snapshot_id": change["snapshot_id"]}, "replace")

    runner, _ = make_runner(call("write", {"path": "note", "content": "first\r\n"}), replace, text())
    assert runner.run("write").status == "waiting"
    assert "+first" in runner.input_request.message and not (tmp_path / "note").exists()
    assert runner.resume(runner.input_request.id, "1").status == "waiting"
    assert "-first" in runner.input_request.message and "+second" in runner.input_request.message
    assert runner.resume(runner.input_request.id, "1").status == "complete"
    assert (tmp_path / "note").read_bytes() == b"second\r\n"
    changes = [result["value"]["data"]["change_set"][0] for result in results(runner)]
    assert changes[1]["operation"] == "modified"
    assert changes[0]["snapshot_id"] != changes[1]["snapshot_id"]


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("approval", ["1", "2"])
def test_write_revalidates_the_reviewed_target_before_execution(tmp_path, make_runner, existing, approval):
    path = tmp_path / "note"
    args = {"path": path.name, "content": "proposed"}
    if existing:
        path.write_text("initial")

    def propose(request):
        if existing:
            result = json.loads(request.messages[-1]["content"][0]["content"])
            args["snapshot_id"] = result["value"]["data"]["snapshot_id"]
        return call("write", args, "replace")

    runner, provider = make_runner(call("read", {"path": path.name if existing else "."}), propose, text())
    assert runner.run("write").status == "waiting"
    path.write_text("other work")
    assert runner.resume(runner.input_request.id, approval).status == "complete"
    projected = json.loads(provider.requests[-1].messages[-1]["content"][0]["content"])
    assert projected["error"] == ("invalid_edit" if approval == "1" else "edit_batch_conflict")
    assert "user declined" not in str(projected["value"])
    assert path.read_text() == "other work"


@pytest.mark.parametrize("mode", ["default", "full-access"])
def test_write_is_create_only_without_a_snapshot(tmp_path, make_runner, mode):
    (tmp_path / "note").write_text("keep")
    runner, provider = make_runner(call("write", {"path": "note", "content": "lost"}), text(), mode=mode)
    assert runner.run("change").status == "complete"
    error = json.loads(provider.requests[-1].messages[-1]["content"][0]["content"])
    assert error["error"] in {"invalid_edit", "edit_batch_conflict"}
    assert "snapshot_id" in str(error["value"])
    assert (tmp_path / "note").read_text() == "keep"


@pytest.mark.parametrize("first", ["edit", "write"])
def test_declined_create_cannot_be_repeated_through_the_other_tool(tmp_path, make_runner, first):
    change = {"path": "note", "content": "no"}
    calls = [call("edit", {"creates": [change]}, "edit"), call("write", change, "write")]
    if first == "write":
        calls.reverse()
    runner, _ = make_runner(*calls, text())
    assert runner.run("change").status == "waiting"
    assert runner.resume(runner.input_request.id, "4").status == "complete"
    assert [result["error"] for result in results(runner)] == ["permission_denied"] * 2
    assert not (tmp_path / "note").exists()


def test_search_edit_and_follow_up_reuse_current_snapshots_without_rereading(tmp_path, make_runner):
    source = tmp_path / "app.py"
    source.write_text("before\nunchanged\n")
    snapshots = []

    def request_edit(request):
        value = json.loads(request.messages[-1]["content"][0]["content"])["value"]
        if not snapshots:
            assert "app.py:1:before" in value["message"]
            snapshots.append(value["data"]["snapshot_id"])
            old, new = "before", "after"
        else:
            changes = value["data"]["change_set"]
            snapshots.append(changes[0]["snapshot_id"])
            old, new = "unchanged", "second"
        return call("edit", {"path": "app.py", "old": old, "new": new,
                             "snapshot_id": snapshots[-1]}, f"edit-{len(snapshots)}")

    runner, provider = make_runner(
        call("read", {"path": "app.py", "query": ["before", "unchanged"]}),
        request_edit, request_edit, text(),
    )
    assert runner.run("update").status == "waiting"
    assert runner.resume(runner.input_request.id, "1").status == "waiting"
    assert runner.resume(runner.input_request.id, "1").status == "complete"
    assert len(set(snapshots)) == 2 and source.read_text() == "after\nsecond\n"
    stored = results(runner)[-1]["value"]
    updated = json.loads(provider.requests[-1].messages[-1]["content"][0]["content"])["value"]
    assert stored["data"]["base_snapshots"][0]["snapshot_id"] == snapshots[-1]
    assert "base_snapshots" not in updated["data"]
    assert updated["data"]["change_set"] == stored["data"]["change_set"]
    assert len(provider.requests) == 4 and not runner.report.summary()["failures"]


def test_real_file_tools_and_approval_share_the_core_loop(tmp_path, make_runner):
    (tmp_path / "note.txt").write_text("before")

    def edit_from_read(request):
        snapshot = json.loads(request.messages[-1]["content"][0]["content"])["value"][
            "data"
        ]["snapshot_id"]
        return call(
            "edit",
            {
                "path": "note.txt",
                "snapshot_id": snapshot,
                "old": "before",
                "new": "after",
            },
            "edit-1",
        )

    events = []
    runner, provider = make_runner(
        call("read", {"path": "note.txt"}),
        edit_from_read,
        text(),
        on_event=lambda kind, **data: events.append(kind),
    )
    assert runner.run("fix note").status == "waiting"
    assert (tmp_path / "note.txt").read_text() == "before"
    assert runner.resume(runner.input_request.id, "1").status == "complete"
    assert (tmp_path / "note.txt").read_text() == "after"
    assert len(provider.requests) == 3
    assert events.count("tool_finished") == 2
    assert events[-1] == "run_summary"
    tools = {item["name"]: item for item in provider.requests[0].tools}
    assert set(tools) == {"read", "bash", "edit", "write", "ask_user"}
    assert tools["write"]["input_schema"]["required"] == ["path", "content"]
    assert set(tools["bash"]["input_schema"]["properties"]) == {"command", "timeout_seconds", "tail_lines"}


def test_pending_background_command_cannot_be_approved_as_foreground(make_runner, tmp_path):
    @tool(name="bash", version="3")
    def previous_bash(command: str, run_in_background: bool = False):
        """Prior command contract with a background option."""
        raise AssertionError("the fixture only records a pending approval")

    args = {"command": "echo unexpected > marker", "run_in_background": True}
    previous, _ = make_runner(call("bash", args))
    previous.agent.tools = (previous_bash,)
    assert previous.run("start a job").status == "waiting"
    request = previous.input_request
    previous.close()

    current, _ = make_runner(text(), session_id=previous.core.id)
    assert current.resume(request.id, "2").status == "complete"
    assert "tool_changed" in results(current)[0]["error"]
    assert not current.approval.approved
    assert not (tmp_path / "marker").exists()


@pytest.mark.parametrize("name", ["bash", "task_output", "task_stop"])
def test_retired_background_calls_never_execute(make_runner, tmp_path, name):
    args = {"command": "echo unexpected > marker", "run_in_background": True} if name == "bash" else {"task_id": "expired"}
    runner, _ = make_runner(call(name, args), text(), mode="full-access")
    assert runner.run("use an obsolete tool").status == "complete"
    assert ("invalid_arguments" if name == "bash" else "tool_changed") in results(runner)[0]["error"]
    assert not (tmp_path / "marker").exists()


@pytest.mark.parametrize("reply,expected", [("1", True), ("2", True), ("4", False)])
def test_shell_permission_choices(tmp_path, make_runner, reply, expected):
    runner, _ = make_runner(call("bash", {"command": "touch created.txt"}), text())
    assert runner.run("create").status == "waiting"
    assert runner.resume(runner.input_request.id, reply).status == "complete"
    assert runner.snapshot()["report"]["approval_reasons"] == {"bash.default": 1}
    assert (tmp_path / "created.txt").exists() == expected
    assert runner.approval.is_approved(
        bash, {"command": "touch created.txt"}
    ) == (reply == "2")


def test_invalid_nested_arguments_never_reach_tools(tmp_path, make_runner):
    (tmp_path / "note.txt").write_text("before")
    runner, _ = make_runner(
        call(
            "edit",
            {
                "edits": [
                    {"path": "note.txt", "snapshot_id": "x", "old": "before", "new": 7}
                ]
            },
        ),
        text(),
        mode="full-access",
    )
    assert runner.run("fix").status == "complete"
    assert results(runner)[0]["error"]
    assert (tmp_path / "note.txt").read_text() == "before"


def test_full_access_shell_creation(tmp_path, make_runner):
    runner, _ = make_runner(
        call("bash", {"command": "printf content > created.txt"}),
        text(),
        mode="full-access",
    )
    assert runner.run("create").status == "complete"
    assert (tmp_path / "created.txt").read_text() == "content"


def test_auto_review_allows_inspection_reviews_edit_and_waits_for_uncertain_shell(
    tmp_path, make_runner
):
    (tmp_path / ".gitmodules").write_text("before")
    runner, provider = make_runner(
        call("read", {"path": ".gitmodules"}, "read-1"),
        call("edit", {"path": ".gitmodules", "old": "before", "new": "after"}, "edit-1"),
        text("ASK_USER"),
        call("bash", {"command": "pwd"}, "bash-1"),
        call("bash", {"command": "printf content | tee created.txt"}, "bash-2"),
        text("ASK_USER"), text(),
        mode="auto-review",
    )
    assert runner.run("inspect and update").status == "waiting"
    assert (tmp_path / ".gitmodules").read_text() == "before"
    assert not (tmp_path / "created.txt").exists()
    assert [item["error"] for item in results(runner)] == [None]
    assert "-before" in runner.input_request.message
    assert runner.resume(runner.input_request.id, "1").status == "waiting"
    assert (tmp_path / ".gitmodules").read_text() == "after"
    assert [item["error"] for item in results(runner)] == [None, None, None]
    assert len(provider.requests) == 6
    assert runner.resume(runner.input_request.id, "1").status == "complete"
    assert (tmp_path / "created.txt").read_text() == "content"


def test_project_instructions_and_skills_refresh_on_each_request(tmp_path, make_runner):
    (tmp_path / "AGENTS.md").write_text("Keep things small")
    skill = tmp_path / "skills" / "check" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: check\ndescription: Check changes\n---\nReview files.")
    runner, provider = make_runner(text(), text())
    runner.run("first")
    (tmp_path / "AGENTS.md").write_text("Keep things modular")
    skill.write_text(
        "---\nname: check\ndescription: Review changes carefully\n---\nReview files."
    )
    runner.run("second")
    assert "Keep things small" in provider.requests[0].messages[0]["content"]
    assert "Keep things modular" in provider.requests[1].messages[0]["content"]
    assert "Review changes carefully" in provider.requests[1].system
    assert not any(
        "project_instructions" in str(message) for message in runner.messages
    )


def test_metadata_revision_conflict_does_not_overwrite_another_owner(
    tmp_path, make_runner
):
    runner, _ = make_runner(text())
    second = Session(open_session(tmp_path, runner.core.id))
    runner.update_metadata(name="first")
    with pytest.raises(SessionConflict):
        second.update_metadata(name="second")
    assert open_session(tmp_path, second.core.id).state.metadata["name"] == "first"


def install_plugin(monkeypatch, *, events=None):
    events = events if events is not None else []

    @tool
    def count() -> str:
        """Read the counter."""
        events.append("executed")
        return "one"

    async def startup():
        events.append(("start", id(asyncio.get_running_loop())))

    async def shutdown():
        events.append(("stop", id(asyncio.get_running_loop())))

    async def transform(context):
        from penhin import Context

        return Context(context.system + "\nNative plugin context", context.messages)

    module = ModuleType("host_test_plugin")
    module.create = lambda: Plugin(
        "counter",
        "1",
        (count,),
        startup=startup,
        shutdown=shutdown,
        transform_context=transform,
    )
    monkeypatch.setitem(sys.modules, module.__name__, module)
    return "host_test_plugin:create"


def test_native_plugin_lifecycle_and_context_use_the_same_event_loop(
    make_runner, monkeypatch
):
    events = []
    reference = install_plugin(monkeypatch, events=events)
    runner, provider = make_runner(
        call("counter__count", {}), text(), mode="full-access"
    )
    assert not runner.plugins.active
    assert runner.activate_plugin(reference) == "counter"
    assert runner.run("count").status == "complete"
    assert "Native plugin context" in provider.requests[0].system
    assert "executed" in events
    runner.close()
    assert events[0][1] == events[-1][1]
    assert not runner.plugins.active


def test_planning_hides_plugin_tools_until_approval(make_runner, monkeypatch):
    runner, provider = make_runner(text('{"content":"Inspect the counter"}'), text())
    runner.activate_plugin(install_plugin(monkeypatch))
    runner.start_planning()
    runner.run("plan")
    assert {tool["name"] for tool in provider.requests[0].tools} == {"read", "ask_user"}
    assert "Native plugin context" in provider.requests[0].system
    runner.resume(runner.input_request.id, "1")
    assert "counter__count" in {tool["name"] for tool in provider.requests[1].tools}


def test_deactivation_prevents_a_waiting_plugin_call(make_runner, monkeypatch):
    events = []
    runner, _ = make_runner(call("counter__count", {}), text())
    runner.activate_plugin(install_plugin(monkeypatch, events=events))
    assert runner.run("count").status == "waiting"
    request = runner.input_request
    runner.deactivate_plugin("counter")
    assert runner.resume(request.id, "1").status == "complete"
    assert "executed" not in events
    assert "tool_changed" in results(runner)[0]["error"]


def test_limit_can_continue_without_repeating_completed_tool(make_runner):
    runner, provider = make_runner(call("read", {"path": "."}), text())
    runner.agent.max_turns = 1
    assert runner.run("inspect").status == "limit"
    assert runner.run().status == "complete"
    assert len(results(runner)) == 1
    assert len(provider.requests) == 2


@pytest.mark.parametrize("reply", ["2", "permission.allow_session"])
def test_compound_approval_scopes_the_grant_to_pending_commands(make_runner, tmp_path, reply):
    (tmp_path / "note.txt").write_text("note")
    check = "printf checked"
    command = f"cat note.txt && {check}"
    runner, _ = make_runner(
        call("bash", {"command": command}, "mixed"),
        call("bash", {"command": check, "tail_lines": 1}, "standalone"),
        call("bash", {"command": f"{check} && pwd"}, "reused"),
        call("bash", {"command": f"{check} && printf changed"}, "changed"),
        text(),
    )
    assert runner.run("check the note").status == "waiting"
    assert not runner.report.summary()["commands"]
    first = runner.snapshot()["waiting"]["payload"]
    assert first["arguments"]["command"] == command
    assert first["requires_approval"] == [check]
    assert runner.resume(runner.input_request.id, reply).status == "waiting"
    assert runner.snapshot()["waiting"]["payload"]["requires_approval"] == ["printf changed"]
    assert runner.resume(runner.input_request.id, "4").status == "complete"
    assert [c["command"] for c in runner.report.summary()["commands"]] == [command, check, f"{check} && pwd"]
    assert runner.report.summary()["approval_reasons"] == {"bash.default": 2}
    assert results(runner)[-1]["error"] == "permission_denied"


def test_mixed_approval_survives_restart_and_preserves_shell_short_circuit(make_runner, tmp_path):
    command = "cat note.txt && false && touch skipped || touch done"
    (tmp_path / "note.txt").write_text("note")
    first, _ = make_runner(call("bash", {"command": command}))
    assert first.run("run the chain").status == "waiting"
    request = first.input_request
    first.close()

    resumed, _ = make_runner(text(), session_id=first.core.id)
    assert resumed.input_request == request
    assert resumed.resume(request.id, "2").status == "complete"
    assert not (tmp_path / "skipped").exists()
    assert (tmp_path / "done").exists()
    assert [item["command"] for item in resumed.report.summary()["commands"]] == [command]
    assert resumed.approval.is_approved(bash, {"command": "touch done"})
    assert not resumed.approval.is_approved(bash, {"command": "cat note.txt"})


def test_plugin_session_approval_does_not_cover_different_arguments(
    make_runner, monkeypatch
):
    @tool
    def write(value: str) -> str:
        """Write one value."""
        return value

    module = ModuleType("approval_plugin")
    module.create = lambda: Plugin("writer", "1", (write,))
    monkeypatch.setitem(sys.modules, module.__name__, module)
    runner, _ = make_runner(
        call("writer__write", {"value": "one"}),
        call("writer__write", {"value": "two"}, "second"),
        text(),
    )
    runner.activate_plugin("approval_plugin:create")
    runner.run("write")
    assert runner.resume(runner.input_request.id, "2").status == "waiting"
    assert runner.core.inspect().waiting.payload["arguments"] == {
        "value": "two"
    }
    runner.resume(runner.input_request.id, "4")
    assert results(runner)[-1]["error"] == "permission_denied"


def test_approving_a_removed_plugin_does_not_grant_future_tools(
    make_runner, monkeypatch
):
    runner, _ = make_runner(
        call("counter__count", {}), call("counter__count", {}, "second"), text()
    )
    reference = install_plugin(monkeypatch)
    runner.activate_plugin(reference)
    runner.run("count")
    request = runner.input_request
    runner.deactivate_plugin("counter")
    runner.agent.max_turns = 1
    runner.resume(request.id, "2")
    assert not runner.approval.approved
    runner.activate_plugin(reference)
    # The removed calls were recorded as changed/unknown, without invoking the new instance.
    runner.run()
    assert not runner.approval.is_approved(
        runner.plugins.catalog()["counter__count"], {}
    )


def test_session_grant_reuses_exact_calls_but_expires_on_plugin_version_change(
    make_runner, monkeypatch
):
    executed = []

    @tool
    def write(value: str) -> str:
        """Write one value."""
        executed.append(value)
        return value

    module = ModuleType("versioned_plugin")
    module.create = lambda: Plugin("writer", "1", (write,))
    monkeypatch.setitem(sys.modules, module.__name__, module)
    runner, _ = make_runner(
        call("writer__write", {"value": "one"}, "first"),
        call("writer__write", {"value": "one"}, "second"),
        text(),
        call("writer__write", {"value": "one"}, "third"),
        text(),
    )
    runner.activate_plugin("versioned_plugin:create")
    assert runner.run("write twice").status == "waiting"
    assert runner.resume(runner.input_request.id, "2").status == "complete"
    assert executed == ["one", "one"]

    runner.deactivate_plugin("writer")
    module.create = lambda: Plugin("writer", "2", (write,))
    runner.activate_plugin("versioned_plugin:create")
    assert runner.run("write again").status == "waiting"
    assert executed == ["one", "one"]
    assert runner.resume(runner.input_request.id, "4").status == "complete"
    assert results(runner)[-1]["error"] == "permission_denied"


def test_plugin_cannot_immediately_repeat_a_declined_request(make_runner, monkeypatch):
    events = []
    runner, provider = make_runner(
        call("counter__count", {}, "first"), call("counter__count", {}, "retry"), text(),
        call("counter__count", {}, "new-task"),
    )
    runner.activate_plugin(install_plugin(monkeypatch, events=events))
    assert runner.run("Count").status == "waiting"
    feedback = ApprovalFeedback("Use the saved value.")
    assert runner.resume(runner.input_request.id, feedback).status == "complete"
    assert feedback.text in str(provider.requests[1].messages)
    assert [item["error"] for item in results(runner)] == ["permission_denied"] * 2
    assert "executed" not in events
    assert runner.run("Count again").status == "waiting"


def test_rejection_reason_stays_with_one_call_across_restarts(make_runner, tmp_path):
    change = {"path": "new", "content": "example"}
    other = {"command": "printf alternative"}
    batch = call("write", change, "original") + call("bash", other, "other")
    first, _ = make_runner(batch)
    assert first.run("Create an example").status == "waiting"
    request = first.input_request
    first.close()

    second, _ = make_runner(session_id=first.core.id)
    with pytest.raises(ValueError):
        second.resume(request.id, ApprovalFeedback(" "))
    feedback = "Only show the example. Consider printf alternative."
    assert second.resume(request.id, ApprovalFeedback(feedback)).status == "waiting"
    assert not (tmp_path / "new").exists()
    next_request = second.input_request
    assert next_request.kind == "tool_approval" and next_request.id != request.id
    second.close()

    last, provider = make_runner(call("write", change, "retry"), text(), session_id=first.core.id)
    assert last.resume(next_request.id, "permission.reject").status == "complete"
    blocks = provider.requests[0].messages[-1]["content"]
    assert json.loads(blocks[0]["content"])["value"]["user_feedback"] == feedback
    assert feedback not in blocks[1]["content"]
    assert str(last.messages).count(feedback) == 1
    assert last.report.user_declined() and not last.report.summary()["commands"]
    assert [item["error"] for item in results(last)] == ["permission_denied"] * 3
    assert not (tmp_path / "new").exists()
