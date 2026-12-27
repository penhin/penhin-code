"""Offline release checks. No GitHub token, private key or network access is needed."""

import base64
import hashlib
import json
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml


DESKTOP = Path(__file__).resolve().parents[1]
WORKFLOW = DESKTOP.parents[1] / ".github/workflows/desktop.yml"


def test_preview_never_publishes_and_release_requires_signing():
    workflow = yaml.load(WORKFLOW.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    assert workflow["on"]["push"]["tags"] == ["desktop-v*"]
    assert "workflow_dispatch" in workflow["on"]
    assert workflow["permissions"] == {"contents": "read"}
    release = workflow["jobs"]["release"]
    assert release["needs"] == ["windows-runtime", "linux"]
    windows = workflow["jobs"]["windows-runtime"]
    assert windows["needs"] == "build" and windows["runs-on"].startswith("windows-")
    assert "--run-host" in windows["steps"][-1]["run"]
    assert any("check_linux.py" in step.get("run", "") for step in workflow["jobs"]["linux"]["steps"])
    assert "github.event_name == 'push'" in release["if"] and "github.ref_type == 'tag'" in release["if"]
    assert release["environment"] == "desktop-release"
    signer = next(s for s in release["steps"] if "SIGNING_KEY" in s.get("env", {}))
    assert "if" not in signer and "continue-on-error" not in signer
    assert "SIGNING_KEY:?" in signer["run"] and "SIGNING_PASSWORD:?" in signer["run"]
    assert "--linux-deb" in signer["run"] and "Penhin-Code-Linux-x64.deb" in signer["run"]
    assert "publish_release.py" in release["steps"][-1]["run"]


@pytest.fixture
def publisher(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(DESKTOP / "packaging"))
    import publish_release

    monkeypatch.setenv("GITHUB_REF_NAME", "desktop-v1.10.0")
    monkeypatch.setenv("GITHUB_SHA", "abc")
    monkeypatch.setenv("GH_REPO", "penhin/penhin-code")
    monkeypatch.setattr(publish_release, "DESKTOP", tmp_path)
    (tmp_path / "Cargo.toml").write_text('[package]\nversion = "1.10.0"\n', encoding="ascii")
    digest = hashlib.sha256(b"build").hexdigest()
    for name in publish_release.PACKAGES:
        (tmp_path / name).write_bytes(b"build")
    (tmp_path / "SHA256SUMS.txt").write_text("".join(f"{digest}  {name}\n" for name in publish_release.PACKAGES))
    monkeypatch.setattr(publish_release, "gh", Mock(return_value=""))
    monkeypatch.setattr(publish_release, "updater_public_key", lambda: "test-public")
    monkeypatch.setattr(publish_release.subprocess, "check_output", Mock(return_value="version:1.10.0\n"))
    manifest = {"version": "1.10.0", "platforms": {
        target: {
            "url": f"{publish_release.RELEASES}/desktop-v1.10.0/{filename}",
            "signature": base64.b64encode(target.encode()).decode(),
        }
        for target, filename in publish_release.INSTALLERS.items()
    }}
    (tmp_path / "desktop.json").write_text(json.dumps(manifest), encoding="ascii")
    return publish_release


def test_tag_and_signed_version_are_checked_before_github_access(publisher, tmp_path, monkeypatch):
    publisher.subprocess.check_output.return_value = "version:1.9.0\n"
    with pytest.raises(ValueError, match="signed version"):
        publisher.publish(tmp_path)
    monkeypatch.setenv("GITHUB_REF_NAME", "desktop-v1.9.0")
    with pytest.raises(ValueError, match="Cargo.toml"):
        publisher.publish(tmp_path)
    publisher.gh.assert_not_called()


def test_first_publication_creates_versioned_release_before_stable_links(publisher, tmp_path):
    publisher.publish(tmp_path)
    assert publisher.PACKAGES == (
        "Penhin-Code-Setup-x64.exe", "Penhin-Code-Portable-x64.zip",
        "Penhin-Code-Linux-x64.deb", "Penhin-Code-Linux-x64.tar.gz",
    )
    verified = [call.args[0] for call in publisher.subprocess.check_output.call_args_list]
    assert [cmd[cmd.index("-m") + 1].name for cmd in verified] == [publisher.INSTALLER, publisher.LINUX_DEB]
    versioned, stable = (c.args for c in publisher.gh.call_args_list[-2:])
    assert versioned[:3] == ("release", "create", "desktop-v1.10.0")
    assert "--verify-tag" in versioned
    assert stable[:3] == ("release", "create", "desktop-latest")
    for create in (versioned, stable):
        assert "--latest=false" in create
        assert {asset.name for asset in create if isinstance(asset, Path)} == set(publisher.ASSETS)


@pytest.mark.parametrize("case", ["missing", "signature", "url", "checksums"])
def test_linux_must_be_present_and_valid_before_release(publisher, tmp_path, case):
    path = tmp_path / "desktop.json"
    manifest = json.loads(path.read_text())
    if case == "missing":
        del manifest["platforms"]["linux-x86_64"]
    elif case == "signature":
        publisher.subprocess.check_output.side_effect = ["version:1.10.0", "version:1.9.0"]
    elif case == "url":
        manifest["platforms"]["linux-x86_64"]["url"] = manifest["platforms"]["windows-x86_64"]["url"]
    else:
        (tmp_path / publisher.LINUX_PORTABLE).write_bytes(b"changed")
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="platforms|signed version|installer URL|checksums"):
        publisher.publish(tmp_path)
    publisher.gh.assert_not_called()


