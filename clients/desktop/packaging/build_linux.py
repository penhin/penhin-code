"""Build Linux x86-64 portable and Debian packages from the same desktop payload."""

import argparse
import hashlib
from pathlib import Path
import shutil
import subprocess
import tempfile
import tomllib

from build_host import DESKTOP, copy_licenses


DEB = "Penhin-Code-Linux-x64.deb"
PORTABLE = "Penhin-Code-Linux-x64.tar.gz"
APP = Path("usr/lib/penhin-code")
BINARY = "penhin-desktop"
ENTRY = """[Desktop Entry]
Type=Application
Name=Penhin Code
Comment=AI coding assistant
Comment[zh_CN]=编程助手
Exec=/usr/bin/penhin-desktop
Icon=com.penhin.code
Terminal=false
Categories=Development;
"""


def build_deb(root: Path, output: Path):
    version = tomllib.loads((DESKTOP / "Cargo.toml").read_text(encoding="utf-8"))["package"]["version"]
    launcher = root / "usr/bin" / BINARY
    launcher.parent.mkdir()
    launcher.symlink_to("../lib/penhin-code/" + BINARY)
    entry = root / "usr/share/applications/com.penhin.code.desktop"
    entry.parent.mkdir(parents=True)
    entry.write_text(ENTRY, encoding="utf-8")
    icon = root / "usr/share/icons/hicolor/256x256/apps/com.penhin.code.png"
    icon.parent.mkdir(parents=True)
    shutil.copyfile(DESKTOP / "icons/icon.png", icon)
    size = sum((p.stat().st_size + 1023) // 1024 for p in root.rglob("*") if p.is_file() and not p.is_symlink())
    control = root / "DEBIAN/control"
    control.parent.mkdir()
    control.write_text(f"""Package: penhin-code
Version: {version}
Architecture: amd64
Section: devel
Priority: optional
Maintainer: Penhin <penhin@users.noreply.github.com>
Homepage: https://github.com/penhin/penhin-code
Installed-Size: {size}
Depends: libc6 (>= 2.39), libgcc-s1, libgtk-3-0t64, libwebkit2gtk-4.1-0, libdbus-1-3, ca-certificates, xdg-utils, pkexec
Recommends: git, default-dbus-session-bus | dbus-session-bus, gnome-keyring | keepassxc
Description: Penhin Code desktop coding assistant
 Native desktop client with a private Python runtime.
""", encoding="utf-8")
    for file in (launcher, control, entry, icon):
        for folder in file.relative_to(root).parents:
            (root / folder).chmod(0o755)
    for path in (control, entry, icon):
        path.chmod(0o644)
    subprocess.run(["dpkg-deb", "--root-owner-group", "-Zxz", "-z4", "--build", root, output], check=True)


def build(args):
    from linux_runtime import install_runtime

    with tempfile.TemporaryDirectory(prefix="penhin-linux-") as directory:
        tmp = Path(directory)
        root = tmp / "deb"
        payload = root / APP
        payload.mkdir(parents=True)
        binary = payload / BINARY
        shutil.copyfile(args.release / BINARY, binary)
        subprocess.run(["strip", "--strip-unneeded", binary], check=True)
        copy_licenses(payload)
        install_runtime(tmp, payload / "runtime")

        # A developer's umask must not make the system package unreadable to other users.
        root.chmod(0o755)
        executables = {binary, payload / "runtime/bin/python3"}
        for path in root.rglob("*"):
            if path.is_symlink() or not (path.is_dir() or path.is_file()):
                raise ValueError(f"Unexpected file in Linux runtime: {path}")
            path.chmod(0o755 if path.is_dir() or path in executables else 0o644)
        subprocess.run([
            "tar", "--owner=0", "--group=0", "--numeric-owner", "--sort=name", "--mtime=@0",
            "-czf", tmp / PORTABLE, "-C", payload.parent, payload.name,
        ], check=True)
        build_deb(root, tmp / DEB)
        args.output.mkdir(parents=True, exist_ok=True)
        for name in (DEB, PORTABLE):
            output = args.output / name
            shutil.copyfile(tmp / name, output)
            with output.open("rb") as stream:
                print(hashlib.file_digest(stream, "sha256").hexdigest(), output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, default=DESKTOP / "target/release")
    parser.add_argument("--output", type=Path, default=DESKTOP / "target/linux-x64")
    build(parser.parse_args())
