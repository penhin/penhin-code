"""Compare the archives without installing. Optionally probe the embedded Windows interpreter."""

import argparse
import os
from pathlib import Path
import subprocess
import tempfile
from zipfile import ZipFile

from build_host import DESKTOP
from build_windows import INSTALLER, PORTABLE
from check_host import check_host


def check(output, seven_zip, run_host):
    with tempfile.TemporaryDirectory(prefix="penhin-check-") as directory:
        extracted = Path(directory)
        subprocess.run([seven_zip, "x", "-bso0", "-o" + directory, output / INSTALLER], check=True)
        with ZipFile(output / PORTABLE) as portable:
            names = set(portable.namelist())
            required = {
                "penhin-desktop.exe", "WebView2Loader.dll", "runtime/python.exe", "runtime/providers.zip",
                "runtime/LICENSE.txt", "LICENSE.txt", "Lobe-Icons-LICENSE.txt", "UI-Vendor-LICENSE.txt",
            }
            if not required <= names or names & {"installed.flag", "Uninstall.exe"}:
                raise ValueError("Unexpected portable layout")
            # The release binary must trust the same key used to sign future installers.
            public_key = os.environ.get("PENHIN_UPDATE_PUBKEY")
            for name in names:
                payload = portable.read(name)
                if name == "penhin-desktop.exe" and public_key and public_key.encode("ascii") not in payload:
                    raise ValueError("Desktop executable does not contain PENHIN_UPDATE_PUBKEY")
                if payload != (extracted / name).read_bytes():
                    raise ValueError(f"Installer payload differs at {name}")
            print(f"{len(names)} matching files")
        if run_host:
            python = extracted / "runtime/python.exe"
            python.chmod(0o755)  # 7-Zip on WSL does not set the executable bit.
            check_host(python)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, nargs="?", default=DESKTOP / "target/windows-x64")
    parser.add_argument("--seven-zip", default="7z")
    parser.add_argument("--run-host", action="store_true", help="Run only on Windows or WSL with trusted builds")
    args = parser.parse_args()
    check(args.output, args.seven_zip, args.run_host)