@pytest.mark.parametrize("previous", ["desktop-v1.11.0", "desktop-v2.0.0"])
def test_never_overwrite_or_downgrade(publisher, previous, tmp_path):
    publisher.gh.return_value = "v3.0.0\ndesktop-latest\n" + previous
    with pytest.raises(ValueError, match="already exists"):
        publisher.publish(tmp_path)
    assert publisher.gh.call_count == 1


@pytest.mark.parametrize("case", [
    "first", "legacy", "upgrade", "stable", "retagged", "draft", "signature", "checksum",
])
def test_retry_promotes_only_verified_published_files(publisher, tmp_path, monkeypatch, case):
    tag = "desktop-v1.10.0"
    manifest = (tmp_path / "desktop.json").read_text(encoding="ascii")
    promoted = []

    def promote(directory):
        for name in publisher.PACKAGES:
            assert (directory / name).read_bytes() == b"published"
        promoted.append(case)

    def github(*args):
        if args[:2] == ("api", "--paginate"):
            return tag + ("\ndesktop-latest\ndesktop-v1.9.0" if case in ("legacy", "upgrade", "stable") else "")
        if args[:3] == ("release", "download", "desktop-latest"):
            if args[-1] == publisher.LINUX_DEB:
                assert case == "upgrade"
                (Path(args[4]) / publisher.LINUX_DEB).write_bytes(b"linux")
                return
            version = "1.10.0" if case == "stable" else "1.9.0"
            previous = json.loads(manifest.replace("1.10.0", version))
            if case == "legacy":
                del previous["platforms"]["linux-x86_64"]
            (Path(args[4]) / "desktop.json").write_text(json.dumps(previous))
        elif args == ("api", f"{publisher.API}/tags/{tag}"):
            return json.dumps({"tag_name": tag, "draft": case == "draft", "prerelease": False})
        elif args == ("api", f"repos/penhin/penhin-code/commits/tags/{tag}", "--jq", ".sha"):
            return "other" if case == "retagged" else "abc\n"
        elif args[:3] == ("release", "download", tag):
            directory = Path(args[4])
            (directory / "desktop.json").write_text(manifest)
            digest = hashlib.sha256(b"published").hexdigest()
            packages = publisher.PACKAGES
            for name in packages:
                (directory / name).write_bytes(b"published")
            (directory / "SHA256SUMS.txt").write_text("".join(f"{digest}  {name}\n" for name in packages))
            if case == "checksum":
                (directory / publisher.LINUX_PORTABLE).write_bytes(b"changed")
        else:
            assert case == "first" and args[:3] == ("release", "create", "desktop-latest")
            promote(args[3].parent)

    monkeypatch.setattr(publisher, "promote", promote)
    publisher.gh.side_effect = github
    if case in ("legacy", "upgrade"):
        previous = ["version:1.9.0"] * (1 if case == "legacy" else 2)
        publisher.subprocess.check_output.side_effect = ["version:1.10.0"] * 2 + previous + ["version:1.10.0"] * 2
    if case == "signature":
        publisher.subprocess.check_output.side_effect = ["version:1.10.0"] * 3 + [ValueError("bad signature")]
    if case in ("first", "legacy", "upgrade"):
        publisher.publish(tmp_path)
        assert promoted == [case]
    else:
        with pytest.raises(ValueError, match="already stable|tag and commit|bad signature|checksums"):
            publisher.publish(tmp_path)
        assert not promoted


