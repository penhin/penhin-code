"""Bounded microphone capture, loaded only when an audio capability is invoked."""

from __future__ import annotations

from importlib import import_module, util
import asyncio
import math
import os
import sys
from threading import Event
from time import monotonic

from penhin.capabilities import AudioClip, CapabilityUnavailable, InvocationExpired


def audio_available() -> bool:
    """Advertise the optional adapter without importing a native audio library."""
    return util.find_spec("sounddevice") is not None


def capture_pcm16(max_seconds, stop, scope, *, loader=None):
    """Capture bounded PCM16 until stopped; release the device before returning."""
    scope.check()
    if sys.byteorder != "little":
        raise CapabilityUnavailable("Audio input currently requires a little-endian host")
    try:
        sounddevice = (loader or import_module)("sounddevice")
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


async def finish_recording(task, stop=None):
    """Do not release a device's owner while its native worker is still running."""
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError as cancelled:
        if stop is not None:
            stop.set()
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        try:
            task.result()
        except (asyncio.CancelledError, InvocationExpired):
            pass
        except BaseException as error:
            # Cancellation still invalidated the invocation, but a device cleanup
            # failure must remain visible to the user instead of looking successful.
            raise error from cancelled
        raise

def validate_duration(max_seconds):
    if (
        isinstance(max_seconds, bool) or not isinstance(max_seconds, (int, float))
        or not math.isfinite(max_seconds) or not 0 < max_seconds <= 60
    ):
        raise ValueError("Recording duration must be a finite number in (0, 60] seconds")
    if int(max_seconds * 16000) < 1:
        raise ValueError("Recording duration must allow at least one PCM16 sample")


class Recording:
    """One explicitly authorized recording. Activation alone never opens a device."""

    def __init__(self, notify):
        self._notify = notify
        self._stop = Event()
        self._scope = None
        self._used = False

    def bind(self, scope):
        if self._scope is not None:
            raise InvocationExpired("Recording permission already used")
        self._scope = scope
        return self

    def finish(self):
        self._stop.set()

    async def record(self, *, max_seconds: float = 30.0) -> AudioClip:
        self._scope.check()
        validate_duration(max_seconds)
        if self._used:
            raise CapabilityUnavailable("Request another recording to use the microphone again")
        self._used = True
        self._notify(True, max_seconds)
        try:
            task = asyncio.create_task(asyncio.to_thread(capture_pcm16, max_seconds, self._stop, self._scope))
            clip = await finish_recording(task, self._stop)
            self._scope.check()
            return clip
        finally:
            self.finish()
            self._notify(False, 0)
