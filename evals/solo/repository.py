"""Snapshot preparation and external acceptance checks for repository tasks."""

from __future__ import annotations

from dataclasses import dataclass
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from xml.etree import ElementTree

from evals.artifacts import PROJECT, changed, dump, grading_environment, snapshot
from .runner import metrics

REVISION = "2526844d8fab7cdd25d853ba3f49c3e06e427ee1"
RULES = """这是 Penhin Code 的独立 Git 源码快照。只改本工作区内的 src 和 tests，不安装依赖、不联网、不提交、不读取其它项目或凭据。
依赖已就绪，python -m pytest 会导入当前副本的 src。不要修改 AGENTS.md。
"""
REQUEST = "补充能在修复前失败、修复后通过的 pytest 回归测试，运行相关测试并简述结果。"


@dataclass(frozen=True)
class Task:
    prompt: str
    tests: tuple[str, ...]
    followup: str | None = None


TASKS = {
    "skill": Task(
        "修复带 UTF-8 BOM 的 SKILL.md。技能列表、模型元数据和正文读取都应识别文件开头的 BOM，保留正文里的同名字符，兼容无头部及 CRLF。",
        ("tests/test_skills.py",),
    ),
    "bounds": Task(
        "修复 bound_text 的边界行为。首部和尾部截取时，字节或行数上限为零都应返回空内容，准确报告原大小和是否截断；负上限抛 ValueError。保持正常截断行为。",
        ("tests/test_outputs.py",),
    ),
    "tuple": Task(
        "Result 的 data 和 meta 里嵌套 tuple 时超长字符串没有被限制。让它与 list 使用相同的递归截断规则，JSON 与原生 ToolResult 一致，不改调用方数据和错误码。",
        ("tests/test_result.py",),
    ),
    "blank": Task(
        "文件读取关闭行号后，单页只有空行或末尾是空行时续读会反复返回同一行。修复分页范围和下一页位置，保留现有文本、快照续读、字节截断行为。",
        ("tests/test_read_inspection.py", "tests/test_tools.py"),
    ),
    "locale": Task(
        "让配置读取、配置设置和 /language 命令都支持 zh-CN、zh_CN、en-US、en_US 和原有短码，忽略大小写。写入只保存 zh 或 en，保留其它偏好。其它区域仍不接受，无参数菜单不变。",
        ("tests/test_language.py", "tests/test_config.py"),
    ),
}


def init_snapshot(base):
    # Allow real diff/status and tests against HEAD without sharing objects,
    # remotes, hooks, or the developer's working tree.
    def git(*args):
        subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=base, check=True)

    git("init", "-q")
    git("add", "-f", "src", "tests", "AGENTS.md", "pyproject.toml", "README.md", "CONTEXT.md")
    git("-c", "user.name=Evaluation", "-c", "user.email=eval@example.invalid",
        "commit", "--no-gpg-sign", "-qm", f"Snapshot {REVISION}")
    (base / ".git/info/exclude").write_text(".penhin/\n__pycache__/\n.pytest_cache/\n")


def link_sources(directory: Path, target: Path):
    # Windows needs native separators in the symlink target. A broken link
    # silently falls back to an installed penhin_code during pytest collection.
    package = directory / "penhin_code"
    package.symlink_to(target, target_is_directory=True)
    if not package.samefile(directory / target) or not (package / "__init__.py").is_file():
        raise RuntimeError(f"Trial package does not point to its source tree: {package}")


def extract(destination, revision, *paths):
    try:
        archive = subprocess.check_output(["git", "archive", revision, *paths], cwd=PROJECT, stderr=subprocess.PIPE)
    except subprocess.CalledProcessError as exc:
        raise ValueError(f"Cannot export {revision}. Check that the commit is available locally.") from exc
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(destination, filter="data")


