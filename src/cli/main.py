#!/usr/bin/env python3

import argparse
import asyncio
import logging
import os
import sys
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from threading import Condition, Thread

from penhin_code.agent.runner import AgentRunner
from penhin_code.cli.agent_adapter import TerminalAgentAdapter, drive_runner
from penhin_code.cli.commands.router import (
    CommandRouter, LocalCommandCompleter, PluginInvocation,
    is_local_command, normalize_command_input,
)
from penhin_code.infrastructure.config import get_permission_mode, get_version
from penhin_code.agent.session import Session, load_session, open_session, session_store
from penhin_code.permissions import PERMISSION_CYCLE, normalize_permission_mode
from penhin import AuthenticationRequired, Command, PluginRuntime
from penhin.capabilities import AudioInput, DraftEditor
from penhin_code.runtime.models import runtime_manager
from penhin_code.runtime.enhancements import discover_enhancements
from penhin_code.agent.runner import CODING_TOOLS
from penhin_code.tools.workspace import Workspace, workspace_info
from penhin_code.cli import ui
from penhin_code.cli.i18n import tr
from penhin_code.cli.audio import audio_available
from penhin_code.cli.ui import print_error, print_user_message, print_welcome


logger = logging.getLogger("penhin_code.main")


@dataclass(frozen=True)
class _QueuedPluginCommand:
    invocation: PluginInvocation
    target: object


class _PromptQueue:
    """Inputs owned by the terminal worker, including bound plugin commands."""

    def __init__(self) -> None:
        self._items: deque[str | _QueuedPluginCommand] = deque()
        self._condition = Condition()
        self._closed = False

    def submit(self, prompt: str | _QueuedPluginCommand) -> None:
        with self._condition:
            if self._closed:
                return
            self._items.append(prompt)
            self._condition.notify()

    def next(self) -> str | _QueuedPluginCommand | None:
        with self._condition:
            self._condition.wait_for(lambda: self._items or self._closed)
            return self._items.popleft() if self._items and not self._closed else None

    def restore_all(self) -> list[str | _QueuedPluginCommand]:
        with self._condition:
            prompts = list(self._items)
            self._items.clear()
            return prompts

    def close(self) -> None:
        with self._condition:
            self._closed = True
            self._condition.notify_all()

    @property
    def size(self) -> int:
        with self._condition:
            return len(self._items)


def _close_runtime(runner) -> list[BaseException]:
    failures = []
    for close in (runner.close, runtime_manager.close):
        try:
            close()
        except BaseException as error:
            failures.append(error)
    return failures


def _raise_failures(failures) -> None:
    if len(failures) == 1:
        raise failures[0]
    if failures:
        raise BaseExceptionGroup("Terminal execution or shutdown failed", failures)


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
        from penhin import redact_text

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
        description=tr("Penhin Code command line interface.", "Penhin Code 命令行界面。"),
        epilog=tr(
            "Optional enhancements: run 'penhin module' or enter 'module' in chat. Language: /language en|zh.",
            "增强模块：运行 penhin module，或在会话中输入 module。界面语言：/language en|zh。",
        ),
    )

    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {get_version()}"
    )
    parser.add_argument(
        "--once", "-o", nargs="+", metavar="TEXT", help=tr("run one prompt and exit", "执行一条输入后退出")
    )
    parser.add_argument(
        "--sessions", "-s", action="store_true", help=tr("list saved sessions", "列出已保存的会话")
    )
    parser.add_argument(
        "--inspect-session", "-i", metavar="ID", help=tr("show details for a session", "查看会话详情")
    )
    parser.add_argument(
        "--events",
        "-e",
        type=non_negative_int,
        default=8,
        metavar="N",
        help=tr("number of inspect events to show", "会话检查显示的事件数量"),
    )
    parser.add_argument(
        "--resume", "-r", metavar="ID", help=tr("resume a specific session", "恢复指定会话")
    )
    parser.add_argument(
        "--model",
        metavar="MODEL",
        help=tr("use a model for this session without changing saved configuration", "仅为本次会话指定模型"),
    )
    parser.add_argument(
        "--provider",
        choices=("anthropic", "openai", "openai-codex", "gemini", "deepseek"),
        help=tr("use a Provider for this session without changing saved configuration", "仅为本次会话指定服务商"),
    )
    parser.add_argument(
        "--workspace", type=Path, default=Path.cwd(), help=tr("coding workspace", "工作区目录")
    )
    parser.add_argument("--state-dir", type=Path, help=tr("core session store directory", "会话存储目录"))
    parser.add_argument(
        "--enable",
        action="append",
        default=[],
        metavar="CAPABILITY",
        help=tr("enable an available capability for this session (repeatable)", "在本次会话启用增强能力，可重复指定"),
    )
    parser.add_argument(
        "--list-capabilities",
        action="store_true",
        help=tr("list available capabilities without starting a session", "列出可用增强能力，不启动会话"),
    )
    parser.add_argument(
        "--plugin",
        action="append",
        default=[],
        metavar="REFERENCE",
        help=argparse.SUPPRESS,
    )
    return parser.parse_args(args)


