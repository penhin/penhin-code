import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "penhin_code"


def test_legacy_top_level_python_modules_are_removed() -> None:
    legacy = {
        "agent.py", "commands.py", "compact.py", "main.py", "runtime.py",
        "subagent.py", "task.py", "tool_runtime.py", "ui.py",
    }
    assert not {path.name for path in ROOT.glob("*.py")} & legacy


def test_stable_package_boundaries_exist() -> None:
    required = {
        "cli/main.py", "cli/commands/router.py", "agent/runner.py", "agent/session.py", "agent/session_manager.py",
        "agent/session_store.py",
        "runtime/manager.py", "runtime/client.py",
        "auth/service.py", "auth/oauth/callback.py", "providers/registry.py",
        "providers/protocols.py", "tools/execution/approval.py",
        "tools/execution/validation.py", "tools/execution/observability.py",
        "plugins/service.py", "plugins/runtime.py",
        "infrastructure/atomic_io.py",
    }
    assert not {name for name in required if not (PACKAGE / name).is_file()}


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def test_low_level_packages_do_not_depend_on_cli_or_orchestration() -> None:
    for area in ("agent", "tools", "runtime", "providers", "infrastructure"):
        for path in (PACKAGE / area).rglob("*.py"):
            forbidden = {
                name for name in _imports(path)
                if name.startswith(("penhin_code.cli", "penhin_code.orchestration", "penhin_code.evaluation"))
            }
            assert not forbidden, f"{path.relative_to(ROOT)} imports {sorted(forbidden)}"


def test_public_packages_export_explicit_facades() -> None:
    from penhin_code.agent import Session, SessionManager, SessionStore
    from penhin_code.agent.runner import AgentRunner
    from penhin_code.auth import AuthService
    from penhin_code.cli.commands import CommandRouter
    from penhin_code.runtime import RuntimeManager
    from penhin_code.tools.execution import run_tool

    assert all((AgentRunner, Session, SessionManager, SessionStore, AuthService, CommandRouter, RuntimeManager, run_tool))


def test_importing_runner_does_not_load_optional_hosts():
    import subprocess
    import sys
    result = subprocess.run([sys.executable, '-c', '''
import sys
from penhin_code.agent.runner import AgentRunner
assert not [name for name in sys.modules if name.startswith((
    'penhin_code.cli', 'penhin_code.evaluation', 'penhin_code.orchestration', 'penhin_code.plugins'))]
'''], cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_retired_framework_modules_have_no_imports():
    retired = ("penhin_code.orchestration", "penhin_code.evaluation", "penhin_code.sandbox",
               "penhin_code.agent.subagents", "penhin_code.agent.loop", "penhin_code.agent.state",
               "penhin_code.tools.execution.invocation", "penhin_code.infrastructure.events",
               "penhin_code.runtime.envelope")
    for path in PACKAGE.rglob("*.py"):
        assert not {name for name in _imports(path) if name.startswith(retired)}, path
    for name in retired:
        path = ROOT.joinpath(*name.split("."))
        assert not path.exists() and not path.with_suffix(".py").exists()
