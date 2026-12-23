"""Language changes persist and refresh existing commands without a restart."""

import pytest
from penhin import Plugin
from prompt_toolkit.document import Document
from prompt_toolkit.formatted_text import to_plain_text

from penhin_code.cli import ui
from penhin_code.cli.commands import CommandRouter, LocalCommandCompleter
from penhin_code.cli.ui import tr
from penhin_code import config
from tests.test_cli_plugin_lifecycle import run_terminal, until


@pytest.fixture(autouse=True)
def settings(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "config" / "config.json")


def test_language_defaults_to_english_and_persists_without_replacing_settings(monkeypatch):
    monkeypatch.setenv("LANG", "zh_CN.UTF-8")
    assert config.get_language() == "en"
    assert tr("Hello {name}", "你好 {name}", name="world") == "Hello world"
    config.set_permission_mode("auto-review")
    config.set_provider_model("openai", "custom")
    config.set_language("zh")
    assert config.load_config()["language"] == "zh"
    assert config.get_permission_mode() == "auto-review"
    assert config.get_provider_model("openai") == "custom"
    assert tr("Hello {name}", "你好 {name}", name="世界") == "你好 世界"
    before = config.CONFIG_FILE.read_bytes()
    with pytest.raises(ValueError, match="en, zh"):
        config.set_language("fr")
    assert config.CONFIG_FILE.read_bytes() == before


def test_existing_router_and_completer_follow_language_switch(monkeypatch):
    router = CommandRouter()
    completer = LocalCommandCompleter(router)
    lines = []
    monkeypatch.setattr(ui, "print_info", lines.append)
    assert router.command_description("/module") == "Manage modules"
    router.dispatch("/settings language zh")
    assert config.get_language() == "zh"
    assert lines[-1] == "界面语言：简体中文"
    assert router.command_description("/module") == "管理增强模块"
    result = list(completer.get_completions(Document("/modu"), None))
    assert result[0].display_meta_text == "管理增强模块"
    router.dispatch("/settings language en")
    assert lines[-1] == "Language: English"
    assert router.command_description("/module") == "Manage modules"


def test_language_picker_only_offers_english_and_chinese_and_cancels(monkeypatch):
    def cancel(title, options, **kwargs):
        assert options == (("en", "English"), ("zh", "简体中文"))
        assert kwargs["initial_value"] == "en"
        raise KeyboardInterrupt

    monkeypatch.setattr(ui, "prompt_select", cancel)
    CommandRouter().dispatch("/settings language")
    assert not config.CONFIG_FILE.exists()


def test_settings_back_returns_to_menu_without_changing_permissions(tmp_path, monkeypatch):
    async def scenario(terminal, pipe):
        pipe.send_text("/settings \r")
        await until(lambda: terminal._selection is not None)
        assert terminal._selection.title == "Settings"
        pipe.send_text("permission\r")
        await until(lambda: terminal._selection is not None and terminal._selection.title == "Choose permission mode")
        selection = terminal._selection
        assert not selection.group_by_prefix
        assert selection.options[selection.selected][0] == "default"
        assert "without approval" in dict(selection.options)["full-access"]
        pipe.send_text("\x1b")
        await until(lambda: terminal._selection is not None and terminal._selection.title == "Settings")
        pipe.send_text("language\r")
        await until(lambda: terminal._selection is not None and terminal._selection.title == "Choose a language")
        pipe.send_text("zh\r")
        await until(lambda: config.get_language() == "zh")
        assert config.get_permission_mode() == "default"

    run_terminal(tmp_path, monkeypatch, Plugin("fixture", "1"), scenario)


def test_theme_repaints_the_active_terminal_and_survives_restart(tmp_path, monkeypatch):
    config.set_permission_mode("auto-review")

    def accent(terminal):
        return terminal.app.style.get_attrs_for_style_str("class:prompt").color

    async def scenario(terminal, pipe):
        original = accent(terminal)
        pipe.send_text("/settings \r")
        await until(lambda: terminal._selection is not None)
        assert set(dict(terminal._selection.options)) == {"language", "permission", "theme"}
        pipe.send_text("theme\r")
        await until(lambda: terminal._selection is not None and terminal._selection.title == "Color theme")
        pipe.send_text("light\r")
        await until(lambda: accent(terminal) != original)
        pipe.send_text("/settings theme bad\r")
        await until(lambda: "Available themes" in terminal.transcript.render())

    terminal = run_terminal(tmp_path, monkeypatch, Plugin("fixture", "1"), scenario)
    assert config.load_config()["theme"] == "light"
    assert config.get_permission_mode() == "auto-review"
    assert accent(ui.TerminalInterface(lambda _: None)) == accent(terminal)


def test_changing_language_updates_the_next_module_picker_in_the_same_terminal(tmp_path, monkeypatch):
    async def scenario(terminal, pipe):
        terminal.app.ttimeoutlen = 0.01
        pipe.send_text("/settings language zh \r")
        await until(lambda: "界面语言：简体中文" in terminal.transcript.render())
        pipe.send_text("/module \r")
        await until(lambda: terminal._selection is not None)
        chinese = to_plain_text(terminal._main_panel(width=60))
        assert "voice-input" in chinese
        assert "取消" in chinese
        assert "转写" in chinese
        pipe.send_text("\x1b")
        await until(lambda: terminal._selection is None)
        pipe.send_text("/settings language en \r")
        await until(lambda: "Language: English" in terminal.transcript.render())
        pipe.send_text("/module \r")
        await until(lambda: terminal._selection is not None)
        english = to_plain_text(terminal._main_panel(width=60))
        assert "voice-input" in english
        assert "Cancel" in english
        assert "转写" not in english
        pipe.send_text("\x1b")
        await until(lambda: terminal._selection is None)

    run_terminal(tmp_path, monkeypatch, Plugin("fixture", "1"), scenario)
