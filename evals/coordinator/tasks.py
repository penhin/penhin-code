"""Prepare, execute and independently grade the six synthetic tasks."""

from __future__ import annotations

import json
from asyncio import CancelledError
from contextlib import chdir
from pathlib import Path
from time import monotonic

from penhin import redact_text
from penhin_code.coordinator.scheduler import Coordinator
from penhin_code.models import load_environment

from evals.artifacts import COMMON, PROJECT, changed, dump, snapshot
from .cases import cases, checks
from .runner import NeedsInput, new_turn, play_turn, read_outputs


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


def evaluate(root: Path, name: str | None = None):
    """Recheck workspace evidence without modifying the saved trial."""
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
        process = {}
        if record["status"] in ("complete", "waiting") and len(turns) == len(case.prompts):
            tests["unchanged_since_run"] = turns[-1]["outputs"] == read_outputs(directory / "workspace", case)
            acceptance, process = checks(key, case, turns)
            tests.update(acceptance)
        counts = {role: sum(t["calls"][role] for t in turns) for role in ("coordinator", "workers")}
        score = {
            "case": key, "status": record["status"], "passed": all(tests.values()),
            "checks": tests, "process_checks": process,
            "model_calls": counts, "batches": sum(len(t["reports"]) for t in turns),
            **{token: sum(t["tokens"][token] for t in turns) for token in ("input_tokens", "output_tokens")},
            "seconds": record.get("seconds"),
        }
        yield score, turns


def grade(root: Path, name: str | None = None):
    scores = [score for score, _ in evaluate(root, name)]
    dump(root / (f"{name}/grade.json" if name else "grades.json"), scores)
    return scores
