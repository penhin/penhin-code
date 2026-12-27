"""Optional modules: catalog, package installation, and activation ownership.

Discovery reads metadata without importing factories. Installation does not
activate a module; enabled instances use Penhin's existing plugin runtime.
"""

from __future__ import annotations

import configparser
from dataclasses import dataclass
from email.parser import BytesParser
from importlib import metadata, util
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from typing import Callable
from zipfile import BadZipFile, ZipFile

from penhin import Plugin, PluginRuntime, discover_plugins, load_plugin


@dataclass(frozen=True)
class EnhancementModule:
    id: str
    title: str
    description: str
    distribution: str
    # None means there is no approved published release to install by name.
    requirement: str | None = None
    host_extra: str | None = None
    setup_hint: str = ""
    description_zh: str = ""
    setup_hint_zh: str = ""


MODULES = (
    EnhancementModule(
        id="voice-input",
        title="Voice input",
        description="Transcribe speech into your draft",
        description_zh="将语音转写到草稿",
        distribution="penhin-asr",
        host_extra="audio",
        setup_hint=(
            "Prepare the model following the voice module documentation and set "
            "PENHIN_ASR_MODEL_DIR. Recording also requires PortAudio and an input device."
        ),
        setup_hint_zh=(
            "按语音模块文档准备模型并设置 PENHIN_ASR_MODEL_DIR。"
            "录音还需要系统 PortAudio 和可用输入设备。"
        ),
    ),
)


def _package_name(value: str) -> str:
    return re.sub(r"[-_.]+", "-", value).lower()


def module_named(name: str) -> EnhancementModule:
    for module in MODULES:
        if module.id == name:
            return module
    raise ValueError(f"Unknown module: {name}. Run 'penhin modules list'.")


def module_catalog() -> list[dict[str, str | None]]:
    """Report package presence only, without claiming devices/models are ready."""
    result = []
    for module in MODULES:
        try:
            version = metadata.version(module.distribution)
        except metadata.PackageNotFoundError:
            version = None
        result.append(
            {
                "id": module.id,
                "title": module.title,
                "description": module.description,
                "distribution": module.distribution,
                "installed_version": version,
                "release": "published" if module.requirement else "local-wheel",
            }
        )
    return result


def wheel_source(path: Path) -> tuple[str, Path, set[str]]:
    """Read a local wheel's identity and declared entry points without importing it."""
    path = path.expanduser().resolve(strict=True)
    if not path.is_file() or path.suffix != ".whl":
        raise ValueError(f"Expected a local .whl file: {path}")
    try:
        with ZipFile(path) as wheel:
            names = [
                name
                for name in wheel.namelist()
                if name.endswith(".dist-info/METADATA")
            ]
            if len(names) != 1:
                raise ValueError("Wheel must contain exactly one distribution")
            info = BytesParser().parsebytes(wheel.read(names[0]))
            distribution = info.get("Name")
            if not distribution:
                raise ValueError("Wheel has no distribution name")
            entry_file = names[0].rsplit("/", 1)[0] + "/entry_points.txt"
            entries = configparser.ConfigParser(interpolation=None)
            entries.optionxform = str
            if entry_file in wheel.namelist():
                entries.read_string(wheel.read(entry_file).decode("utf-8"))
            ids = (
                set(entries["penhin.plugins"])
                if entries.has_section("penhin.plugins")
                else set()
            )
    except (BadZipFile, configparser.Error, UnicodeError) as error:
        raise ValueError(f"Invalid module wheel: {path.name}") from error
    return _package_name(distribution), path, ids


def installation_requirements(
    names: list[str],
    wheels: list[Path],
) -> tuple[list[EnhancementModule], list[str]]:
    modules = [module_named(name) for name in dict.fromkeys(names)]
    if not modules:
        raise ValueError("Select at least one module")
    sources = {}
    for wheel in wheels:
        distribution, path, ids = wheel_source(wheel)
        if distribution in sources:
            raise ValueError(f"More than one wheel supplied for {distribution}")
        sources[distribution] = (path, ids)
    selected = {_package_name(module.distribution) for module in modules}
    if unused := sources.keys() - selected:
        raise ValueError(
            f"Wheel does not belong to the selected modules: {', '.join(sorted(unused))}"
        )
    requirements = []
    for module in modules:
        source = sources.get(_package_name(module.distribution))
        if source is not None:
            path, ids = source
            if module.id not in ids:
                raise ValueError(f"{path.name} does not declare module {module.id!r}")
            requirements.append(str(path))
        elif module.requirement:
            requirements.append(module.requirement)
        else:
            raise ValueError(
                f"{module.id} has no published release in this catalog; "
                "provide its candidate package with --wheel /path/to/package.whl"
            )
    extras = sorted({module.host_extra for module in modules if module.host_extra})
    if extras:
        requirements.append(
            f"penhin-code[{','.join(extras)}]=={metadata.version('penhin-code')}"
        )
    return modules, requirements


def _installer() -> list[str]:
    if sys.prefix == sys.base_prefix:
        raise ValueError(
            "Run module installation from the virtual environment containing penhin-code. "
            "Create one with uv or python -m venv first."
        )
    if util.find_spec("pip") is not None:
        return [
            sys.executable,
            "-I",
            "-m",
            "pip",
            "--isolated",
            "install",
            "--disable-pip-version-check",
            "--no-input",
        ]
    if uv := shutil.which("uv"):
        return [uv, "--no-config", "pip", "install", "--python", sys.executable]
    raise ValueError("This environment needs pip, or uv on PATH, to install modules.")


