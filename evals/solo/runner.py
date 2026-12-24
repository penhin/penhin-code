"""Single-session execution, approvals, follow-ups and trial measurements."""

from __future__ import annotations

from collections import Counter
from contextlib import chdir
from dataclasses import asdict, is_dataclass
import json
import os
from pathlib import Path
import re
import sys
from threading import Timer
import time
import traceback
from unittest.mock import patch

from evals.artifacts import PROJECT, changed, dump, snapshot


def run(root, name, mode, *, resume=False, gates=False, message=None, use_trial_sources=False, host=None):
    """Run one prepared case without leaking its import path or working directory."""
    from penhin_code.models import load_environment

    root = root.resolve()
    cases = json.loads((root / "cases.json").read_text(encoding="utf-8"))
    if name not in cases or not name or Path(name).name != name or name == "..":
        raise ValueError("Select a prepared --case")
    directory = root / name
    workspace = directory / "workspace"
    env = {"PATH": str(Path(sys.executable).parent) + os.pathsep + os.environ.get("PATH", "")}
    if use_trial_sources:
        env["PYTHONPATH"] = str(directory)
    with patch.dict(os.environ, env):
        load_environment(PROJECT)
        with chdir(workspace):
            return _play(directory, cases[name], mode, resume, gates, message, host)


