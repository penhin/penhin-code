"""Package a Windows x64 release build with an isolated CPython host."""

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import tomllib
from urllib.request import urlopen
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from build_host import DESKTOP, HERE, copy_licenses, install_wheels


PYTHON = "3.14.11"
PYTHON_SHA256 = "52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964"
PORTABLE = "Penhin-Code-Portable-x64.zip"
INSTALLER = "Penhin-Code-Setup-x64.exe"


def archive(output, base, files):
    """Stable metadata even when building on different filesystems."""
    with ZipFile(output, "w") as bundle:
        for path in sorted(files):
            if path.is_file():
                info = ZipInfo(path.relative_to(base).as_posix())
                info.create_system = 0
                info.external_attr = 0x20
                bundle.writestr(info, path.read_bytes(), compress_type=ZIP_DEFLATED)


def embed_python(runtime, source):
    if source is None:
        name = f"python-{PYTHON}-embed-amd64.zip"
        source = runtime.parent.parent / name
        with urlopen(f"https://www.python.org/ftp/python/{PYTHON}/{name}", timeout=60) as response:
            source.write_bytes(response.read())
    if hashlib.sha256(source.read_bytes()).hexdigest() != PYTHON_SHA256:
        raise ValueError("Unexpected Windows Python archive digest")
    with ZipFile(source) as embedded:
        embedded.extractall(runtime)
    # No site initialization, PYTHONPATH, user packages or workspace imports.
    (runtime / "python314._pth").write_text(
        "python314.zip\n.\nLib/site-packages\nproviders.zip\n", encoding="ascii", newline="\r\n",
    )


def install_host(tmp, runtime):
    site = runtime / "Lib" / "site-packages"
    install_wheels(tmp, site, HERE / "pylock.toml", [
        "--python-platform", "x86_64-pc-windows-msvc", "--python", "3.14",
    ])

    # These pure-Python SDKs ship thousands of files, some with very long names.
    providers = [site / "anthropic", site / "openai"]
    archive(runtime / "providers.zip", site, (p for sdk in providers for p in sdk.rglob("*")))
    for sdk in providers:
        shutil.rmtree(sdk)


def build_installer(tmp, payload):
    config = json.loads((DESKTOP / "tauri.conf.json").read_text(encoding="utf-8"))
    version = tomllib.loads((DESKTOP / "Cargo.toml").read_text(encoding="utf-8"))["package"]["version"]
    # Only remove files we shipped. Unknown files and nonempty directories survive uninstall.
    with (tmp / "uninstall.nsh").open("w", encoding="utf-8") as script:
        for path in sorted(payload.rglob("*"), reverse=True):
            name = path.relative_to(payload).as_posix().replace("/", "\\").replace("$", "$$")
            action = "Delete" if path.is_file() else "RMDir"
            script.write(f'{action} "$INSTDIR\\{name}"\n')
    shutil.copyfile(DESKTOP / "icons" / "icon.ico", tmp / "icon.ico")
    shutil.copyfile(HERE / "installer.nsi", tmp / "installer.nsi")
    subprocess.run([
        "makensis", "-V2", f"-DVERSION={version}", f"-DAPPID={config['identifier']}",
        f"-DOUTPUT={INSTALLER}", "installer.nsi",
    ], check=True, cwd=tmp)


def build(args):
    with tempfile.TemporaryDirectory(prefix="penhin-windows-") as directory:
        tmp = Path(directory)
        payload = tmp / "payload"
        payload.mkdir()
        for name in ("penhin-desktop.exe", "WebView2Loader.dll"):
            shutil.copyfile(args.release / name, payload / name)
        copy_licenses(payload)
        embed_python(payload / "runtime", args.python_zip)
        install_host(tmp, payload / "runtime")
        archive(tmp / PORTABLE, payload, payload.rglob("*"))
        build_installer(tmp, payload)
        args.output.mkdir(parents=True, exist_ok=True)
        for name in (PORTABLE, INSTALLER):
            output = args.output / name
            shutil.copyfile(tmp / name, output)
            print(hashlib.sha256(output.read_bytes()).hexdigest(), output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, default=DESKTOP / "target/x86_64-pc-windows-gnu/release")
    parser.add_argument("--output", type=Path, default=DESKTOP / "target/windows-x64")
    parser.add_argument("--python-zip", type=Path, help="Use a local copy of the official embeddable archive")
    build(parser.parse_args())
