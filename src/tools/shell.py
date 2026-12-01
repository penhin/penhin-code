"""Shell tool contract, command restrictions, execution, and process lifecycle."""

import os
import re
import shlex
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import Annotated

from penhin import CancellationToken, ToolContext, ToolResult, tool
from pydantic import Field
from penhin_code.result import Result
from penhin_code.tools.outputs import MAX_TOOL_OUTPUT_BYTES, bound_text
from penhin_code.tools.workspace import (
    IGNORED_PATH_PARTS,
    current_workspace,
    workspace_root,
)


DANGEROUS_COMMAND_NAMES = {"sudo", "shutdown", "reboot"}
DANGEROUS_RM_ROOT = re.compile(r"(^|[;&|]\s*)rm\s+(-[A-Za-z]*[rf][A-Za-z]*\s+)+/(\s|$)")
PARENT_TRAVERSAL = re.compile(r"(^|[\s/'\"=])\.\.($|[\s/'\";&|])")
SENSITIVE_CREDENTIAL_COMMAND = re.compile(
    r"(?:\bkeyring\b|\bsecret-tool\b|find-generic-password|\bcmdkey\b|credentialmanager|auth\.json|penhin-code)",
    re.IGNORECASE,
)


@tool(version="2")
def bash(
    command: str,
    context: ToolContext,
    timeout_seconds: Annotated[float, Field(gt=0, le=86400)] = 300,
) -> ToolResult:
    """Run a workspace command with live output and cancellation. Default timeout 300s, max 86400s. Output tails include output: references readable with read; each stream retains up to 32 MiB."""
    return run_bash(
        command,
        timeout_seconds,
        cancellation=context.cancellation,
        call_id=context.invocation_id,
    ).to_tool_result()


def command_references_ignored_path(command: str) -> str | None:
    if SENSITIVE_CREDENTIAL_COMMAND.search(command):
        return "credential access"
    environment_file = re.search(
        r"(^|[\s/\"'`=])\.env(?:\.[A-Za-z0-9_-]+)?($|[\s/\"'`/*])", command
    )
    if environment_file:
        return environment_file.group(0).strip() or ".env"
    for part in IGNORED_PATH_PARTS:
        pattern = rf"(^|[\s/\"'`=]){re.escape(part)}($|[\s/\"'`/*])"
        if re.search(pattern, command):
            return part
    return None


def command_uses_dangerous_name(command: str) -> str | None:
    for name in DANGEROUS_COMMAND_NAMES:
        pattern = rf"(^|[;&|]\s*){re.escape(name)}(\s|$)"
        if re.search(pattern, command):
            return name
    return None


def command_is_dangerous(command: str) -> str | None:
    dangerous_name = command_uses_dangerous_name(command)
    if dangerous_name:
        return dangerous_name
    if DANGEROUS_RM_ROOT.search(command):
        return "rm"
    return None


def command_escapes_workspace(command: str) -> str | None:
    """Reject shell paths that can leave the workspace."""
    if PARENT_TRAVERSAL.search(command):
        return "parent traversal"
    try:
        tokens = shlex.split(command)
    except ValueError:
        return "invalid shell syntax"
    for token in tokens[1:]:
        candidate = token.split("=", 1)[-1].rstrip(",;:)")
        if Path(candidate).is_absolute() or candidate.startswith("/"):
            resolved = Path(candidate).resolve()
            if not resolved.is_relative_to(workspace_root()):
                return "absolute path outside workspace"
    return None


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
        # Descendants can outlive the shell or ignore SIGTERM.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    else:
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            capture_output=True,
            timeout=5,
            check=False,
        )
        if process.poll() is None:
            process.kill()
    process.wait()


