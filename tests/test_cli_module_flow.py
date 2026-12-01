"""Exercise local module commands through the real terminal and CLI worker."""

from zipfile import ZipFile

import pytest
from penhin import ModelClient, Plugin, Session as CoreSession

from penhin_code.agent.session import Session
from penhin_code.cli import main, modules, ui
from penhin_code.infrastructure import config
from tests.test_cli_plugin_lifecycle import run_terminal, until


def forbid_agent_or_installation(*args, **kwargs):
    pytest.fail("Browsing modules must not invoke a model or install a package")


@pytest.fixture(autouse=True)
def english_interface(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "config.json")


@pytest.fixture
def local_commands_only(monkeypatch):
    monkeypatch.setattr(main, "drive_runner", forbid_agent_or_installation)
    monkeypatch.setattr(ModelClient, "connect", forbid_agent_or_installation)
    monkeypatch.setattr(modules, "install_modules", forbid_agent_or_installation)


@pytest.mark.parametrize(
    ("command", "feedback"),
    [
        ("/module install --help", "usage: penhin modules install"),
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
        await until(
            lambda: "/help Show local commands" in terminal.transcript.render()
        )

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
        await until(
            lambda: "/help Show local commands" in terminal.transcript.render()
        )

    run_terminal(tmp_path, monkeypatch, Plugin("fixture", "1"), scenario)


def test_once_bare_module_lists_locally_without_a_model_or_history(
    tmp_path, monkeypatch, capsys, local_commands_only
):
    session = Session(CoreSession())
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(main.runtime_manager, "initialize", lambda **_: None)
    monkeypatch.setattr(main.runtime_manager, "available", lambda: False)
    monkeypatch.setattr(main.runtime_manager, "close", lambda: None)
    monkeypatch.setattr(main, "_session_for_args", lambda _: session)
    monkeypatch.setattr(modules.sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(ui, "prompt_select", forbid_agent_or_installation)

    main.main(["--once", "module"])

    assert "voice-input" in capsys.readouterr().out
    assert session.messages == []
