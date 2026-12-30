"""Exercise CLI and retained desktop registration with isolated fake entry points."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import runpy
from threading import Event
from types import SimpleNamespace

import pytest

from penhin import Command, ModelClient, Plugin
from penhin.capabilities import AudioInput, CapabilityUnavailable, DraftChanged, DraftEditor, InvocationExpired
import penhin.plugins as sdk
from penhin_code import audio, enhancements
from penhin_code.application import InteractiveWorkspace
from penhin_code.cli.commands import CommandRouter


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(ModelClient, "connect", lambda *a, **kw: pytest.fail("Unexpected model call"))
    points = []

    def install(name, factory):
        points.append(SimpleNamespace(name=name, load=lambda: factory))

    def entries(*, group, name=None):
        assert group == "penhin.plugins"
        return tuple(item for item in points if not name or item.name == name)

    monkeypatch.setattr(sdk, "entry_points", entries)
    bridge = runpy.run_path(str(Path(__file__).resolve().parents[1] / "host.py"))
    confirmation = bridge["LocalConfirmation"]()
    with closing(InteractiveWorkspace(tmp_path)) as runtime:
        def call(command, stream=None):
            return confirmation.dispatch(runtime, command, stream or bridge["ControlStream"]())
        yield runtime, install, call, bridge


def test_explicit_activation_uses_same_parser_and_lease_as_cli(workspace):
    runtime, install, call, _ = workspace
    session = runtime.select("solo", None)
    identity = dict(mode="solo", session=session.conversation().id)
    history = list(session.messages)
    events, references = [], []

    async def replace(ctx):
        draft = ctx.require(DraftEditor)
        references.append(draft)
        previous = await draft.read()
        await draft.replace(previous.text + " ".join(ctx.args), expected_revision=previous.revision)
        with pytest.raises(DraftChanged):
            await draft.replace("lost", expected_revision=previous.revision)
        return "changed"

    def factory():
        events.append("load")
        return Plugin("editor", "1", requires=(DraftEditor,),
                      contributions=(Command("append", "Append text", replace),),
                      startup=lambda: events.append("start"), shutdown=lambda: events.append("stop"))

    install("fixture", factory)
    manage = dict(op="capability", **identity)
    assert call(dict(manage, action="list"))["commands"] == []
    with pytest.raises(ValueError):
        call(dict(manage, action="enable", name="pkg:factory"))
    assert not events
    enable = dict(manage, action="enable", name="fixture")
    [item] = call(enable)["commands"]
    assert item["name"] == "/editor:append" and not item["audio"]
    assert call(enable)["commands"] == [item]
    assert events == ["load", "start"]
    command = dict(op="plugin", text='/editor:append "two words" tail', draft="before ",
                   registration=item["registration"], **identity)
    result = call(command)
    assert result["feedback"] == "changed"
    assert result["replacement"] == "before two words tail"
    assert session.messages == history
    with pytest.raises(InvocationExpired):
        asyncio.run(references[-1].read())
    with pytest.raises(ValueError):
        call(dict(command, text='/editor:append "incomplete'))
    with pytest.raises(CapabilityUnavailable):
        call(dict(command, record=True))

    # Terminal queue entries capture the same activation instance.
    router = CommandRouter()
    cli = enhancements.SessionPlugins(commands=router, supported_capabilities=(DraftEditor,))
    asyncio.run(cli.activate(factory()))
    try:
        assert router.capture_plugin(command["text"]).args == ("two words", "tail")
        assert item["name"] in router.command_descriptions()
    finally:
        asyncio.run(cli.close())
    assert item["name"] not in router.command_descriptions()
    with pytest.raises(InvocationExpired):
        call(dict(command, mode="coordinator", session=runtime.coordinator().conversation().id))
    assert call(dict(manage, action="disable", name="fixture"))["commands"] == []
    [fresh] = call(enable)["commands"]
    assert fresh["registration"] != item["registration"]
    with pytest.raises(InvocationExpired):
        call(command)
    runtime.select("solo", None)
    assert events.count("start") == events.count("stop") == 3


class Device:
    """An in-memory sample source. Never imports or opens an audio device."""

    def __init__(self):
        self.started = Event()
        self.closed = Event()
        self.active = False

    def RawInputStream(self, **settings):
        assert settings["samplerate"] == 16000 and settings["channels"] == 1
        self.callback = settings["callback"]
        return self

    def start(self):
        self.active = True
        self.callback(b"\x01\x00" * 400, 400, None, None)
        self.started.set()

    def close(self):
        self.active = False
        self.closed.set()


@pytest.mark.parametrize("control", ["finish_audio", "cancel"])
def test_recording_requires_per_command_consent_and_always_releases(workspace, monkeypatch, control):
    runtime, install, call, bridge = workspace
    device = Device()
    events = []
    monkeypatch.setattr(enhancements, "audio_available", lambda: True)
    monkeypatch.setattr(audio, "import_module", lambda name: device)
    monkeypatch.setitem(bridge["live_action"].__globals__, "emit",
                        lambda kind, **data: events.append((kind, data)))
    session = runtime.select("solo", None)
    identity = dict(mode="solo", session=session.conversation().id)

    async def listen(ctx):
        microphone = ctx.require(AudioInput)
        clip = await microphone.record(max_seconds=5)
        assert clip.pcm16 == b"\x01\x00" * 400
        with pytest.raises(CapabilityUnavailable):
            await microphone.record()
        editor = ctx.require(DraftEditor)
        draft = await editor.read()
        await editor.replace("transcribed", expected_revision=draft.revision)

    install("voice", lambda: Plugin("mic", "1", requires=(DraftEditor, AudioInput),
                                   contributions=(Command("listen", "Listen", listen),)))
    [entry] = call(dict(op="capability", action="enable", name="voice", **identity))["commands"]
    assert entry["audio"]
    request = dict(op="plugin", text=entry["name"], registration=entry["registration"], draft="", **identity)
    with pytest.raises(CapabilityUnavailable):
        call(request)
    with pytest.raises(ValueError):
        call(dict(request, record=1))
    assert not device.started.is_set()
    stream = bridge["ControlStream"]()
    with ThreadPoolExecutor(1) as executor:
        future = executor.submit(call, dict(request, record=True), stream)
        assert device.started.wait(3)
        stream.inbox.put(json.dumps({"op":control}))
        if control == "finish_audio":
            assert future.result(timeout=3)["replacement"] == "transcribed"
        else:
            with pytest.raises(ValueError, match="取消"):
                future.result(timeout=3)
    assert device.closed.is_set() and not session.busy
    assert events == [
        ("recording", dict(session=identity["session"], active=True, seconds=5)),
        ("recording", dict(session=identity["session"], active=False, seconds=0)),
    ]
    assert not session.messages
