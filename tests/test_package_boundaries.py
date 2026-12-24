import ast
import subprocess
import sys
import tomllib
from importlib.util import resolve_name
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "src"


def test_every_host_package_is_installed_without_development_suites():
    settings = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    declared = settings["tool"]["setuptools"]["packages"]
    discovered = {
        ".".join(("penhin_code", *path.parent.relative_to(PACKAGE).parts))
        for path in PACKAGE.rglob("__init__.py")
    }
    assert set(declared) == discovered
    for path in PACKAGE.rglob("*.py"):
        assert not {name for name in imports(path) if name.split(".")[0] in {"evals", "tests"}}, path


def imports(path, package_root=PACKAGE):
    tree = ast.parse(path.read_bytes())
    package = ".".join(("penhin_code", *path.relative_to(package_root).parent.parts))
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            name = node.module or ""
            if node.level:
                name = resolve_name("." * node.level + name, package)
            if name:
                found.add(name)
                found.update(f"{name}.{alias.name}" for alias in node.names)
    return found


def test_boundary_check_resolves_relative_and_plain_imports(tmp_path):
    path = tmp_path / "agent" / "runner.py"
    path.parent.mkdir()
    path.write_text("from ..cli import ui\nfrom .. import providers\nimport penhin_code.plugins\n")
    assert {"penhin_code.cli", "penhin_code.providers", "penhin_code.plugins"} <= imports(path, tmp_path)


def test_kernel_implementations_and_old_plugin_platform_are_retired():
    retired = ["plugins", "providers", "agent/session_manager.py", "agent/compaction.py", "runtime/client.py", "runtime/retry.py", "auth", "tools/execution", "tools/catalog.py", "tools/registry.py"]
    assert not [name for name in retired if (PACKAGE / name).exists()]
    for path in PACKAGE.rglob("*.py"):
        assert not {name for name in imports(path) if name.startswith(("penhin_code.plugins", "penhin_code.providers"))}


def test_same_responsibility_fragments_are_retired():
    retired = (
        "agent/runner.py",
        "approval_rules.py",
        "agent/clarification.py",
        "agent/dialogue.py",
        "agent/prompts.py",
        "tools/coding.py",
        "agent/planning.py",
        "agent/projection.py",
        "agent/session_store.py",
        "runtime/manager.py",
        "runtime/settings.py",
        "tools/artifacts.py",
        "tools/auto_review.py",
        "tools/changes.py",
        "tools/output_budget.py",
        "tools/builtin",
        "cli/commands/auth.py",
        "cli/commands/runtime.py",
        "cli/commands/language.py",
        "cli/commands/permissions.py",
        "cli/commands/modules.py",
        "cli/commands/types.py",
        "cli/prompt_queue.py",
        "cli/drafts.py",
        "cli/agent_adapter.py",
        "cli/i18n.py",
        "cli/commands/__init__.py",
        "cli/commands/router.py",
        "cli/commands/providers.py",
        "cli/commands/session.py",
        "cli/commands/settings.py",
        "infrastructure/observability.py",
        "infrastructure/modules.py",
        "runtime/enhancements.py",
        "runtime",
        "infrastructure",
    )
    assert not [name for name in retired if (PACKAGE / name).exists()]
    old_modules = tuple(
        "penhin_code." + name.removesuffix(".py").replace("/", ".")
        for name in retired
    )
    for path in PACKAGE.rglob("*.py"):
        assert not {
            name for name in imports(path)
            if any(name == old or name.startswith(old + ".") for old in old_modules)
        }, path


def test_host_imports_core_and_does_not_import_terminal_into_business_tools():
    assert "penhin" in imports(PACKAGE / "agent/session.py")
    for module in ("tools/files.py", "tools/shell.py", "agent/session.py"):
        assert "penhin" in imports(PACKAGE / module)
    for path in PACKAGE.rglob("*.py"):
        relative = path.relative_to(PACKAGE)
        if relative.parts[0] == "cli" or relative.as_posix() == "core_host.py":
            continue
        assert not {name for name in imports(path) if name.startswith("penhin_code.cli")}, path


def test_presenters_use_session_operations_instead_of_execution_internals():
    paths = [*(PACKAGE / "cli").rglob("*.py"), PACKAGE / "core_host.py"]
    for path in paths:
        tree = ast.parse(path.read_bytes())
        forbidden = {"core", "agent", "runner", "runtime_manager"}
        leaked = {
            node.attr for node in ast.walk(tree)
            if isinstance(node, ast.Attribute) and node.attr in forbidden
        }
        assert not leaked, (path, leaked)
        if path != PACKAGE / "cli/main.py":
            assert "penhin_code.models.ModelManager" not in imports(path)


def test_importing_host_does_not_load_terminal_or_vendor_sdks():
    result = subprocess.run([sys.executable, "-c", '''
import sys
import penhin
def forbid_factory(*args, **kwargs):
    raise AssertionError("metadata inspection must not activate plugins")
penhin.load_plugin = forbid_factory
from penhin_code.agent.session import Session
from penhin_code.models import ModelManager
from penhin_code.modules import module_catalog, discover_enhancements
from penhin import Agent
module_catalog()
discover_enhancements()
assert not [name for name in sys.modules if name.startswith(('penhin_code.cli', 'openai.', 'anthropic.'))]
'''], cwd=ROOT, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
