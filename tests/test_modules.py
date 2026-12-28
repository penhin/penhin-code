"""Optional installation never doubles as activation or a new plugin loader."""

from importlib import metadata
import json
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from penhin_code.cli import main as cli
from penhin_code.cli import modules as setup
from penhin_code import config
from penhin_code import modules


@pytest.fixture(autouse=True)
def english_interface(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "config.json")


@pytest.fixture
def wheel(tmp_path):
    def make(name="penhin-asr", entry="voice-input", filename=None):
        distribution = name.replace("-", "_")
        path = tmp_path / (filename or f"{distribution}-0.1.0-py3-none-any.whl")
        with ZipFile(path, "w") as archive:
            base = f"{distribution}-0.1.0.dist-info"
            archive.writestr(
                f"{base}/METADATA",
                f"Metadata-Version: 2.1\nName: {name}\nVersion: 0.1.0\n",
            )
            archive.writestr(
                f"{base}/entry_points.txt",
                f"[penhin.plugins]\n{entry} = example:create\n",
            )
        return path

    return make


@pytest.fixture
def terminal(monkeypatch):
    lines = []
    monkeypatch.setattr(setup.ui, "print_info", lines.append)
    monkeypatch.setattr(setup.ui, "print_list", lines.extend)
    monkeypatch.setattr(setup.ui, "print_error", lines.append)
    monkeypatch.setattr(setup.sys.stdin, "isatty", lambda: True)
    return lines


def forbid(*args, **kwargs):
    pytest.fail("This operation must remain inactive")


def test_module_discovery_is_metadata_only_even_when_package_is_installed(monkeypatch):
    monkeypatch.setattr(modules.metadata, "version", lambda name: "0.1.0")
    monkeypatch.setattr("penhin.load_plugin", forbid)
    monkeypatch.setattr(modules.subprocess, "run", forbid)
    (entry,) = modules.module_catalog()
    assert entry["id"] == "voice-input"
    assert entry["installed_version"] == "0.1.0"
    assert entry["release"] == "local-wheel"
    assert "enabled" not in entry


def test_missing_module_package_is_listed_without_import_or_install(monkeypatch):
    def missing(name):
        raise metadata.PackageNotFoundError(name)

    monkeypatch.setattr(modules.metadata, "version", missing)
    monkeypatch.setattr(modules.subprocess, "run", forbid)
    assert modules.module_catalog()[0]["installed_version"] is None


@pytest.mark.parametrize("args", [["modules", "list", "--json"], ["modules", "--help"]])
def test_main_routes_module_commands_before_session_model_or_workspace(
    args, monkeypatch, tmp_path, capsys
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli.ModelManager, "initialize", forbid)
    monkeypatch.setattr(cli, "_session_for_args", forbid)
    monkeypatch.setattr(cli.os, "chdir", forbid)
    if "--help" in args:
        with pytest.raises(SystemExit) as stopped:
            cli.main(args)
        assert stopped.value.code == 0
    else:
        assert cli.main(args) == 0
        assert json.loads(capsys.readouterr().out)["modules"][0]["id"] == "voice-input"
    assert not list(tmp_path.iterdir())


def test_blank_selection_keeps_minimal_installation(terminal, monkeypatch):
    monkeypatch.setattr(setup.ui, "prompt_select", lambda *args, **kwargs: "")
    monkeypatch.setattr(setup, "install_modules", forbid)
    assert setup.main([]) == 0
    assert "No modules installed or enabled." in terminal


@pytest.mark.parametrize(
    ("language", "description"),
    [("en", "Transcribe speech into your draft"), ("zh", "将语音转写到草稿")],
)
def test_module_list_has_only_a_name_and_short_description(
    terminal, monkeypatch, language, description
):
    config.set_language(language)
    monkeypatch.setattr(modules.metadata, "version", lambda _: "0.1.0")
    assert setup.main(["list"]) == 0
    assert terminal == [f"voice-input  {description}"]


def test_json_catalog_keeps_canonical_metadata_in_chinese_interface(
    monkeypatch, capsys
):
    config.set_language("zh")
    assert setup.main(["list", "--json"]) == 0
    entry = json.loads(capsys.readouterr().out)["modules"][0]
    assert entry["title"] == "Voice input"
    assert entry["description"] == "Transcribe speech into your draft"
    assert {"distribution", "installed_version", "release"} <= entry.keys()


