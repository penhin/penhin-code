#!/usr/bin/env python3

import argparse
import logging
import os
import sys
from pathlib import Path
from threading import Thread

from penhin_code.agent.runner import AgentRunner
from penhin_code.cli.agent_adapter import TerminalAgentAdapter, drive_runner
from penhin_code.cli.commands.router import CommandRouter, LocalCommandCompleter
from penhin_code.infrastructure.config import get_permission_mode, get_version
from penhin_code.agent.session import Session
from penhin_code.permissions import PERMISSION_CYCLE, normalize_permission_mode
from penhin.auth.models import AuthenticationRequired
from penhin_code.runtime.manager import runtime_manager
from penhin_code.tools.coding import CODING_TOOLS
from penhin_code.tools.builtin.workspace import workspace_info
from penhin_code.agent.session_store import open_session, session_store, load_session
from penhin_code.tools.workspace import Workspace
from penhin_code.cli import ui
from penhin_code.cli.prompt_queue import PromptQueue
from penhin_code.cli.ui import print_error, print_user_message, print_welcome


logger = logging.getLogger("penhin_code.main")


class TerminalLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        from penhin_code.cli import ui

        return ui.active_terminal is None


class ColorFormatter(logging.Formatter):
    COLORS = {
        logging.DEBUG: "\033[36m",
        logging.INFO: "\033[32m",
        logging.WARNING: "\033[33m",
        logging.ERROR: "\033[31m",
        logging.CRITICAL: "\033[35m",
    }
    RESET = "\033[0m"

    def format(self, record: logging.LogRecord) -> str:
        from penhin.auth.secrets import redact_text

        color = self.COLORS.get(record.levelno, "")
        message = redact_text(super().format(record))
        return f"{color}{message}{self.RESET}"


def setup_logging() -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(ColorFormatter("%(message)s"))
    handler.addFilter(TerminalLogFilter())

    app_logger = logging.getLogger("penhin_code")
    app_logger.setLevel(logging.INFO)
    app_logger.handlers.clear()
    app_logger.addHandler(handler)


def non_negative_int(value: str) -> int:
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("must be non-negative")
    return number


def workspace_summary_line(info: dict[str, object] | None = None) -> str:
    info = workspace_info([item.name for item in CODING_TOOLS]) if info is None else info
    dirty = info.get("dirty_files_count")
    if dirty is None:
        dirty = "unknown"
    agents = str(bool(info.get("has_agents_md"))).lower()
    return (
        f"[workspace] branch={info.get('git_branch', '-')} "
        f"dirty={dirty} "
        f"test={info.get('test_command_hint', '-')} "
        f"agents={agents}"
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    args = sys.argv[1:] if argv is None else argv
    if args == ["help"]:
        args = ["--help"]

    parser = argparse.ArgumentParser(
        description="Penhin Code command line interface.",
    )

    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {get_version()}"
    )
    parser.add_argument(
        "--once", "-o", nargs="+", metavar="TEXT", help="run one prompt and exit"
    )
    parser.add_argument(
        "--sessions", "-s", action="store_true", help="list saved sessions"
    )
    parser.add_argument(
        "--inspect-session", "-i", metavar="ID", help="show details for a session"
    )
    parser.add_argument(
        "--events",
        "-e",
        type=non_negative_int,
        default=8,
        metavar="N",
        help="number of inspect events to show",
    )
    parser.add_argument(
        "--resume", "-r", metavar="ID", help="resume a specific session"
    )
    parser.add_argument(
        "--model",
        metavar="MODEL",
        help="use a model for this session without changing saved configuration",
    )
    parser.add_argument(
        "--provider",
        choices=("anthropic", "openai", "openai-codex", "gemini", "deepseek"),
        help="use a Provider for this session without changing saved configuration",
    )
    parser.add_argument(
        "--workspace", type=Path, default=Path.cwd(), help="coding workspace"
    )
    parser.add_argument("--state-dir", type=Path, help="core session store directory")
    parser.add_argument(
        "--plugin",
        action="append",
        default=[],
        metavar="REFERENCE",
        help="explicitly activate a native Penhin plugin",
    )
    return parser.parse_args(args)


