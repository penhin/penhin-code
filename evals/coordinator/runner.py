"""Run Coordinator turns, record tool evidence and decide scoped approvals."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from queue import Empty, Queue
from threading import Timer
from time import monotonic
from unittest.mock import patch

from penhin import redact_text
from penhin.context import estimate_text_tokens
from penhin_code.coordinator.scheduler import Coordinator
from penhin_code.agent.session import WORKER_REPORT_PREFIX, Session
from penhin_code.models import ModelManager
from penhin_code.permissions import ApprovalAction
from penhin_code.tools.workspace import Workspace

from .cases import Case


class NeedsInput(Exception):
    """The scenario has no scripted answer for this decision."""


def read_outputs(workspace, case):
    outputs = {}
    for name in case.outputs:
        path = workspace / name
        if not path.is_symlink() and path.is_file() and path.stat().st_size <= 65536:
            outputs[name] = path.read_bytes().decode("utf-8", errors="replace")
    return outputs


def decide(project, info, case, turn, allow_check=None):
    with project.review(info.id) as worker:
        request = worker.input_request
        if not request or request.id != info.request_id:
            return  # Coordinator already answered a worker question.
        if request.kind != "tool_approval":
            raise NeedsInput(f"Unanswered worker request: {request.kind}")
        payload = worker.snapshot()["waiting"]["payload"]
    tool, args = payload["tool"], payload["arguments"]
    paths = []
    if tool in {"edit", "write"}:
        if args.get("path") is not None:
            paths.append(args["path"])
        for field in ("creates", "edits"):
            paths.extend(item["path"] for item in args.get(field) or [])
    # Strip only the exact workspace prefix. Leave '..' and unrelated paths
    # intact so they cannot match the allowlist by resolving through a link.
    paths = [(p.relative_to(project.root) if p.is_relative_to(project.root) else p).as_posix()
             for p in map(Path, paths)]
    allowed = bool(paths) and all(
        path in case.outputs and not (project.root / path).is_symlink() for path in paths
    )
    if tool == "bash" and allow_check is not None:
        allowed = allow_check(args.get("command"))
    turn["approvals"].append({"id": info.id, "tool": tool, "paths": paths, "allowed": allowed})
    action = ApprovalAction.ALLOW_ONCE if allowed else ApprovalAction.REJECT
    project.reply(info.id, request.id, action.value)


def collect_reads(turn, identifier, messages, workspace):
    pending = {}
    for message in messages:
        if not isinstance(message["content"], list):
            continue
        for block in message["content"]:
            if block["type"] == "tool_use":
                pending[block["id"]] = block
            elif block["type"] == "tool_result":
                call = pending.pop(block["tool_use_id"], None)
                if not call or block.get("is_error"):
                    continue
                args = call["input"]
                if call["name"] == "recall_project" and args.get("topic"):
                    turn["recalls"].append(args["topic"])
                    content = block["content"]
                    turn["recall_details"].append({
                        "id": identifier, "topic": args["topic"],
                        "version": hashlib.sha256(content.encode()).hexdigest()[:16],
                        "tokens": estimate_text_tokens(content),
                    })
                elif call["name"] == "read":
                    path = (workspace / args["path"]).resolve()
                    if path.is_relative_to(workspace):
                        content = block["content"]
                        data = json.loads(content)["value"].get("data") or {}
                        turn["reads"].append({"id": identifier, "path": path.relative_to(workspace).as_posix(),
                                              "version": data.get("snapshot_id"), "tokens": estimate_text_tokens(content),
                                              "search_all": path == workspace and bool(args.get("query"))})


def count_usage(turn, session, role):
    report = session.report.summary()
    for usage in report.get("usage", []):
        turn["calls"][role] += 1
        for key in turn["tokens"]:
            turn["tokens"][key] += usage.get(key) or 0
    for failure in report.get("failures", []):
        detail = failure.get("detail") or {}
        code = (detail.get("meta") or {}).get("code") if isinstance(detail, dict) else None
        turn["failures"].append({"role": role, "tool": failure["tool"], "error": code or failure["error"]})


def new_turn(prompt):
    return {"prompt": prompt, "replies": [], "events": [], "approvals": [], "reports": [],
            "reads": [], "recalls": [], "recall_details": [], "failures": [], "calls": {"coordinator": 0, "workers": 0},
            "tokens": {"input_tokens": 0, "output_tokens": 0}}


def drive(session, case, turn, updates, deadline, allow_check=None):
    project = session.project

    def ask(prompt):
        result = session.run(prompt)
        count_usage(turn, session, "coordinator")
        turn["replies"].append(redact_text(result.text))
        if session.input_request:
            raise NeedsInput(f"Unanswered Coordinator request: {session.input_request.kind}")
        if result.status != "complete":
            raise RuntimeError(f"Main conversation stopped: {result.status}")

    ask(turn["prompt"])
    # The scheduler emits queued synchronously. A worker can release its slot
    # before it delivers the report, so wait for its terminal notification.
    busy = set()
    while busy or not updates.empty():
        if monotonic() >= deadline:
            raise TimeoutError("Case deadline exceeded")
        try:
            info, event = updates.get(timeout=max(0, deadline - monotonic()))
        except Empty:
            raise TimeoutError("Worker deadline exceeded") from None
        turn["events"].append(event)
        if info.status in ("queued", "running"):
            busy.add(info.id)
            continue
        busy.discard(info.id)
        if info.status in ("complete", "failed"):
            with project.review(info.id) as worker:
                count_usage(turn, worker, "workers")
        if info.reports:
            with project.worker_reports([info]) as reports:
                if reports:
                    turn["reports"].append([report["session"] for report in reports])
                    ask(WORKER_REPORT_PREFIX + json.dumps(reports, ensure_ascii=False))
        if info.status == "waiting" and project.thread(info.id).status == "waiting":
            decide(project, info, case, turn, allow_check)


def play_turn(workspace: Path, case: Case, turn: dict, deadline: float, *, allow_check=None):
    updates = Queue()

    def observe(info):
        event = info.brief()
        if info.status == "running":
            if info.summary:
                return  # Ignore individual tool progress notifications.
            event["files"] = [path for path in case.outputs if (workspace / path).is_file()]
        updates.put((info, event))

    project = Coordinator(workspace, notify=observe)
    project.progress = observe
    runtime = ModelManager()
    session = None
    try:
        runtime.initialize()
        session = Session(project.open(mode="coordinator"), runtime=runtime, project=project,
                          workspace=Workspace(workspace), permission_mode="default")
        model = runtime.current()
        turn.update(coordinator=session.status().session_id, provider=model.provider_id,
                    model=model.model, thinking_level=model.thinking_level)
        history = len(session.messages)
        worker_history = {t.id: len(project.conversation(t.id)) for t in project.sessions(include_archived=True)}
        timer = Timer(max(0, deadline - monotonic()), session.cancel)
        timer.daemon = True
        timer.start()
        try:
            # The exercise allows only its assigned check, even for read-only commands.
            with patch("penhin_code.permissions.approval_parts", return_value=None):
                drive(session, case, turn, updates, deadline, allow_check)
        finally:
            timer.cancel()
            turn["outputs"] = read_outputs(workspace, case)
            turn["threads"] = {t.id: t.status for t in project.sessions(include_archived=True) if t.managed}
            collect_reads(turn, turn["coordinator"], session.messages[history:], workspace)
            for key in turn["threads"]:
                collect_reads(turn, key, project.conversation(key)[worker_history.get(key, 0):], workspace)
    finally:
        if session:
            session.close()
        else:
            project.close()
            runtime.close()
