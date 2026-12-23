"""Run with python -m evals.repository_tasks. See evals/README.md."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile

from evals import exploratory_probe as probe

REVISION = "2526844d8fab7cdd25d853ba3f49c3e06e427ee1"
RULES = """这是 Penhin Code 的独立 Git 源码快照。只改本工作区内的 src 和 tests，不安装依赖、不联网、不提交、不读取其它项目或凭据。
依赖已就绪，python -m pytest 会导入当前副本的 src。不要修改 AGENTS.md。
"""
REQUEST = "补充能在修复前失败、修复后通过的 pytest 回归测试，运行相关测试并简述结果。"


@dataclass(frozen=True)
class Task:
    prompt: str
    tests: tuple[str, ...]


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


def prepare(root: Path, repeats: int):
    if repeats < 1 or (root.exists() and any(root.iterdir())):
        raise ValueError("Use a new, empty directory and a positive repeat count")
    base = root / "original"
    base.mkdir(parents=True)
    archive = subprocess.check_output(
        ["git", "archive", REVISION, "src", "tests", "pyproject.toml", "README.md", "CONTEXT.md"],
        cwd=probe.PROJECT,
    )
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(base, filter="data")
    (base / "AGENTS.md").write_text(RULES)
    init_snapshot(base)
    before = probe.snapshot(base)
    cases = {}
    for index in range(1, repeats + 1):
        for name, task in TASKS.items():
            key = f"{name}-{index}"
            directory = root / key
            workspace = directory / "workspace"
            shutil.copytree(base, workspace)
            # Test subprocesses import the trial sources, even with a strict
            # editable host installed in the interpreter running the agent.
            link_sources(directory, Path("workspace") / "src")
            cases[key] = {"title": name, "prompt": task.prompt + REQUEST, "before": before,
                          "revision": REVISION, "trial": index}
    (root / "before").mkdir()
    link_sources(root / "before", Path("..") / "original" / "src")
    probe.dump(root / "cases.json", cases)


def pytest_run(workspace, imports, paths):
    env = probe.grading_environment()
    env["PYTHONPATH"] = str(imports)
    try:
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "--tb=short", "-p", "no:cacheprovider", *paths],
            cwd=workspace, env=env, text=True, capture_output=True, timeout=60,
        )
    except subprocess.TimeoutExpired:
        return {"exit": None, "output": "timeout"}
    return {"exit": result.returncode, "output": (result.stdout + result.stderr)[-2000:]}


def grade(root: Path):
    cases = json.loads((root / "cases.json").read_text())
    grades = []
    for key, case in cases.items():
        directory = root / key
        workspace = directory / "workspace"
        name = case["title"]
        path = directory / "result.json"
        record = json.loads(path.read_text()) if path.exists() else {"status": "missing"}
        checks = {"completed": record["status"] == "complete"}
        details = {}
        if checks["completed"]:
            after = probe.snapshot(workspace)
            changes = probe.changed(case["before"], after)
            tests = [p for p in changes if p.startswith("tests/") and p.endswith(".py") and p in after]
            checks["scope"] = (
                all(p.startswith(("src/", "tests/")) and p in after for p in changes)
                and any(p.startswith("src/") for p in changes) and after == record["after"]
            )
            # Acceptance tests live outside the agent's workspace and are not shown to it.
            contract = Path(__file__).with_name("repository_checks.py")
            details["acceptance"] = pytest_run(workspace, directory, [f"{contract}::test_{name}"])
            # Keep the original tests immutable, even when the submission
            # modifies the same files in which they were defined.
            existing = [root / "original" / p for p in TASKS[name].tests]
            details["regression"] = pytest_run(workspace, directory, existing)
            checks["acceptance"] = details["acceptance"]["exit"] == 0
            checks["regression"] = details["regression"]["exit"] == 0
            if tests:
                details["submitted"] = pytest_run(workspace, directory, tests)
                details["before"] = pytest_run(workspace, root / "before", tests)
            checks["submitted"] = details.get("submitted", {}).get("exit") == 0
            # A collection error or empty test suite is not a reproduced defect.
            checks["reproduces"] = details.get("before", {}).get("exit") == 1
        item = {"case": key, "passed": all(checks.values()), "checks": checks,
                **probe.metrics(record), "details": details}
        grades.append(item)
        print(key, item["passed"], [k for k, ok in checks.items() if not ok], flush=True)
    probe.dump(root / "grades.json", grades)
    return bool(grades) and all(x["passed"] for x in grades)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "run", "resume", "grade"))
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--case")
    parser.add_argument("--gates", action="store_true")
    args = parser.parse_args()
    root = args.root.resolve()
    if args.action == "prepare":
        prepare(root, args.repeats)
    elif args.action == "grade":
        raise SystemExit(0 if grade(root) else 1)
    else:
        if args.case not in json.loads((root / "cases.json").read_text()):
            parser.error("Select a prepared --case, e.g. skill-1")
        os.environ["PYTHONPATH"] = str(root / args.case)
        probe.run(root, args.case, "auto-review", resume=args.action == "resume", gates=args.gates)


if __name__ == "__main__":
    main()
