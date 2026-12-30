import hashlib
import json

import pytest

from penhin_code.agent.history import Conversation
from penhin_code.agent.session import open_session
from tests.helpers import call, text


def digest(value):
    return hashlib.sha256(value).hexdigest()


def test_active_time_survives_approval_and_retry_without_counting_waits(make_runner, monkeypatch):
    from penhin_code.agent import report

    now = 0
    monkeypatch.setattr(report, "monotonic_ns", lambda: now * 1_000_000)

    def request(_):
        nonlocal now
        now += 1200
        return call("write", {"path": "note", "content": "data"})

    def fail(_):
        nonlocal now
        # If this process stops, a later reader cannot recover the duration of this attempt.
        assert "elapsed_ms" not in json.loads(path.read_text(encoding="utf-8"))
        now += 75
        raise OSError("offline")

    def finish(_):
        nonlocal now
        now += 600
        return text()

    first, _ = make_runner(request)
    assert first.run("write").status == "waiting"
    path = first.report.path
    assert json.loads(path.read_text(encoding="utf-8"))["elapsed_ms"] == 1200
    assert "elapsed_ms" not in first.report.task_result()
    now += 90_000
    assert first.run().status == "waiting"
    second, _ = make_runner(fail, session_id=first.core.id)
    with pytest.raises(OSError, match="offline"):
        second.resume(second.input_request.id, "1")
    assert second.report.task_result()["elapsed_ms"] == 1275
    now += 60_000
    last, _ = make_runner(finish, finish, session_id=first.core.id)
    assert last.run().status == "complete"
    assert last.report.task_result()["elapsed_ms"] == 1875
    assert "elapsed_ms" not in last.snapshot()["report"]
    assert last.run().status == "complete"
    assert last.run("another task").status == "complete"
    assert last.report.task_result()["elapsed_ms"] == 600
    assert last.conversation().task_result(path.stem)["elapsed_ms"] == 1875


@pytest.mark.parametrize("elapsed", [None, True, -1, 2.5, "4", 2**53])
def test_resuming_without_reliable_timing_does_not_publish_a_partial_total(make_runner, elapsed):
    runner, _ = make_runner(call("write", {"path": "note", "content": "data"}))
    assert runner.run("write").status == "waiting"
    path = runner.report.path
    state = json.loads(path.read_text(encoding="utf-8"))
    if elapsed is None:
        del state["elapsed_ms"]
    else:
        state["elapsed_ms"] = elapsed
    path.write_text(json.dumps(state), encoding="utf-8")
    saved, _ = make_runner(text(), session_id=runner.core.id)
    assert saved.resume(saved.input_request.id, "1").status == "complete"
    assert "elapsed_ms" not in saved.report.task_result()


def test_file_facts_distinguish_missing_empty_and_provisional_changes():
    from penhin_code.agent.report import file_facts

    summary = {"status": "complete", "outputs": [{"output": "output:one"}]}
    assert file_facts(summary) is None
    summary["changes"] = []
    assert file_facts(summary) == ()
    summary["changes"] = [
        {"path": "z", "operation": "created", "preexisting_change": False},
        {"path": "a", "operation": "deleted", "preexisting_change": None},
    ]
    summary["status"] = "waiting"
    assert file_facts(summary, final_only=True) is None
    rows = file_facts(summary)
    assert [(row.path, row.operation, row.preexisting_change) for row in rows] == [
        ("z", "created", False), ("a", "deleted", None),
    ]
    summary["status"] = "cancelled"
    assert file_facts(summary, final_only=True) == rows
    summary["changes"].append({"path": "other", "operation": "invalid"})
    assert file_facts(summary, final_only=True) is None


def test_legacy_commands_keep_positions_without_inventing_history(make_runner):
    runner, _ = make_runner(text())
    runner.run("legacy")
    path = runner.report.path
    state = json.loads(path.read_text(encoding="utf-8"))
    state["commands"] = [
        {"call_id": "twice", "returncode": 0}, {"returncode": 1},
        {"call_id": "twice", "returncode": 7}, {"call_id": "last", "returncode": False, "edited_files": "same"},
    ]
    del state["changes"], state["elapsed_ms"]
    for before in (None, -1, 5, True):
        path.write_text(json.dumps({**state, "commands_before_last_edit": before}), encoding="utf-8")
        saved, _ = make_runner(session_id=runner.core.id, with_model=False)
        assert saved.report.task_result() == {
            "status": "complete", "changes": None,
            "commands": {"twice": None, "last": {"number": 4, "exit_code": None, "comparison": "unknown"}},
        }
        assert saved.snapshot()["report"]["commands"][-1]["returncode"] is False

    del state["identity"]
    path.write_text(json.dumps(state), encoding="utf-8")
    legacy, _ = make_runner(session_id=runner.core.id, with_model=False)
    assert legacy.report.summary()["commands"] == state["commands"]
    assert legacy.report.task_result() == {}


