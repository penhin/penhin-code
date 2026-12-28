"""Install explicit core/host wheels and exercise the host outside both checkouts.

Run after building: python tests/wheel_smoke.py --core-wheel /path/to/penhin.whl
An optional --host-wheel selects an artifact instead of this version's dist wheel.
Pass --module-wheel /path/to/penhin_asr.whl to also verify opt-in module installation.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import tomllib
import venv


IMPORTS = r'''
import json
from pathlib import Path
import sys
import penhin
import penhin_code
from penhin_code.agent.session import Session
from penhin_code.result import MAX_RESULT_CHARS, Result

for package in (penhin, penhin_code):
    assert Path(package.__file__).resolve().is_relative_to(Path(sys.prefix).resolve())
assert not any(name == prefix or name.startswith(prefix + ".")
    for name in sys.modules
    for prefix in ("penhin_code.cli", "openai", "anthropic", "google.genai", "sounddevice",
                   "httpx", "rich", "pygments"))
business = Result.failure("failure", code="sample_error",
    data={"text": "x" * (MAX_RESULT_CHARS + 10)}, output_ref="output:sample")
native = business.to_tool_result()
assert native.error == "sample_error"
assert native.value == json.loads(business.to_json())
assert native.value["data"]["text"].endswith("truncated 10 chars")
assert native.value["meta"]["output_ref"] == "output:sample"
assert Result.success("ok").to_tool_result().error is None
print("Installed imports, lazy dependencies and Result mapping passed.")
'''


HOST = r'''
import json
import os
from pathlib import Path
import sys
from penhin import ModelClient
from penhin.models import LLMResponse, LLMUsage
from penhin_code import config

# Keep the fixture independent of the user's permission/configuration choices.
config.CONFIG_DIR = Path.cwd() / "fixture-config"
config.CONFIG_FILE = config.CONFIG_DIR / "config.json"
config.ENV_FILE = config.CONFIG_DIR / ".env"
from penhin_code import core_host

class Provider:
    retry_errors = ()

    def create_message(self, request):
        last = request.messages[-1]["content"]
        if isinstance(last, str):
            content = [{"type": "tool_use", "id": "read-1", "name": "read",
                "input": {"path": "note.txt"}}]
        elif last[0]["tool_name"] == "read":
            result = json.loads(last[0]["content"])["value"]
            content = [{"type": "tool_use", "id": "edit-1", "name": "edit",
                "input": {"path": "note.txt", "snapshot_id": result["data"]["snapshot_id"],
                    "old": "before", "new": "after"}}]
        else:
            result = json.loads(last[0]["content"])
            content = [{"type": "text", "text": result["error"] or "edited"}]
        return LLMResponse(content,
            "tool_use" if content[0]["type"] == "tool_use" else "end_turn", LLMUsage())

    def stream_message(self, request, callback):
        response = self.create_message(request)
        for block in response.content:
            if block["type"] == "text":
                callback(block["text"])
        return response

if os.environ.get("PENHIN_WHEEL_FAIL_COMMIT"):
    from penhin import FileSessionStore
    save = FileSessionStore.save
    def fail_result_commit(self, state, *, expected_revision):
        if any(isinstance(message["content"], list) and any(
            block.get("tool_name") == "edit" for block in message["content"]
        ) for message in state.messages):
            raise OSError("wheel fixture result save failure")
        return save(self, state, expected_revision=expected_revision)
    FileSessionStore.save = fail_result_commit

def no_model(*args, **kwargs):
    raise AssertionError("Read-only status and reconciliation must not connect a model")

ModelClient.connect = no_model
without_model = "--status" in sys.argv or "--resolve" in sys.argv
connect = None if without_model else lambda *args: ModelClient(Provider(), "offline")
raise SystemExit(core_host.main(sys.argv[1:], connect=connect))
'''


def verify_host(python: Path, root: Path, environment: dict[str, str]) -> None:
    def invoke(workspace: Path, *args: str, fail_commit: bool = False) -> dict | str:
        env = dict(environment)
        if fail_commit:
            env["PENHIN_WHEEL_FAIL_COMMIT"] = "1"
        model_args = [] if "--status" in args or "--resolve" in args else ["--model", "offline"]
        result = subprocess.run(
            [str(python), "-I", "-c", HOST, "--workspace", str(workspace), *model_args, *args],
            cwd=workspace, env=env, text=True, capture_output=True, timeout=30,
        )
        if fail_commit:
            assert result.returncode != 0 and "wheel fixture result save failure" in result.stderr, result
            return result.stderr
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)

    for decision in ("approve", "deny", "stale", "reconcile"):
        workspace = root / decision
        workspace.mkdir()
        document = workspace / "note.txt"
        document.write_text("before", encoding="utf-8")
        waiting = invoke(workspace, "Update the note")
        assert waiting["status"] == "waiting" and document.read_text() == "before"
        session = ["--session", waiting["session"]]
        status = invoke(workspace, *session, "--status")
        assert status["waiting"] == waiting["waiting"]
        if decision == "stale":
            document.write_text("changed externally", encoding="utf-8")
        reply = [*session, "--reply", waiting["waiting"]["id"]]
        if decision == "reconcile":
            invoke(workspace, *reply, "--approve", fail_commit=True)
            assert document.read_text() == "after"
            status = invoke(workspace, *session, "--status")
            assert status["status"] == "interrupted" and status["executing"] == "edit-1"
            recorded = invoke(workspace, *session, "--resolve", "edit-1", "--result",
                '{"value":"verified file contains after"}')
            assert recorded["status"] == "pending"
            result = invoke(workspace, *session)
        else:
            result = invoke(workspace, *reply, "--deny" if decision == "deny" else "--approve")
        expected_text = {"deny": "permission_denied", "stale": "invalid_edit"}.get(decision, "edited")
        expected_file = {"deny": "before", "stale": "changed externally"}.get(decision, "after")
        assert result["status"] == "complete" and result["text"] == expected_text, (decision, result)
        if decision == "stale":
            failure = result["report"]["failures"][-1]["detail"]
            assert failure["meta"]["code"] == "invalid_edit"
            assert failure["meta"]["origin"] == "edit_preflight"
            assert "Stale read snapshot" in failure["error"]
        assert document.read_text() == expected_file
        assert invoke(workspace, *session, "--status")["status"] == "complete"
    print("Installed host passed: no-model status/resolve, approval, denial, stale edits and reconciliation.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--core-wheel", required=True, type=Path)
    parser.add_argument("--host-wheel", type=Path)
    parser.add_argument("--module-wheel", type=Path)
    args = parser.parse_args()
    if args.host_wheel is None:
        repository = Path(__file__).resolve().parents[1]
        project = tomllib.loads((repository / "pyproject.toml").read_text(encoding="utf-8"))
        version = project["project"]["version"]
        candidates = list((repository / "dist").glob(f"penhin_code-{version}-*.whl"))
        if len(candidates) != 1:
            parser.error("Build exactly one host wheel for the current version, or pass --host-wheel")
        args.host_wheel = candidates[0]
    wheels = [args.core_wheel.resolve(), args.host_wheel.resolve()]
    if any(not path.is_file() or path.suffix != ".whl" for path in wheels):
        parser.error("Both artifacts must be existing .whl files")
    if args.module_wheel is not None:
        args.module_wheel = args.module_wheel.resolve()
        if not args.module_wheel.is_file() or args.module_wheel.suffix != ".whl":
            parser.error("--module-wheel must be an existing ASR .whl file")
    environment = dict(os.environ)
    for name in ("PYTHONPATH", "PYTHONHOME", "PENHIN_VERSION", "PENHIN_WHEEL_FAIL_COMMIT"):
        environment.pop(name, None)
    with tempfile.TemporaryDirectory(prefix="penhin-code-wheel-") as directory:
        root = Path(directory)
        isolated = root / "venv"
        uv = shutil.which("uv")
        venv.EnvBuilder(with_pip=uv is None).create(isolated)
        binary_dir = isolated / ("Scripts" if os.name == "nt" else "bin")
        python = binary_dir / ("python.exe" if os.name == "nt" else "python")
        installer = (
            [uv, "--no-config", "pip", "install", "--python", str(python)]
            if uv else [str(python), "-m", "pip", "install", "--disable-pip-version-check"]
        )
        subprocess.run(
            [*installer, *map(str, wheels)],
            cwd=root, env=environment, check=True,
        )
        subprocess.run([str(python), "-I", "-c", IMPORTS], cwd=root, env=environment, check=True)
        suffix = ".exe" if os.name == "nt" else ""
        for command, option in (("penhin", "--version"), ("penhin-core", "--help")):
            completed = subprocess.run(
                [str(binary_dir / (command + suffix)), option],
                cwd=root, env=environment, text=True, capture_output=True, check=True, timeout=30,
            )
            assert completed.stdout.strip(), command
        verify_modules(python, binary_dir / ("penhin" + suffix), root, environment, args.module_wheel)
        verify_host(python, root, environment)
    print("Host wheel smoke passed in an isolated environment outside the source checkouts.")


def verify_modules(python, console, root, environment, module_wheel):
    def invoke(*args, expect=0):
        result = subprocess.run(
            [str(console), *args], cwd=root, env=environment,
            text=True, input="", capture_output=True, timeout=300,
        )
        if result.returncode != expect:
            raise AssertionError(f"{args}: {result.stdout}\n{result.stderr}")
        return result.stdout

    baseline = json.loads(invoke("modules", "list", "--json"))["modules"]
    assert baseline[0]["installed_version"] is None
    invoke("modules")  # Noninteractive default selection installs nothing.
    invoke("modules", "install", "voice-input", "--yes", expect=1)
    subprocess.run([str(python), "-I", "-c", '''
from importlib.util import find_spec
assert find_spec("penhin_asr") is None
assert find_spec("sounddevice") is None
assert find_spec("sherpa_onnx") is None
'''], cwd=root, env=environment, check=True)
    if module_wheel is None:
        print("Minimal installation and optional module catalog passed.")
        return
    before = subprocess.check_output([
        str(python), "-I", "-c",
        "from importlib.metadata import version; print(version('penhin'), version('penhin-code'))",
    ], cwd=root, env=environment, text=True)
    output = invoke("modules", "install", "voice-input", "--wheel", str(module_wheel), "--yes")
    assert "Modules installed, not yet enabled" in output or "尚未启用" in output
    assert json.loads(invoke("modules", "list", "--json"))["modules"][0]["installed_version"]
    assert "voice-input" in json.loads(invoke("--list-capabilities"))["capabilities"]
    after = subprocess.check_output([
        str(python), "-I", "-c",
        "from importlib.metadata import version; print(version('penhin'), version('penhin-code'))",
    ], cwd=root, env=environment, text=True)
    assert before == after
    subprocess.run([str(python), "-I", "-c", '''
import sys
from importlib.metadata import version
from penhin import PluginRuntime
from penhin_code.cli.main import main
from penhin_code.models import ModelManager

def forbidden(*args, **kwargs):
    raise AssertionError("module selection must not initialize a model or activate a plugin")

ModelManager.initialize = forbidden
PluginRuntime.activate = forbidden
assert main(["modules", "list", "--json"]) == 0
assert version("sounddevice") and version("sherpa-onnx")
assert not any(name == prefix or name.startswith(prefix + ".")
    for name in sys.modules
    for prefix in ("penhin_asr", "sounddevice", "sherpa_onnx", "numpy"))
assert PluginRuntime().active == ()
'''], cwd=root, env=environment, check=True)
    assert not (root / ".penhin").exists()
    print("Real module installed with its optional audio dependencies; core/host unchanged, no activation.")


if __name__ == "__main__":
    main()