def install_modules(
    names: list[str],
    wheels: list[Path],
    *,
    output: Callable[[str], None] | None = None,
) -> list[EnhancementModule]:
    modules, requirements = installation_requirements(names, wheels)
    installer = _installer()
    # Installing an enhancement must not replace the running host/core with a
    # different version. Dependency resolution and package writes belong to pip/uv.
    constraints = "".join(
        f"{name}=={metadata.version(name)}\n" for name in ("penhin", "penhin-code")
    )
    with TemporaryDirectory(prefix="penhin-modules-") as directory:
        path = Path(directory) / "constraints.txt"
        path.write_text(constraints, encoding="utf-8")
        command = [*installer, "--constraint", str(path), *requirements]
        if output is None:
            result = subprocess.run(command, check=False)
        else:
            # Never let pip/uv write over the active prompt_toolkit application.
            result = subprocess.run(
                command, check=False, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True,
            )
            if result.stdout:
                output(result.stdout.rstrip())
    if result.returncode:
        raise RuntimeError(
            f"Module installation failed (exit {result.returncode}). "
            "No module was activated; inspect the package manager's output before retrying."
        )
    return modules


_PUBLIC_ID = re.compile(r"[A-Za-z][A-Za-z0-9_-]*\Z")


def _valid_name(name: object) -> bool:
    return isinstance(name, str) and _PUBLIC_ID.fullmatch(name) is not None


def _check_name(name: str) -> None:
    if not _valid_name(name):
        raise ValueError(
            "Capability IDs must start with a letter and contain only ASCII "
            "letters, digits, hyphens or underscores; factory references are developer-only"
        )


def discover_enhancements() -> tuple[str, ...]:
    """List installed public IDs without importing factories or claiming readiness.

    IDs are case-sensitive and have no imposed length limit. Ambiguous installed
    names appear once here, but enabling them fails before any factory is loaded.
    """
    return tuple(sorted({name for name in discover_plugins() if _valid_name(name)}))


class _PluginHooks:
    """Keep active plugin lifecycle and context hooks when plugin tools are unavailable."""

    def __init__(self, runtime: PluginRuntime):
        self.runtime = runtime

    @property
    def active(self):
        return self.runtime.active

    def lease(self):
        return self.runtime.lease()

    def catalog(self):
        return {}


class EnhancementManager:
    """Map user IDs to activation instances; the caller owns and closes the runtime.

    Enable and disable run on the runtime's owning loop, serialized with other
    host controls. A developer activation outside this manager stays separate.
    """

    def __init__(self, runtime: PluginRuntime) -> None:
        self._runtime = runtime
        self._enabled: dict[str, Plugin] = {}

    def agent_plugins(self, *, allow_tools: bool) -> PluginRuntime | _PluginHooks:
        return self._runtime if allow_tools else _PluginHooks(self._runtime)

    def _active_bindings(self) -> dict[str, Plugin]:
        active = {plugin.name: plugin for plugin in self._runtime.active}
        return {
            name: plugin
            for name, plugin in tuple(self._enabled.items())
            if active.get(plugin.name) is plugin
        }

    def reconcile(self) -> None:
        """Forget stopped bindings after a host-owned developer lifecycle change."""
        self._enabled = self._active_bindings()

    def snapshot(self) -> list[dict[str, str | bool]]:
        """Include still-active IDs even if their installation is no longer visible."""
        active = self._active_bindings()
        names = set(discover_enhancements()) | active.keys()
        return [{"name": name, "enabled": name in active} for name in sorted(names)]

    async def enable(self, name: str) -> str:
        _check_name(name)
        if name in self._active_bindings():
            return name
        self._enabled.pop(name, None)
        try:
            count = discover_plugins().count(name)
            if not count:
                raise ValueError("Capability is not installed")
            if count != 1:
                raise ValueError(
                    "Multiple installed packages declare this capability ID"
                )
            plugin = load_plugin(name)
            active = self._active_bindings()
            if any(item.name == plugin.name for item in self._runtime.active):
                owner = next(
                    (key for key, item in active.items() if item.name == plugin.name),
                    None,
                )
                if owner is not None:
                    raise ValueError(
                        f"Implementation is already enabled as capability {owner!r}"
                    )
                raise ValueError(
                    "Implementation is already active through a developer entry"
                )
            await self._runtime.activate(plugin)
        except Exception as error:
            raise ValueError(f"Cannot enable capability {name!r}: {error}") from error
        self._enabled[name] = plugin
        return name

    async def disable(self, name: str) -> None:
        _check_name(name)
        plugin = self._enabled.get(name)
        if plugin is None:
            if name not in discover_enhancements():
                raise ValueError(f"Unknown capability {name!r}")
            return
        if name not in self._active_bindings():
            self._enabled.pop(name, None)
            return
        try:
            await self._runtime.deactivate(plugin.name)
        except Exception as error:
            raise ValueError(f"Cannot disable capability {name!r}: {error}") from error
        finally:
            # Runtime removes an activation before shutdown, which may itself fail
            # or be cancelled. A busy rejection leaves the original binding alive.
            if (
                self._enabled.get(name) is plugin
                and name not in self._active_bindings()
            ):
                self._enabled.pop(name, None)
