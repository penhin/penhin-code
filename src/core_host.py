"""JSON automation interface to the same Penhin coding host used by the terminal."""

from __future__ import annotations

import argparse
from contextlib import nullcontext
import json
import sys
from pathlib import Path

from penhin import FileSessionStore, ModelClient, Session, ToolResult
from penhin_code.tools.workspace import Workspace

from penhin_code.agent.session import Session as CodingSession
from penhin_code.agent.runner import AgentRunner
from penhin_code.agent.session import load_session
from penhin_code.runtime.enhancements import discover_enhancements


def _snapshot(session: Session, result=None) -> dict:
    view = session.inspect()
    return {
        "session": view.session_id,
        "revision": view.revision,
        "status": result.status if result else view.status,
        "text": result.text if result else "",
        "waiting": view.waiting.model_dump(mode="json") if view.waiting else None,
        "executing": view.interrupted_call_id,
    }


def main(argv=None, *, connect=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("query", nargs="?")
    parser.add_argument("--workspace", type=Path, default=Path.cwd())
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument("--session", help="load an existing core session")
    parser.add_argument("--provider", default="openai")
    parser.add_argument("--model", help="model ID chosen by the host")
    parser.add_argument(
        "--enable", action="append", default=[], metavar="CAPABILITY",
        help="enable an available capability for this session (repeatable)",
    )
    parser.add_argument("--list-capabilities", action="store_true")
    parser.add_argument(
        "--plugin", action="append", default=[], metavar="REFERENCE", help=argparse.SUPPRESS,
    )
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--status", action="store_true")
    actions.add_argument("--reply", metavar="REQUEST_ID")
    actions.add_argument(
        "--resolve", metavar="CALL_ID", help="record a manually reconciled result"
    )
    answers = parser.add_mutually_exclusive_group()
    answers.add_argument("--approve", action="store_true")
    answers.add_argument("--deny", action="store_true")
    answers.add_argument(
        "--answer", help="text reply to a host question or plugin wait"
    )
    parser.add_argument(
        "--result", help='reconciled ToolResult JSON, e.g. {"value":"verified"}'
    )
    args = parser.parse_args(argv)
    if args.list_capabilities:
        print(json.dumps({"capabilities": list(discover_enhancements())}, ensure_ascii=False))
        return 0
    action = args.status or args.reply or args.resolve
    if action and (not args.session or args.query is not None):
        parser.error(
            "status, reply and resolve require --session and do not take a query"
        )
    if bool(args.reply) != bool(args.approve or args.deny or args.answer is not None):
        parser.error("--reply requires --approve, --deny or --answer")
    if bool(args.resolve) != (args.result is not None):
        parser.error("--resolve and --result must be supplied together")
    if not action and args.query is None and args.session is None:
        parser.error("provide a query or --session to continue")
    workspace = args.workspace.resolve()
    state_dir = (args.state_dir or workspace / ".penhin" / "core-sessions").resolve()
    if args.status:
        session = load_session(FileSessionStore(state_dir), args.session, workspace)
        runner = AgentRunner(
            CodingSession(session), None, workspace=Workspace(workspace)
        )
        try:
            from dataclasses import asdict

            snapshot = _snapshot(session)
            snapshot["report"] = runner.report.summary()
            snapshot["recovery"] = runner.recovery_info()
            request = runner.input_request
            snapshot["request"] = asdict(request) if request else None
            if request:
                snapshot["status"] = "waiting"
            print(json.dumps(snapshot, ensure_ascii=False))
        finally:
            runner.close()
        return 0
    if not args.model and not args.resolve:
        parser.error("--model is required for execution")
    reconciled = ToolResult.model_validate_json(args.result) if args.resolve else None

    def observe(kind, **payload):
        if kind == "text_delta":
            print(payload["text"], end="", file=sys.stderr, flush=True)
        elif kind == "tool_output":
            from penhin_code.cli.tool_preview import terminal_text
            print(terminal_text(payload["text"]), end="", file=sys.stderr, flush=True)

    if connect is None and not args.resolve:
        from penhin_code.auth import auth_service
        from penhin_code.runtime.models import (
            load_environment,
            configured_provider_options,
        )

        load_environment(workspace)
        connect = lambda provider, model: ModelClient.connect(
            provider,
            model,
            auth=auth_service(),
            provider_options=configured_provider_options(provider),
        )
    connection = (
        nullcontext(None) if args.resolve else connect(args.provider, args.model)
    )
    with connection as model:
        store = FileSessionStore(state_dir)
        core = (
            load_session(store, args.session, workspace)
            if args.session
            else Session(store, metadata={"workspace": str(workspace)})
        )
        context = CodingSession(core)
        runner = AgentRunner(
            context, model, workspace=Workspace(workspace), on_event=observe
        )
        print(f"Session: {core.id}", file=sys.stderr, flush=True)
        try:
            for name in args.enable:
                runner.enable_capability(name)
            for reference in args.plugin:
                runner.activate_plugin(reference)
            if args.reply:
                wait = context.core.inspect().waiting
                request = runner.input_request
                if args.answer is not None:
                    if (
                        request is None
                        or request.id != args.reply
                        or request.kind == "tool_approval"
                    ):
                        raise ValueError("reply does not match a pending host question")
                    result = runner.resume(request.id, args.answer)
                else:
                    if (
                        wait is None
                        or wait.id != args.reply
                        or request is None
                        or wait.kind != "permission"
                    ):
                        raise ValueError(
                            "reply does not match a pending permission request"
                        )
                    result = runner.resume(request.id, "1" if args.approve else "4")
            elif args.resolve:
                runner.resolve(args.resolve, reconciled)
                result = None
            else:
                result = runner.run(args.query)
            # This invocation owns its commands. Stop them before constructing
            # the response so JSON never advertises a task that dies on exit.
            runner.workspace.close()
            snapshot = _snapshot(context.core, result)
            snapshot["report"] = runner.report.summary()
            snapshot["recovery"] = runner.recovery_info()
            snapshot["context"] = runner.context_usage
            request = runner.input_request
            from dataclasses import asdict

            snapshot["request"] = asdict(request) if request else None
            print(json.dumps(snapshot, ensure_ascii=False))
        finally:
            runner.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
