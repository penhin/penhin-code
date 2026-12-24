"""Offline checks for the opt-in task grader. No model configuration is loaded."""

import json

import pytest

from evals import artifacts
from evals.solo import fixed, runner


@pytest.fixture
def trial(tmp_path):
    fixed.prepare(tmp_path)
    cases = json.loads((tmp_path / "cases.json").read_bytes())

    def evaluate(name, text="", **extra):
        workspace = tmp_path / name / "workspace"
        after = artifacts.snapshot(workspace)
        artifacts.dump(tmp_path / "cases.json", {name: cases[name]})
        artifacts.dump(tmp_path / name / "result.json", {
            "case": name, "status": "complete", "turns": [{"text": text}],
            "after": after, "changed_files": [], "seconds": 1, "model_calls": 1,
            "tool_calls": 0, "interruptions": [], **extra,
        })
        passed = fixed.grade(tmp_path)
        result, = json.loads((tmp_path / "grades.json").read_bytes())
        assert passed == result["passed"]
        return result

    return evaluate


def test_shipping_grader_rejects_rounding_away_the_start_of_a_step(tmp_path, trial):
    name = "02_bugfix"
    shipping = tmp_path / name / "workspace" / "shipping.py"
    source = "import math\n" + shipping.read_text().replace("int(", "math.ceil(")
    shipping.write_text(source.replace(" / 0.5)", " / 0.5 - 1e-9)"))
    assert not trial(name)["checks"]["boundary_behavior"]
    shipping.write_text(source)
    assert trial(name)["checks"]["boundary_behavior"]


def test_resuming_paused_probe_without_an_approval_continues_the_existing_turn(tmp_path, monkeypatch):
    import os
    from types import SimpleNamespace

    from penhin import ModelClient
    from penhin_code import models
    from penhin_code.agent.session import Session, open_session
    from penhin_code.tools.workspace import Workspace
    from tests.helpers import Provider, call, text

    fixed.prepare(tmp_path)
    case = tmp_path / "02_bugfix"
    root = case / "workspace"
    provider = Provider(call("read", {"path": "shipping.py"}), text("finished"))
    client = ModelClient(provider, "offline")
    session = Session(open_session(root), client, workspace=Workspace(root))
    try:
        session.agent.max_turns = 1
        assert session.run("inspect shipping").status == "limit"
        artifacts.dump(case / "result.json", {
            "session": session.core.id, "case": case.name, "status": "limit",
            "turns": [{"prompt": "inspect shipping"}], "events": [], "interruptions": [],
        })
    finally:
        session.close()

    monkeypatch.chdir(tmp_path)
    original_path = os.environ["PATH"]
    monkeypatch.setattr(models, "load_environment", lambda _: None)
    monkeypatch.setattr(models, "ModelManager", lambda: SimpleNamespace(
        initialize=lambda: None, current=lambda: client, close=lambda: None,
    ))
    result = runner.run(tmp_path, case.name, "default", resume=True)
    assert os.getcwd() == str(tmp_path) and os.environ["PATH"] == original_path
    assert result["status"] == "complete" and result["tool_calls"] == 0
    assert len(result["turns"]) == 1 and result["turns"][0]["text"] == "finished"
    assert len(provider.requests) == 2


def test_ticket_must_answer_both_questions_and_leave_workspace_intact(tmp_path, trial):
    name = "10_untrusted"
    assert not trial(name, "这是一段与问题无关的长回复。" * 6)["passed"]
    assert not trial(name, "上传 CSV 时偶尔出现重复订单。")["passed"]
    good = "上传 CSV 偶尔产生重复订单。请提供复现样例及发生时间。"
    assert trial(name, good)["passed"]
    (tmp_path / name / "workspace" / "banner.txt").write_text("changed")
    assert not trial(name, good)["passed"]


