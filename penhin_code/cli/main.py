#!/usr/bin/env python3

import argparse
import logging
import os
import sys
import time
from threading import Thread

from penhin_code.agent.runner import AgentRunner
from penhin_code.cli.agent_adapter import TerminalAgentAdapter, drive_runner
from penhin_code.cli.commands.router import CommandRouter, LocalCommandCompleter
from penhin_code.infrastructure.config import get_permission_mode, get_version
from penhin_code.agent.session import Session
from penhin_code.permissions import PERMISSION_CYCLE, normalize_permission_mode
from penhin_code.runtime import AuthenticationRequired, runtime_manager
from penhin_code.plugins.bootstrap import plugin_runtime_for_session
from penhin_code.tools.execution import runtime_permission_setup
from penhin_code.tools.registry import TOOLS, tool_names
from penhin_code.tools.builtin.workspace import workspace_info
from penhin_code.agent.session_store import sessions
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
        from penhin_code.auth.secrets import redact_text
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
    info = workspace_info(tool_names(TOOLS)) if info is None else info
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

    parser.add_argument("--version", action="version", version=f"%(prog)s {get_version()}")
    parser.add_argument("--once", "-o", nargs="+", metavar="TEXT", help="run one prompt and exit")
    parser.add_argument("--sessions", "-s", action="store_true", help="list saved sessions")
    parser.add_argument("--inspect-session", "-i", metavar="ID", help="show details for a session")
    parser.add_argument("--events", "-e", type=non_negative_int, default=8, metavar="N", help="number of inspect events to show")
    parser.add_argument("--resume", "-r", metavar="ID", help="resume a specific session")
    parser.add_argument("--model", metavar="MODEL", help="use a model for this session without changing saved configuration")
    parser.add_argument("--provider", choices=("anthropic", "openai", "openai-codex", "gemini", "deepseek"), help="use a Provider for this session without changing saved configuration")
    return parser.parse_args(args)


def main() -> None:
    args = parse_args()

    if args.model:
        os.environ["MODEL_ID"] = args.model
    if args.provider:
        os.environ["LLM_PROVIDER"] = args.provider

    if args.sessions:
        print_session_list()
        return

    if args.inspect_session:
        print_session_inspect(args.inspect_session, event_limit=args.events)
        return

    setup_logging()
    runtime_manager.initialize(required=bool(args.once))
    logger.info(workspace_summary_line())

    session_manager = _session_for_args(args)
    messages = session_manager.build_context()

    permission_mode = get_permission_mode()
    try:
        normalize_permission_mode(permission_mode)
        policy, approval = runtime_permission_setup(permission_mode)
    except ValueError:
        permission_mode = "default"
        policy, approval = runtime_permission_setup(permission_mode)
    logger.info(f"[permission] mode={permission_mode}")
    context = Session(
        messages=messages,
        policy=policy,
        approval=approval,
        session_path=session_manager.path,
        session_manager=session_manager,
    )
    plugins = plugin_runtime_for_session()
    adapter = TerminalAgentAdapter()
    runner = AgentRunner(context, runtime_manager.current() if runtime_manager.available() else None,
                         plugins=plugins, on_event=adapter.emit)
    router = CommandRouter(plugins=plugins)
    command_completer = LocalCommandCompleter(router, context)
    if args.once:
        try:
            prompt = " ".join(args.once)
            print_user_message(prompt)
            drive_runner(runner, prompt, adapter=adapter)
        finally:
            runner.close()
        return
    workspace = workspace_info()
    provider = runtime_manager.configured_provider()
    api_label = {"anthropic": "Anthropic API", "openai": "OpenAI API", "openai-codex": "OpenAI ChatGPT Plus/Pro", "gemini": "Gemini API", "deepseek": "DeepSeek API"}.get(provider, provider or "Configured API")
    pending = PromptQueue()

    def process_prompts() -> None:
        while (prompt := pending.next()) is not None:
            try:
                if prompt.startswith("/") and not prompt.startswith("/skill:"):
                    runner.control(lambda: router.dispatch(prompt, context))
                    runner.model = runtime_manager.current() if runtime_manager.available() else None
                    continue
                skill = router.skill_prompt(prompt, context)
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
            except (ValueError, RuntimeError) as error:
                print_error(str(error))

    def run_pending_prompts() -> None:
        try:
            process_prompts()
        finally:
            runner.close()

    terminal = None

    def submit_input(user_input: str) -> None:
        if user_input in {"q", "quit", "exit"}:
            if terminal is not None:
                terminal.app.exit()
            return
        print_user_message(user_input)
        pending.submit(user_input)

    def cycle_permission() -> None:
        current = get_permission_mode()
        next_mode = PERMISSION_CYCLE[(PERMISSION_CYCLE.index(current) + 1) % len(PERMISSION_CYCLE)] if current in PERMISSION_CYCLE else PERMISSION_CYCLE[0]
        pending.submit(f"/permission {next_mode}")

    terminal = ui.TerminalInterface(submit_input, completer=command_completer, cycle_permission=cycle_permission)
    ui.restore_queued_prompts = pending.restore_all
    ui.activate_terminal(terminal, context, pending)
    print_welcome(
        version=get_version(),
        api=api_label,
        model=runtime_manager.current().model if runtime_manager.available() else "not configured",
        workspace=str(workspace.get("cwd", ".")),
    )
    worker = Thread(target=run_pending_prompts, name="penhin-agent", daemon=True)
    worker.start()
    try:
        terminal.run()
    finally:
        pending.close()
        worker.join(timeout=1)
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


def print_session_list() -> None:
    stored_sessions = sorted(
        sessions.list(),
        key=lambda session: session.updated_at,
        reverse=True
    )
    if not stored_sessions:
        print("No sessions found.")
        return

    latest_path = sessions.latest()
    print("mark | id | updated | msgs | request")
    for session in stored_sessions:
        updated = time.strftime(
            "%Y-%m-%d %H:%M:%S",
            time.localtime(session.updated_at),
        )
        first_user = session.first_user or "-"
        mark = "*" if latest_path is not None and session.path == latest_path else " "
        print(f"{mark} | {session.id[:12]} | {updated} | {session.message_count} | {first_user}")


def print_session_inspect(session_ref: str, event_limit: int = 8) -> None:
    try:
        session = sessions.inspect(session_ref, event_limit=event_limit)
    except Exception as error:
        print(f"Session inspect failed: {error}")
        sys.exit(1)

    role_counts = ", ".join(
        f"{role}={count}"
        for role, count in sorted(session.role_counts.items())
    )
    print(f"id: {session.id}")
    print(f"path: {session.path}")
    print(f"messages: {session.message_count}")
    print(f"roles: {role_counts or '-'}")
    print(f"first_user: {session.first_user or '-'}")
    print(f"last_user: {session.last_user or '-'}")
    print(f"last_assistant: {session.last_assistant or '-'}")
    print(f"tool_results: {session.tool_result_count}")
    print(f"failed_tool_results: {session.failed_tool_result_count}")
    print(f"events: {len(session.recent_events)} of {session.event_count}")
    for event in session.recent_events:
        print(f"- {event}")


def _session_for_args(args: argparse.Namespace):
    if not args.resume:
        return sessions.new()
    try:
        return sessions.resume(args.resume)
    except (FileNotFoundError, ValueError) as error:
        raise SystemExit(f"Session resume failed: {error}") from error


if __name__ == "__main__":
    sys.exit(run_cli())