def test_versions_belong_to_the_visible_request_across_reloads(tmp_path, make_runner):
    note = tmp_path / "note"
    note.write_bytes(b"initial")
    (tmp_path / "kept").write_bytes(b"unchanged")

    def first_edit(_):
        note.write_bytes(b"private content")
        (tmp_path / "new").touch()
        return text()

    def second_edit(_):
        note.unlink()
        return text()

    runner, _ = make_runner(first_edit, second_edit)
    runner.run("same request")
    first = runner.conversation().report_id
    final = digest(b"private content")
    assert runner.report.state["final_digests"] == {"note": final, "new": digest(b"")}
    assert "private content" not in runner.report.path.read_text(encoding="utf-8")
    assert final not in str([runner.report.summary(), runner.report.task_result(), runner.snapshot()])
    runner.run("same request")
    second = runner.conversation().report_id
    note.write_bytes(b"later edits")
    saved = Conversation(open_session(tmp_path, runner.core.id))
    assert saved.task_versions(first, "note") == (digest(b"initial"), final)
    assert saved.task_versions(second, "note") == (final, None)
    assert saved.task_versions(first, "new") == (None, digest(b""))
    assert saved.task_versions(second, "new") is None
    assert saved.task_versions(first, "kept") is None
    assert saved.task_versions(first, "./note") is None
    runner.force_snip_turns([1])
    assert runner.conversation().task_versions(first, "note") is None
    assert runner.conversation().task_versions(second, "note") == (final, None)


def test_versions_require_an_unambiguous_current_checkpoint(tmp_path, make_runner):
    runner, _ = make_runner(call("write", {"path": "note", "content": "data"}), text(), text())
    assert runner.run("write").status == "waiting"
    waiting = runner.conversation()
    first = waiting.report_id
    assert runner.resume(runner.input_request.id, "1").status == "complete"
    assert waiting.task_versions(first, "note") is None
    assert runner.conversation().task_versions(first, "note") == (None, digest(b"data"))
    runner.run("write")
    core = open_session(tmp_path, runner.core.id)
    core.update_metadata(task_reports=dict.fromkeys(core.state.metadata["task_reports"], first))
    assert Conversation(core).task_versions(first, "note") is None


def test_resuming_a_failed_task_replaces_only_its_final_version(tmp_path, make_runner):
    note = tmp_path / "note"
    note.write_bytes(b"original")

    def fail(_):
        note.write_bytes(b"partial")
        raise OSError("provider error")

    def finish(_):
        note.write_bytes(b"finished")
        return text()

    runner, _ = make_runner(fail, finish)
    with pytest.raises(OSError, match="provider error"):
        runner.run("write")
    failed = Conversation(open_session(tmp_path, runner.core.id))
    request = failed.report_id
    assert failed.task_versions(request, "note") == (digest(b"original"), digest(b"partial"))
    assert runner.run().status == "complete"
    assert failed.task_versions(request, "note") is None
    assert runner.conversation().task_versions(request, "note") == (digest(b"original"), digest(b"finished"))


def test_missing_or_inconsistent_version_evidence_is_not_guessed(make_runner):
    runner, _ = make_runner(call("write", {"path": "note", "content": "data"}), text(), mode="full-access")
    runner.run("write")
    saved = runner.conversation()
    report = runner.report.path
    original = json.loads(report.read_text(encoding="utf-8"))
    change, = original["changes"]
    for fields in [
        {"identity": ["other", saved.report_id]},
        {"status": "failed"},
        {"changes": [change, change]},
        {"changes": [{**change, "operation": "deleted"}]},
        {"changes": [None]},
        {"baseline": {"note": None}},
        {"final_digests": {}},
        {"final_digests": {"note": "malformed"}},
        {"final_digests": {"note": None}},
    ]:
        report.write_text(json.dumps({**original, **fields}), encoding="utf-8")
        assert saved.task_versions(saved.report_id, "note") is None
    del original["final_digests"]
    report.write_text(json.dumps(original), encoding="utf-8")
    assert saved.task_result(saved.report_id)["changes"] == [change]
    assert saved.task_versions(saved.report_id, "note") is None
