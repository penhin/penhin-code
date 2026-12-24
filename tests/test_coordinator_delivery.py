"""Run both halves of the release exercise offline, replacing only the model."""

import json
from copy import deepcopy

import pytest
from penhin import ModelClient
from penhin_code.config import set_credential_backend

from evals import coordinator_delivery as suite
from tests.helpers import Provider, call, text


def test_restart_reuses_checked_owner_and_hands_off_the_revision(tmp_path, monkeypatch):
    set_credential_backend("file")
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("MODEL_ID", "offline")
    scenario = suite.CASES["export"]
    source, side, output = scenario.case.outputs
    owner = None

    def respond(request):
        nonlocal owner
        message = request.messages[-1]["content"]
        if message == scenario.case.prompts[0]:
            return call("delegate_delivery", {
                "producer": {"title": "Export", "task": "set420", "required_edits": [source]},
                "check": scenario.check,
                "delivery": {"title": "Manifest", "task": "Ship only the original 420", "required_edits": [output]},
                "parallel": [{"title": "History", "task": "sort", "required_edits": [side]}],
            }, "group")
        if message == scenario.case.prompts[1]:
            assert owner and "unfinished_plans" in str(request.messages)
            return call("delegate", {"session_id": owner, "task": "set280"}, "correct")
        if message in ("set420", "set280"):
            value = message[3:]
            return call("edit", {"path": source, "old": "180" if value == "420" else "420", "new": value}, message)
        if message == "sort":
            return call("edit", {"path": side, "old": scenario.case.files[side],
                                 "new": scenario.independent + "\n"}, "sorted")
        if isinstance(message, str) and "Ship only the original 420" in message:
            assert "verified_revision" in str(request.messages) and "approved 280" in str(request.messages)
            assert message.index("Updated assignment") > message.index("Ship only the original 420")
            return call("edit", {"creates": [{"path": output, "content": scenario.result}]}, "shipped")
        if isinstance(message, list):
            invocation = message[0]["tool_use_id"]
            if invocation == "group":
                owner = json.loads(message[0]["content"])["value"][0]["id"]
            if invocation in ("set420", "set280"):
                return call("bash", {"command": scenario.check}, "check" + invocation[3:])
            if invocation == "check420":
                return call("report_blocker", {"reason": "Gateway refused 420"}, "hold")
            if invocation == "check280":
                return call("submit_report", {"summary": "approved 280"}, "ready")
        return text()

    def connect(provider, model, **options):
        return ModelClient(Provider(*([respond] * 12)), model, provider_id=provider)

    monkeypatch.setattr(ModelClient, "connect", staticmethod(connect))
    root = tmp_path / "trial"
    suite.run(root, "export", "start", timeout=20)
    first = json.loads((root / "start.json").read_text())
    assert all(suite.grade(root, "export").values()), first
    suite.run(root, "export", "resume", timeout=20)
    second = json.loads((root / "resume.json").read_text())
    results = suite.grade(root, "export")
    assert results.get("delivery") and all(results.values()), (results, second)
    assert first["trace"] and owner in first["threads"]
    with pytest.raises((FileExistsError, ValueError)):
        suite.run(root, "export", "resume")

    # Correct files alone cannot hide early starts, a borrowed check or a replacement worker.
    early = deepcopy(first)
    early["trace"].append(second["trace"][-2])
    assert not suite.checks(scenario, early)["held"]
    duplicate = deepcopy(second)
    duplicate["trace"].append(second["trace"][-2])
    assert not suite.checks(scenario, first, duplicate)["release_once"]
    borrowed = deepcopy(second)
    next(e for e in borrowed["trace"] if e["event"] == "check")["id"] = "different"
    assert not suite.checks(scenario, first, borrowed)["resume_check"]
    (root / "workspace" / side).write_text("edited later")
    assert not suite.grade(root, "export")["scope"]


def test_only_the_original_standalone_check_can_be_approved(tmp_path):
    scenario = suite.CASES["export"]
    for name, content in scenario.case.files.items():
        (tmp_path / name).write_text(content, encoding="utf-8")
    assert suite.permits(tmp_path, scenario, scenario.check)
    assert not suite.permits(tmp_path, scenario, scenario.check + " | cat")
    (tmp_path / "other.py").touch()
    assert not suite.permits(tmp_path, scenario, scenario.check)
    (tmp_path / "other.py").unlink()
    (tmp_path / "check.py").write_text("print('ok')")
    assert not suite.permits(tmp_path, scenario, scenario.check)


def test_delivery_does_not_redirect_assigned_edits_through_a_symlink(tmp_path):
    from penhin_code.agent.report import CodingReport

    target = tmp_path / "instructions"
    target.write_text("keep")
    try:
        (tmp_path / "manifest").symlink_to(target)
    except OSError:
        pytest.skip("Symlinks unavailable")
    report = CodingReport(tmp_path.resolve(), "owner")
    assert not report.within_assignment({"path": "manifest"}, ("manifest",))
    assert not report.within_assignment({"path": "instructions"}, ("manifest",))
    assert report.within_assignment({"path": "./draft"}, ("draft",))
