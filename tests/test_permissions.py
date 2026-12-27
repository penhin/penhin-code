import json
from types import SimpleNamespace

import pytest

from penhin_code import permissions
from penhin_code.permissions import (
    ApprovalFlow,
    PermissionMode,
    normalize_permission_mode,
    review_action,
)
from penhin_code.tools.shell import bash
from penhin_code.tools.workspace import Workspace, current_workspace, using_workspace


def test_permission_modes_are_runtime_parent_modes_only() -> None:
    assert {mode.value for mode in PermissionMode} == {
        "default",
        "auto-review",
        "full-access",
    }


def test_normalize_permission_mode_rejects_unknown_mode() -> None:
    raised = False
    try:
        normalize_permission_mode("verification")
    except ValueError:
        raised = True

    assert raised is True


def _check(flow, command, mode="default", **options):
    return flow.permission(
        bash, {"command": command, **options}, mode=mode, planning_active=False,
        runtime=None, workspace=current_workspace(),
    )


@pytest.mark.parametrize("mode", ["default", "auto-review"])
def test_session_grants_only_pending_parts(mode):
    flow = ApprovalFlow()
    flow.approve(bash, {"command": "npm test"})
    command = "git status && npm test; npm run lint || npm run fallback"
    wait = _check(flow, command, mode)
    assert wait.kind == "wait"
    assert wait.payload["requires_approval"] == ["npm run lint", "npm run fallback"]
    message, choices = flow.request(wait.payload)
    assert command in message and "requires_approval" in message
    assert [c.key for c in choices] == ["1", "2", "4"]
    assert flow.answer(wait.payload, "1", [bash])
    assert _check(flow, command, mode).kind == "wait"
    assert flow.answer(wait.payload, "2", [bash])
    assert _check(flow, "npm run lint && git status", mode).kind == "allow"
    assert _check(flow, "npm run fallback", mode, timeout_seconds=42).kind == "wait"


def test_auto_review_instructions_only_add_tool_selection_hints() -> None:
    auto = ApprovalFlow.instructions("auto-review")
    assert "Prefer read" in auto
    assert "edit(edits=...)" in auto

    for mode in ("default", "full-access"):
        instructions = ApprovalFlow.instructions(mode)
        assert "edit(edits=...)" not in instructions
        assert "Prefer read" not in instructions


@pytest.mark.parametrize("command", [
    "cd src && npm test", "export VAR=yes; npm test", "VAR=yes npm test",
    "npm test | head", "npm test > out", "git status && npm test > out",
    "git status && npm test # comment", "git status && npm test &",
    "git status && npm test $(pwd)", "git status && npm test *",
    "echo '&&' npm test", "npm test && echo 'a; b'",
    "printf -vVAR yes && npm test", "printf %n VAR && npm test",
])
def test_unrecognized_or_context_dependent_commands_cannot_borrow_grants(command):
    flow = ApprovalFlow()
    flow.approve(bash, {"command": "npm test"})
    wait = _check(flow, command)
    assert wait.kind == "wait"
    assert "requires_approval" not in wait.payload


def test_grants_do_not_cross_workspaces_or_override_preflight(tmp_path):
    flow = ApprovalFlow()
    flow.approve(bash, {"command": "npm test"})
    other = tmp_path / "other"
    other.mkdir()
    with using_workspace(Workspace(other)):
        assert _check(flow, "npm test").kind == "wait"
    assert _check(flow, "cat .env && npm test", "full-access").kind == "deny"
    assert _check(flow, "git status && npm test").kind == "allow"


def test_declined_check_and_shell_invocation_share_one_refusal_across_restarts(tmp_path):
    from penhin_code.agent.report import CodingReport

    report = CodingReport(tmp_path, "worker")
    report.start()
    check = "printf verified"
    report.record("declined_calls", permissions.decline_key("run_required_check", {}, required_check=check))
    reopened = CodingReport(tmp_path, "worker")
    assert permissions.was_declined(reopened, "bash", {"command": check, "tail_lines": 20})
    assert not permissions.was_declined(reopened, "run_required_check", {}, required_check="printf different")


