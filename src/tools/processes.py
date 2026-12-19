"""Host-owned command processes, bounded output, and deterministic cleanup."""

from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
from uuid import uuid4

from penhin import CancellationToken
from penhin.auth.secrets import redact_text, scrubbed_environment
from penhin_code.result import Result
from penhin_code.tools.outputs import MAX_TOOL_OUTPUT_BYTES, bound_text


MAX_BACKGROUND_TASKS = 64
FINAL_DRAIN_BYTES = 1024 * 1024
FINAL_DRAIN_SECONDS = 0.1


def _pipe_reader(pipe):
    """Read only currently available bytes, including Windows Python 3.11."""
    descriptor = pipe.fileno()
    if os.name == "posix":
        os.set_blocking(descriptor, False)
        return lambda limit: os.read(descriptor, limit)

    # Windows os.set_blocking supports pipes only from Python 3.12. Peek works
    # with anonymous pipes as well; this thread is the handle's sole reader.
    import ctypes
    from ctypes import wintypes
    import msvcrt

    peek = ctypes.WinDLL("kernel32", use_last_error=True).PeekNamedPipe
    peek.argtypes = [
        wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD),
    ]
    peek.restype = wintypes.BOOL
    handle = wintypes.HANDLE(msvcrt.get_osfhandle(descriptor))

    def read(limit):
        available = wintypes.DWORD()
        if not peek(handle, None, 0, None, ctypes.byref(available), None):
            error = ctypes.get_last_error()
            if error in {109, 232, 233}:  # Broken, closing, or disconnected pipe.
                return b""
            raise ctypes.WinError(error)
        if not available.value:
            raise BlockingIOError()
        return os.read(descriptor, min(limit, available.value))

    return read


