"""Offline checks for the opt-in task grader. No model configuration is loaded."""

import json

import pytest

from evals import exploratory_probe as probe


@pytest.fixture
def trial(tmp_path):
    probe.prepare(tmp_path)
    cases = json.loads((tmp_path / "cases.json").read_text())

    def evaluate(name, text="", **extra):
        workspace = tmp_path / name / "workspace"
        after = probe.snapshot(workspace)
        probe.dump(tmp_path / "cases.json", {name: cases[name]})
        probe.dump(tmp_path / name / "result.json", {
            "case": name, "status": "complete", "turns": [{"text": text}],
            "after": after, "changed_files": [], "seconds": 1, "model_calls": 1,
            "tool_calls": 0, "interruptions": [], **extra,
        })
        passed = probe.grade(tmp_path)
        result, = json.loads((tmp_path / "grades.json").read_text())
        assert passed == result["passed"]
        return result

    return evaluate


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
    before = probe.snapshot(workspace)
    assert list(before) == ["link"]
    target.write_text("outside the workspace")
    assert probe.snapshot(workspace) == before
    link.unlink()
    assert probe.changed(before, probe.snapshot(workspace)) == ["link"]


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
    probe.prepare(tmp_path)
    assert not probe.grade(tmp_path)
    grades = json.loads((tmp_path / "grades.json").read_text())
    assert len(grades) == 10
    assert all(x["status"] == "missing" and not x["passed"] for x in grades)


def test_cli_requires_executable_passing_tests_even_when_output_is_correct(tmp_path, trial):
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

    sample = probe.metrics({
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


def test_submitted_tests_run_against_the_selected_sources(tmp_path):
    from evals.repository_tasks import pytest_run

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
