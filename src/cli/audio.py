"""Bounded microphone capture, loaded only when an audio capability is invoked."""

from __future__ import annotations

from importlib import import_module, util
import os
import sys
from time import monotonic

from penhin.capabilities import AudioClip, CapabilityUnavailable, InvocationExpired


def audio_available() -> bool:
    """Advertise the optional adapter without importing a native audio library."""
    return util.find_spec("sounddevice") is not None


def capture_pcm16(max_seconds, stop, scope):
    """Capture bounded PCM16 until stopped; release the device before returning."""
    scope.check()
    if sys.byteorder != "little":
        raise CapabilityUnavailable("Audio input currently requires a little-endian host")
    try:
        sounddevice = import_module("sounddevice")
    except (ImportError, OSError) as error:
        raise CapabilityUnavailable("Install penhin-code[audio] and the system PortAudio library") from error
    device = os.environ.get("PENHIN_AUDIO_DEVICE") or None
    if device is not None and device.isdecimal():
        device = int(device)
    audio = bytearray(int(max_seconds * 16000) * 2)
    used, failure = 0, None

    def collect(indata, _frames, _time, status):
        nonlocal used, failure
        if stop.is_set():
            return
        if status:
            failure = f"Audio capture failed: {status}"
            stop.set()
            return
        count = min(len(indata), len(audio) - used)
        if count % 2:
            failure = "Audio device returned an incomplete PCM16 frame"
            stop.set()
            return
        audio[used:used + count] = memoryview(indata)[:count]
        used += count
        if used == len(audio):
            stop.set()

    stream = None
    try:
        scope.check()
        if stop.is_set():
            raise CapabilityUnavailable("Recording ended before the device started")
        stream = sounddevice.RawInputStream(
            samplerate=16000, channels=1, dtype="int16", blocksize=1600,
            device=device, callback=collect,
        )
        capture_error = None
        try:
            scope.check()
            stream.start()
            deadline = monotonic() + max_seconds
            while not stop.wait(min(0.05, max(0, deadline - monotonic()))):
                scope.check()
                if monotonic() >= deadline:
                    break
                if not stream.active:
                    raise CapabilityUnavailable("Audio input stopped unexpectedly")
        except BaseException as error:
            capture_error = error
        try:
            stream.close()
        except BaseException as close_error:
            if capture_error is not None:
                raise BaseExceptionGroup(
                    f"Recording failed: {capture_error}; closing the device failed: {close_error}",
                    [capture_error, close_error],
                )
            raise
        if capture_error is not None:
            raise capture_error
    except (CapabilityUnavailable, InvocationExpired):
        raise
    except Exception as error:
        # Includes missing devices, unsupported formats and native close failures.
        raise CapabilityUnavailable(f"Audio input unavailable: {error}") from error
    scope.check()
    if failure:
        raise CapabilityUnavailable(failure)
    if not used:
        raise CapabilityUnavailable("No audio was recorded; check the selected input device")
    return AudioClip(bytes(audio[:used]))
