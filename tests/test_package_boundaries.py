import ast
import subprocess
import sys
from importlib.util import resolve_name
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "src"


def imports(path, package_root=PACKAGE):
    tree = ast.parse(path.read_text())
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


def test_host_imports_core_and_does_not_import_terminal_into_business_tools():
    assert "penhin" in imports(PACKAGE / "agent/runner.py")
    assert "penhin" in imports(PACKAGE / "tools/coding.py")
    for area in ("agent", "tools", "runtime", "infrastructure"):
        for path in (PACKAGE / area).rglob("*.py"):
            assert not {name for name in imports(path) if name.startswith("penhin_code.cli")}


def test_importing_host_does_not_load_terminal_or_vendor_sdks():
    result = subprocess.run([sys.executable, "-c", '''
import sys
from penhin_code.agent.runner import AgentRunner
from penhin import Agent
assert not [name for name in sys.modules if name.startswith(('penhin_code.cli', 'openai.', 'anthropic.'))]
'''], cwd=ROOT, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