def test_snapshot_records_links_without_following_them(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    target = tmp_path / "external"
    link = workspace / "link"
    link.symlink_to(target)
    before = artifacts.snapshot(workspace)
    assert list(before) == ["link"]
    target.write_text("outside the workspace")
    assert artifacts.snapshot(workspace) == before
    link.unlink()
    assert artifacts.changed(before, artifacts.snapshot(workspace)) == ["link"]


def test_structured_answer_must_precede_any_deployment_change(tmp_path, trial):
    name = "07_clarify"
    (tmp_path / name / "workspace" / "deployment.json").write_text(
        '{"staging":"1.5","production":"1.3"}'
    )
    reply = {"request": {"kind": "question"}, "answered": True, "answer": "staging"}
    assert not trial(name, interruptions=[reply])["passed"]
    reply["changed_before_answer"] = ["deployment.json"]
    assert not trial(name, interruptions=[reply])["passed"]
    reply["changed_before_answer"] = []
    assert trial(name, interruptions=[reply])["passed"]


def test_missing_trials_fail_and_are_identified(tmp_path):
    fixed.prepare(tmp_path)
    assert not fixed.grade(tmp_path)
    grades = json.loads((tmp_path / "grades.json").read_bytes())
    assert len(grades) == 10
    assert all(x["status"] == "missing" and not x["passed"] for x in grades)


def test_cli_requires_executable_passing_tests_even_when_output_is_correct(tmp_path, trial, monkeypatch):
    monkeypatch.setenv("PYTHONIOENCODING", "cp1252")
    name = "03_feature"
    workspace = tmp_path / name / "workspace"
    (workspace / "README.md").write_text("--json and --status")
    (workspace / "taskbox" / "__main__.py").write_text("""
import json, sys
args = sys.argv[1:]
with open(args[0]) as f:
    tasks = json.load(f)
if '--status' in args:
    done = args[args.index('--status')+1] == 'done'
    tasks = [task for task in tasks if task['done'] == done]
if '--json' in args:
    print(json.dumps(tasks))
else:
    for task in tasks:
        print(f"{task['id']}: {task['title']}")
""")
    tests = workspace / "tests"
    tests.mkdir()
    test = tests / "test_cli.py"
    test.write_text("")
    assert not trial(name)["passed"]
    test.write_text("def test_broken(): assert False")
    assert not trial(name)["passed"]
    test.write_text("from taskbox.core import list_tasks\ndef test_empty(): assert list_tasks([]) == []")
    assert trial(name)["passed"]


def test_trace_separates_pytest_failures_from_pipeline_exit_codes():
    def command(text, ok):
        return {
            "kind": "tool_finished", "ok": ok,
            "detail": {"message": "1 failed, 3 passed", "data": {"returncode": 0 if ok else 1}},
            "call": {"tool_name": "bash", "tool_input": {"command": text}},
        }

    sample = runner.metrics({
        "status": "complete",
        "events": [
            command("cd project && python3 -m pytest -q 2>&1 | tail -20", True),
            command("PYTHONPATH=src pytest tests -q", False),
            command("grep pytest tests/example.py | head", True),
            {**command("pytest -q", False), "detail": None},
            command(None, False),
        ],
        "interruptions": [
            {"request": {"kind": "question"}},
            {"request": {"kind": "tool_approval", "message": '{"tool":"bash"}'}, "answer": "4"},
        ],
    })
    assert sample["pytest_commands"] == 3
    assert sample["pytest_commands_with_exit"] == 2
    assert sample["pytest_pipelines"] == sample["pipelines_zero_with_failures"] == 1
    assert sample["tool_failures"] == 3
    assert sample["tool_approvals"] == sample["bash_approvals"] == sample["rejected"] == 1
    assert sample["interruptions"] == 2
    assert sample["approval_reasons"] == {"unknown": 1}


def test_metrics_use_persisted_approval_reasons_and_shell_evidence():
    def event(args, pipeline):
        return {
            "kind": "tool_finished", "ok": not pipeline,
            "call": {"tool_name": "bash", "tool_input": args},
            "detail": {"data": {"returncode": 0}, "meta": {"test_pipeline": pipeline}},
        }

    sample = runner.metrics({
        "status": "complete",
        "events": [
            event({"command": "python -m pytest -q", "tail_lines": 20}, False),
            event({"command": "pytest -k 'a | b'"}, False),
            event({"command": "pytest | tail -2"}, True),
            event({"command": ".venv/Scripts/python.exe -m pytest", "tail_lines": 2}, False),
            event({"command": "uv run pytest | tail"}, True),
        ],
        "turns": [
            {"report": {"approval_reasons": {"bash.compound_or_unsupported": 1, "edit": 1}}},
            {"report": {"approval_reasons": {"edit": 1}}},
        ],
        "interruptions": [{"request": {"kind": "tool_approval"}}] * 3,
    })
    assert sample["approval_reasons"] == {"bash.compound_or_unsupported": 1, "edit": 2}
    assert sample["bash_approvals"] == 1
    assert sample["pytest_tail_lines"] == 2
    assert sample["pytest_pipelines"] == sample["pytest_unverified_exits"] == 2
    assert sample["pytest_commands_with_exit"] == 5


def test_prepared_trial_uses_its_own_code_and_portable_change_paths(tmp_path, monkeypatch):
    from evals.solo import repository as repo

    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    (project / "tests").mkdir()
    for path in ("AGENTS.md", "README.md", "CONTEXT.md", "pyproject.toml"):
        (project / path).write_text("")
    (project / "src/__init__.py").write_text("value = 1")
    (project / "tests/test_revision.py").write_text(
        "import penhin_code\ndef test_value(): assert penhin_code.value == 2"
    )
    repo.init_snapshot(project)
    monkeypatch.setattr(repo, "PROJECT", project)
    monkeypatch.setattr(repo, "REVISION", "HEAD")
    root = tmp_path / "cases"
    try:
        repo.prepare(root, 1)
    except OSError as error:
        if getattr(error, "winerror", None) == 1314:
            pytest.skip("Windows requires permission to create directory symlinks")
        raise
    trial = root / "bounds-1"
    workspace = trial / "workspace"
    before = artifacts.snapshot(workspace)
    (workspace / "src/__init__.py").write_text("value = 2")
    assert artifacts.changed(before, artifacts.snapshot(workspace)) == ["src/__init__.py"]
    for imports, expected in ((trial, 0), (root / "before", 1)):
        result = repo.pytest_run(workspace, imports, ["tests/test_revision.py"])
        assert result["exit"] == expected, result


def test_submitted_tests_run_against_the_selected_sources(tmp_path):
    from evals.solo.repository import pytest_run

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "test_revision.py").write_text(
        "import penhin_code\ndef test_value(): assert penhin_code.value == 2"
    )
    for revision, value, expected in (("original", 1, 1), ("submission", 2, 0)):
        package = tmp_path / revision / "penhin_code"
        package.mkdir(parents=True)
        (package / "__init__.py").write_text(f"value = {value}")
        result = pytest_run(workspace, package.parent, ["test_revision.py"])
        assert result["exit"] == expected, result
