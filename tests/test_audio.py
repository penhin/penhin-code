"""Device-boundary substitutes exercise the real recorder, UI and command runtime.

These tests do not claim physical microphone or speech recognition acceptance.
"""

import asyncio
import threading
import pytest

from penhin import Command, Plugin
from penhin.capabilities import AudioInput, CapabilityUnavailable, DraftChanged, DraftEditor
from penhin.commands import InvocationScope
from penhin_code.cli import audio, main, ui
from tests.test_cli_plugin_lifecycle import run_terminal, until


class Device:
    def __init__(self, *, samples=b"\x01\x00" * 1600, status=None, start_error=None, close_gate=None, close_error=None):
        self.samples, self.status, self.start_error = samples, status, start_error
        self.close_gate = close_gate
        self.close_error = close_error
        self.started, self.closing, self.closed = threading.Event(), threading.Event(), threading.Event()
        self.settings = None
        self.close_count = 0

    def RawInputStream(self, **settings):
        self.settings = settings
        device = self

        class Stream:
            active = False

            def start(self):
                if device.start_error:
                    raise device.start_error
                self.active = True
                if device.samples or device.status:
                    settings["callback"](device.samples, len(device.samples) // 2, None, device.status)
                device.started.set()

            def close(self):
                device.closing.set()
                if device.close_gate is not None:
                    assert device.close_gate.wait(5)
                self.active = False
                device.close_count += 1
                device.closed.set()
                if device.close_error:
                    raise device.close_error

        return Stream()


def device_boundary(monkeypatch, device):
    monkeypatch.setattr(audio, "import_module", lambda _: device)
    monkeypatch.setattr(main, "audio_available", lambda: True)


def test_capture_bounds_native_bytes_and_device_selection(monkeypatch):
    device = Device(samples=b"\x01\x00" * 3200)
    device_boundary(monkeypatch, device)
    monkeypatch.setenv("PENHIN_AUDIO_DEVICE", "3")
    clip = audio.capture_pcm16(0.1, threading.Event(), InvocationScope())
    assert clip.pcm16 == b"\x01\x00" * 1600
    assert clip.sample_rate == 16000 and clip.channels == 1
    assert device.settings["dtype"] == "int16" and device.settings["device"] == 3
    assert device.close_count == 1


@pytest.mark.parametrize("options, diagnostic", [
    ({"samples": b""}, "No audio"),
    ({"status": "input overflow"}, "input overflow"),
    ({"samples": b"x"}, "incomplete PCM16"),
    ({"start_error": RuntimeError("device disconnected")}, "device disconnected"),
    ({"close_error": RuntimeError("close failed")}, "close failed"),
])
def test_capture_errors_close_device(monkeypatch, options, diagnostic):
    device = Device(**options)
    device_boundary(monkeypatch, device)
    with pytest.raises(CapabilityUnavailable, match=diagnostic):
        audio.capture_pcm16(0.01, threading.Event(), InvocationScope())
    assert device.close_count == 1


def test_capture_and_close_failures_are_both_preserved(monkeypatch):
    device = Device(start_error=RuntimeError("start failed"), close_error=RuntimeError("close failed"))
    device_boundary(monkeypatch, device)
    with pytest.raises(CapabilityUnavailable, match="start failed.*close failed") as raised:
        audio.capture_pcm16(0.01, threading.Event(), InvocationScope())
    assert isinstance(raised.value.__cause__, ExceptionGroup)
    assert device.close_count == 1


@pytest.mark.parametrize("duration", [0, -1, 61, True, float("nan"), float("inf"), "30", 0.000001])
def test_invalid_duration_never_opens_device(duration):
    bound = ui._BoundAudioInput(None, None, InvocationScope())
    with pytest.raises(ValueError):
        asyncio.run(bound.record(max_seconds=duration))


@pytest.mark.parametrize("edit_during_recording", [False, True])
def test_enter_finishes_recording_without_submitting_and_preserves_edits(tmp_path, monkeypatch, edit_during_recording):
    device = Device()
    device_boundary(monkeypatch, device)
    completed = threading.Event()
    clips = []

    async def record(ctx):
        draft = ctx.require(DraftEditor)
        before = await draft.read()
        clips.append(await ctx.require(AudioInput).record())
        try:
            await draft.replace("captured audio", expected_revision=before.revision)
        except DraftChanged:
            return "Draft changed; recover: captured audio"
        finally:
            completed.set()

    plugin = Plugin("audio", "1", requires=(AudioInput, DraftEditor), contributions=(Command("record", "Record", record),))

    async def scenario(terminal, pipe):
        pipe.send_text("/audio:record \r")
        await until(device.started.is_set)
        footer = str(terminal._bottom_toolbar())
        assert "Recording" in footer and "Cancel (Esc)" in footer
        if edit_during_recording:
            pipe.send_text("user draft")
            await until(lambda: terminal.composer.text == "user draft")
        pipe.send_text("\r")
        await until(completed.is_set)
        await until(lambda: not ui.status_context.busy)
        assert terminal._recording_stop is None
        if edit_during_recording:
            assert terminal.composer.text == "user draft"
            # The terminal can render the reply after the command releases the session.
            await until(lambda: "recover: captured audio" in terminal.transcript.render())
        else:
            assert terminal.composer.text == "captured audio"
            pipe.send_text(" edited")
            await until(lambda: terminal.composer.text == "captured audio edited")

    run_terminal(tmp_path, monkeypatch, plugin, scenario)
    assert len(clips) == 1 and clips[0].pcm16 == device.samples
    assert device.close_count == 1


def test_escape_drains_native_close_before_command_lease_ends(tmp_path, monkeypatch):
    release = threading.Event()
    device = Device(close_gate=release)
    device_boundary(monkeypatch, device)
    cancelled, next_ran = threading.Event(), threading.Event()

    async def record(ctx):
        try:
            await ctx.require(AudioInput).record()
            pytest.fail("cancelled recording returned audio")
        finally:
            cancelled.set()

    def again(ctx):
        next_ran.set()

    plugin = Plugin("audio", "1", requires=(AudioInput,), contributions=(
        Command("record", "Record", record), Command("again", "Again", again),
    ))

    async def scenario(terminal, pipe):
        pipe.send_text("/audio:record \r")
        await until(device.started.is_set)
        pipe.send_text("\x1b")
        await asyncio.wait_for(until(device.closing.is_set), 0.25)
        assert ui.status_context.busy and ui.status_context.plugins.busy
        assert not cancelled.is_set()
        release.set()
        await until(cancelled.is_set)
        await until(lambda: not ui.status_context.busy)
        assert terminal.composer.text == "" and terminal._recording_stop is None
        pipe.send_text("/audio:again \r")
        await until(next_ran.is_set)

    try:
        run_terminal(tmp_path, monkeypatch, plugin, scenario)
    finally:
        release.set()
    assert device.close_count == 1


def test_terminal_exit_stops_capture_and_releases_device(tmp_path, monkeypatch):
    device = Device()
    device_boundary(monkeypatch, device)
    stopped = []

    async def record(ctx):
        await ctx.require(AudioInput).record()
        pytest.fail("closed terminal must not receive a recording")

    plugin = Plugin("audio", "1", requires=(AudioInput,), contributions=(Command("record", "Record", record),), shutdown=lambda: stopped.append(device.closed.is_set()))

    async def scenario(terminal, pipe):
        pipe.send_text("/audio:record \r")
        await until(device.started.is_set)

    run_terminal(tmp_path, monkeypatch, plugin, scenario)
    assert stopped == [True] and device.close_count == 1


def test_missing_library_has_actionable_error(monkeypatch):
    def fail_import(_):
        raise OSError("PortAudio missing")

    monkeypatch.setattr(audio, "import_module", fail_import)
    with pytest.raises(CapabilityUnavailable, match=r"penhin-code\[audio\]"):
        audio.capture_pcm16(1, threading.Event(), InvocationScope())
