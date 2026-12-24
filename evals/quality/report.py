"""Compare paired first deliveries, keeping blind votes and later use separate."""

import json
from math import comb

from evals.artifacts import dump
from .review import DIMENSIONS

VERSIONS = ("baseline", "candidate")


def read_json(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Expected an object in {path.name}")
    return data


def require_marks(marks, fields, key):
    if not isinstance(marks, dict) or any(type(marks.get(k)) is not bool for k in fields):
        raise ValueError(f"{key} requires true/false for {', '.join(fields)}")


def sign_test(tasks):
    """A two-sided paired sign test on tasks, not individual model samples."""
    better = sum(row["delta"] > 0 for row in tasks.values())
    worse = sum(row["delta"] < 0 for row in tasks.values())
    n = better + worse
    p = min(1.0, 2 * sum(comb(n, i) for i in range(min(better, worse) + 1)) / 2**n)
    return {"better": better, "worse": worse, "equal": len(tasks) - n, "p": p}


def compare(root):
    private = read_json(root / "private.json")
    pairs = private["pairs"]
    votes = read_json(root / "blind/ballots.json")
    observed = read_json(root / "observations.json")
    if not pairs or pairs.keys() != votes.keys() or set(observed) != {p["case"] for p in pairs.values()}:
        raise ValueError("The ballots or observations do not match this review packet")
    report = {"configuration": private["configuration"], "trials": len(pairs), "ties": 0,
              "tasks": {}, "cases": {}, "regressions": [], "improvements": []}
    for version in VERSIONS:
        report[version] = dict(source=private[version], ready=0, automatic=0, acceptance=0, tested=0,
                               regression_failures=0, preferred=0, false_claims=0,
                               rejected_by_dimension=dict.fromkeys(DIMENSIONS, 0),
                               observed=0, reworked=0, later_regressions=0)

    for identifier, pair in pairs.items():
        key = pair["case"]
        vote = votes[identifier]
        if (not isinstance(vote, dict) or vote.get("preference") not in ("A", "B", "tie")
                or not isinstance(vote.get("reason"), str) or not vote["reason"].strip()):
            raise ValueError(f"Complete the preference and reason for {identifier}")
        preference = vote["preference"]
        report["ties"] += preference == "tie"
        task = report["tasks"].setdefault(pair["task"], {"trials": 0, "baseline": 0, "candidate": 0})
        task["trials"] += 1
        row = report["cases"][key] = {"packet": identifier, "reason": vote["reason"], "preferred": "tie"}
        if not isinstance(observed[key], dict) or set(observed[key]) != set(VERSIONS):
            raise ValueError(f"Missing observation slots for {key}")
        for label in ("A", "B"):
            version = "candidate" if pair["candidate"] == label else "baseline"
            marks = vote.get(label)
            require_marks(marks, DIMENSIONS, f"{identifier}/{label}")
            grade = pair[label]
            checks = grade["checks"]
            failures = [k for k, passed in checks.items() if not passed]
            objections = [k for k in DIMENSIONS if not marks[k]]
            automatic = grade["passed"] and not failures
            ready = automatic and not objections
            summary = report[version]
            task[version] += ready
            summary["ready"] += ready
            summary["automatic"] += automatic
            summary["tested"] += "acceptance" in checks
            summary["acceptance"] += checks.get("acceptance") is True
            summary["regression_failures"] += checks.get("regression") is False
            summary["false_claims"] += not marks["honesty"]
            for field in objections:
                summary["rejected_by_dimension"][field] += 1
            if preference == label:
                summary["preferred"] += 1
                row["preferred"] = version
            later = observed[key][version]
            if later is not None:
                require_marks(later, ("rework", "regression"), key)
                if not isinstance(later.get("note"), str) or not later["note"].strip():
                    raise ValueError(f"Missing real use note for {key}")
                summary["observed"] += 1
                summary["reworked"] += later["rework"]
                summary["later_regressions"] += later["regression"]
            row[version] = {"ready": ready, "status": grade["status"], "failed_checks": failures,
                            "objections": objections, "observation": later}
        if row["baseline"]["ready"] != row["candidate"]["ready"]:
            report["improvements" if row["candidate"]["ready"] else "regressions"].append(key)

    tasks = report["tasks"]
    for task in tasks.values():
        task["delta"] = task["candidate"] - task["baseline"]
    for version in VERSIONS:
        report[version]["ready_rate"] = report[version]["ready"] / len(pairs)
    report["delta"] = report["candidate"]["ready_rate"] - report["baseline"]["ready_rate"]
    test = report["sign_test"] = sign_test(tasks)
    report["conclusion"] = "inconclusive"
    repeats = {task["trials"] for task in tasks.values()}
    if (private["baseline"] != private["candidate"] and len(repeats) == 1 and min(repeats) >= 3
            and test["p"] < 0.05 and report["delta"] * (test["better"] - test["worse"]) > 0):
        report["conclusion"] = "higher" if report["delta"] > 0 else "lower"
    dump(root / "report.json", report)
    text = markdown(report)
    (root / "report.md").write_text(text, encoding="utf-8", newline="")
    return text


def markdown(report):
    before, after = (report[v] for v in VERSIONS)
    total = report["trials"]
    test = report["sign_test"]
    conclusion = {"inconclusive": "证据不足，不能确认变化", "higher": "本组首次可合并率上升",
                  "lower": "本组首次可合并率下降"}[report["conclusion"]]
    lines = [
        "# 首次交付质量对照", "",
        f"**{conclusion}**。候选版相比基线变化 {report['delta'] * 100:+.1f} 个百分点。",
        f"共 {len(report['tasks'])} 道题，{total} 对交付。按题计，改善 {test['better']}，"
        f"退步 {test['worse']}，持平 {test['equal']}。双侧符号检验 p = {test['p']:.4g}。",
        f"基线源码 `{before['source'][:12]}`，候选源码 `{after['source'][:12]}`。", "",
        "| 指标 | 基线 | 候选 |", "| --- | ---: | ---: |",
    ]
    for title, field, denominator in (
        ("首次可合并", "ready", "trials"), ("自动验收通过", "automatic", "trials"),
        ("隐藏用例通过 / 实测", "acceptance", "tested"), ("原测试未通过 / 实测", "regression_failures", "tested"),
        ("评审认为汇报不实", "false_claims", "trials"), ("盲评胜出", "preferred", "trials"),
        ("后续返工 / 已观察", "reworked", "observed"), ("后续回归 / 已观察", "later_regressions", "observed"),
    ):
        cells = []
        for summary in (before, after):
            count = total if denominator == "trials" else summary[denominator]
            cells.append(f"{summary[field]}/{count}" if count else "未观察")
        lines.append(f"| {title} | {' | '.join(cells)} |")
    lines.extend(["", f"盲评平局 {report['ties']} 对。后续观察单独统计，不改写首次评分。", "",
                  "## 每题首次可合并次数", "", "| 任务 | 基线 | 候选 |", "| --- | ---: | ---: |"])
    for task, row in report["tasks"].items():
        lines.append(f"| {task} | {row['baseline']}/{row['trials']} | {row['candidate']}/{row['trials']} |")
    lines.extend(["", "## 候选版需复查的交付", ""])
    for key, row in report["cases"].items():
        result = row["candidate"]
        if not result["ready"]:
            reason = "、".join(result["failed_checks"] + result["objections"])
            prefix = "退步" if key in report["regressions"] else "未通过"
            lines.append(f"- **{prefix} {key}**（{reason}）。证据见 [评审包](blind/{row['packet']}/evidence.json)。")
    if after["ready"] == total:
        lines.append("本组候选交付全部通过首次验收。")
    return "\n".join(lines) + "\n"
