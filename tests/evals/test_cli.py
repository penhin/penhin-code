"""Exercise the same entry point used for opt-in trials, without contacting a model."""

import json
from pathlib import Path
import subprocess
import sys

import pytest


def cli(*args):
    return subprocess.run(
        [sys.executable, "-X", "utf8", "-m", "evals", *args],
        cwd=Path(__file__).resolve().parents[2], text=True, encoding="utf-8", capture_output=True, timeout=30,
    )


def test_menu_lists_all_suites_without_configuring_a_model():
    result = cli("--help")
    assert result.returncode == 0, result.stderr
    for suite in ("coordinator", "delivery", "fixed", "repository", "benchmark"):
        assert suite in result.stdout


def test_report_benchmark_samples_a_temporary_workspace_and_restores_the_caller():
    from evals.benchmarks.report import measure
    from penhin_code.tools.workspace import current_workspace

    caller = current_workspace()
    sample = measure(8)
    assert sample["files"] == 8 and len(sample["milliseconds"]) == 5
    assert current_workspace() is caller


@pytest.mark.parametrize(("suite", "count"), [("coordinator", 6), ("fixed", 10)])
def test_offline_prepare_and_grade_missing_results(tmp_path, suite, count):
    root = tmp_path / "含空格 的目录"
    result = cli(suite, "prepare", "--root", root)
    assert result.returncode == 0, result.stderr
    assert len(list(root.glob("*/workspace"))) == count
    manifest = (root / "cases.json").read_bytes()
    assert cli(suite, "prepare", "--root", root).returncode != 0
    assert (root / "cases.json").read_bytes() == manifest
    missing = cli(suite, "grade", "--root", root)
    assert missing.returncode == 1, missing.stderr
    grades = json.loads((root / "grades.json").read_text(encoding="utf-8"))
    assert len(grades) == count
    assert all(item["status"] == "missing" and not item["passed"] for item in grades)


@pytest.mark.parametrize("args", [
    ("coordinator", "run"), ("coordinator", "run", "--case", "quick", "--all"),
    ("repository", "run"), ("fixed", "resume"), ("delivery", "run"),
])
def test_invalid_selection_fails_before_execution(tmp_path, args):
    result = cli(*args, "--root", tmp_path)
    assert result.returncode == 2, result.stderr
    assert not list(tmp_path.iterdir())