def main(argv=None) -> None:
    args = parse_args(argv)
    workspace_path = args.workspace.resolve()
    os.chdir(workspace_path)

    if args.model:
        os.environ["MODEL_ID"] = args.model
    if args.provider:
        os.environ["LLM_PROVIDER"] = args.provider

    if args.sessions:
        print_session_list(workspace_path, args.state_dir)
        return

    if args.inspect_session:
        print_session_inspect(
            args.inspect_session,
            event_limit=args.events,
            workspace=workspace_path,
            state_dir=args.state_dir,
        )
        return

    setup_logging()
    runtime_manager.initialize(required=bool(args.once))
    logger.info(workspace_summary_line())

    context = _session_for_args(args)
    adapter = TerminalAgentAdapter()
    runner = AgentRunner(
        context,
        runtime_manager.current() if runtime_manager.available() else None,
        on_event=adapter.emit,
        workspace=Workspace(workspace_path),
    )
    try:
        for reference in args.plugin:
            runner.activate_plugin(reference)
    except BaseException:
        try:
            runner.close()
        finally:
            runtime_manager.close()
        raise
    router = CommandRouter()
    command_completer = LocalCommandCompleter(router, context)
    if args.once:
        try:
            prompt = " ".join(args.once)
            print_user_message(prompt)
            runner.control(lambda: drive_runner(runner, prompt, adapter=adapter))
        finally:
            try:
                runner.close()
            finally:
                runtime_manager.close()
        return
    workspace = runner.control(workspace_info)
    provider = runtime_manager.configured_provider()
    api_label = {
        "anthropic": "Anthropic API",
        "openai": "OpenAI API",
        "openai-codex": "OpenAI ChatGPT Plus/Pro",
        "gemini": "Gemini API",
        "deepseek": "DeepSeek API",
    }.get(provider, provider or "Configured API")
    pending = PromptQueue()

    def process_prompts() -> None:
        while (prompt := pending.next()) is not None:
            try:
                if prompt.startswith("/") and not prompt.startswith("/skill:"):
                    runner.control(lambda: router.dispatch(prompt, context))
                    runner.model = (
                        runtime_manager.current()
                        if runtime_manager.available()
                        else None
                    )
                    continue
                skill = runner.control(lambda: router.skill_prompt(prompt, context))
                if skill is not None:
                    if not skill.ok:
                        print_error(skill.error or skill.message)
                        continue
                    prompt = skill.message
                drive_runner(runner, prompt, adapter=adapter)
            except AuthenticationRequired as error:
                print_error(str(error))
            except OSError as error:
                print_error(f"Session persistence failed: {error}")
            except Exception as error:
                print_error(str(error))

    def run_pending_prompts() -> None:
        try:
            if args.resume:
                try:
                    drive_runner(runner, adapter=adapter)
                except Exception as error:
                    print_error(str(error))
            process_prompts()
        finally:
            try:
                runner.close()
            finally:
                runtime_manager.close()

    terminal = None

    def submit_input(user_input: str) -> None:
        if user_input.strip() == "/cancel":
            runner.cancel()
            return
        if user_input in {"q", "quit", "exit"}:
            if terminal is not None:
                terminal.app.exit()
            return
        print_user_message(user_input)
        pending.submit(user_input)

    def cycle_permission() -> None:
        current = get_permission_mode()
        next_mode = (
            PERMISSION_CYCLE[
                (PERMISSION_CYCLE.index(current) + 1) % len(PERMISSION_CYCLE)
            ]
            if current in PERMISSION_CYCLE
            else PERMISSION_CYCLE[0]
        )
        pending.submit(f"/permission {next_mode}")

    terminal = ui.TerminalInterface(
        submit_input, completer=command_completer, cycle_permission=cycle_permission,
        cancel_run=runner.cancel,
    )
    ui.restore_queued_prompts = pending.restore_all
    ui.activate_terminal(terminal, context, pending)
    print_welcome(
        version=get_version(),
        api=api_label,
        model=runtime_manager.current().model
        if runtime_manager.available()
        else "not configured",
        workspace=str(workspace.get("cwd", ".")),
    )
    worker = Thread(target=run_pending_prompts, name="penhin-agent", daemon=True)
    worker.start()
    try:
        terminal.run()
    finally:
        pending.close()
        runner.cancel(closing=True)
        worker.join()
        ui.restore_queued_prompts = None
        ui.deactivate_terminal()
        if not worker.is_alive():
            runner.close()


def run_cli() -> int:
    """Run the CLI without surfacing normal terminal-exit signals as errors."""
    try:
        main()
    except (EOFError, KeyboardInterrupt):
        return 0
    return 0


def print_session_list(workspace=None, state_dir=None) -> None:
    workspace = workspace or Path.cwd()
    store = session_store(workspace, state_dir)
    ids = store.list()
    if not ids:
        print("No core sessions found. Legacy JSONL files are not imported.")
        return
    print("id | revision | name | request")
    for identifier in ids:
        state = store.load(identifier)
        if state.metadata.get("workspace") != str(workspace.resolve()):
            continue
        first = next(
            (
                message["content"]
                for message in state.messages
                if message["role"] == "user" and isinstance(message["content"], str)
            ),
            "-",
        )
        print(
            f"{identifier} | {state.revision} | {state.metadata.get('name', '-')} | {first[:100]}"
        )


def print_session_inspect(
    session_ref, event_limit=8, *, workspace=None, state_dir=None
):
    workspace = workspace or Path.cwd()
    try:
        core = load_session(session_store(workspace, state_dir), session_ref, workspace)
    except (KeyError, ValueError) as error:
        raise SystemExit(f"Session inspect failed: {error}") from error
    view = core.inspect()
    ui.print_json(
        {
            "session": view.session_id,
            "revision": view.revision,
            "status": view.status,
            "waiting": view.waiting.model_dump(mode="json") if view.waiting else None,
            "interrupted": view.interrupted_call_id,
            "messages": core.state.messages[-event_limit:] if event_limit else [],
        }
    )


def _session_for_args(args):
    try:
        core = open_session(args.workspace, args.resume, args.state_dir)
    except (KeyError, ValueError) as error:
        raise SystemExit(f"Session resume failed: {error}") from error
    mode = get_permission_mode()
    try:
        normalize_permission_mode(mode)
    except ValueError:
        mode = "default"
    return Session(core, permission_mode=mode)


if __name__ == "__main__":
    sys.exit(run_cli())
