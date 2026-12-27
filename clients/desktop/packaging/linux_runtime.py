"""Build a relocatable x86-64 Linux host from uv's standalone CPython."""

from pathlib import Path
import shutil
import subprocess

from build_host import install_wheels


HERE = Path(__file__).resolve().parent
PYTHON = "3.14.5"


def install_runtime(tmp: Path, runtime: Path) -> None:
    source = Path(subprocess.check_output([
        "uv", "python", "find", "--managed-python", "--system", "--resolve-links",
        f"cpython-{PYTHON}-linux-x86_64-gnu",
    ], text=True).strip())
    prefix = source.parents[1]
    python = runtime / "bin/python3"
    python.parent.mkdir(parents=True)
    # This standalone build links libpython statically and only needs the standard library.
    shutil.copyfile(source, python)
    python.chmod(0o755)
    stdlib = runtime / "lib/python3.14"
    shutil.copytree(
        prefix / "lib/python3.14", stdlib, symlinks=True,
        ignore=shutil.ignore_patterns(
            "site-packages", "sitecustomize.*", "usercustomize.*", "__pycache__", "*.pyc",
            "ensurepip", "config-*", "idlelib", "tkinter", "_tkinter.*", "turtledemo", "turtle.py",
        ),
    )
    if any(path.is_symlink() for path in stdlib.rglob("*")):
        raise ValueError("Unexpected symlink in the embedded standard library")
    # Undo uv's build-machine prefix. CPython detects the relocated prefix on startup.
    config, = stdlib.glob("_sysconfigdata_*.py")
    config.write_text(config.read_text(encoding="utf-8").replace(str(prefix), "/install"), encoding="utf-8")

    install_wheels(tmp, stdlib / "site-packages", HERE / "pylock.linux.toml", ["--python", PYTHON])
