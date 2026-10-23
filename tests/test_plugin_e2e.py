import json
from pathlib import Path

from penhin_code.plugins import authoring
from penhin_code.plugins.installation import resolve_plugin_source, update_project_lock
from penhin_code.plugins.routing import PluginCapability, PluginRouter
from penhin_code.plugins.service import load_local_plugin
from penhin_code.agent.runner import AgentRunner, TerminalReason
from penhin_code.agent.session import Session
from penhin_code.tools.execution import PermissionPolicy, ApprovalFlow
from penhin_code.tools.workspace import Workspace
from tests.test_minimal_planning import ScriptedProvider, call


def test_asr_fixture_author_to_governed_invocation_and_reproducible_lock(tmp_path: Path) -> None:
    source = tmp_path / "asr"
    authoring.init(source, "asr")
    (source / "penhin-plugin.yaml").write_text(
        """api_version: 1
name: asr
capabilities: [state]
tools:
  - name: transcribe
    description: Transcribe a short audio fixture.
    entrypoint: plugin:transcribe
    input_schema:
      type: object
      properties:
        audio: {type: string}
      required: [audio]
""", encoding="utf-8")
    (source / "plugin.py").write_text(
        "from penhin_plugin_sdk import capability\n"
        "def transcribe(audio):\n"
        "    capability('state', 'set', scope='project', key='last_audio', value=audio)\n"
        "    return {'text': 'fixture transcript', 'audio': audio}\n",
        encoding="utf-8")
    assert authoring.check(source) == []
    artifact = resolve_plugin_source(str(source), tmp_path / "artifacts")
    lock_file = tmp_path / "project" / "plugins.lock.json"
    first_lock = update_project_lock("asr", artifact, lock_file)
    second_lock = update_project_lock("asr", artifact, lock_file)
    assert first_lock == second_lock

    plugin = load_local_plugin(source)
    try:
        route = PluginRouter([PluginCapability("asr", ("audio",), ("transcribe",), plugin.catalog())]).route("transcribe audio")
        assert route.selected == "asr"
        session = Session([], PermissionPolicy({"asr__transcribe"}), ApprovalFlow())
        model = ScriptedProvider([call("asr__transcribe", audio="sample.wav")], [{"type": "text", "text": "done"}])
        runner = AgentRunner(session, model, catalog=route.catalog, workspace=Workspace(tmp_path))
        assert runner.run("transcribe audio").terminal_reason == TerminalReason.END_TURN
        assert [tool["name"] for tool in model.requests[0]["tools"]] == ["asr__transcribe"]
        result = json.loads(session.messages[-2]["content"][0]["content"])
        assert result["ok"] and result["data"]["text"] == "fixture transcript"
        assert plugin.broker._state[("asr", "project")]["last_audio"] == "sample.wav"
    finally:
        plugin.close()
