"""Opt-in Coordinator evaluation. Only 'run' contacts the configured provider."""

from __future__ import annotations

import argparse
import hashlib
import json
from asyncio import CancelledError
from contextlib import chdir
from pathlib import Path
from queue import Empty, Queue
from threading import Timer
from time import monotonic

from penhin import redact_text
from penhin.context import estimate_text_tokens
from penhin_code.agent.coordinator import Coordinator
from penhin_code.agent.session import WORKER_REPORT_PREFIX, Session
from penhin_code.models import ModelManager, load_environment
from penhin_code.permissions import ApprovalAction
from penhin_code.tools.workspace import Workspace

from evals.coordinator_cases import Case, cases, checks
from evals.exploratory_probe import COMMON, PROJECT, changed, dump, snapshot


class NeedsInput(Exception):
    """The scenario has no scripted answer for this decision."""


def prepare(root: Path, seed: int = 1):
    if root.exists() and any(root.iterdir()):
        raise ValueError("Prepare requires a new or empty directory")
    manifest = {}
    for name, case in cases(seed).items():
        workspace = root / name / "workspace"
        workspace.mkdir(parents=True)
        rules = COMMON + "只使用内置的读写文件工具完成任务，不运行命令。\n"
        for path, value in {"AGENTS.md": rules, **case.files}.items():
            (workspace / path).write_text(value, encoding="utf-8", newline="")
        manifest[name] = {"prompts": case.prompts, "before": snapshot(workspace)}
    dump(root / "cases.json", {"seed": seed, "cases": manifest})


def load_cases(root, name):
    manifest = json.loads((root / "cases.json").read_text(encoding="utf-8"))
    definitions = cases(manifest["seed"])
    if name is not None and name not in definitions:
        raise ValueError(f"Unknown case {name}")
    for key, case in definitions.items():
        if name is None or key == name:
            entry = manifest["cases"][key]
            if tuple(entry["prompts"]) != case.prompts:
                raise ValueError(f"Prepared prompts differ from the current case: {key}")
            yield key, case, entry["before"]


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
    if tool == "edit":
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


def run(root: Path, name: str, *, timeout: int = 240):
    root = root.resolve()
    _, case, before = next(load_cases(root, name))
    directory = root / name
    workspace = directory / "workspace"
    target = directory / "result.json"
    if timeout <= 0 or snapshot(workspace) != before or (workspace / ".penhin").exists():
        raise ValueError("Use a positive timeout and a fresh prepared workspace")
    with target.open("x", encoding="utf-8") as stream:
        json.dump({"status": "running"}, stream)
    record = {"case": name, "status": "running", "turns": []}
    start = monotonic()
    deadline = start + timeout
    try:
        load_environment(PROJECT)
        with chdir(workspace):
            if case.topics:
                project = Coordinator(workspace)
                try:
                    for topic, note in case.topics.items():
                        project.state.remember(note, topic=topic)
                finally:
                    project.close()
            for prompt in case.prompts:
                turn = new_turn(prompt)
                record["turns"].append(turn)
                play_turn(workspace, case, turn, deadline)
                if monotonic() >= deadline:
                    raise TimeoutError("Case deadline exceeded")
        record["status"] = "complete"
    except NeedsInput as exc:
        record.update(status="waiting", error=str(exc))
    except (Exception, CancelledError) as exc:  # noqa: BLE001 - preserve failed trials for the grader
        record["status"] = "timeout" if monotonic() >= deadline else "error"
        record["error"] = redact_text(f"{type(exc).__name__}: {exc}")[:500]
    finally:
        record["seconds"] = round(monotonic() - start, 2)
        dump(target, record)
    return record


def grade(root: Path, name: str | None = None):
    scores = []
    for key, case, before in load_cases(root, name):
        directory = root / key
        path = directory / "result.json"
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            record = {"status": "missing"}
        except ValueError:
            record = {"status": "invalid"}
        turns = record.get("turns", [])
        files = changed(before, snapshot(directory / "workspace"))
        tests = {
            "finished": record["status"] == "complete" and len(turns) == len(case.prompts),
            "scope": set(files) == set(case.outputs),
        }
        if record["status"] in ("complete", "waiting") and len(turns) == len(case.prompts):
            tests["unchanged_since_run"] = turns[-1]["outputs"] == read_outputs(directory / "workspace", case)
            tests.update(checks(key, case, turns))
        counts = {role: sum(t["calls"][role] for t in turns) for role in ("coordinator", "workers")}
        scores.append({"case": key, "status": record["status"], "passed": all(tests.values()),
                       "checks": tests, "model_calls": counts, "batches": sum(len(t["reports"]) for t in turns),
                       **{token: sum(t["tokens"][token] for t in turns) for token in ("input_tokens", "output_tokens")},
                       "seconds": record.get("seconds")})
    dump(root / (f"{name}/grade.json" if name else "grades.json"), scores)
    return scores


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "run", "grade"))
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--timeout", type=int, default=240)
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--case", choices=list(cases(1)))
    selection.add_argument("--all", action="store_true")
    args = parser.parse_args()
    if args.action == "prepare":
        prepare(args.root, args.seed)
        print("Prepared", ", ".join(cases(args.seed)))
        return 0
    if args.action == "run":
        if not (args.case or args.all):
            parser.error("Choose --case NAME or --all to run real models")
        for name, _, _ in load_cases(args.root, args.case):
            record = run(args.root, name, timeout=args.timeout)
            print(name, record["status"], record.get("error", ""), flush=True)
    scores = grade(args.root, args.case)
    for item in scores:
        print(json.dumps(item, ensure_ascii=False))
    passed = sum(item["passed"] for item in scores)
    print(f"Passed {passed}/{len(scores)}")
    return int(passed != len(scores))


if __name__ == "__main__":
    raise SystemExit(main())
