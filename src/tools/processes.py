"""Stream and reap a single foreground command before returning."""

from __future__ import annotations

import asyncio
import os
import shutil
import signal
import subprocess
import time
from pathlib import Path

from penhin.auth.secrets import redact_text, scrubbed_environment
from penhin_code.config import load_config
from penhin_code.result import Result
from penhin_code.tools.outputs import MAX_TOOL_OUTPUT_BYTES


FINAL_DRAIN_BYTES = 1024 * 1024
FINAL_DRAIN_SECONDS = 0.1


def _default_shells():
    if os.name != "nt":
        for name in ("bash", "sh"):
            path = Path("/bin") / name
            yield str(path), path
            if found := shutil.which(name):
                yield name, Path(found)
        return

    for key in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        if folder := os.environ.get(key):
            root = Path(folder) / "Programs" if key == "LOCALAPPDATA" else Path(folder)
            yield "Git Bash", root / "Git" / "bin" / "bash.exe"
    if git := shutil.which("git.exe"):
        yield "Git Bash", Path(git).parent.parent / "bin" / "bash.exe"
    windows = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    for entry in os.get_exec_path():
        directory = Path(entry.strip('"'))
        # WSL launchers may exist even without a distro and use a different filesystem.
        if directory.is_relative_to(windows) or "windowsapps" in map(str.lower, directory.parts):
            continue
        yield "bash.exe", directory / "bash.exe"
    yield "cmd.exe", windows / "System32" / "cmd.exe"


def _select_shell() -> tuple[str, Path | None]:
    configured = load_config().get("shell_path")
    if configured in (None, ""):
        candidates = _default_shells()
    else:
        path = Path(configured) if isinstance(configured, str) else Path()
        candidates = [(path.name, path)]
    for name, path in candidates:
        if os.name == "nt" and path.suffix.lower() != ".exe":
            continue
        if path.is_absolute() and path.is_file() and os.access(path, os.X_OK):
            return name, path
    return "an unavailable shell", None


# Keep the interpreter fixed for the lifetime of the tool contract.
SHELL_NAME, SHELL_PATH = _select_shell()


def _shell_command(command):
    assert SHELL_PATH is not None  # Checked before approval and again before execution.
    name = SHELL_PATH.name.lower()
    if os.name == "nt" and name == "cmd.exe":
        # cmd parses the text after /c itself, without C-style argv escaping.
        return f'"{SHELL_PATH}" /d /s /c "{command}"'
    if name in {"powershell.exe", "pwsh.exe", "pwsh"}:
        return (str(SHELL_PATH), "-NoProfile", "-NonInteractive", "-Command", command)
    if name in {"bash", "bash.exe"}:
        return (str(SHELL_PATH), "--noprofile", "--norc", "-c", command)
    return (str(SHELL_PATH), "-c", command)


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


def _signal_group(process, sig) -> None:
    try:
        os.killpg(process.pid, sig)
    except ProcessLookupError:
        return
    except PermissionError:
        if process.poll() is None:
            raise
        # macOS can report EPERM while only zombies remain in the group.
        # Probe for disappearance without sending another terminating signal.
        deadline = time.monotonic() + 0.5
        while time.monotonic() < deadline:
            try:
                os.killpg(process.pid, 0)
            except ProcessLookupError:
                return
            except PermissionError:
                time.sleep(0.01)
            else:
                break
        raise


def _stop_process(process) -> None:
    """Reap a managed command and its ordinary descendants before returning."""
    if os.name == "posix":
        _signal_group(process, signal.SIGTERM)
        try:
            process.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            pass
        _signal_group(process, signal.SIGKILL)
    elif process.poll() is None:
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


def _copy_chunk(read, output, limit=65536):
    try:
        chunk = read(limit)
    except BlockingIOError:
        return 0
    if chunk:
        output.write(chunk)
    return len(chunk)


def _drain_remaining(read, output):
    """Keep queued diagnostics without waiting on inherited pipes."""
    remaining = FINAL_DRAIN_BYTES
    deadline = time.monotonic() + FINAL_DRAIN_SECONDS
    while remaining and time.monotonic() < deadline:
        copied = _copy_chunk(read, output, min(65536, remaining))
        if not copied:
            break
        remaining -= copied


def _wait(process, stdout, stderr, deadline, cancellation):
    """Poll both pipes fairly on the caller's thread, including on Windows."""
    pipes = []
    try:
        for pipe, stream in ((process.stdout, stdout), (process.stderr, stderr)):
            pipes.append((_pipe_reader(pipe), stream))
        while process.poll() is None:
            cancellation.check()
            if time.monotonic() >= deadline:
                return "timed_out"
            if not sum(_copy_chunk(read, stream) for read, stream in pipes):
                cancellation.wait(0.01)
        cancellation.check()
        return "completed" if process.returncode == 0 else "failed"
    finally:
        try:
            _stop_process(process)
        finally:
            for read, stream in pipes:
                _drain_remaining(read, stream)


def run_command(
    workspace, command, timeout_seconds, cancellation, call_id, *, tail_lines: int,
) -> Result:
    """Finish cleanup and record the command before returning or propagating cancellation."""
    def stream(channel):
        callback = workspace.on_output
        return workspace.outputs.stream(
            (lambda text: callback(call_id=call_id, channel=channel, text=text))
            if callback else None
        )

    args = _shell_command(command)
    env = scrubbed_environment()
    # OutputStream decodes UTF-8. Python otherwise uses the local code page for pipes.
    env.setdefault("PYTHONIOENCODING", "utf-8")
    started = time.monotonic()
    state = "failed"
    process = None
    try:
        with stream("stdout") as stdout, stream("stderr") as stderr:
            cancellation.check()
            with subprocess.Popen(
                args, cwd=workspace.root, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                env=env, start_new_session=os.name == "posix",
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
            ) as process:
                state = _wait(process, stdout, stderr, started + timeout_seconds, cancellation)
    except asyncio.CancelledError:
        state = "cancelled"
        raise
    finally:
        if process is not None and workspace.on_command:
            workspace.on_command({
                "call_id": call_id,
                "command": redact_text(command),
                "state": state,
                "returncode": process.returncode,
                "timeout": state == "timed_out",
                "cancelled": state == "cancelled",
                "duration_seconds": round(time.monotonic() - started, 3),
                "outputs": [stdout.details(), stderr.details()],
            })

    budget = MAX_TOOL_OUTPUT_BYTES // 2 if stdout.total_bytes and stderr.total_bytes else MAX_TOOL_OUTPUT_BYTES
    out = stdout.preview(max_bytes=budget, max_lines=tail_lines)
    err = stderr.preview(max_bytes=budget, max_lines=tail_lines)
    timed_out = state == "timed_out"
    meta = {
        "code": "timeout" if timed_out else "ok" if state == "completed" else "command_failed",
        "truncated": stdout.total_bytes > len(out.encode("utf-8"))
        or stderr.total_bytes > len(err.encode("utf-8")),
        "stdout_bytes": stdout.total_bytes,
        "stderr_bytes": stderr.total_bytes,
        "tail_preserved": True,
        "tail_lines": tail_lines,
        "timeout_seconds": timeout_seconds,
    }
    return Result(
        ok=meta["code"] == "ok",
        message=out,
        error=f"Timeout ({timeout_seconds:g}s)\n{err}".rstrip() if timed_out else err,
        data={
            "command": redact_text(command),
            "returncode": process.returncode,
            "stdout_output": stdout.details(),
            "stderr_output": stderr.details(),
        },
        meta=meta,
    )