def test_preserve_existing_channel_if_signing_key_changes(publisher, tmp_path):
    def github(*args):
        if args[:2] == ("api", "--paginate"):
            return "desktop-latest\ndesktop-v1.9.0"
        assert args[:3] == ("release", "download", "desktop-latest")
        previous = Path(args[4]) / "desktop.json"
        current = (tmp_path / "desktop.json").read_text(encoding="ascii")
        previous.write_text(current.replace("1.10.0", "1.9.0"), encoding="ascii")

    publisher.gh.side_effect = github
    publisher.subprocess.check_output.side_effect = [
        "version:1.10.0", "version:1.10.0", "version:1.9.0", RuntimeError("wrong key"),
    ]
    with pytest.raises(RuntimeError, match="wrong key"):
        publisher.publish(tmp_path)


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("fail", [False, True])
def test_stable_links_move_manifest_last_and_restore_on_failure(publisher, tmp_path, fail, legacy):
    existing = [n for n in publisher.ASSETS if not legacy or n not in (publisher.LINUX_DEB, publisher.LINUX_PORTABLE)]
    original = dict(enumerate(existing))
    assets = original.copy()
    switched = []

    def github(*args):
        if args[:2] == ("release", "upload"):
            assert args[2] == "desktop-latest"
            for name, staged in zip(publisher.ASSETS, args[3:], strict=True):
                assert staged.read_bytes() == (tmp_path / name).read_bytes()
                assert staged.name not in assets.values()
                assets[len(assets)] = staged.name
        elif args[:2] == ("api", "--method"):
            identifier = int(args[3].split("/")[-1])
            if args[2] == "DELETE":
                assert not fail and identifier in original
                del assets[identifier]
                return
            name = args[-1].removeprefix("name=")
            assert name not in assets.values()
            if identifier not in original and name in publisher.ASSETS:
                switched.append(name)
                if fail and name == "desktop.json":
                    raise RuntimeError("connection lost")
            assets[identifier] = name
        else:
            assert args == ("api", f"{publisher.API}/tags/desktop-latest")
            return json.dumps({"assets": [
                {"id": i, "name": name, "state": "uploaded"} for i, name in assets.items()
            ]})

    publisher.gh.side_effect = github
    if fail:
        with pytest.raises(RuntimeError):
            publisher.promote(tmp_path)
        assert all(assets[i] == name for i, name in original.items())
    else:
        publisher.promote(tmp_path)
        assert set(assets.values()) == set(publisher.ASSETS) and not assets.keys() & original.keys()
    assert switched == list(publisher.ASSETS) and switched[-1] == "desktop.json"
