"""Compare like-for-like Coordinator trials using their original workspace evidence."""

from __future__ import annotations

from collections import Counter
import json
from pathlib import Path

from .tasks import evaluate


def _summary(root, name):
    totals = Counter()
    models = set()
    rows = {}
    for score, turns in evaluate(root, name):
        key = score["case"]
        if not turns or score["status"] in {"running", "missing", "invalid"}:
            raise ValueError(f"Cannot compare {key}: {score['status']} trial")
        for turn in turns:
            models.add((turn.get("provider"), turn.get("model"), turn.get("thinking_level")))
        counts = {
            "passed": int(score["passed"]),
            "model_calls": sum(score["model_calls"].values()),
            "input_tokens": score["input_tokens"],
            "output_tokens": score["output_tokens"],
            "reads": sum(len(turn["reads"]) for turn in turns),
            "recalls": sum(len(turn["recalls"]) for turn in turns),
            "approvals": sum(len(turn["approvals"]) for turn in turns),
            "failures": sum(len(turn["failures"]) for turn in turns),
        }
        totals.update(counts)
        rows[key] = {
            **counts, "status": score["status"],
            "failed_checks": [k for k, ok in score["checks"].items() if not ok],
            "failed_process_checks": [k for k, ok in score["process_checks"].items() if not ok],
        }
    if len(models) != 1:
        raise ValueError("A comparison requires one model configuration throughout the trial")
    model = models.pop()
    if not all(model[:2]):
        raise ValueError("Missing model identity")
    return model, {"totals": dict(totals), "cases": rows}


def compare(baseline: Path, candidate: Path, name: str | None = None):
    """Return counts and failed checks only, never prompts or conversation identifiers."""
    first, second = (json.loads((path / "cases.json").read_text(encoding="utf-8"))
                     for path in (baseline, candidate))
    if first != second:
        raise ValueError("Trial manifests differ. Prepare both runs with the same inputs and seed.")
    model, before = _summary(baseline, name)
    other, after = _summary(candidate, name)
    if model != other:
        raise ValueError("The provider, model or thinking level differs")
    return {
        "seed": first["seed"], "provider": model[0], "model": model[1], "thinking_level": model[2],
        "baseline": before, "candidate": after,
        "delta": {key: value - before["totals"][key] for key, value in after["totals"].items()},
    }
