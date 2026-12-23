"""Exercise local module commands through the real terminal and CLI worker."""

from zipfile import ZipFile

import pytest
from penhin import ModelClient, Plugin, Session as CoreSession

from penhin_code.agent.session import Session
from penhin_code.cli import main, modules, ui
from penhin_code import config
from tests.test_cli_plugin_lifecycle import run_terminal, until


def forbid_agent_or_installation(*args, **kwargs):
    pytest.fail("Browsing modules must not invoke a model or install a package")


@pytest.fixture(autouse=True)
def english_interface(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "config.json")


@pytest.fixture
def local_commands_only(monkeypatch):
    monkeypatch.setattr(main, "drive_session", forbid_agent_or_installation)
    monkeypatch.setattr(ModelClient, "connect", forbid_agent_or_installation)
    monkeypatch.setattr(modules, "install_modules", forbid_agent_or_installation)


@pytest.mark.parametrize(
    ("command", "feedback"),
    [
        ("/module install --help", "usage: /module install"),
        ("/module --help", "Usage: /module"),
    ],
)
def test_module_parser_feedback_keeps_the_command_worker_alive(
    tmp_path, monkeypatch, local_commands_only, command, feedback
):
    async def scenario(terminal, pipe):
        pipe.send_text(f"{command} \r")
        await until(lambda: feedback in terminal.transcript.render())
        pipe.send_text("/help \r")
        await until(lambda: any(card.kind == "system" and "/help " in card.content for card in terminal.cards))

    run_terminal(tmp_path, monkeypatch, Plugin("fixture", "1"), scenario)


def test_module_install_keeps_a_quoted_wheel_path_through_the_worker(
    tmp_path, monkeypatch, local_commands_only
):
    wheel = tmp_path / "candidate with spaces.whl"
    with ZipFile(wheel, "w") as archive:
        archive.writestr(
            "penhin_asr.dist-info/METADATA", "Name: penhin-asr\nVersion: 0.1.0\n"
        )
        archive.writestr(
            "penhin_asr.dist-info/entry_points.txt",
            "[penhin.plugins]\nvoice-input = example:create\n",
        )
    installed = []

    def install(names, wheels, *, output):
        installed.append((names, wheels))
        output("package manager output")

    monkeypatch.setattr(modules, "install_modules", install)

    async def scenario(terminal, pipe):
        pipe.send_text(f'/module install voice-input --wheel "{wheel}" --yes \r')
        await until(lambda: "Modules installed" in terminal.transcript.render())
        assert "package manager output" in terminal.transcript.render()
        assert installed == [(["voice-input"], [wheel])]
        pipe.send_text("/help \r")
        await until(lambda: any(card.kind == "system" and "/help " in card.content for card in terminal.cards))

    run_terminal(tmp_path, monkeypatch, Plugin("fixture", "1"), scenario)


def test_once_module_lists_locally_without_startup_or_command_echo(
    tmp_path, monkeypatch, capsys, local_commands_only
):
    session = Session(CoreSession())
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(main.ModelManager, "initialize", lambda _self, **_: None)
    monkeypatch.setattr(main.ModelManager, "available", lambda _self: False)
    monkeypatch.setattr(main.ModelManager, "close", lambda _self: None)
    monkeypatch.setattr(main, "_session_for_args", lambda _, **kwargs: session)
    monkeypatch.setattr(modules.sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(ui, "prompt_select", forbid_agent_or_installation)

    main.main(["--once", "/module list"])

    output = capsys.readouterr().out
    assert "voice-input" in output and "/module list" not in output
    assert "[workspace]" not in output
    assert session.messages == []


def test_escape_from_module_details_returns_to_module_list(
    tmp_path, monkeypatch, local_commands_only,
):
    monkeypatch.setattr(modules, "module_status", lambda _: [{
        "id": "custom", "description": "Installed extension", "release": "installed",
        "installed_version": "1", "available": True, "enabled": False,
    }])

    async def scenario(terminal, pipe):
        terminal.app.ttimeoutlen = 0.01
        pipe.send_text("/module \r")
        await until(lambda: terminal._selection is not None)
        pipe.send_text("custom\r")
        await until(lambda: terminal._selection is not None and terminal._selection.title.startswith("custom  "))
        pipe.send_text("\x1b")
        await until(lambda: terminal._selection is not None and terminal._selection.title == "Modules")
        pipe.send_text("\x1b")
        await until(lambda: terminal._selection is None)
        pipe.send_text("/help \r")
        await until(lambda: any(card.kind == "system" and "/help " in card.content for card in terminal.cards))

    run_terminal(tmp_path, monkeypatch, Plugin("fixture", "1"), scenario)


def test_escape_from_install_confirmation_returns_to_wheel_then_module_list(
    tmp_path, monkeypatch, local_commands_only,
):
    wheel = tmp_path / "candidate.whl"
    with ZipFile(wheel, "w") as archive:
        archive.writestr("penhin_asr.dist-info/METADATA", "Name: penhin-asr\nVersion: 0.1.0\n")
        archive.writestr("penhin_asr.dist-info/entry_points.txt", "[penhin.plugins]\nvoice-input = example:create\n")
    monkeypatch.setattr(modules, "module_status", lambda _: [{
        "id": "voice-input", "description": "Voice input", "release": "local-wheel",
        "installed_version": None, "available": False, "enabled": False,
    }])

    async def scenario(terminal, pipe):
        terminal.app.ttimeoutlen = 0.01
        pipe.send_text("/module \r")
        await until(lambda: terminal._selection is not None)
        pipe.send_text("voice-input\r")
        await until(lambda: terminal._input_request is not None)
        wheel_request = terminal._input_request
        pipe.send_text(str(wheel) + "\r")
        await until(lambda: terminal._input_request is not None and terminal._input_request is not wheel_request)
        confirmation = terminal._input_request
        pipe.send_text("\x1b")
        await until(lambda: terminal._input_request is not None and terminal._input_request is not confirmation)
        pipe.send_text("\x1b")
        await until(lambda: terminal._selection is not None and terminal._selection.title == "Modules")
        pipe.send_text("\x1b")
        await until(lambda: terminal._selection is None)

    run_terminal(tmp_path, monkeypatch, Plugin("fixture", "1"), scenario)
