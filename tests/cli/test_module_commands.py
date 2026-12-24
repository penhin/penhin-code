"""The module picker shares real install validation and explicit runtime controls."""

from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from penhin import Plugin

from penhin_code.cli import modules as setup
from penhin_code.cli import modules as commands
from penhin_code import config
from penhin_code import modules


@pytest.fixture(autouse=True)
def english_interface(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "config.json")


@pytest.fixture
def terminal(monkeypatch):
    messages, errors, data = [], [], []
    monkeypatch.setattr(commands.ui, "print_info", messages.append)
    monkeypatch.setattr(commands.ui, "print_list", messages.extend)
    monkeypatch.setattr(commands.ui, "print_error", errors.append)
    monkeypatch.setattr(commands.ui, "print_json", data.append)
    monkeypatch.setattr(commands.ui, "active_terminal", object())
    monkeypatch.setattr(setup.sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(commands, "discover_enhancements", lambda: ())
    return SimpleNamespace(messages=messages, errors=errors, data=data)


def forbid(*args, **kwargs):
    pytest.fail("The picker must not invoke this operation")


@pytest.mark.parametrize(
    ("language", "description", "cancelled"),
    [
        ("en", "Transcribe speech into your draft", "Returned. Modules unchanged."),
        ("zh", "将语音转写到草稿", "已返回，未更改模块。"),
    ],
)
def test_picker_lists_name_and_description_without_printing_catalog(
    terminal, monkeypatch, language, description, cancelled
):
    config.set_language(language)
    monkeypatch.setattr(modules.metadata, "version", lambda _: "0.1.0")
    seen = []

    def select(message, options, **kwargs):
        seen.extend(options)
        assert kwargs == {"initial_value": "", "group_by_prefix": False}
        return ""

    monkeypatch.setattr(commands.ui, "prompt_select", select)
    monkeypatch.setattr(setup, "install_modules", forbid)
    commands.handle_module_command([])
    assert [value for value, _ in seen] == ["voice-input", ""]
    assert seen[0][1] == f"voice-input  {description}"
    assert terminal.messages == [cancelled]
    assert not terminal.errors


def test_picker_install_review_uses_active_terminal_without_stdin_tty(terminal, monkeypatch, tmp_path):
    path = tmp_path / "candidate with spaces.whl"
    with ZipFile(path, "w") as archive:
        archive.writestr("penhin_asr.dist-info/METADATA", "Name: penhin-asr\nVersion: 0.1.0\n")
        archive.writestr("penhin_asr.dist-info/entry_points.txt", "[penhin.plugins]\nvoice-input = example:create\n")
    monkeypatch.setattr(commands.ui, "prompt_select", lambda *args, **kwargs: "voice-input")
    monkeypatch.setattr(commands.ui, "prompt_text", lambda _: str(path))
    monkeypatch.setattr("penhin.PluginRuntime.activate", forbid)
    confirmed, installed = [], []

    def confirm(message, *, default):
        confirmed.append(default)
        assert any(str(path) in line for line in terminal.messages)
        return True

    def install(names, wheels, *, output):
        installed.append((names, wheels))
        output("package manager output")

    monkeypatch.setattr(commands.ui, "prompt_confirm", confirm)
    monkeypatch.setattr(setup, "install_modules", install)
    commands.handle_module_command([])
    assert confirmed == [False]
    assert installed == [(["voice-input"], [path])]
    assert "package manager output" in terminal.messages
    assert any("not yet enabled" in message for message in terminal.messages)
    assert terminal.messages[-1] == "penhin --enable voice-input"
    assert not terminal.errors


def test_list_combines_catalog_and_installed_custom_enhancements(terminal):
    context = SimpleNamespace(
        capability_status=lambda: [{"name": "custom", "enabled": True}],
    )
    commands.handle_module_command(["list", "--json"], context)
    entries = {entry["id"]: entry for entry in terminal.data[0]["modules"]}
    assert entries["voice-input"]["release"] == "local-wheel"
    assert entries["voice-input"]["available"] is False
    assert entries["voice-input"]["enabled"] is False
    assert entries["custom"]["available"] is True
    assert entries["custom"]["enabled"] is True


def test_plain_list_is_concise_and_includes_custom_enhancements(terminal):
    context = SimpleNamespace(
        capability_status=lambda: [{"name": "custom", "enabled": True}],
    )
    commands.handle_module_command(["list"], context)
    assert terminal.messages == [
        "voice-input  Transcribe speech into your draft",
        "custom  Extension installed in this environment",
    ]
    assert terminal.data == []


@pytest.mark.parametrize("enabled,action", [(False, "enable"), (True, "disable")])
def test_installed_module_picker_explicitly_controls_session(terminal, monkeypatch, enabled, action):
    calls = []
    context = SimpleNamespace(
        capability_status=lambda: [{"name": "custom", "enabled": enabled}],
        enable_capability=lambda name: calls.append(("enable", name)) or name,
        disable_capability=lambda name: calls.append(("disable", name)),
    )
    answers = iter(["custom", action])
    monkeypatch.setattr(commands.ui, "prompt_select", lambda *args, **kwargs: next(answers))
    monkeypatch.setattr(setup, "install_modules", forbid)
    commands.handle_module_command([], context)
    assert calls == [(action, "custom")]
    assert not terminal.errors


def test_esc_dismisses_picker_without_install_or_activation(terminal, monkeypatch):
    def cancel(*args, **kwargs):
        raise KeyboardInterrupt()

    monkeypatch.setattr(commands.ui, "prompt_select", cancel)
    monkeypatch.setattr(setup, "install_modules", forbid)
    commands.handle_module_command([])
    assert not terminal.errors


@pytest.mark.parametrize("args", [["install"], ["install", "--bad"], ["install", "--help"]])
def test_invalid_install_args_and_help_keep_session_alive(terminal, args):
    commands.handle_module_command(args)
    assert terminal.messages or terminal.errors


def test_real_terminal_opens_picker_and_keeps_worker_after_cancel_and_invalid_args(tmp_path, monkeypatch):
    from tests.terminal import run_terminal, until

    monkeypatch.setattr(setup, "install_modules", forbid)

    async def scenario(terminal, pipe):
        pipe.send_text("/module\r")
        await until(lambda: terminal._selection is not None)
        selection = terminal._selection
        assert "voice-input" in {name for name, _ in selection.options}
        assert selection.options[selection.selected][0] == ""
        assert "Transcribe speech into your draft" not in terminal.transcript.render()
        pipe.send_text("\r")
        await until(lambda: terminal._selection is None)
        await until(lambda: "Returned. Modules unchanged." in terminal.transcript.render())
        await until(lambda: not commands.ui.status_context.busy)
        pipe.send_text("/module\r")
        await until(lambda: terminal._selection is not None)
        pipe.send_text("\x1b")
        await until(lambda: terminal._selection is None)
        await until(lambda: "Cancelled." in terminal.transcript.render())
        await until(lambda: not commands.ui.status_context.busy)
        pipe.send_text("/module install\r")
        await until(lambda: "required: MODULE" in terminal.transcript.render())
        await until(lambda: not commands.ui.status_context.busy)
        pipe.send_text("/module active\r")
        await until(lambda: "No modules enabled." in terminal.transcript.render())

    run_terminal(tmp_path, monkeypatch, Plugin("test", "1"), scenario)