def main(argv=None) -> int | None:
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] in {"module", "modules"}:
        from penhin_code.cli.modules import main as module_setup

        return module_setup(argv[1:])
    args = parse_args(argv)
    if args.list_capabilities:
        ui.print_json({"capabilities": list(discover_enhancements())})
        return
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
    runtime_manager.initialize(required=False)
    logger.info(workspace_summary_line())

    context = _session_for_args(args)
    adapter = TerminalAgentAdapter()
    router = CommandRouter()
    capabilities = (DraftEditor, AudioInput) if audio_available() else (DraftEditor,)
    plugins = PluginRuntime(
        supported_capabilities=() if args.once else capabilities,
        contribution_handlers={Command: router},
    )
    runner = AgentRunner(
        context,
        runtime_manager.current() if runtime_manager.available() else None,
        on_event=adapter.emit,
        workspace=Workspace(workspace_path),
        plugins=plugins,
    )

    def activate_plugins():
        for name in args.enable:
            runner.enable_capability(name)
        for reference in args.plugin:
            runner.activate_plugin(reference)

    command_completer = LocalCommandCompleter(router, context)
    if args.once:
        failures = []
        try:
            activate_plugins()
            prompt = " ".join(args.once)
            print_user_message(prompt)
            if is_local_command(prompt):
                runner.control(lambda: router.dispatch(prompt, context))
            else:
                runner.control(lambda: drive_runner(runner, prompt, adapter=adapter))
        except BaseException as error:
            failures.append(error)
        finally:
            failures.extend(_close_runtime(runner))
        _raise_failures(failures)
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
    pending = _PromptQueue()
    worker_failures = []

    def process_prompts() -> None:
        while (prompt := pending.next()) is not None:
            try:
                if isinstance(prompt, _QueuedPluginCommand):
                    router.invoke_plugin(
                        prompt.invocation, context,
                        bind_capabilities=lambda scope: {
                            DraftEditor: terminal.bind_draft(prompt.target, scope),
                            **({AudioInput: terminal.bind_audio(prompt.target, scope)}
                               if AudioInput in capabilities else {}),
                        },
                    )
                    continue
                if is_local_command(prompt):
                    runner.control(lambda: router.dispatch(prompt, context))
                    if prompt.split(maxsplit=1)[0] in {"/tree", "/fork"}:
                        terminal.invalidate_draft()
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
            except asyncio.CancelledError:
                ui.print_info(tr("Operation cancelled.", "操作已取消。"))
            except AuthenticationRequired as error:
                print_error(str(error))
            except OSError as error:
                print_error(tr("Session persistence failed: {error}", "会话保存失败：{error}", error=error))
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
        except BaseException as error:
            worker_failures.append(error)
        finally:
            worker_failures.extend(_close_runtime(runner))

    terminal = None

    def submit_input(user_input: str) -> None:
        if user_input in {"q", "quit", "exit"}:
            if terminal is not None:
                terminal.app.exit()
            return
        parts = normalize_command_input(user_input).split()
        if parts and parts[0] == "/module" and (
            runner.busy or pending.size
        ):
            print_error(tr(
                "An operation is running; cancel and wait for cleanup before managing modules.",
                "操作仍在运行；请取消并等待清理完成后再管理模块。",
            ))
            return
        try:
            invocation = router.capture_plugin(user_input)
            if (
                invocation is None and parts and ":" in parts[0]
                and parts[0].startswith("/") and not parts[0].startswith("/skill:")
            ):
                raise ValueError(tr("Unknown command: {name}", "未知命令：{name}", name=parts[0]))
            queued = (
                _QueuedPluginCommand(invocation, terminal.capture_draft(context))
                if invocation is not None else user_input
            )
        except (ValueError, RuntimeError) as error:
            print_error(str(error))
            return
        print_user_message(user_input)
        pending.submit(queued)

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
    ui.restore_queued_prompts = lambda: [
        item.invocation.text if isinstance(item, _QueuedPluginCommand) else item
        for item in pending.restore_all()
    ]
    ui.activate_terminal(terminal, context)
    try:
        activate_plugins()
    except BaseException as error:
        failures = [error]
        try:
            terminal.close()
        except BaseException as close_error:
            failures.append(close_error)
        ui.restore_queued_prompts = None
        try:
            ui.deactivate_terminal()
        except BaseException as close_error:
            failures.append(close_error)
        _raise_failures([*failures, *_close_runtime(runner)])
    print_welcome(
        version=get_version(),
        api=api_label,
        model=runtime_manager.current().model
        if runtime_manager.available()
        else tr("not configured", "未配置"),
        workspace=str(workspace.get("cwd", ".")),
    )
    worker = Thread(target=run_pending_prompts, name="penhin-agent", daemon=True)
    failures = []
    try:
        terminal.run(on_start=worker.start)
    except BaseException as error:
        failures.append(error)
    finally:
        try:
            terminal.close()
        except BaseException as error:
            failures.append(error)
        pending.close()
        runner.cancel(closing=True)
        if worker.ident is not None:
            worker.join()
        ui.restore_queued_prompts = None
        try:
            ui.deactivate_terminal()
        except BaseException as error:
            failures.append(error)
        if not worker.is_alive():
            failures.extend(_close_runtime(runner))
    _raise_failures([*failures, *worker_failures])


def run_cli() -> int:
    """Run the CLI without surfacing normal terminal-exit signals as errors."""
    try:
        return main() or 0
    except (EOFError, KeyboardInterrupt):
        return 0


def print_session_list(workspace=None, state_dir=None) -> None:
    workspace = workspace or Path.cwd()
    store = session_store(workspace, state_dir)
    ids = store.list()
    if not ids:
        print(tr("No core sessions found. Legacy JSONL files are not imported.", "没有找到会话。旧版 JSONL 文件不会自动导入。"))
        return
    print(tr("id | revision | name | request", "ID | 检查点 | 名称 | 请求"))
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
        raise SystemExit(tr("Session inspect failed: {error}", "会话检查失败：{error}", error=error)) from error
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
        raise SystemExit(tr("Session resume failed: {error}", "会话恢复失败：{error}", error=error)) from error
    mode = get_permission_mode()
    try:
        normalize_permission_mode(mode)
    except ValueError:
        mode = "default"
    return Session(core, permission_mode=mode)


if __name__ == "__main__":
    sys.exit(run_cli())
