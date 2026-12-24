from threading import Event

import pytest
from penhin import ModelClient

from penhin_code.cli import main as main_module
from penhin_code.agent.session import open_session, session_store
from tests.helpers import Provider, text


def test_parse_session_args():
    args = main_module.parse_args(
        ["--workspace", "/tmp", "--plugin", "notes:create", "-i", "123", "-e", "3"]
    )
    assert (
        args.plugin == ["notes:create"]
        and args.inspect_session == "123"
        and args.events == 3
    )
    assert main_module.parse_args(["-o", "hello", "world"]).once == ["hello", "world"]
    with pytest.raises(SystemExit):
        main_module.parse_args(["--new"])


def test_primary_cli_once_and_resume_use_penhin(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    provider = Provider(text("first"), text("second"))
    model = ModelClient(provider, "offline")
    monkeypatch.setattr(main_module.ModelManager, "initialize", lambda _self, **_: None)
    monkeypatch.setattr(main_module.ModelManager, "current", lambda _self: model)
    monkeypatch.setattr(main_module.ModelManager, "available", lambda _self: True)
    monkeypatch.setattr(main_module.ModelManager, "close", lambda _self: None)
    main_module.main(["--once", "hello"])
    ids = session_store(tmp_path).list()
    assert len(ids) == 1
    main_module.main(["--resume", ids[0], "--once", "continue"])
    core = open_session(tmp_path, ids[0])
    assert [m["content"] for m in core.state.messages if m["role"] == "user"] == [
        "hello",
        "continue",
    ]
    assert core.inspect().can_accept_query
    assert not (tmp_path / ".penhin" / "sessions").exists()


def test_interactive_skill_submission_runs_in_workspace(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    skill = tmp_path / "skills" / "review" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text(
        "---\nname: review\ndescription: Review changes\n---\nCheck correctness and tests.\n"
    )
    completed, rejected = Event(), Event()
    provider = Provider(text())
    model = ModelClient(provider, "offline")
    actual_drive = main_module.drive_session

    def drive(*args, **kwargs):
        result = actual_drive(*args, **kwargs)
        completed.set()
        return result

    class Terminal:
        def __init__(self, submit, **kwargs):
            self.submit = submit

        def run(self, *, on_start):
            on_start()
            self.submit("/skill:missing")
            assert rejected.wait(3)
            self.submit("/skill:review inspect this project")
            assert completed.wait(3)

        def close(self):
            pass

    monkeypatch.setattr(main_module.ModelManager, "initialize", lambda _self, **_: None)
    monkeypatch.setattr(main_module.ModelManager, "current", lambda _self: model)
    monkeypatch.setattr(main_module.ModelManager, "available", lambda _self: True)
    monkeypatch.setattr(
        main_module.ModelManager, "configured_provider", lambda _self: "offline"
    )
    monkeypatch.setattr(main_module.ModelManager, "close", lambda _self: None)
    monkeypatch.setattr(main_module, "drive_session", drive)
    monkeypatch.setattr(main_module, "print_error", lambda _: rejected.set())
    monkeypatch.setattr(main_module, "print_welcome", lambda **_: None)
    monkeypatch.setattr(main_module.ui, "TerminalInterface", Terminal)
    monkeypatch.setattr(main_module.ui, "activate_terminal", lambda *args: None)
    monkeypatch.setattr(main_module.ui, "deactivate_terminal", lambda: None)
    main_module.main([])
    assert "Check correctness and tests" in provider.requests[0].messages[-1]["content"]


@pytest.mark.parametrize("signal", [EOFError(), KeyboardInterrupt()])
def test_run_cli_exits_silently_for_terminal_exit_signals(monkeypatch, signal):
    monkeypatch.setattr(main_module, "main", lambda: (_ for _ in ()).throw(signal))
    assert main_module.run_cli() == 0


def test_list_and_inspect_do_not_initialize_a_model(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    main_module.main(["--sessions"])
    assert capsys.readouterr().out.strip() == "No conversations in this workspace."
    core = open_session(tmp_path)
    monkeypatch.setattr(
        main_module.ModelManager,
        "initialize",
        lambda _self, **_: pytest.fail("must not initialize a model"),
    )
    main_module.main(["--sessions"])
    assert capsys.readouterr().out.strip() == f"{core.id}  Untitled"
    main_module.main(["--inspect-session", core.id])
    assert core.id in capsys.readouterr().out
