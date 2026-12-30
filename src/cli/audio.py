"""Terminal capture entry point, keeping the host-specific device loader injectable."""

from importlib import import_module

from penhin_code.audio import audio_available, capture_pcm16 as _capture

__all__ = ["audio_available", "capture_pcm16"]


def capture_pcm16(max_seconds, stop, scope):
    return _capture(max_seconds, stop, scope, loader=import_module)
