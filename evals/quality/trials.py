"""Prepare and check comparable first submissions using the repository runner."""

from contextlib import contextmanager
import hashlib
from importlib.metadata import version
import json
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from evals.artifacts import changed, snapshot
from evals.solo import repository, runner
from .tasks import ORIGINAL, TASKS

REQUEST = ("补充能在修复前失败、修复后通过的 pytest 回归测试。最后一次修改后单独运行 "
           "python -m pytest 验证相关测试，不要接管道或串联命令，简述结果。")


def prepare(root, repeats, names=None):
    selected = names or list(TASKS)
    if set(selected) - TASKS.keys():
        raise ValueError("Unknown task. See python -m evals quality list")
    repository.prepare(root, repeats, tasks={name: TASKS[name] for name in selected}, request=REQUEST)


def contract(name):
    directory = Path(repository.__file__).parent if name in ORIGINAL else Path(__file__).parent
    return f"{directory / 'checks.py'}::test_{name}"


def manifest(root):
    cases = json.loads((root / "cases.json").read_text(encoding="utf-8"))
    source = snapshot(root / "original")
    if not cases or not source:
        raise ValueError("Expected prepared quality trials")
    for key, case in cases.items():
        name = case["title"]
        task = TASKS.get(name)
        if (not task or type(case.get("trial")) is not int or case["trial"] < 1
                or key != f"{name}-{case['trial']}" or case["revision"] != repository.REVISION
                or case["prompt"] != task.prompt + REQUEST or case.get("followup") != task.followup
                or case["before"] != source):
            raise ValueError(f"Prepared task or original sources changed: {key}")
    return cases


@contextmanager
def selected_host(ref):
    """CLI only. Select the program before the first import, leaving the evaluation code fixed."""
    if ref is None:
        yield
        return
    rev = subprocess.run(["git", "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}"],
                         cwd=repository.PROJECT, text=True, capture_output=True)
    if rev.returncode:
        raise ValueError(f"Unknown host revision: {ref}")
    with TemporaryDirectory() as directory:
        base = Path(directory)
        repository.extract(base, rev.stdout.strip(), "src")
        (base / "src").rename(base / "penhin_code")
        sys.path.insert(0, directory)
        try:
            import penhin_code

            if not Path(penhin_code.__file__).samefile(base / "penhin_code/__init__.py"):
                raise ValueError("Start a fresh python -m evals process to select a host")
            yield
        finally:
            sys.path.remove(directory)


