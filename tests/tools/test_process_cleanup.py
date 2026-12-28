"""Pipe shutdown must retain queued evidence without waiting on live writers."""

import ctypes
import io
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from penhin_code.tools import processes


@pytest.mark.parametrize("disappears", [True, False])
def test_group_cleanup_confirms_exit_after_permission_error(monkeypatch, disappears):
    calls = []
    signals = SimpleNamespace(SIGTERM=15, SIGKILL=9)
    process = SimpleNamespace(pid=42, poll=lambda: -15, wait=lambda timeout=None: -15)

    def killpg(pid, sig):
        assert pid == process.pid
        calls.append(sig)
        if sig == signals.SIGTERM:
            return
        if sig == 0 and disappears and calls.count(0) == 2:
            raise ProcessLookupError
        raise PermissionError("cannot signal group")

    monkeypatch.setattr(processes, "signal", signals)
    monkeypatch.setattr(processes, "os", SimpleNamespace(name="posix", killpg=killpg))
    if disappears:
        processes._stop_process(process)
        assert calls == [15, 9, 0, 0]
    else:
        with pytest.raises(PermissionError, match="cannot signal group"):
            processes._stop_process(process)
        assert calls[:2] == [15, 9] and not any(calls[2:])


def test_pipe_reader_does_not_wait_for_data_and_recognizes_eof():
    read_fd, write_fd = os.pipe()
    with os.fdopen(read_fd, "rb", buffering=0) as pipe:
        try:
            read = processes._pipe_reader(pipe)
            with pytest.raises(BlockingIOError):
                read(8192)
            os.write(write_fd, b"last output")
            assert read(8192) == b"last output"
        finally:
            os.close(write_fd)
        assert read(8192) == b""


def test_stopped_reader_drains_bytes_already_in_the_pipe():
    read_fd, write_fd = os.pipe()
    output = io.BytesIO()
    os.write(write_fd, b"final diagnostic before termination")
    # Leave the writer open: a detached child must not keep this reader alive.
    try:
        with os.fdopen(read_fd, "rb", buffering=0) as pipe:
            processes._drain_remaining(processes._pipe_reader(pipe), output)
        assert output.getvalue() == b"final diagnostic before termination"
    finally:
        os.close(write_fd)


def test_final_drain_is_bounded_even_if_a_detached_writer_keeps_writing():
    output = io.BytesIO()
    processes._drain_remaining(lambda size: b"x" * size, output)
    assert 0 < len(output.getvalue()) <= processes.FINAL_DRAIN_BYTES


@pytest.mark.parametrize("failure", ["timeout", "unavailable", "nonzero"])
def test_windows_tree_kill_failure_still_kills_and_reaps_direct_process(monkeypatch, failure):
    calls = []

    class Process:
        pid = 42
        killed = False

        def poll(self):
            return 1 if self.killed else None

        def kill(self):
            self.killed = True
            calls.append("kill")

        def wait(self, timeout=None):
            assert self.killed
            assert timeout is not None
            calls.append("wait")

    def taskkill(*args, **kwargs):
        if failure == "timeout":
            raise subprocess.TimeoutExpired("taskkill", 5)
        if failure == "unavailable":
            raise FileNotFoundError("taskkill is unavailable")
        return subprocess.CompletedProcess(["taskkill"], 1, b"", b"access denied")

    monkeypatch.setattr(processes, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(processes.subprocess, "run", taskkill)
    exception = {
        "timeout": subprocess.TimeoutExpired,
        "unavailable": FileNotFoundError,
        "nonzero": subprocess.CalledProcessError,
    }[failure]
    with pytest.raises(exception):
        processes._stop_process(Process())
    assert calls == ["kill", "wait"]


def test_windows_peek_prevents_an_empty_pipe_read_and_limits_read_size(monkeypatch):
    state = {"available": 0, "error": 0}
    reads = []

    class Peek:
        def __call__(self, handle, buffer, size, bytes_read, available, left):
            available._obj.value = state["available"]
            return not state["error"]

    def read(descriptor, limit):
        reads.append((descriptor, limit))
        return b"x" * limit

    monkeypatch.setattr(processes, "os", SimpleNamespace(name="nt", read=read))
    monkeypatch.setitem(sys.modules, "msvcrt", SimpleNamespace(get_osfhandle=lambda _: 123))
    monkeypatch.setattr(
        ctypes, "WinDLL", lambda *args, **kwargs: SimpleNamespace(PeekNamedPipe=Peek()),
        raising=False,
    )
    monkeypatch.setattr(ctypes, "get_last_error", lambda: state["error"], raising=False)
    monkeypatch.setattr(ctypes, "WinError", lambda code: OSError(code, "peek failed"), raising=False)
    pipe_read = processes._pipe_reader(SimpleNamespace(fileno=lambda: 17))

    with pytest.raises(BlockingIOError):
        pipe_read(8192)
    assert reads == []
    state["available"] = 3
    assert pipe_read(8192) == b"xxx"
    assert reads == [(17, 3)]
    state["error"] = 109
    assert pipe_read(8192) == b""
    state["error"] = 5
    with pytest.raises(OSError, match="peek failed"):
        pipe_read(8192)
    assert reads == [(17, 3)]