def _play(directory, case, mode, resume, gates, message, host):
    from penhin import RunResult, redact_text
    from penhin_code.agent.session import Session, open_session
    from penhin_code.models import ModelManager
    from penhin_code.tools.workspace import Workspace

    name = directory.name
    workspace = directory / "workspace"
    if (directory / "result.json").exists() and not resume:
        raise ValueError("Use a new prepared artifact root for a fresh trial")
    started = time.monotonic()
    record = json.loads((directory / "result.json").read_text(encoding="utf-8")) if resume else {"case": name, "title": case["title"], "mode": mode, "turns": [], "interruptions": [], "events": []}
    if host:
        record["host"] = host
    prior_seconds = record.get("seconds", 0)
    if resume and not (directory / "first_stop.json").exists():
        dump(directory / "first_stop.json", record)
    runtime = ModelManager()
    runner = None
    timer = None

    def clean(value):
        if is_dataclass(value):
            return clean(asdict(value))
        if isinstance(value, dict):
            return {str(k): clean(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [clean(v) for v in value]
        if isinstance(value, str):
            return redact_text(value)
        return value

    def observe(kind, **payload):
        event = clean({"seconds": round(prior_seconds + time.monotonic() - started, 3), "kind": kind, **payload})
        record["events"].append(event)
        with (directory / "events.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(event, ensure_ascii=False) + "\n")

    def settle(result):
        questions = 0
        while result.status == "waiting" and runner.input_request:
            if time.monotonic() >= deadline:
                record["time_limit"] = True
                break
            request = runner.input_request
            interruption = next((x for x in record["interruptions"] if x["request"]["id"] == request.id), None)
            if interruption is None:
                interruption = {"request": clean(request), "answered": False}
                record["interruptions"].append(interruption)
            # Only a predeclared persona answer is supplied. Unexpected requests
            # and all permission prompts remain visible as genuine friction.
            if request.kind in {"question", "text"} and case.get("answer") and questions < 2:
                questions += 1
                interruption.update(answered=True, answer=case["answer"],
                                    changed_before_answer=changed(case["before"], snapshot(workspace)))
                result = runner.resume(request.id, case["answer"])
            elif gates and request.kind == "tool_approval":
                gate = directory / "gate.json"
                answer_path = directory / "gate-answer.json"
                dump(gate, clean(request))
                wait_start = time.monotonic()
                answer = None
                while time.monotonic() < min(wait_start + 150, deadline):
                    if answer_path.exists():
                        candidate = json.loads(answer_path.read_text(encoding="utf-8"))
                        if candidate.get("id") == request.id:
                            answer = candidate["answer"]
                            answer_path.unlink()
                            break
                    time.sleep(0.25)
                gate.unlink(missing_ok=True)
                interruption["approval_wait_seconds"] = round(
                    interruption.get("approval_wait_seconds", 0) + time.monotonic() - wait_start, 2
                )
                if answer is None:
                    record["time_limit"] = time.monotonic() >= deadline
                    break
                interruption.update(answered=True, answer=answer)
                result = runner.resume(request.id, answer)
            else:
                break
        return result

    def connect():
        runtime.initialize()
        model = runtime.current()
        profile = dict(provider=model.provider_id, model=model.model, thinking_level=model.thinking_level,
                       context_window=model.context_window)
        if host and "provider" in record and any(record[k] != v for k, v in profile.items()):
            raise ValueError("Model configuration changed during the trial")
        record.update(profile)
        return model

    try:
        model = connect()
        core = open_session(workspace, record["session"] if resume else None)
        runner = Session(core, model, permission_mode=mode, workspace=Workspace(workspace), on_event=observe)
        record["session"] = core.id
        limit = 600 if gates else 180
        deadline = time.monotonic() + limit
        timer = Timer(limit, lambda: runner.cancel())
        timer.daemon = True
        timer.start()
        if resume and message is None:
            # A reconciled interruption has pending work, but no approval to answer.
            if not runner.unfinished:
                raise ValueError("The task has finished. Use --message for a follow-up.")
            result = settle(RunResult("waiting") if runner.input_request else runner.run())
        else:
            result = settle(runner.run(message if message is not None else case["prompt"]))
        prompt = record["turns"][-1]["prompt"] if resume and message is None else message or case["prompt"]
        turn = {"prompt": prompt, "status": result.status, "text": result.text, "report": runner.report.summary()}
        if resume and message is None:
            record["turns"][-1] = turn
        else:
            record["turns"].append(turn)
        followup_done = any(t["prompt"] == case.get("followup") for t in record["turns"])
        if case.get("followup") and result.status == "complete" and message is None and not followup_done:
            if case.get("compact"):
                before = len(core.state.messages)
                runner.compact("保留用户约束、商品单价和已创建文件，供后续继续修改。")
                record["compaction"] = {"before_messages": before, "after_messages": len(core.state.messages)}
            reference = core.id
            runner.close()
            runtime.close()
            model = connect()
            core = open_session(workspace, reference)
            runner = Session(core, model, permission_mode=mode, workspace=Workspace(workspace), on_event=observe)
            result = settle(runner.run(case["followup"]))
            record["turns"].append({"prompt": case["followup"], "status": result.status, "text": result.text, "report": runner.report.summary()})
        record["status"] = result.status
        if host and result.status == "waiting" and runner.input_request and runner.input_request.kind != "tool_approval":
            # No extra hints in the first-submission protocol. Keep the question as evidence.
            record["status"] = "needs_input"
        record.pop("error", None)
        record.pop("traceback", None)
    except BaseException as error:
        record.update(status="exception", error=redact_text(str(error)), traceback=redact_text(traceback.format_exc()))
    finally:
        if timer:
            timer.cancel()
        if runner:
            dump(directory / "transcript.json", clean(runner.core.state.messages))
            try:
                runner.close()
            except Exception as error:
                record["close_error"] = redact_text(str(error))
        try:
            runtime.close()
        except Exception as error:
            record["model_close_error"] = redact_text(str(error))
        record["seconds"] = round(prior_seconds + time.monotonic() - started, 2)
        record["approval_wait_seconds"] = round(sum(x.get("approval_wait_seconds", 0) for x in record["interruptions"]), 2)
        record["active_seconds"] = round(record["seconds"] - record["approval_wait_seconds"], 2)
        record["after"] = snapshot(workspace)
        record["changed_files"] = changed(case["before"], record["after"])
        usage = [event["usage"] for event in record["events"] if event["kind"] == "model_usage"]
        record["usage"] = {key: sum(item.get(key) or 0 for item in usage) for key in ("input_tokens", "output_tokens", "cache_read_input_tokens")}
        record["model_calls"] = len(usage)
        record["tool_calls"] = sum(event["kind"] == "tool_started" for event in record["events"])
        dump(directory / "result.json", clean(record))
        print(json.dumps({k: record.get(k) for k in ("case", "status", "seconds", "model_calls", "tool_calls", "changed_files", "error")}, ensure_ascii=False), flush=True)
    return record


PYTEST_COMMAND = (
    r"(?:^|&&|[;\n])\s*(?:\w+=\S+\s+)*(?:timeout\s+\d+\s+)?"
    r"(?:(?:uv|poetry)\s+run\s+)?"
    r"(?:(?:\S*[/\\])?(?:python[.\d]*|py)(?:\.exe)?\s+-m\s+)?"
    r"(?:\S*[/\\])?py\.?test(?:\.exe)?(?=[\s;&|]|$)"
)


def metrics(record):
    interruptions = record.get("interruptions", [])
    approvals = [item for item in interruptions if item["request"]["kind"] == "tool_approval"]
    reasons = Counter()
    for turn in record.get("turns", []):
        reasons.update(turn.get("report", {}).get("approval_reasons", {}))
    if reasons.total() == len(approvals):
        bash_approvals = sum(n for reason, n in reasons.items() if reason.startswith("bash."))
    else:
        # Historical trials only recorded rendered approval messages.
        if reasons.total() < len(approvals):
            reasons["unknown"] = len(approvals) - reasons.total()
        bash_approvals = sum(
            bool(re.search(r'"tool"\s*:\s*"bash"', item["request"].get("message", "")))
            for item in approvals
        )
    finished = [event for event in record.get("events", []) if event["kind"] == "tool_finished"]
    # Diagnostic counts only. A command can contain the expected pre-fix
    # failure, or additional commands after the test process exits.
    tests = pipelines = exits = zero_with_failures = tail_lines = unverified = 0
    for event in finished:
        call = event["call"]
        if call["tool_name"] != "bash":
            continue
        command = call["tool_input"].get("command")
        if not isinstance(command, str) or not re.search(PYTEST_COMMAND, command):
            continue
        tests += 1
        tail_lines += "tail_lines" in call["tool_input"]
        detail = event.get("detail")
        if not isinstance(detail, dict):
            detail = {}
        code = (detail.get("data") or {}).get("returncode")
        exits += code is not None
        pipeline = detail.get("meta", {}).get("test_pipeline")
        if pipeline is None:
            pipeline = re.search(PYTEST_COMMAND + r"[^;|\n]*\|(?!\|)", command)
        if pipeline:
            pipelines += 1
            unverified += code == 0
            if code == 0 and re.search(r"\b[1-9]\d* failed\b", detail.get("message", "")):
                zero_with_failures += 1
    return {
        "status": record["status"],
        "seconds": record.get("seconds"),
        "approval_wait_seconds": record.get("approval_wait_seconds"),
        "active_seconds": record.get("active_seconds"),
        "model_calls": record.get("model_calls"),
        "tool_calls": record.get("tool_calls"),
        "usage": record.get("usage"),
        "tool_failures": sum(not event["ok"] for event in finished),
        "pytest_commands": tests,
        "pytest_commands_with_exit": exits,
        "pytest_tail_lines": tail_lines,
        "pytest_unverified_exits": unverified,
        "pytest_pipelines": pipelines,
        "pipelines_zero_with_failures": zero_with_failures,
        "interruptions": len(interruptions),
        "tool_approvals": len(approvals),
        "bash_approvals": bash_approvals,
        "approval_reasons": dict(reasons),
        "rejected": sum(item.get("answer") == "4" for item in approvals),
    }
