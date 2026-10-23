"""File inspection and approved edits using the embeddable Penhin core."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Annotated

from penhin import (
    Agent,
    Context,
    FileSessionStore,
    ModelClient,
    Permission,
    Session,
    ToolResult,
    tool,
)
from pydantic import Field

from penhin_code.result import Result
from penhin_code.tools.builtin.files import run_edit_batch, run_read
from penhin_code.tools.workspace import Workspace, using_workspace


def _result(result: Result) -> ToolResult:
    return ToolResult(
        value=json.loads(result.to_json()),
        error=None if result.ok else result.meta.get("code", "tool_failed"),
    )


class CodingHost:
    """Own business tools and workspace; delegate execution and recovery to Penhin."""

    def __init__(
        self,
        model: ModelClient,
        workspace: Path,
        *,
        state_dir: Path | None = None,
        observe=None,
    ):
        self.workspace = Workspace(workspace)
        self.store = FileSessionStore(
            state_dir or self.workspace.root / ".penhin" / "core-sessions"
        )

        @tool
        def read(
            path: str,
            offset: Annotated[int, Field(ge=1)] = 1,
            limit: Annotated[int, Field(ge=1, le=1000)] = 200,
        ) -> ToolResult:
            """Read workspace files or list a directory; file results contain a snapshot_id."""
            with using_workspace(self.workspace):
                return _result(run_read(path, offset=offset, limit=limit))

        @tool
        def edit(path: str, snapshot_id: str, old: str, new: str) -> ToolResult:
            """Replace one unique text occurrence using the snapshot_id returned by read."""
            with using_workspace(self.workspace):
                # Snapshots are process-local. Re-read after restart; run_edit_batch
                # verifies that its hash still matches the approved read evidence.
                current = run_read(path)
                if not current.ok:
                    return _result(current)
                return _result(
                    run_edit_batch(
                        [
                            {
                                "path": path,
                                "snapshot_id": snapshot_id,
                                "old": old,
                                "new": new,
                            }
                        ]
                    )
                )

        def permission(item, arguments, context):
            if item.name == "edit":
                return Permission("wait", {"tool": item.name, "arguments": arguments})
            return Permission()

        def project_context(context: Context) -> Context:
            instructions = self.workspace.root / "AGENTS.md"
            text = (
                instructions.read_text(encoding="utf-8")
                if instructions.is_file()
                else ""
            )
            return Context(
                context.system + ("\nProject instructions:\n" + text if text else ""),
                context.messages,
            )

        self.agent = Agent(
            model,
            tools=[read, edit],
            system=(
                "Help maintain the user's workspace. Read files before editing them. "
                "Use the returned snapshot_id for each edit; edits require host approval."
            ),
            permission=permission,
            transform_context=project_context,
            observe=observe,
        )

    def session(self, session_id: str | None = None) -> Session:
        if session_id is None:
            return Session(self.store, metadata={"workspace": str(self.workspace.root)})
        return load_session(self.store, session_id, self.workspace.root)


def load_session(store: FileSessionStore, session_id: str, workspace: Path) -> Session:
    session = Session.load(store, session_id)
    if session.state.metadata.get("workspace") != str(workspace.resolve()):
        raise ValueError("session belongs to another workspace")
    return session


def _snapshot(session: Session, result=None) -> dict:
    state = session.state
    return {
        "session": session.id,
        "revision": state.revision,
        "status": result.status
        if result
        else (
            "interrupted"
            if state.pending and state.pending.executing
            else "waiting"
            if state.waiting
            else "pending"
            if state.needs_response
            else "complete"
        ),
        "text": result.text if result else "",
        "waiting": state.waiting.model_dump(mode="json") if state.waiting else None,
        "executing": state.pending.executing if state.pending else None,
    }


def main(argv=None, *, connect=ModelClient.connect) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("query", nargs="?")
    parser.add_argument("--workspace", type=Path, default=Path.cwd())
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument("--session", help="load an existing core session")
    parser.add_argument("--provider", default="openai")
    parser.add_argument("--model", help="model ID chosen by the host")
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--status", action="store_true")
    actions.add_argument("--reply", metavar="REQUEST_ID")
    actions.add_argument(
        "--resolve", metavar="CALL_ID", help="record a manually reconciled result"
    )
    answers = parser.add_mutually_exclusive_group()
    answers.add_argument("--approve", action="store_true")
    answers.add_argument("--deny", action="store_true")
    parser.add_argument(
        "--result", help='reconciled ToolResult JSON, e.g. {"value":"verified"}'
    )
    args = parser.parse_args(argv)
    action = args.status or args.reply or args.resolve
    if action and (not args.session or args.query is not None):
        parser.error(
            "status, reply and resolve require --session and do not take a query"
        )
    if bool(args.reply) != bool(args.approve or args.deny):
        parser.error("--reply requires exactly one of --approve or --deny")
    if bool(args.resolve) != (args.result is not None):
        parser.error("--resolve and --result must be supplied together")
    if not action and args.query is None and args.session is None:
        parser.error("provide a query or --session to continue")
    workspace = args.workspace.resolve()
    state_dir = (args.state_dir or workspace / ".penhin" / "core-sessions").resolve()
    if args.status:
        session = load_session(FileSessionStore(state_dir), args.session, workspace)
        print(json.dumps(_snapshot(session), ensure_ascii=False))
        return 0
    if not args.model:
        parser.error("--model is required for execution")
    reconciled = ToolResult.model_validate_json(args.result) if args.resolve else None

    async def observe(event):
        if event.kind == "text_delta":
            print(event.data, end="", file=sys.stderr, flush=True)

    async def execute(host, session):
        if args.reply:
            return await host.agent.resume(session, args.reply, args.approve)
        if args.resolve:
            await host.agent.resolve_interrupted_async(session, args.resolve, reconciled)
            return None  # Recording a result never implicitly starts more work.
        return await host.agent.run(session, args.query)

    with connect(args.provider, args.model) as model:
        host = CodingHost(model, workspace, state_dir=state_dir, observe=observe)
        session = host.session(args.session)
        # Publish the ID even if a transport or persistence error interrupts run.
        print(f"Session: {session.id}", file=sys.stderr, flush=True)
        result = asyncio.run(execute(host, session))
        print(json.dumps(_snapshot(session, result), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
