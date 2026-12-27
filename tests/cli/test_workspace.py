"""The CLI enters the workspace before resolving its session store."""

import json

import pytest

from penhin_code import core_host
from penhin_code.cli import main


@pytest.mark.parametrize("state_dir", [None, "records"])
def test_relative_workspace_survives_reopen_across_entries(tmp_path, monkeypatch, capsys, state_dir):
    workspace = tmp_path / "sub"
    workspace.mkdir()
    monkeypatch.setattr(main.ModelManager, "initialize", lambda *a, **kw: None)
    monkeypatch.setattr(main, "setup_logging", lambda: None)

    def cli(*args):
        monkeypatch.chdir(tmp_path)
        store = ["--state-dir", state_dir] if state_dir else []
        main.main(["--workspace", "sub", *store, *args])
        return capsys.readouterr().out

    cli("--once", "/chat rename first")
    listing = cli("--sessions")
    assert "first" in listing
    identifier = listing.split()[0]
    cli("--resume", identifier, "--once", "/chat rename second")
    assert "second" in cli("--sessions")
    assert not (workspace / "sub").exists()
    assert not (tmp_path / "records").exists()

    # JSON resolves both paths from the invoking directory.
    monkeypatch.chdir(tmp_path)
    store = ["--state-dir", "sub/records"] if state_dir else []
    assert core_host.main(["--workspace", "sub", *store, "--session", identifier, "--status"]) == 0
    assert json.loads(capsys.readouterr().out)["session"] == identifier