def test_private_inputs_restrict_tools_until_the_reservation_is_released(tmp_path):
    from penhin_code.agent.report import CodingReport

    report = CodingReport(tmp_path, "worker")
    workspace = Workspace(tmp_path)

    def restriction(tool, **arguments):
        return permissions.workspace_restriction(tool, arguments, workspace=workspace, report=report, member=None)

    workspace.set_inputs({"source": "reader"}, "worker")
    assert restriction("read", path="output:history")
    assert restriction("bash", command="pwd")
    assert restriction("run_required_check")
    assert restriction("edit", path="public") is None
    workspace.set_inputs({"source": "reader"}, "reader")
    assert restriction("read", path="source") is None
    assert restriction("edit", path="source")
    workspace.set_inputs({}, "reader")
    assert restriction("bash", command="pwd") is None


class FakeRuntime:
    profile = None
    thinking_level = "high"

    def __init__(self, reply: str = "", error: Exception | None = None):
        self.reply = reply
        self.error = error
        self.calls: list[dict] = []

    def generate_text_result(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return SimpleNamespace(text=self.reply, usage=None, stop_reason="end_turn")


def test_review_action_allows_only_exact_allow_for_json_input():
    runtime = FakeRuntime(" ALLOW\n")
    action = {"tool": "bash", "command": "npm test"}

    assert review_action(runtime, "run the test suite", action) == "allow"

    call = runtime.calls[0]
    assert call["max_tokens"] >= 1024
    assert call["retry_delays"] == () and call["circuit_breaker"] is None
    assert call["thinking_level"] == "high"
    assert json.loads(call["prompt"]) == {
        "task": "run the test suite",
        "action": action,
    }
    assert "not authorization" in call["system"]
    assert "BLOCK" in call["system"]


def test_review_does_not_resubmit_a_failed_result_call():
    runtime = FakeRuntime(error=AttributeError("provider error"))
    events = []
    assert review_action(runtime, "run tests", {"command": "npm test"}, on_review=events.append) == "unavailable"
    assert len(runtime.calls) == 1
    event, = events
    assert event["verdict"] == "unavailable" and event["usage"] is None


def test_review_action_sends_compact_json_with_unchanged_threshold():
    runtime = FakeRuntime("ALLOW")
    action = {"tool": "bash", "command": "npm test", "meta": {"a": 1, "b": 2}}

    assert review_action(runtime, "run the test suite", action) == "allow"
    prompt = runtime.calls[0]["prompt"]
    assert len(prompt) < len(json.dumps({"task": "run the test suite", "action": action}))
    assert json.loads(prompt) == {"task": "run the test suite", "action": action}

    base = json.dumps(
        {"task": "run tests", "action": {"command": ""}},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    fill = 8000 - len(base.encode())
    assert review_action(FakeRuntime("ALLOW"), "run tests", {"command": "x" * fill}) == "allow"
    assert review_action(FakeRuntime("ALLOW"), "run tests", {"command": "x" * (fill + 1)}) == "uncertain"


@pytest.mark.parametrize("reply", [
    "", "maybe", "allow", "ALLOW because", "ASK_USER or ALLOW", "BLOCK because",
])
def test_review_action_treats_unclear_replies_as_uncertain(reply):
    action = {"tool": "bash", "command": "npm test"}

    assert review_action(FakeRuntime(reply), "run tests", action) == "uncertain"


def test_review_action_is_conservative_on_ask_block_and_failures():
    action = {"tool": "bash", "command": "npm test"}

    assert review_action(FakeRuntime("ASK_USER"), "explain tests", action) == "ask"
    assert review_action(FakeRuntime("BLOCK\n"), "explain tests", action) == "block"
    assert review_action(FakeRuntime(error=RuntimeError("offline")), "run tests", action) == "unavailable"
    assert review_action(None, "run tests", action) == "unavailable"

    runtime = FakeRuntime("ALLOW")
    assert review_action(runtime, " ", action) == "uncertain"
    assert review_action(runtime, "run tests", "not a dict") == "uncertain"
    assert runtime.calls == []


def test_review_action_never_allows_redacted_or_oversized_input(monkeypatch):
    runtime = FakeRuntime("ALLOW")

    monkeypatch.setattr(permissions, "safe_value", lambda value: {**value, "action": "[REDACTED]"})
    assert review_action(runtime, "run tests", {"command": "deploy --token x"}) == "ask"

    monkeypatch.undo()
    assert review_action(runtime, "run tests", {"command": "x" * 9000}) == "uncertain"
    assert runtime.calls == []
