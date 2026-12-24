"""Run development evaluations from the repository root.

Only run, start and resume use a real model. Fixed and repository grading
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

    args.root = args.root.resolve()
    try:
        if args.suite == "coordinator":
            return _coordinator(args)
        if args.suite == "delivery":
            return _delivery(args)
        return _solo(args)
    except (ValueError, FileNotFoundError, FileExistsError) as error:
        cli.error(str(error))


if __name__ == "__main__":
    raise SystemExit(main())