def test_module_labels_and_install_hints_follow_catalog_metadata(terminal, monkeypatch):
    config.set_language("zh")
    entry = modules.EnhancementModule(
        "review", "Review", "Check changes", "example-review", requirement="example-review",
        description_zh="检查改动", setup_hint="Select a workspace", setup_hint_zh="选择工作区",
    )
    monkeypatch.setattr(modules, "MODULES", (entry,))
    monkeypatch.setattr(setup.ui, "prompt_confirm", lambda *_, **kwargs: False)
    monkeypatch.setattr(setup, "install_modules", forbid)
    assert setup.main(["list"]) == 0
    assert terminal == ["review  检查改动"]
    assert setup.main(["install", "review"]) == 0
    assert "选择工作区" in terminal


def test_noninteractive_default_lists_without_prompting_or_installing(
    terminal, monkeypatch
):
    monkeypatch.setattr(setup.sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(setup.ui, "prompt_text", forbid)
    monkeypatch.setattr(setup.ui, "prompt_select", forbid)
    monkeypatch.setattr(setup, "install_modules", forbid)
    assert setup.main([]) == 0


def test_selection_can_be_cancelled_before_candidate_path(terminal, monkeypatch):
    monkeypatch.setattr(setup.ui, "prompt_select", lambda *args, **kwargs: "voice-input")
    monkeypatch.setattr(setup.ui, "prompt_text", lambda _: "")
    monkeypatch.setattr(setup, "install_modules", forbid)
    assert setup.main([]) == 0


def test_selected_module_is_installed_only_after_review(terminal, monkeypatch, wheel):
    path = wheel(filename="candidate with spaces.whl")
    monkeypatch.setattr(setup.ui, "prompt_select", lambda *args, **kwargs: "voice-input")
    monkeypatch.setattr(setup.ui, "prompt_text", lambda _: str(path))
    confirmations, installs = [], []

    def confirm(message, *, default):
        confirmations.append(default)
        assert any(str(path) in line for line in terminal)
        assert any("PENHIN_ASR_MODEL_DIR" in line for line in terminal)
        return True

    monkeypatch.setattr(setup.ui, "prompt_confirm", confirm)
    monkeypatch.setattr(
        setup, "install_modules", lambda names, wheels: installs.append((names, wheels))
    )
    monkeypatch.setattr("penhin.PluginRuntime.activate", forbid)
    assert setup.main([]) == 0
    assert confirmations == [False]
    assert installs == [(["voice-input"], [path])]
    assert terminal[-1] == "penhin --enable voice-input"


def test_declining_installation_does_not_run_package_manager(
    terminal, monkeypatch, wheel
):
    monkeypatch.setattr(setup.ui, "prompt_confirm", lambda *args, **kwargs: False)
    monkeypatch.setattr(setup, "install_modules", forbid)
    assert setup.main(["install", "voice-input", "--wheel", str(wheel())]) == 0


def test_noninteractive_install_requires_explicit_yes(terminal, monkeypatch, wheel):
    monkeypatch.setattr(setup.sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(setup.ui, "prompt_confirm", forbid)
    monkeypatch.setattr(setup, "install_modules", forbid)
    assert setup.main(["install", "voice-input", "--wheel", str(wheel())]) == 1
    assert "--yes" in terminal[-1]


def test_unreleased_module_never_falls_back_to_package_index(monkeypatch):
    monkeypatch.setattr(modules.subprocess, "run", forbid)
    with pytest.raises(ValueError, match="no published release"):
        modules.install_modules(["voice-input"], [])


@pytest.mark.parametrize(
    "name,entry,reason",
    [
        ("unrelated", "voice-input", "does not belong"),
        ("penhin-asr", "other", "does not declare"),
        ("penhin-asr", "VOICE-INPUT", "does not declare"),
    ],
)
def test_wrong_wheel_is_rejected_before_install(
    name, entry, reason, wheel, monkeypatch
):
    monkeypatch.setattr(modules.subprocess, "run", forbid)
    with pytest.raises(ValueError, match=reason):
        modules.install_modules(["voice-input"], [wheel(name, entry)])


def test_unknown_module_does_not_become_an_arbitrary_package_install(
    wheel, monkeypatch
):
    monkeypatch.setattr(modules.subprocess, "run", forbid)
    with pytest.raises(ValueError, match="Unknown module"):
        modules.install_modules(["some-package"], [wheel()])


def test_invalid_archive_and_duplicate_sources_are_rejected(wheel, tmp_path):
    bad = tmp_path / "broken.whl"
    bad.write_text("not a zip")
    with pytest.raises(ValueError, match="Invalid module wheel"):
        modules.installation_requirements(["voice-input"], [bad])
    path = wheel()
    with pytest.raises(ValueError, match="More than one wheel"):
        modules.installation_requirements(["voice-input"], [path, path])


def test_installer_targets_current_environment_and_pins_core_host(wheel, monkeypatch):
    path = wheel(filename="path with spaces.whl")
    monkeypatch.setattr(modules.sys, "prefix", "/test/venv")
    monkeypatch.setattr(modules.sys, "executable", "/test/venv/bin/python")
    monkeypatch.setattr(modules.util, "find_spec", lambda name: object())
    versions = {"penhin": "0.1.3", "penhin-code": "0.1.2"}
    monkeypatch.setattr(modules.metadata, "version", versions.__getitem__)
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        constraint = Path(command[command.index("--constraint") + 1])
        assert constraint.read_text() == "penhin==0.1.3\npenhin-code==0.1.2\n"
        assert command[:6] == [
            "/test/venv/bin/python",
            "-I",
            "-m",
            "pip",
            "--isolated",
            "install",
        ]
        assert str(path) in command
        assert "penhin-code[audio]==0.1.2" in command
        assert kwargs == {"check": False}
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(modules.subprocess, "run", run)
    assert modules.install_modules(["voice-input"], [path]) == [
        modules.module_named("voice-input")
    ]
    assert len(calls) == 1


def test_uv_environment_without_pip_uses_explicit_interpreter(monkeypatch):
    monkeypatch.setattr(modules.sys, "prefix", "/test/venv")
    monkeypatch.setattr(modules.util, "find_spec", lambda name: None)
    monkeypatch.setattr(modules.shutil, "which", lambda name: "/bin/uv")
    assert modules._installer() == [
        "/bin/uv",
        "--no-config",
        "pip",
        "install",
        "--python",
        modules.sys.executable,
    ]


def test_installer_does_not_modify_system_python(wheel, monkeypatch):
    monkeypatch.setattr(modules.sys, "prefix", modules.sys.base_prefix)
    monkeypatch.setattr(modules.subprocess, "run", forbid)
    with pytest.raises(ValueError, match="virtual environment"):
        modules.install_modules(["voice-input"], [wheel()])


def test_failed_install_is_not_reported_as_success(terminal, wheel, monkeypatch):
    monkeypatch.setattr(modules, "_installer", lambda: ["pip", "install"])
    monkeypatch.setattr(
        modules.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=2)
    )
    assert setup.main(["install", "voice-input", "--wheel", str(wheel()), "--yes"]) == 1
    assert "installation failed" in terminal[-1]
    assert not any("Modules installed" in line for line in terminal)


def test_cli_propagates_module_install_failure_to_exit_status(monkeypatch):
    monkeypatch.setattr(
        cli.sys, "argv", ["penhin", "modules", "install", "unknown", "--yes"]
    )
    assert cli.run_cli() == 1


def test_cancelled_selection_returns_without_installing(terminal, monkeypatch):
    def cancel(*args, **kwargs):
        raise KeyboardInterrupt()

    monkeypatch.setattr(setup.ui, "prompt_select", cancel)
    monkeypatch.setattr(setup, "install_modules", forbid)
    assert setup.main([]) == 130


def test_active_terminal_receives_installer_output(wheel, monkeypatch):
    path = wheel()
    monkeypatch.setattr(modules, "_installer", lambda: ["pip", "install"])
    output = []

    def run(command, **kwargs):
        assert str(path) in command
        assert kwargs == {
            "check": False,
            "stdout": modules.subprocess.PIPE,
            "stderr": modules.subprocess.STDOUT,
            "text": True,
        }
        return SimpleNamespace(returncode=0, stdout="Successfully installed candidate\n")

    monkeypatch.setattr(modules.subprocess, "run", run)
    modules.install_modules(["voice-input"], [path], output=output.append)
    assert output == ["Successfully installed candidate"]


def test_failed_install_captured_diagnostics_are_not_lost(wheel, monkeypatch):
    monkeypatch.setattr(modules, "_installer", lambda: ["pip", "install"])
    monkeypatch.setattr(
        modules.subprocess, "run",
        lambda *args, **kwargs: SimpleNamespace(returncode=1, stdout="dependency conflict\n"),
    )
    output = []
    with pytest.raises(RuntimeError, match="installation failed"):
        modules.install_modules(["voice-input"], [wheel()], output=output.append)
    assert output == ["dependency conflict"]


@pytest.mark.parametrize("args", [["install"], ["unknown"], ["list", "--unknown"]])
def test_invalid_arguments_report_failure_without_exiting(terminal, args):
    assert setup.main(args) == 1
    assert terminal[-1].startswith("modules: ")
