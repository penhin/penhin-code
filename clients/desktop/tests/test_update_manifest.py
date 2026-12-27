"""Check the update manifest with disposable installers and no release credentials."""

import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tomllib

import pytest


DESKTOP = Path(__file__).resolve().parents[1]
SCRIPT = DESKTOP / "packaging" / "update_manifest.py"
INSTALLER = "Penhin-Code-Setup-x64.exe"
LINUX_DEB = "Penhin-Code-Linux-x64.deb"


def publish_preview(directory, public_key):
    return subprocess.run(
        [sys.executable, SCRIPT, INSTALLER, "--secret-key", "test.key"],
        cwd=directory,
        env={**os.environ, "PENHIN_UPDATE_PUBKEY": public_key},
        stdin=subprocess.DEVNULL, capture_output=True, text=True,
    )


@pytest.mark.parametrize("public_key", ["", "not base64!", base64.b64encode(b"only one line").decode()])
def test_requires_tauri_encoded_public_key(tmp_path, public_key):
    result = publish_preview(tmp_path, public_key)
    assert result.returncode and "PENHIN_UPDATE_PUBKEY" in result.stderr
    assert not (tmp_path / "desktop.json").exists()


@pytest.mark.parametrize("field", [None, "Package", "Architecture", "Version"])
def test_deb_must_match_expected_name_architecture_and_cargo_version(tmp_path, monkeypatch, field):
    if not shutil.which("dpkg-deb"):
        pytest.skip("requires dpkg-deb")
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    import update_manifest

    control = tmp_path / "input/DEBIAN/control"
    control.parent.mkdir(parents=True)
    fields = dict(Package="penhin-code", Architecture="amd64", Version="1.2.3",
                  Maintainer="Test <test@example.org>", Description="Test desktop package")
    if field:
        fields[field] = {"Package": "other", "Architecture": "arm64", "Version": "1.2.2"}[field]
    control.write_text("".join(f"{k}: {v}\n" for k, v in fields.items()), encoding="ascii")
    archive = tmp_path / LINUX_DEB
    subprocess.run(["dpkg-deb", "--build", tmp_path / "input", archive], check=True)
    if field:
        with pytest.raises(ValueError, match="Cargo.toml"):
            update_manifest.check_deb(archive, "1.2.3")
    else:
        update_manifest.check_deb(archive, "1.2.3")


@pytest.mark.parametrize("fail_linux", [False, True])
def test_manifest_signs_once_and_verifies_each_package_before_replacing(tmp_path, monkeypatch, fail_linux):
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    import update_manifest

    version = tomllib.loads((DESKTOP / "Cargo.toml").read_text(encoding="utf-8"))["package"]["version"]
    comment = f"version:{version}"
    output = tmp_path / "desktop.json"
    output.write_text("previous")
    for name in (INSTALLER, LINUX_DEB):
        (tmp_path / name).write_text(name, encoding="ascii")
    monkeypatch.setattr(update_manifest, "updater_public_key", lambda: "test-public")
    monkeypatch.setattr(update_manifest, "check_installer", lambda path, version: None)
    monkeypatch.setattr(update_manifest, "check_deb", lambda path, version: None)
    calls = []

    def minisign(command, **kwargs):
        assert command[0] == "minisign" and kwargs["check"]
        calls.append(command[1])
        if command[1] == "-S":
            assert command[command.index("-t") + 1] == comment
            packages = command[command.index("-m") + 1:]
            assert [p.name for p in packages] == [INSTALLER, LINUX_DEB]
            for package in packages:
                assert package.read_bytes() == (tmp_path / package.name).read_bytes()
                Path(str(package) + ".minisig").write_bytes(package.name.encode())
            return
        package = command[command.index("-m") + 1]
        signature = command[command.index("-x") + 1]
        assert package.parent == tmp_path and signature.read_bytes() == package.name.encode()
        trusted = "old" if fail_linux and package.name == LINUX_DEB else comment
        return subprocess.CompletedProcess(command, 0, stdout=trusted + "\n")

    monkeypatch.setattr(update_manifest.subprocess, "run", minisign)
    args = tmp_path / INSTALLER, tmp_path / "test.key", tmp_path / LINUX_DEB
    if fail_linux:
        with pytest.raises(ValueError, match="signed version"):
            update_manifest.generate(*args)
        assert output.read_text() == "previous"
    else:
        assert update_manifest.generate(*args) == output
        manifest = json.loads(output.read_text())
        assert manifest["version"] == version
        for target, name in (("windows-x86_64", INSTALLER), ("linux-x86_64", LINUX_DEB)):
            entry = manifest["platforms"][target]
            assert entry["url"] == f"{update_manifest.RELEASES}/desktop-v{version}/{name}"
            assert base64.b64decode(entry["signature"]) == name.encode()
    assert calls == ["-S", "-V", "-V"]
    assert not list(tmp_path.glob("*.minisig"))


def test_installer_version_and_signing_key_must_match(tmp_path):
    pytest.importorskip("pefile")
    if not shutil.which("minisign") or not shutil.which("makensis"):
        pytest.skip("requires minisign and NSIS")

    def key_pair(name):
        public = tmp_path / f"{name}.pub"
        subprocess.run(
            ["minisign", "-G", "-W", "-p", public, "-s", tmp_path / f"{name}.key"],
            cwd=tmp_path, check=True, stdout=subprocess.DEVNULL,
        )
        return base64.b64encode(public.read_bytes()).decode("ascii")

    def installer(version):
        script = tmp_path / "test.nsi"
        script.write_text(
            f'OutFile "{INSTALLER}"\nVIProductVersion "{version}.0"\n'
            f'VIAddVersionKey "ProductVersion" "{version}"\nSection\nSectionEnd\n',
            encoding="ascii",
        )
        subprocess.run(["makensis", "-V1", "test.nsi"], cwd=tmp_path, check=True)

    version = tomllib.loads((DESKTOP / "Cargo.toml").read_text(encoding="utf-8"))["package"]["version"]
    public_key = key_pair("test")
    output = tmp_path / "desktop.json"
    installer("0.0.0" if version != "0.0.0" else "1.0.0")
    mismatch = publish_preview(tmp_path, public_key)
    assert mismatch.returncode and "Cargo.toml" in mismatch.stderr
    assert not output.exists()

    installer(version)
    assert publish_preview(tmp_path, key_pair("other")).returncode
    assert not output.exists()

    result = publish_preview(tmp_path, public_key)
    assert result.returncode == 0, result.stderr
    manifest = json.loads(output.read_text(encoding="utf-8"))
    assert manifest["version"] == version
    platform = manifest["platforms"]["windows-x86_64"]
    assert platform["url"] == (
        f"https://github.com/penhin/penhin-code/releases/download/desktop-v{version}/{INSTALLER}"
    )
    signature = tmp_path / "release.minisig"
    signature.write_bytes(base64.b64decode(platform["signature"], validate=True))
    trusted = subprocess.check_output(
        ["minisign", "-V", "-Q", "-p", "test.pub", "-x", signature, "-m", INSTALLER],
        cwd=tmp_path, text=True,
    )
    assert trusted.strip() == f"version:{version}"
