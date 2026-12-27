"""Check trusted local Linux packages without installing or modifying the desktop."""

import argparse
import hashlib
import os
from pathlib import Path
import stat
import subprocess
import tarfile
import tempfile
import tomllib

from build_host import DESKTOP
from build_linux import APP, BINARY, DEB, PORTABLE
from check_host import check_host
from update_manifest import check_deb


def files(root: Path):
    result = {}
    for path in root.rglob("*"):
        if path.is_symlink():
            raise ValueError(f"Unexpected link in runtime: {path}")
        mode = stat.S_IMODE(path.stat().st_mode)
        if path.is_dir():
            if mode != 0o755:
                raise ValueError(f"Unexpected directory permissions: {path}")
            continue
        relative = path.relative_to(root).as_posix()
        expected = 0o755 if relative in (BINARY, "runtime/bin/python3") else 0o644
        if mode != expected or not path.is_file():
            raise ValueError(f"Unexpected file or permissions: {path}")
        with path.open("rb") as stream:
            result[relative] = hashlib.file_digest(stream, "sha256").digest()
    return result


def check(output: Path):
    version = tomllib.loads((DESKTOP / "Cargo.toml").read_text(encoding="utf-8"))["package"]["version"]
    check_deb(output / DEB, version)
    with tempfile.TemporaryDirectory(prefix="penhin-linux-check-") as directory:
        extracted = Path(directory) / "Linux 预览"
        subprocess.run(["dpkg-deb", "--extract", output / DEB, extracted], check=True)
        app = extracted / APP
        launcher = extracted / "usr/bin" / BINARY
        if not launcher.is_symlink() or launcher.resolve() != app / BINARY:
            raise ValueError("Invalid Linux launcher")
        for name in ("applications/com.penhin.code.desktop", "icons/hicolor/256x256/apps/com.penhin.code.png"):
            if not (extracted / "usr/share" / name).is_file():
                raise ValueError(f"Missing desktop integration: {name}")

        portable = Path(directory) / "portable"
        with tarfile.open(output / PORTABLE) as archive:
            archive.extractall(portable, filter="data")
        payload = files(app)
        if not {"runtime/bin/python3", "runtime/lib/python3.14/LICENSE.txt", "LICENSE.txt", BINARY} <= payload.keys():
            raise ValueError("Incomplete Linux package")
        if payload != files(portable / APP.name):
            raise ValueError("Linux installer and portable contents differ")
        key = os.environ.get("PENHIN_UPDATE_PUBKEY")
        if key and key.encode("ascii") not in (app / BINARY).read_bytes():
            raise ValueError("Desktop executable does not contain PENHIN_UPDATE_PUBKEY")
        print(f"{len(payload)} matching files")
        linked = subprocess.check_output(["ldd", launcher], text=True, env={**os.environ, "LC_ALL": "C"})
        if "not found" in linked:
            raise ValueError(linked)
        check_host(app / "runtime/bin/python3")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, nargs="?", default=DESKTOP / "target/linux-x64")
    check(parser.parse_args().output)