def run_bash(
    command: str,
    timeout_seconds: float = 300,
    *,
    cancellation: CancellationToken | None = None,
    call_id: str = "",
) -> Result:
    if not 0 < timeout_seconds <= 86400:
        return Result.failure(
            "timeout_seconds must be between 0 and 86400", code="invalid_timeout"
        )
    dangerous_command = command_is_dangerous(command)
    if dangerous_command:
        return Result.failure(
            f"Error: blocked dangerous command: {dangerous_command}",
            code="blocked_command",
            command=dangerous_command,
        )
    escape = command_escapes_workspace(command)
    if escape:
        return Result.failure(
            f"Error: command may escape the workspace: {escape}",
            code="workspace_escape",
            reason=escape,
        )
    ignored_part = command_references_ignored_path(command)
    if ignored_part:
        return Result.failure(
            f"Error: command references ignored path: {ignored_part}",
            code="ignored_path",
            ignored_part=ignored_part,
        )
    from penhin.auth.secrets import scrubbed_environment, redact_text

    workspace = current_workspace()
    cancellation = cancellation or CancellationToken()
    cancellation.check()
    streams = []
    readers = []
    errors = []
    stop_readers = threading.Event()
    process = None
    timed_out = False
    started = time.monotonic()

    def output_event(channel, text):
        if workspace.on_output:
            workspace.on_output(call_id=call_id, channel=channel, text=text)

    def drain(pipe, output):
        try:
            if os.name == "posix":
                os.set_blocking(pipe.fileno(), False)
                while not stop_readers.is_set():
                    try:
                        chunk = os.read(pipe.fileno(), 8192)
                    except BlockingIOError:
                        stop_readers.wait(0.02)
                        continue
                    if not chunk:
                        break
                    output.write(chunk)
            else:
                while chunk := pipe.read1(8192):
                    output.write(chunk)
        except Exception as error:
            errors.append(error)
        finally:
            pipe.close()

    try:
        for channel in ("stdout", "stderr"):
            streams.append(
                workspace.outputs.stream(
                    lambda text, channel=channel: output_event(channel, text)
                )
            )
        process = subprocess.Popen(
            command,
            shell=True,
            cwd=workspace.root,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=scrubbed_environment(),
            start_new_session=os.name == "posix",
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
        )
        for pipe, output in zip((process.stdout, process.stderr), streams):
            reader = threading.Thread(target=drain, args=(pipe, output), daemon=True)
            readers.append(reader)
            reader.start()
        while process.poll() is None or any(reader.is_alive() for reader in readers):
            timed_out = time.monotonic() - started >= timeout_seconds
            if timed_out or cancellation.cancelled or errors:
                break
            cancellation.wait(0.05)
    finally:
        if process is not None:
            _stop_process(process)
        stop_readers.set()
        for reader in readers:
            reader.join()
        for output in streams:
            output.close()
        if process is not None and workspace.on_command:
            workspace.on_command(
                {
                    "call_id": call_id,
                    "command": redact_text(command),
                    "returncode": process.returncode,
                    "timeout": timed_out,
                    "cancelled": cancellation.cancelled,
                    "duration_seconds": round(time.monotonic() - started, 3),
                    "outputs": [output.details() for output in streams],
                }
            )
    cancellation.check()
    if errors:
        raise errors[0]
    stdout, stderr = streams
    budget = (
        MAX_TOOL_OUTPUT_BYTES // 2
        if stdout.total_bytes and stderr.total_bytes
        else MAX_TOOL_OUTPUT_BYTES
    )
    bounded_stdout = bound_text(stdout.text, max_bytes=budget, keep="tail")
    bounded_stderr = bound_text(stderr.text, max_bytes=budget, keep="tail")
    return Result(
        ok=not timed_out and process.returncode == 0,
        message=bounded_stdout.text,
        error=f"Timeout ({timeout_seconds:g}s)" if timed_out else bounded_stderr.text,
        data={
            "command": redact_text(command),
            "returncode": process.returncode,
            "stdout_output": stdout.details(),
            "stderr_output": stderr.details(),
        },
        meta={
            "code": "timeout"
            if timed_out
            else "command_failed"
            if process.returncode
            else "ok",
            "truncated": stdout.total_bytes > len(bounded_stdout.text.encode("utf-8"))
            or stderr.total_bytes > len(bounded_stderr.text.encode("utf-8")),
            "stdout_bytes": stdout.total_bytes,
            "stderr_bytes": stderr.total_bytes,
            "tail_preserved": True,
            "timeout_seconds": timeout_seconds,
        },
    )
