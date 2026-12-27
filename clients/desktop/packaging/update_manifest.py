# /// script
# requires-python = ">=3.11"
# dependencies = ["pefile==2024.8.26"]
# ///
"""Sign desktop installers and write desktop.json beside the Windows installer. Never uploads files."""

import argparse
import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import tomllib

from build_host import DESKTOP
from build_linux import DEB as LINUX_DEB
from build_windows import INSTALLER


RELEASES = "https://github.com/penhin/penhin-code/releases/download"


def check_installer(installer: Path, version: str) -> None:
    if installer.name != INSTALLER or not installer.is_file():
        raise ValueError(f"Expected an existing {INSTALLER}")

    import pefile

    try:
        with pefile.PE(str(installer), fast_load=True) as pe:
            pe.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_RESOURCE"]])
            versions = {
                f"{v.ProductVersionMS >> 16}.{v.ProductVersionMS & 65535}."
                f"{v.ProductVersionLS >> 16}.{v.ProductVersionLS & 65535}"
                for v in getattr(pe, "VS_FIXEDFILEINFO", [])
            }
    except pefile.PEFormatError as error:
        raise ValueError("Invalid Windows installer") from error
    if versions != {version + ".0"}:
        raise ValueError(f"Installer product version must match Cargo.toml ({version}.0)")


def check_deb(installer: Path, version: str) -> None:
    if installer.name != LINUX_DEB or not installer.is_file():
        raise ValueError(f"Expected an existing {LINUX_DEB}")
    expected = {"Package": "penhin-code", "Architecture": "amd64", "Version": version}
    result = subprocess.run(
        ["dpkg-deb", "--field", installer, *expected],
        stdin=subprocess.DEVNULL, capture_output=True, text=True,
    )
    if result.returncode or dict(line.split(": ", 1) for line in result.stdout.splitlines()) != expected:
        raise ValueError(f"Expected penhin-code amd64 Debian package matching Cargo.toml ({version})")


def updater_public_key() -> str:
    # Tauri wraps the entire two-line minisign public key file in base64.
    try:
        raw = base64.b64decode(os.environ.get("PENHIN_UPDATE_PUBKEY", ""), validate=True)
        comment, key = raw.decode("utf-8").splitlines()
        if not comment.startswith("untrusted comment: ") or not key:
            raise ValueError
        return key
    except ValueError:
        raise ValueError("Set PENHIN_UPDATE_PUBKEY to the base64-encoded minisign public key file") from None


def verify_signature(package: Path, signature: Path, public_key: str, version: str) -> None:
    comment = subprocess.check_output([
        "minisign", "-V", "-H", "-Q", "-P", public_key, "-m", package, "-x", signature,
    ], text=True, encoding="utf-8")
    if comment.rstrip("\r\n") != f"version:{version}":
        raise ValueError(f"Unexpected signed version for {package.name}")


def generate(installer: Path, secret_key: Path, linux_deb: Path | None = None) -> Path:
    version = tomllib.loads((DESKTOP / "Cargo.toml").read_text(encoding="utf-8"))["package"]["version"]
    public_key = updater_public_key()
    check_installer(installer, version)
    packages = {"windows-x86_64": installer}
    if linux_deb is not None:
        check_deb(linux_deb, version)
        packages["linux-x86_64"] = linux_deb
    output = installer.with_name("desktop.json")
    with tempfile.TemporaryDirectory(dir=installer.parent) as directory:
        # With multiple inputs minisign prompts once and writes <filename>.minisig for each.
        files = [shutil.copyfile(path, Path(directory) / path.name) for path in packages.values()]
        # Tauri's requireSignedVersion reads this field from the verified trusted comment.
        comment = f"version:{version}"
        subprocess.run(["minisign", "-S", "-s", secret_key, "-t", comment, "-m", *files], check=True)
        platforms = {}
        for target, package in packages.items():
            signature = Path(directory) / (package.name + ".minisig")
            verify_signature(package, signature, public_key, version)
            platforms[target] = {
                "url": f"{RELEASES}/desktop-v{version}/{package.name}",
                "signature": base64.b64encode(signature.read_bytes()).decode("ascii"),
            }
        manifest = {"version": version, "platforms": platforms}
        staged = Path(directory) / output.name
        staged.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        staged.replace(output)
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("installer", type=Path)
    parser.add_argument("--linux-deb", type=Path, help="Include the Linux x64 Debian installer")
    parser.add_argument("--secret-key", required=True, type=Path, help="Path to the private minisign key")
    args = parser.parse_args()
    try:
        deb = args.linux_deb.resolve() if args.linux_deb else None
        print(generate(args.installer.resolve(), args.secret_key.resolve(), deb))
    except subprocess.CalledProcessError:
        parser.error("minisign failed. Check the signing key and PENHIN_UPDATE_PUBKEY.")
    except (OSError, ValueError) as error:
        parser.error(str(error))
