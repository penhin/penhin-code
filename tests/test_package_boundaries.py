import ast
import subprocess
import sys
import tomllib
from importlib.util import resolve_name
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "src"
DESKTOP = ROOT / "clients/desktop/host.py"
DESKTOP_SCRIPTS = (DESKTOP, DESKTOP.with_name("review.py"))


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
    package = "clients.desktop" if path in DESKTOP_SCRIPTS else ".".join(
        ("penhin_code", *path.relative_to(package_root).parent.parts)
    )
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


def test_host_uses_public_execution_and_transport_hooks():
    private = {"_acommit", "_commit", "_aexclusive", "_model_turn", "_finish_call", "_catalog",
               "_borrow_provider", "_ensure_provider"}
    for path in [*PACKAGE.rglob("*.py"), *DESKTOP_SCRIPTS]:
        names = imports(path)
        assert not {name for name in names if name.startswith("penhin.") and "._" in name}, path
        tree = ast.parse(path.read_bytes())
        for function in tree.body:
            if path == DESKTOP and isinstance(function, ast.FunctionDef) and function.name == "configure_legacy_images":
                continue
            for node in ast.walk(function):
                if isinstance(node, ast.Attribute):
                    assert node.attr not in private, (path, node.lineno)
                    assert not (node.attr == "client" and isinstance(node.value, ast.Attribute)
                                and node.value.attr == "provider"), (path, node.lineno)
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    assert node.name not in private, (path, node.lineno)
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    modules = [node.module or ""] if isinstance(node, ast.ImportFrom) else [a.name for a in node.names]
                    assert not any(m.split(".")[0] in {"openai", "anthropic"} or m.startswith("google.genai")
                                   for m in modules), (path, node.lineno)


def test_same_responsibility_fragments_are_retired():
    retired = (
        "agent/_legacy_agent.py",
        "agent/_legacy_store.py",
        "_legacy_model.py",
        "_legacy_account_usage.py",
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


def test_host_and_entry_points_do_not_import_other_entry_points():
    for module in ("tools/files.py", "tools/shell.py", "agent/session.py"):
        assert "penhin" in imports(PACKAGE / module)
    for path in [*PACKAGE.rglob("*.py"), *DESKTOP_SCRIPTS]:
        forbidden = {"clients", "penhin_code.core_host"}
        if not path.is_relative_to(PACKAGE / "cli"):
            forbidden.update({"penhin_code.cli", "prompt_toolkit", "rich", "markdown_it", "pygments"})
        names = imports(path)
        assert not {
            name for name in names if any(name == root or name.startswith(root + ".") for root in forbidden)
        }, path


def test_model_projection_and_compaction_do_not_depend_on_execution_or_scheduling():
    names = imports(PACKAGE / "agent/context.py")
    assert not names.intersection({
        "penhin_code.agent.session", "penhin_code.coordinator.scheduler", "penhin.Agent", "penhin.Session",
    })


def test_presenters_use_session_operations_instead_of_execution_internals():
    paths = [*(PACKAGE / "cli").rglob("*.py"), PACKAGE / "core_host.py", *DESKTOP_SCRIPTS]
    for path in paths:
        tree = ast.parse(path.read_bytes())
        forbidden = {"core", "agent", "runner", "runtime_manager", "update_metadata"}
        leaked = {
            node.attr for node in ast.walk(tree)
            if isinstance(node, ast.Attribute) and (
                node.attr in forbidden
                or isinstance(node.value, ast.Name) and node.value.id == "core" and node.attr != "id"
            )
        }
        assert not leaked, (path, leaked)
        names = imports(path)
        assert not names.intersection({"penhin.Agent", "penhin.Session", "penhin.FileSessionStore", "penhin.session"}), path
        assert not {
            name for name in names if name.startswith("penhin_code.") and not name.startswith("penhin_code.cli.")
            and "._" in name
        }, path
        if path not in {PACKAGE / "cli/main.py", DESKTOP}:
            assert "penhin_code.models.ModelManager" not in names


def test_importing_headless_entry_points_does_not_load_terminal_or_vendor_sdks():
    result = subprocess.run([sys.executable, "-I", "-c", '''
import runpy
import sys
from importlib.metadata import version
from importlib.util import find_spec
import penhin
def forbid_factory(*args, **kwargs):
    raise AssertionError("metadata inspection must not activate plugins")
penhin.load_plugin = forbid_factory
from penhin_code.agent.session import Session
from penhin_code.models import ModelManager
from penhin_code.modules import module_catalog, discover_enhancements
from penhin import Agent
import penhin_code.core_host
for script in sys.argv[1:]:
    runpy.run_path(script)
module_catalog()
discover_enhancements()
forbidden = {"penhin_code.cli", "prompt_toolkit", "rich", "markdown_it", "pygments", "openai", "anthropic", "httpx"}
loaded = forbidden.intersection(sys.modules)
if loaded:
    print("Penhin", version("penhin"), "Click available", find_spec("click") is not None,
          "HTTPX CLI loaded", "httpx._main" in sys.modules, file=sys.stderr)
assert not loaded, loaded
''', *map(str, DESKTOP_SCRIPTS)], cwd=ROOT, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr


def test_embedded_kernel_never_imports_the_coding_host_or_its_presenters():
    # Inspect the dependency actually used, including its nested packages.
    # The kernel can come from a wheel or a checkout with strict editable links.
    import penhin

    kernel = Path(penhin.__file__).resolve().parent
    for path in kernel.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_bytes())):
            if isinstance(node, ast.ImportFrom) and not node.level:
                names = [node.module or ""]
            elif isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            else:
                continue
            assert not {name.partition(".")[0] for name in names} & {
                "penhin_code", "clients", "prompt_toolkit", "rich",
            }, path


def test_desktop_actions_go_through_public_host_operations():
    names = imports(DESKTOP)
    assert {
        "penhin_code.application.InteractiveWorkspace", "penhin_code.skills.load_skill",
        "penhin_code.coordinator.project.ProjectState",
        "penhin_code.coordinator.scheduler.saved_workers", "penhin_code.modules.module_catalog",
    } <= names
    assert not names.intersection({
        "penhin_code.coordinator.scheduler.Coordinator",
        "penhin_code.agent.context.prepare_aside", "penhin_code.agent.context.create_compactor",
    })
    for path in (PACKAGE / "interaction.py", PACKAGE / "skills.py", PACKAGE / "coordinator/project.py"):
        assert not imports(path).intersection({
            "penhin_code.agent.session", "penhin_code.coordinator.scheduler", "penhin_code.cli",
        }), path

def test_interactive_adapters_share_code_runtime_without_terminal_imports():
    assert "penhin_code.application.open_interactive" in imports(PACKAGE / "cli/main.py")
    app = imports(PACKAGE / "application.py")
    assert {"penhin_code.agent.session.Session", "penhin_code.coordinator.scheduler.Coordinator"} <= app
    for path in (PACKAGE / "agent/session.py", PACKAGE / "coordinator/scheduler.py"):
        assert "penhin_code.application" not in imports(path)
