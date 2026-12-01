"""Bounded microphone capture, loaded only when an audio capability is invoked."""

from __future__ import annotations

import asyncio
from importlib import import_module, util
import math
import os
import sys
from threading import Event
from time import monotonic

from penhin.capabilities import AudioClip, CapabilityUnavailable, InvocationExpired


def audio_available() -> bool:
    """Advertise the optional adapter without importing a native audio library."""
    return util.find_spec("sounddevice") is not None


def _capture_pcm16(max_seconds, stop, scope):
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


async def _drain_if_cancelled(task, stop=None):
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


class BoundAudioInput:
    """One invocation and original draft, with an independent recording overlay."""

    def __init__(self, terminal, target, scope):
        self._terminal, self._target, self._scope = terminal, target, scope

    def _check(self):
        self._scope.check()
        self._terminal._check_draft(self._target)

    async def record(self, *, max_seconds: float = 30.0) -> AudioClip:
        if (
            isinstance(max_seconds, bool) or not isinstance(max_seconds, (int, float))
            or not math.isfinite(max_seconds) or not 0 < max_seconds <= 60
        ):
            raise ValueError("Recording duration must be a finite number in (0, 60] seconds")
        if int(max_seconds * 16000) < 1:
            raise ValueError("Recording duration must allow at least one PCM16 sample")
        stop = Event()

        def begin():
            self._check()
            if self._terminal._recording_stop is not None:
                raise CapabilityUnavailable("Another recording is already active")
            self._terminal._recording_stop = stop
            self._terminal._recording_seconds = max_seconds
            self._terminal.app.invalidate()

        def finish():
            if self._terminal._recording_stop is stop:
                self._terminal._recording_stop = None
                self._terminal.app.invalidate()

        try:
            await self._terminal._ui.acall(begin)
            task = asyncio.create_task(asyncio.to_thread(_capture_pcm16, max_seconds, stop, self._scope))
            clip = await _drain_if_cancelled(task, stop)
        finally:
            stop.set()
            cleanup = asyncio.wrap_future(self._terminal._ui.submit(finish))
            try:
                await _drain_if_cancelled(cleanup)
            except CapabilityUnavailable:
                # A closed UI has already invalidated all bound targets.
                pass
        await self._terminal._ui.acall(self._check)
        return clip