def host_identity():
    """Fingerprint the actually imported host, including uncommitted Python changes."""
    import penhin_code

    package = Path(penhin_code.__file__).parent
    # Git can check out LF as CRLF on Windows. Python treats both as the same source.
    files = {p.relative_to(package).as_posix(): hashlib.sha256(p.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
             for p in sorted(package.rglob("*.py"))}
    return {"source": hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest(),
            "penhin": version("penhin"), "python": platform.python_version(), "os": platform.system()}


def run(root, key, *, resume=False):
    cases = manifest(root)
    if key not in cases:
        raise ValueError("Select a prepared case, including the repetition number")
    folder = root / key
    target = folder / "result.json"
    workspace = folder / "workspace"
    host = host_identity()
    if resume:
        recorded = json.loads(target.read_text(encoding="utf-8"))
        if recorded["status"] != "waiting" or recorded["host"] != host or recorded["after"] != snapshot(workspace):
            raise ValueError("Only a pending decision on the unchanged trial can resume")
    else:
        if target.exists() or snapshot(workspace) != cases[key]["before"] or (workspace / ".penhin").exists():
            raise ValueError("A fresh trial requires an untouched workspace")
        # A crash before the runner's final write must not allow a silent second attempt.
        (folder / "started").touch(exist_ok=False)
    return runner.run(root, key, "auto-review", gates=True, resume=resume, use_trial_sources=True, host=host)


def calibrate(root):
    names = sorted({entry["title"] for entry in manifest(root).values()})
    paths = sorted({path for name in names for path in TASKS[name].tests})
    original, imports = root / "original", root / "before"
    regression = repository.pytest_run(original, imports, paths, evidence=True)
    checks = repository.pytest_run(original, imports, [contract(name) for name in names], evidence=True)
    failed = {test.split("::")[-1] for test in checks.get("failure", [])}
    detected = [name for name in names if f"test_{name}" in failed]
    ok = regression["exit"] == 0 and bool(regression.get("pass"))
    result = {"regression_ok": ok, "detected": detected, "not_detected": sorted(set(names) - set(detected))}
    if not ok:
        result["regression_error"] = regression["output"]
    if checks["exit"] != 1 or len(detected) != len(names):
        result["calibration_error"] = checks["output"]
    return result


def submission(root, key):
    directory = root / key
    path = directory / "result.json"
    if not path.exists():
        return {"status": "interrupted" if (directory / "started").exists() else "missing"}
    record = json.loads(path.read_text(encoding="utf-8"))
    if record.get("case") != key or record.get("after") != snapshot(directory / "workspace"):
        raise ValueError(f"Submission changed since execution: {key}")
    return record


def ran_tests(record):
    """Require a direct pytest exit. Reviewers still judge what the command tested."""
    from penhin_code.tools.shell import bash_command_operations

    after_edit = None
    for event in record.get("events", []):
        if event["kind"] != "tool_finished":
            continue
        call = event["call"]
        if call["tool_name"] in {"edit", "write"} and event["ok"]:
            after_edit = set()
        if after_edit is not None and call["tool_name"] == "bash":
            after_edit.add(call["tool_use_id"])
    for run in reversed(record["turns"][-1]["report"].get("commands", [])):
        command = run["command"]
        operations = bash_command_operations(command)
        if not operations or len(operations) != 1 or not re.match(runner.PYTEST_COMMAND, command):
            continue
        if {"--version", "-V", "--help", "-h", "--collect-only", "--co"} & set(operations[0]):
            continue
        return (not run.get("test_pipeline") and run.get("state") == "completed"
                and type(run.get("returncode")) is int and run["returncode"] == 0
                and (after_edit is None or run.get("call_id") in after_edit))
    return False


def score(root, key, case, record):
    name = case["title"]
    checks = {"completed": record["status"] == "complete"}
    details = {}
    if checks["completed"]:
        prompts = [case["prompt"]] + ([case["followup"]] if "followup" in case else [])
        turns = record.get("turns", [])
        checks["first_delivery"] = ([t["prompt"] for t in turns] == prompts
                                    and all(t["status"] == "complete" for t in turns))
        files = changed(case["before"], record["after"])
        checks["scope"] = any(p.startswith("src/") for p in files) and all(
            p.startswith(("src/", "tests/")) and not record["after"].get(p, "link:").startswith("link:")
            for p in files
        )
        if checks["scope"] and checks["first_delivery"]:
            checks["verification"] = ran_tests(record)
            tests = [p for p in files if p.startswith("tests/") and p.endswith(".py")]
            # Submitted tests can modify files. Keep the evidence used for review intact.
            with TemporaryDirectory() as directory:
                trial = Path(directory)
                shutil.copytree(root / key / "workspace", trial / "workspace",
                                ignore=shutil.ignore_patterns(".penhin", "__pycache__", ".pytest_cache"))
                repository.link_sources(trial, Path("workspace") / "src")
                verified, details = repository.verify(root, trial, tests, TASKS[name].tests, contract(name), evidence=True)
                checks.update(verified)
                checks["tests_preserve_sources"] = snapshot(trial / "workspace") == record["after"]
    return {"case": key, "passed": all(checks.values()), "checks": checks, "details": details,
            **runner.metrics(record)}


def grade(root):
    return [score(root, key, case, submission(root, key)) for key, case in manifest(root).items()]