def _stop_process(process) -> None:
    """Reap a managed command and its ordinary descendants before returning."""
    if os.name == "posix":
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    else:
        errors = []
        try:
            result = subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                capture_output=True, timeout=5, check=False,
            )
            if result.returncode and process.poll() is None:
                result.check_returncode()
        except Exception as error:
            errors.append(error)
        finally:
            try:
                if process.poll() is None:
                    process.kill()
            except Exception as error:
                errors.append(error)
            try:
                process.wait(timeout=5)
            except Exception as error:
                errors.append(error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise ExceptionGroup("Windows command cleanup failed", errors)
        return
    process.wait()


class CommandProcess:
    """One process with a lifetime independent of any model/tool wait."""

    def __init__(
        self, root, outputs, command, timeout_seconds, *, background,
        call_id, on_output, on_command,
    ):
        self.task_id = uuid4().hex
        self.command = redact_text(command)
        self.background = background
        self.call_id = call_id
        # Capture the originating task's callback, even if a new turn starts.
        self.on_command = on_command
        self.timeout_seconds = timeout_seconds
        self.started = time.monotonic()
        self.done = threading.Event()
        self.stop_requested = threading.Event()
        self.stop_readers = threading.Event()
        self.lock = threading.RLock()
        self.state = "running"
        self.errors = []
        self.cleanup_errors = []
        self.streams = []
        self.readers = []
        self.process = None
        try:
            for channel in ("stdout", "stderr"):
                callback = (
                    (lambda text, channel=channel: on_output(
                        call_id=call_id, channel=channel, text=text,
                    )) if on_output and not background else None
                )
                self.streams.append(outputs.stream(callback))
            self.process = subprocess.Popen(
                command, shell=True, cwd=root, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                env=scrubbed_environment(), start_new_session=os.name == "posix",
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
            )
            for pipe, output in zip(
                (self.process.stdout, self.process.stderr), self.streams,
            ):
                reader = threading.Thread(
                    target=self._drain, args=(pipe, output), daemon=True,
                )
                reader.start()
                self.readers.append(reader)
            if background:
                self._record()
            self.worker = threading.Thread(target=self._supervise, daemon=True)
            self.worker.start()
        except BaseException as error:
            self.errors.append(error)
            self.stop_requested.set()
            self._cleanup()
            self.state = "failed"
            if self.process is not None:
                self._record()
            self.on_command = None
            self.done.set()
            raise

    def _drain(self, pipe, output):
        try:
            read = _pipe_reader(pipe)
            drain_deadline = None
            drained_bytes = 0
            while True:
                limit = 8192
                if self.stop_readers.is_set():
                    if drain_deadline is None:
                        drain_deadline = time.monotonic() + FINAL_DRAIN_SECONDS
                    remaining = FINAL_DRAIN_BYTES - drained_bytes
                    if remaining <= 0 or time.monotonic() >= drain_deadline:
                        break
                    limit = min(limit, remaining)
                try:
                    chunk = read(limit)
                except BlockingIOError:
                    if self.stop_readers.is_set():
                        break
                    self.stop_readers.wait(0.02)
                    continue
                if not chunk:
                    break
                if drain_deadline is not None:
                    drained_bytes += len(chunk)
                with self.lock:
                    output.write(chunk)
        except Exception as error:
            self.errors.append(error)
        finally:
            pipe.close()

    def _cleanup(self):
        if self.process is not None:
            try:
                _stop_process(self.process)
            except Exception as error:
                self.cleanup_errors.append(error)
        self.stop_readers.set()
        for reader in self.readers:
            reader.join()
        if self.process is not None:
            for pipe in (self.process.stdout, self.process.stderr):
                # Thread startup can fail before either pipe has an owner.
                if pipe is not None:
                    try:
                        pipe.close()
                    except Exception as error:
                        self.cleanup_errors.append(error)
        with self.lock:
            for output in self.streams:
                try:
                    output.close()
                except Exception as error:
                    self.cleanup_errors.append(error)

    def _supervise(self):
        state = "failed"
        try:
            while self.process.poll() is None or any(r.is_alive() for r in self.readers):
                if self.stop_requested.is_set():
                    state = "stopped"
                    break
                if time.monotonic() - self.started >= self.timeout_seconds:
                    state = "timed_out"
                    break
                if self.errors:
                    break
                self.stop_requested.wait(0.02)
            else:
                state = "completed" if self.process.returncode == 0 else "failed"
        except Exception as error:
            self.errors.append(error)
        finally:
            try:
                self._cleanup()
                with self.lock:
                    self.state = "failed" if self.errors or self.cleanup_errors else state
                self._record()
            finally:
                self.on_command = None
                self.done.set()

    def _record(self):
        if self.on_command is None:
            return
        with self.lock:
            record = {
                "call_id": self.call_id,
                "command": self.command,
                "state": self.state,
                "returncode": self.process.returncode,
                "timeout": self.state == "timed_out",
                "cancelled": self.stop_requested.is_set(),
                "duration_seconds": round(time.monotonic() - self.started, 3),
                "outputs": [output.details() for output in self.streams],
            }
            if self.background:
                record["task_id"] = self.task_id
        try:
            self.on_command(record)
        except Exception:
            pass  # Evidence persistence cannot abandon a live command.

    def wait(self, timeout_seconds=None, cancellation=None):
        cancellation = cancellation or CancellationToken()
        deadline = None if timeout_seconds is None else time.monotonic() + timeout_seconds
        while True:
            cancellation.check()
            if self.done.is_set():
                return
            remaining = None if deadline is None else deadline - time.monotonic()
            if remaining is not None and remaining <= 0:
                return
            self.done.wait(0.02 if remaining is None else min(0.02, remaining))

    def stop(self):
        if not self.done.is_set():
            self.stop_requested.set()
            self.done.wait()
        self.worker.join()

    def result(self):
        with self.lock:
            stdout, stderr = self.streams
            budget = (
                MAX_TOOL_OUTPUT_BYTES // 2
                if stdout.total_bytes and stderr.total_bytes else MAX_TOOL_OUTPUT_BYTES
            )
            out = bound_text(stdout.text, max_bytes=budget, keep="tail")
            err = bound_text(stderr.text, max_bytes=budget, keep="tail")
            data = {
                "command": self.command,
                "returncode": self.process.returncode if self.state != "running" else None,
                "stdout_output": stdout.details(),
                "stderr_output": stderr.details(),
            }
            if self.background:
                data.update(task_id=self.task_id, state=self.state)
            error = err.text
            if self.state == "timed_out":
                error = f"Timeout ({self.timeout_seconds:g}s)\n{error}".rstrip()
            elif self.errors or self.cleanup_errors:
                error = redact_text(str((self.errors + self.cleanup_errors)[0]))
            return Result(
                ok=self.state in {"running", "completed", "stopped"},
                message=out.text, error=error, data=data,
                meta={
                    "code": "timeout" if self.state == "timed_out" else
                    "command_failed" if self.state == "failed" else self.state
                    if self.state in {"running", "stopped"} else "ok",
                    "truncated": stdout.total_bytes > len(out.text.encode("utf-8"))
                    or stderr.total_bytes > len(err.text.encode("utf-8")),
                    "stdout_bytes": stdout.total_bytes,
                    "stderr_bytes": stderr.total_bytes,
                    "tail_preserved": True,
                    "timeout_seconds": self.timeout_seconds,
                },
            )


class CommandManager:
    """Process-local handles; disk logs survive, live processes do not resume."""

    def __init__(self, root, outputs):
        self.root, self.outputs = root, outputs
        self.lock = threading.RLock()
        self.commands = {}
        self.closed = False

    def start(self, command, timeout_seconds, **kwargs):
        with self.lock:
            if self.closed:
                raise RuntimeError("Command manager is closed")
            if kwargs["background"]:
                tasks = [task for task in self.commands.values() if task.background]
                if len(tasks) >= MAX_BACKGROUND_TASKS:
                    expired = next((task for task in tasks if task.done.is_set()), None)
                    if expired is None:
                        raise RuntimeError("Too many running background commands; stop one first")
                    del self.commands[expired.task_id]
            task = CommandProcess(self.root, self.outputs, command, timeout_seconds, **kwargs)
            self.commands[task.task_id] = task
            return task

    def release(self, task):
        with self.lock:
            self.commands.pop(task.task_id, None)

    def get(self, task_id):
        with self.lock:
            task = self.commands.get(task_id)
            return task if task is not None and task.background else None

    def tasks(self):
        with self.lock:
            return [task.result().data for task in self.commands.values() if task.background]

    def has_running_background(self) -> bool:
        with self.lock:
            return any(task.background and not task.done.is_set() for task in self.commands.values())

    def close(self):
        with self.lock:
            if self.closed:
                return
            self.closed = True
            tasks = list(self.commands.values())
        for task in tasks:
            if not task.done.is_set():
                task.stop_requested.set()
        errors = []
        for task in tasks:
            task.stop()
            errors.extend(task.cleanup_errors)
        if errors:
            raise ExceptionGroup("Command cleanup failed", errors)
