"""Run development evaluations from the repository root.

Only run, start and resume use a real model. Grading and quality review
can execute submitted code. Use trusted, isolated trial directories.
"""

import argparse
import json
from pathlib import Path


def _actions(suites, name, help_text, actions):
    suite = suites.add_parser(name, help=help_text)
    commands = suite.add_subparsers(dest="action", required=True)
    result = {}
    for action in actions:
        parser = commands.add_parser(action)
        if action not in ("list", "host"):
            parser.add_argument("--root", type=Path, required=True, help="trial directory")
        result[action] = parser
    return result


def parser():
    from .coordinator.cases import cases

    root = argparse.ArgumentParser(prog="python -m evals", description=__doc__)
    suites = root.add_subparsers(dest="suite", required=True)
    tasks = _actions(suites, "coordinator", "six multi-session tasks", ("prepare", "run", "grade", "compare"))
    tasks["prepare"].add_argument("--seed", type=int, default=1)
    tasks["run"].add_argument("--timeout", type=int, default=240, help="seconds per case")
    selection = tasks["run"].add_mutually_exclusive_group(required=True)
    selection.add_argument("--case", choices=cases(1))
    selection.add_argument("--all", action="store_true", help="run all six real-model cases")
    tasks["grade"].add_argument("--case", choices=cases(1))
    tasks["compare"].add_argument("--case", choices=cases(1))
    tasks["compare"].add_argument("--baseline", type=Path, required=True, help="matching reference trial")

    delivery = _actions(suites, "delivery", "checked delivery across restarts", ("start", "resume", "grade"))
    for command in delivery.values():
        command.add_argument("--case", default="export", help="export, theatre or observatory")

    for name, description in (("fixed", "ten fixed tasks"), ("repository", "five coding tasks on a Git snapshot")):
        solo = _actions(suites, name, description, ("prepare", "run", "resume", "grade"))
        for command in (solo["run"], solo["resume"]):
            command.add_argument("--case", required=True)
            command.add_argument("--gates", action="store_true", help="wait for a reviewer-written gate-answer.json")
            if name == "fixed":
                command.add_argument("--mode", default="auto-review", choices=("default", "auto-review", "full-access"))
        if name == "fixed":
            solo["resume"].add_argument("--message", help="user follow-up to a completed turn")
        else:
            solo["prepare"].add_argument("--repeats", type=int, default=3)

    quality = _actions(suites, "quality", "paired first-submission quality evaluation",
                       ("list", "host", "prepare", "calibrate", "run", "resume", "grade", "review", "compare"))
    for command in (quality["host"], quality["run"], quality["resume"]):
        command.add_argument("--host-ref", help="load a trusted local Git revision instead of the installed host")
    quality["review"].add_argument("--baseline", type=Path, required=True)
    quality["review"].add_argument("--out", type=Path, required=True, help="new review directory")
    for command in (quality["run"], quality["resume"]):
        command.add_argument("--case", required=True, help="one prepared trial, e.g. skill-1 (uses model account)")
    quality["prepare"].add_argument("--case", action="append", help="task name, repeat to select several")
    quality["prepare"].add_argument("--repeats", type=int, default=3)
    bench = suites.add_parser("benchmark", help="offline latency measurements")
    bench.add_argument("name", choices=("report", "scroll"))
    return root


def _coordinator(args):
    from .coordinator import tasks

    if args.action == "compare":
        from .coordinator.compare import compare

        report = compare(args.baseline.resolve(), args.root, args.case)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    if args.action == "prepare":
        tasks.prepare(args.root, args.seed)
        print("Prepared", ", ".join(tasks.cases(args.seed)))
        return 0
    if args.action == "run":
        for name, _, _ in tasks.load_cases(args.root, args.case):
            record = tasks.run(args.root, name, timeout=args.timeout)
            print(name, record["status"], record.get("error", ""), flush=True)
    scores = tasks.grade(args.root, args.case)
    for item in scores:
        print(json.dumps(item, ensure_ascii=False))
    passed = sum(item["passed"] for item in scores)
    print(f"Passed {passed}/{len(scores)}")
    return int(passed != len(scores))


def _delivery(args):
    from .coordinator import delivery

    if args.case not in delivery.CASES:
        raise ValueError(f"Choose a case from {', '.join(delivery.CASES)}")
    if args.action != "grade":
        delivery.run(args.root, args.case, args.action)
    results = delivery.grade(args.root, args.case)
    print(json.dumps(results))
    return int(not all(results.values()) or (args.action != "start" and "delivery" not in results))


def _solo(args):
    from .solo import fixed, repository, runner

    if args.action == "prepare":
        if args.suite == "repository":
            repository.prepare(args.root, args.repeats)
        else:
            fixed.prepare(args.root)
        return 0
    if args.action == "grade":
        suite = repository if args.suite == "repository" else fixed
        return int(not suite.grade(args.root))
    result = runner.run(
        args.root, args.case, getattr(args, "mode", "auto-review"), resume=args.action == "resume",
        gates=args.gates, message=getattr(args, "message", None), use_trial_sources=args.suite == "repository",
    )
    return int(result["status"] == "exception")


def _quality(args):
    from .quality import trials
    from .quality.tasks import TASKS

    if args.action == "list":
        print(json.dumps({name: task.prompt for name, task in TASKS.items()}, ensure_ascii=False, indent=2))
        return 0
    if args.action == "compare":
        from .quality.report import compare

        print(compare(args.root))
        return 0
    if args.action == "review":
        from .quality.review import export

        export(args.baseline.resolve(), args.root, args.out.resolve())
        print("Review packet:", args.out / "blind")
        return 0
    if args.action == "calibrate":
        result = trials.calibrate(args.root)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return int(not result["regression_ok"] or "calibration_error" in result)
    if args.action in {"host", "run", "resume"}:
        with trials.selected_host(args.host_ref):
            if args.action == "host":
                print(json.dumps(trials.host_identity()))
                return 0
            result = trials.run(args.root, args.case, resume=args.action == "resume")
            return int(result["status"] != "complete")
    if args.action == "grade":
        from .artifacts import dump

        scores = trials.grade(args.root)
        dump(args.root / "grades.json", scores)
        for score in scores:
            print(score["case"], score["status"], [k for k, ok in score["checks"].items() if not ok])
        return int(not all(s["passed"] for s in scores))
    trials.prepare(args.root, args.repeats, args.case)
    return 0


def main(argv=None):
    cli = parser()
    args = cli.parse_args(argv)
    if args.suite == "benchmark":
        if args.name == "report":
            from .benchmarks.report import run
        else:
            from .benchmarks.scroll import run
        run()
        return 0

    if hasattr(args, "root"):
        args.root = args.root.resolve()
    try:
        if args.suite == "quality":
            return _quality(args)
        if args.suite == "coordinator":
            return _coordinator(args)
        if args.suite == "delivery":
            return _delivery(args)
        return _solo(args)
    except (ValueError, FileNotFoundError, FileExistsError) as error:
        cli.error(str(error))


if __name__ == "__main__":
    raise SystemExit(main())
