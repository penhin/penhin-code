"""Publish a signed desktop release and promote its files to the stable download URLs."""

import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import tomllib
from uuid import uuid4

from build_host import DESKTOP
from build_linux import DEB as LINUX_DEB, PORTABLE as LINUX_PORTABLE
from build_windows import INSTALLER, PORTABLE
from update_manifest import RELEASES, updater_public_key, verify_signature


CHANNEL = "desktop-latest"
INSTALLERS = {"windows-x86_64": INSTALLER, "linux-x86_64": LINUX_DEB}
PACKAGES = (INSTALLER, PORTABLE, LINUX_DEB, LINUX_PORTABLE)
ASSETS = (*PACKAGES, "SHA256SUMS.txt", "desktop.json")
REPO = "penhin/penhin-code"
API = f"repos/{REPO}/releases"
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")


def check_tag():
    version = tomllib.loads((DESKTOP / "Cargo.toml").read_text(encoding="utf-8"))["package"]["version"]
    if not VERSION.fullmatch(version) or os.environ["GITHUB_REF_NAME"] != f"desktop-v{version}":
        raise ValueError(f"Expected desktop-v{version} from Cargo.toml")
    return version


def gh(*args):
    return subprocess.check_output(["gh", *args], text=True)


def verify_installers(directory, version, manifest, *, previous=False):
    platforms = manifest["platforms"]
    # Only the previous stable channel may predate the Linux installer.
    if platforms.keys() != INSTALLERS.keys() and not (previous and platforms.keys() == {"windows-x86_64"}):
        raise ValueError("Unexpected desktop platforms")
    if manifest["version"] != version:
        raise ValueError("Unexpected desktop version")
    public_key = updater_public_key()
    with tempfile.TemporaryDirectory() as tmp:
        signature = Path(tmp) / "installer.minisig"
        for target, platform in platforms.items():
            installer = INSTALLERS[target]
            if platform["url"] != f"{RELEASES}/desktop-v{version}/{installer}":
                raise ValueError("Unexpected installer URL")
            signature.write_bytes(base64.b64decode(platform["signature"], validate=True))
            verify_signature(directory / installer, signature, public_key, version)


def verify(directory, version):
    manifest = json.loads((directory / "desktop.json").read_text(encoding="utf-8"))
    verify_installers(directory, version, manifest)
    expected = []
    for name in PACKAGES:
        with (directory / name).open("rb") as stream:
            expected.append(f"{hashlib.file_digest(stream, 'sha256').hexdigest()}  {name}\n")
    if (directory / "SHA256SUMS.txt").read_text(encoding="ascii") != "".join(expected):
        raise ValueError("Desktop package checksums do not match")


def download_published(directory, version):
    tag = f"desktop-v{version}"
    release = json.loads(gh("api", f"{API}/tags/{tag}"))
    commit = gh("api", f"repos/{REPO}/commits/tags/{tag}", "--jq", ".sha").strip()
    if (release["tag_name"] != tag or release["draft"] or release["prerelease"]
            or commit != os.environ["GITHUB_SHA"]):
        raise ValueError("Expected a published desktop release for this tag and commit")
    patterns = [arg for name in ASSETS for arg in ("-p", name)]
    gh("release", "download", tag, "--dir", directory, *patterns)
    verify(directory, version)


def promote(directory):
    # Upload first. gh release upload --clobber deletes the old files before the upload.
    prefix = uuid4().hex + "-"
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        uploads = []
        for name in ASSETS:
            staged = Path(tmp) / (prefix + name)
            staged.hardlink_to(directory / name)
            uploads.append(staged)
        gh("release", "upload", CHANNEL, *uploads)
    release = json.loads(gh("api", f"{API}/tags/{CHANNEL}"))
    ids = {asset["name"]: asset["id"] for asset in release["assets"] if asset["state"] == "uploaded"}

    def rename(identifier, name):
        gh("api", "--method", "PATCH", f"{API}/assets/{identifier}", "-f", f"name={name}")

    renamed = []
    try:
        for name in ASSETS:  # The manifest switches last and always points to a versioned installer.
            for old, new in ((name, "old-" + prefix + name), (prefix + name, name)):
                if old == name and old not in ids:
                    continue
                rename(ids[old], new)
                renamed.append((ids[old], old))
    except Exception:
        for identifier, old in reversed(renamed):
            rename(identifier, old)
        raise
    for name in ASSETS:
        if name in ids:
            gh("api", "--method", "DELETE", f"{API}/assets/{ids[name]}")


def publish(directory):
    version = check_tag()
    tag = f"desktop-v{version}"
    if os.environ["GH_REPO"] != REPO:
        raise ValueError("Unexpected release repository")
    verify(directory, version)
    tags = gh("api", "--paginate", f"{API}?per_page=100", "--jq", ".[].tag_name").splitlines()
    versions = {t.removeprefix("desktop-v") for t in tags if t.startswith("desktop-v")}
    candidate = tuple(map(int, version.split(".")))
    if any(tuple(map(int, v.split("."))) > candidate for v in versions if VERSION.fullmatch(v)):
        raise ValueError("A newer desktop release already exists")

    if CHANNEL in tags:
        # A signing-key change would strand existing clients. Verify the previous public release first.
        with tempfile.TemporaryDirectory() as tmp:
            gh("release", "download", CHANNEL, "--dir", tmp, "-p", "desktop.json", "-p", INSTALLER)
            manifest = json.loads((Path(tmp) / "desktop.json").read_text(encoding="utf-8"))
            current = manifest["version"]
            if not VERSION.fullmatch(current) or current not in versions:
                raise ValueError("Stable manifest does not match an existing desktop release")
            if current == version:
                raise ValueError("This desktop release is already stable")
            if "linux-x86_64" in manifest["platforms"]:
                gh("release", "download", CHANNEL, "--dir", tmp, "-p", LINUX_DEB)
            verify_installers(Path(tmp), current, manifest, previous=True)

    with tempfile.TemporaryDirectory() as tmp:
        if tag in tags:
            # Retry a failed promotion using the exact published files, never a rebuild.
            directory = Path(tmp)
            download_published(directory, version)
        assets = [directory / name for name in ASSETS]
        if tag not in tags:
            gh("release", "create", tag, *assets, "--verify-tag", "--latest=false",
               "--title", f"Penhin Code Desktop {version}", "--generate-notes")
        if CHANNEL in tags:
            promote(directory)
        else:
            gh("release", "create", CHANNEL, *assets, "--target", os.environ["GITHUB_SHA"], "--latest=false",
               "--title", "Penhin Code Desktop", "--notes", "Windows and Linux x64 installers and portable builds.")


if __name__ == "__main__":
    publish(Path(sys.argv[1]))
