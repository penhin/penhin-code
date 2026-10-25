"""Workspace-owned output files with bounded streaming and paged retrieval."""

from __future__ import annotations

import codecs
import os
import re
from pathlib import Path
from uuid import uuid4

from penhin.auth.secrets import registered_secrets, sensitive_name
from penhin_code.result import Result
from penhin_code.tools.output_budget import MAX_TOOL_OUTPUT_BYTES, bound_text

MAX_SAVED_OUTPUT_BYTES = 32 * 1024 * 1024
_REFERENCE = re.compile(r"output:([a-f0-9]{32})\Z")


class OutputStore:
    def __init__(self, directory: Path):
        self.directory = directory

    def stream(self, on_text=None) -> OutputStream:
        self.directory.mkdir(parents=True, exist_ok=True)
        identifier = uuid4().hex
        path = self.directory / f"{identifier}.txt"
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        return OutputStream(
            os.fdopen(descriptor, "wb"), f"output:{identifier}", on_text
        )

    def save(self, text: str) -> dict:
        with self.stream() as output:
            # Avoid a second unbounded UTF-8 copy for plugin results.
            for start in range(0, len(text), 8192):
                output.write(text[start : start + 8192].encode("utf-8"))
        return output.details()

    def read(self, reference: str, *, offset: int = 0, limit: int = 16_000) -> Result:
        """Offsets count UTF-8 bytes; returned offsets never split a code point."""
        match = _REFERENCE.fullmatch(reference)
        if not match or offset < 0 or not 1 <= limit <= MAX_TOOL_OUTPUT_BYTES:
            return Result.failure(
                "Invalid output reference, offset or limit", code="invalid_output"
            )
        try:
            with (self.directory / f"{match[1]}.txt").open("rb") as stream:
                stream.seek(offset)
                raw = stream.read(limit + 4)
                end = min(limit, len(raw))
                # An arbitrary starting offset may point into a code point.
                start = 0
                while start < len(raw) and raw[start] & 0xC0 == 0x80:
                    start += 1
                while end < len(raw) and raw[end] & 0xC0 == 0x80:
                    end += 1
                text = raw[start:end].decode("utf-8", errors="replace")
                more = bool(raw[end:]) or bool(stream.read(1))
            return Result.success(
                text,
                data={
                    "output": reference,
                    "offset": offset,
                    "next_offset": offset + end if more else None,
                },
            )
        except OSError as error:
            return Result.failure(str(error), code="output_unavailable")


class OutputStream:
    """Keep only a tail in memory; redact secrets across pipe chunk boundaries."""

    def __init__(self, file, reference, on_text=None):
        self.file, self.reference, self.on_text = file, reference, on_text
        self.decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self.secrets = tuple(
            sorted(
                set(registered_secrets())
                | {
                    value
                    for key, value in os.environ.items()
                    if sensitive_name(key) and len(value) >= 6
                },
                key=len,
                reverse=True,
            )
        )
        self.overlap = max(map(len, self.secrets), default=1) - 1
        self.pending = ""
        self.tail = b""
        self.total_bytes = self.saved_bytes = 0
        self.closed = False
        self.storage_full = False

    def write(self, data: bytes) -> None:
        self.pending += self.decoder.decode(data)
        self._flush(final=False)

    def _flush(self, *, final):
        cut = len(self.pending) if final else max(0, len(self.pending) - self.overlap)
        # Do not split any complete secret that crosses the safe prefix.
        previous = -1
        while previous != cut:
            previous = cut
            for secret in self.secrets:
                position = self.pending.find(secret, max(0, cut - len(secret) + 1))
                if 0 <= position < cut < position + len(secret):
                    cut = position
        if not cut:
            return
        text, self.pending = self.pending[:cut], self.pending[cut:]
        for secret in self.secrets:
            text = text.replace(secret, "<redacted>")
        data = text.encode("utf-8")
        self.total_bytes += len(data)
        self.tail = (self.tail + data)[-MAX_TOOL_OUTPUT_BYTES:]
        available = (
            max(0, MAX_SAVED_OUTPUT_BYTES - self.saved_bytes)
            if not self.storage_full
            else 0
        )
        saved = data[:available].decode("utf-8", errors="ignore").encode("utf-8")
        self.file.write(saved)
        self.file.flush()
        self.saved_bytes += len(saved)
        self.storage_full = self.storage_full or len(saved) < len(data)
        if self.on_text:
            try:
                self.on_text(text)
            except Exception:
                pass  # Display failures must not stop draining the child pipe.

    @property
    def text(self):
        return bound_text(self.tail.decode("utf-8", errors="ignore"), keep="tail").text

    def details(self):
        return {
            "output": self.reference,
            "bytes": self.total_bytes,
            "saved_bytes": self.saved_bytes,
            "storage_truncated": self.total_bytes > self.saved_bytes,
        }

    def close(self):
        if not self.closed:
            try:
                self.pending += self.decoder.decode(b"", final=True)
                self._flush(final=True)
            finally:
                self.file.close()
                self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()