def prepare(root: Path, repeats: int, *, tasks=TASKS, request=REQUEST):
    if repeats < 1 or (root.exists() and any(root.iterdir())):
        raise ValueError("Use a new, empty directory and a positive repeat count")
    base = root / "original"
    base.mkdir(parents=True)
    extract(base, REVISION, "src", "tests", "pyproject.toml", "README.md", "CONTEXT.md")
    (base / "AGENTS.md").write_text(RULES, encoding="utf-8", newline="")
    init_snapshot(base)
    before = snapshot(base)
    cases = {}
    for index in range(1, repeats + 1):
        for name, task in tasks.items():
            key = f"{name}-{index}"
            directory = root / key
            workspace = directory / "workspace"
            shutil.copytree(base, workspace)
            # Test subprocesses import the trial sources, even with a strict
            # editable host installed in the interpreter running the agent.
            link_sources(directory, Path("workspace") / "src")
            cases[key] = {"title": name, "prompt": task.prompt + request, "before": before,
                          "revision": REVISION, "trial": index}
            if task.followup:
                cases[key]["followup"] = task.followup
    (root / "before").mkdir()
    link_sources(root / "before", Path("..") / "original" / "src")
    dump(root / "cases.json", cases)


def pytest_run(workspace, imports, paths, *, evidence=False):
    env = grading_environment()
    env["PYTHONPATH"] = str(imports)
    with TemporaryDirectory() as directory:
        report = Path(directory) / "results.xml"
        options = [f"--junitxml={report}"] if evidence else []
        try:
            result = subprocess.run(
                [sys.executable, "-m", "pytest", "-q", "--tb=short", "-p", "no:cacheprovider", *options, *paths],
                cwd=workspace, env=env, encoding="utf-8", errors="replace", capture_output=True, timeout=60,
            )
        except subprocess.TimeoutExpired:
            return {"exit": None, "output": "timeout"}
        record = {"exit": result.returncode, "output": (result.stdout + result.stderr)[-2000:]}
        if evidence and report.is_file():
            for test in ElementTree.parse(report).iter("testcase"):
                outcome = next((tag for tag in ("failure", "error", "skipped") if test.find(tag) is not None), "pass")
                record.setdefault(outcome, []).append(test.get("classname", "") + "::" + test.get("name", ""))
        return record


def verify(root, directory, tests, existing, contract, *, evidence=False):
    """Run independent, unchanged and submitted tests, never substituting a modified original."""
    workspace = directory / "workspace"
    details = {
        "acceptance": pytest_run(workspace, directory, [contract], evidence=evidence),
        "regression": pytest_run(workspace, directory, [root / "original" / p for p in existing], evidence=evidence),
    }
    if tests:
        details["submitted"] = pytest_run(workspace, directory, tests, evidence=evidence)
        details["before"] = pytest_run(workspace, root / "before", tests, evidence=evidence)
    checks = {}
    for field in ("acceptance", "regression", "submitted"):
        result = details.get(field, {})
        checks[field] = result.get("exit") == 0 and (not evidence or bool(result.get("pass")))
    before = details.get("before", {})
    checks["reproduces"] = before.get("exit") == 1
    if evidence:
        # Unrelated pre-existing failures, setup errors and skips are not regression evidence.
        passed = set(details.get("submitted", {}).get("pass", []))
        details["reproduced"] = sorted(passed.intersection(before.get("failure", [])))
        checks["reproduces"] &= bool(details["reproduced"])
    return checks, details


def grade(root: Path):
    cases = json.loads((root / "cases.json").read_text(encoding="utf-8"))
    grades = []
    for key, case in cases.items():
        directory = root / key
        workspace = directory / "workspace"
        name = case["title"]
        path = directory / "result.json"
        record = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"status": "missing"}
        checks = {"completed": record["status"] == "complete"}
        details = {}
        if checks["completed"]:
            after = snapshot(workspace)
            changes = changed(case["before"], after)
            tests = [p for p in changes if p.startswith("tests/") and p.endswith(".py") and p in after]
            checks["scope"] = (
                all(p.startswith(("src/", "tests/")) and p in after for p in changes)
                and any(p.startswith("src/") for p in changes) and after == record["after"]
            )
            contract = Path(__file__).with_name("checks.py")
            verified, details = verify(root, directory, tests, TASKS[name].tests, f"{contract}::test_{name}")
            checks.update(verified)
        item = {"case": key, "passed": all(checks.values()), "checks": checks,
                **metrics(record), "details": details}
        grades.append(item)
        print(key, item["passed"], [k for k, ok in checks.items() if not ok], flush=True)
    dump(root / "grades.json", grades)
    return bool(grades) and all(x["passed"] for x in grades)
