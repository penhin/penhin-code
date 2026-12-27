"""Exercise the installed host and real file tools across fresh Python processes."""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


OFFLINE_PROVIDER = """
import json
import os
import sys
from penhin import ModelClient
from penhin.models import LLMResponse, LLMUsage

class Provider:
    retry_errors = ()
    def create_message(self, request):
        last = request.messages[-1]["content"]
        if last == "Clarify":
            content = [{"type": "tool_use", "id": "question-1", "name": "ask_user", "input": {
                "questions": [{"question": "Which target?", "options": ["A", "B", "C"]}]}}]
        elif isinstance(last, str):
            content = [{"type": "tool_use", "id": "read-1", "name": "read", "input": {"path": "note.txt"}}]
        elif last[0]["tool_name"] == "read":
            result = json.loads(last[0]["content"])["value"]
            content = [{"type": "tool_use", "id": "edit-1", "name": "edit", "input": {
                "path": "note.txt", "snapshot_id": result["data"]["snapshot_id"], "old": "before", "new": "after"}}]
        else:
            result = json.loads(last[0]["content"])
            content = [{"type": "text", "text": result["error"] or "edited"}]
        return LLMResponse(content, "tool_use" if content[0]["type"] == "tool_use" else "end_turn", LLMUsage())
    def stream_message(self, request, callback):
        result = self.create_message(request)
        for block in result.content:
            if block["type"] == "text":
                callback(block["text"])
        return result
"""

PROGRAM = OFFLINE_PROVIDER + """
from penhin_code import core_host

if os.environ.get("PENHIN_TEST_FAIL_COMMIT"):
    from penhin import FileSessionStore
    save = FileSessionStore.save
    def fail_result_commit(self, state, *, expected_revision):
        if any(isinstance(message["content"], list) and any(
            block.get("tool_name") == "edit" for block in message["content"]
        ) for message in state.messages):
            raise OSError("simulated result save failure")
        return save(self, state, expected_revision=expected_revision)
    FileSessionStore.save = fail_result_commit

raise SystemExit(core_host.main(sys.argv[1:], connect=lambda *args: ModelClient(Provider(), "offline")))
"""


def invoke(workspace, *args, fail_commit=False, expected=0):
    environment = {**os.environ}
    environment.pop("PENHIN_TEST_FAIL_COMMIT", None)
    if fail_commit:
        environment["PENHIN_TEST_FAIL_COMMIT"] = "1"
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            PROGRAM,
            "--workspace",
            str(workspace),
            "--model",
            "offline",
            *args,
        ],
        cwd=workspace,
        env=environment,
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )
    assert completed.returncode == expected, completed.stderr
    return json.loads(completed.stdout) if completed.stdout else completed.stderr


@pytest.mark.parametrize("decision", ["approve", "deny", "stale"])
def test_file_edit_approval_survives_process_restart(tmp_path, decision):
    document = tmp_path / "note.txt"
    document.write_text("before", encoding="utf-8")
    waiting = invoke(tmp_path, "Update the note")
    assert waiting["status"] == "waiting"
    assert waiting["waiting"]["payload"]["arguments"]["new"] == "after"
    assert document.read_text() == "before"
    status = invoke(tmp_path, "--session", waiting["session"], "--status")
    assert status["waiting"] == waiting["waiting"]
    if decision == "stale":
        document.write_text("changed externally", encoding="utf-8")
    result = invoke(
        tmp_path,
        "--session",
        waiting["session"],
        "--reply",
        waiting["waiting"]["id"],
        "--deny" if decision == "deny" else "--approve",
    )
    assert result["status"] == "complete"
    assert (
        document.read_text()
        == {"approve": "after", "deny": "before", "stale": "changed externally"}[
            decision
        ]
    )
    assert (
        result["text"]
        == {
            "approve": "edited",
            "deny": "permission_denied",
            "stale": "invalid_edit",
        }[decision]
    )
    if decision == "stale":
        failure, = result["report"]["failures"]
        assert failure["error"] == "permission_denied"
        assert failure["detail"]["meta"]["origin"] == "edit_preflight"
    assert invoke(tmp_path, "--session", waiting["session"])["status"] == "complete"


def test_completed_edit_with_failed_save_requires_manual_reconciliation(tmp_path):
    document = tmp_path / "note.txt"
    document.write_text("before", encoding="utf-8")
    waiting = invoke(tmp_path, "Update the note")
    failure = invoke(
        tmp_path,
        "--session",
        waiting["session"],
        "--reply",
        waiting["waiting"]["id"],
        "--approve",
        fail_commit=True,
        expected=1,
    )
    assert "simulated result save failure" in failure
    assert document.read_text() == "after"
    status = invoke(tmp_path, "--session", waiting["session"], "--status")
    assert status["status"] == "interrupted" and status["executing"] == "edit-1"
    failure = invoke(tmp_path, "--session", waiting["session"], expected=1)
    assert "InterruptedTool" in failure
    recorded = invoke(
        tmp_path,
        "--session",
        waiting["session"],
        "--resolve",
        "edit-1",
        "--result",
        '{"value":"verified file contains after"}',
    )
    assert recorded["status"] == "pending"
    assert invoke(tmp_path, "--session", waiting["session"])["text"] == "edited"
    assert document.read_text() == "after"


def test_session_cannot_be_resumed_in_another_workspace(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    (first / "note.txt").write_text("before", encoding="utf-8")
    waiting = invoke(first, "Update the note")
    failure = invoke(
        second,
        "--session",
        waiting["session"],
        "--status",
        "--state-dir",
        str(first / ".penhin" / "core-sessions"),
        expected=1,
    )
    assert "another workspace" in failure


def test_json_clarification_can_be_answered_across_processes(tmp_path, monkeypatch):
    # Redirected stdout can use a legacy Windows code page even for bilingual prompts.
    monkeypatch.setenv("PYTHONIOENCODING", "cp1252")
    waiting = invoke(tmp_path, "Clarify")
    assert waiting["request"]["kind"] == "question"
    status = invoke(tmp_path, "--session", waiting["session"], "--status")
    assert status["request"] == waiting["request"]
    free_text = invoke(
        tmp_path,
        "--session",
        waiting["session"],
        "--reply",
        waiting["request"]["id"],
        "--answer",
        "4",
    )
    assert free_text["status"] == "waiting" and free_text["request"]["kind"] == "text"
    completed = invoke(
        tmp_path,
        "--session",
        waiting["session"],
        "--reply",
        free_text["request"]["id"],
        "--answer",
        "Custom target",
    )
    assert completed["status"] == "complete"
    assert completed["request"] is None
