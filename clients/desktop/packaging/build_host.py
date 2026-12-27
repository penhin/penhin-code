"""Shared desktop payload built from the current source tree."""

from pathlib import Path
import shutil
import subprocess
from zipfile import ZipFile


HERE = Path(__file__).resolve().parent
DESKTOP = HERE.parent
ROOT = DESKTOP.parents[1]


def build_wheel(tmp: Path) -> Path:
    # Setuptools creates build and egg-info directories. Keep both off the source tree.
    host = tmp / "host"
    shutil.copytree(ROOT / "src", host / "src", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    for name in ("pyproject.toml", "README.md", "LICENSE", "THIRD_PARTY_NOTICES.md"):
        shutil.copyfile(ROOT / name, host / name)
    subprocess.run([
        "uv", "build", "--wheel", "--quiet", "--no-sources", "--require-hashes",
        "--build-constraints", HERE / "build-constraints.txt", "--out-dir", tmp, host,
    ], check=True)
    wheel, = tmp.glob("penhin_code-*-py3-none-any.whl")
    return wheel


def copy_licenses(payload: Path):
    shutil.copyfile(ROOT / "LICENSE", payload / "LICENSE.txt")
    shutil.copyfile(ROOT / "THIRD_PARTY_NOTICES.md", payload / "THIRD_PARTY_NOTICES.md")
    shutil.copyfile(DESKTOP / "ui/providers/LICENSE.txt", payload / "Lobe-Icons-LICENSE.txt")
    shutil.copyfile(DESKTOP / "ui/vendor/LICENSE.txt", payload / "UI-Vendor-LICENSE.txt")


def install_wheels(tmp: Path, site: Path, lock: Path, python_options: list[str]):
    wheel = build_wheel(tmp)
    install = [
        "uv", "pip", "install", "--quiet", "--target", site, "--link-mode", "copy",
        *python_options,
        "--only-binary", ":all:",
    ]
    subprocess.run([*install, "--require-hashes", "-r", lock], check=True)
    # Validate the local wheel against the lock. Avoid embedding a temporary direct_url.json.
    subprocess.run([*install, "--no-index", "--dry-run", wheel], check=True)
    with ZipFile(wheel) as project:
        project.extractall(site)
    for directory in ("bin", "Scripts"):
        if (site / directory).exists():
            shutil.rmtree(site / directory)
    (site / ".lock").unlink(missing_ok=True)
