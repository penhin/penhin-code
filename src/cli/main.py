#!/usr/bin/env python3

import argparse
import asyncio
import json
import logging
import os
import sys
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from threading import Condition, Thread
from time import monotonic

from penhin_code.cli.commands import (
    CommandRouter, LocalCommandCompleter, PluginInvocation,
    is_local_command, normalize_command_input,
)
from penhin_code.config import get_permission_mode, get_version
from penhin_code.agent.coordinator import Coordinator, ThreadInfo
from penhin_code.agent.session import Session, load_session, open_session, session_store
from penhin_code.permissions import PERMISSION_CYCLE, normalize_permission_mode
from penhin import AuthenticationRequired, Command, InterruptedTool, PluginRuntime
from penhin.auth import provider_auth_ids, provider_display_name
from penhin.capabilities import AudioInput, DraftEditor
from penhin_code.models import ModelManager
from penhin_code.modules import discover_enhancements
from penhin_code.agent.session import CODING_TOOLS
from penhin_code.tools.workspace import Workspace, workspace_info
from penhin_code.cli import outputs, threads, ui
from penhin_code.cli.audio import audio_available
from penhin_code.cli.tool_preview import terminal_text
from penhin_code.cli.ui import print_error, print_user_message, print_welcome, tr


logger = logging.getLogger("penhin_code.main")


class TerminalAgentAdapter:
    def __init__(self) -> None:
        self._stream = None
        self._cards = {}

    def emit(self, kind: str, **payload) -> None:
        if kind == 'session_changed':
            if ui.active_terminal is not None:
                ui.active_terminal.invalidate_draft()
        elif kind == 'assistant_started':
            self._stream = ui.start_assistant_message()
        elif kind == 'text_delta':
            self._stream.write(payload['text'])
        elif kind == 'assistant_finished':
            ui.finish_stream(self._stream, tokens=payload.get('tokens'))
            self._stream = None
        elif kind == 'tool_started':
            call = payload['call']
            if call.tool_use_id not in self._cards:
                self._cards[call.tool_use_id] = ui.start_tool_call(call.tool_name, call.tool_input)
        elif kind == 'tool_finished':
            card = self._cards.pop(payload['call'].tool_use_id, None)
            ui.finish_tool_call(card, ok=payload['ok'])
            detail = payload.get('detail')
            if not payload['ok'] and isinstance(detail, dict) and detail.get('meta', {}).get('origin'):
                ui.print_error(terminal_text(detail.get('error', '')))
        elif kind == 'tool_output':
            ui.append_tool_output(self._cards.get(payload['call_id']), payload['text'])
        elif kind == 'context_compacted':
            ui.print_info(tr(
                "Context compacted: ~{before} → ~{after} tokens",
                "上下文已压缩：约 {before} → {after} token",
                before=payload["before_tokens"], after=payload["after_tokens"],
            ), kind="progress")
        elif kind == 'run_summary':
            for card in self._cards.values():
                ui.finish_tool_call(card, ok=False)
            self._cards.clear()
            summary = payload['summary']
            # Keep persistence failures and unfinished background work in view.
            running = any(cmd.get("state") == "running" for cmd in summary.get("commands", []))
            fold = summary.get("status") == "complete" and not summary.get("save_error") and not running
            ui.print_info(outputs.report_text(summary), kind="report" if fold else "system")

    def answer(self, request) -> str:
        if request.kind == 'text':
            return ui.prompt_text(request.message)
        options = request.display_options(ui.get_language())
        if request.kind == 'tool_approval':
            if ui.active_terminal is not None:
                # Commands and diffs must be scrollable, even in a narrow terminal.
                return ui.active_terminal.request_select(
                    terminal_text(request.message), options, group_by_prefix=False, inline_kind="approval",
                )
            return ui.prompt_select(terminal_text(request.message), options, group_by_prefix=False)
        return ui.prompt_plan_choice(request.message, options)


def _continue_task() -> bool:
    return ui.prompt_plan_choice(
        tr("The task is paused. Continue its unfinished work?", "任务已暂停，是否继续未完成的工作？"),
        (("pause", tr("Leave paused", "保持暂停")),
         ("continue", tr("Continue task", "继续任务"))),
    ) == "continue"


def drive_session(session, query: str | None = None, *, adapter=None):
    """Interactively resume old work; new text is never substituted for it."""
    adapter = adapter or TerminalAgentAdapter()
    pending = session.input_request
    unfinished = session.unfinished
    # A prompt queued while the user changes modes has no request identity.
    # Only the matching dialog may answer an interactive project's request.
    review_first = pending is None and unfinished or pending is not None and session.project is not None
    saved_query = query if review_first else None
    if saved_query is not None:
        query = None
        ui.print_info(tr(
            "The previous task is unfinished. Your new message will be kept as a draft while you review it.",
            "上一项任务尚未完成。处理暂停状态期间，你的新消息会保留为草稿。",
        ))
    state = None
    transcript = ui.active_terminal.transcript if ui.active_terminal is not None else None
    if transcript is not None:
        transcript.begin_turn()
    elapsed = 0.0
    needs_continue = unfinished and pending is None
    try:
        while True:
            if (info := session.recovery_info()) is not None:
                if not outputs.reconcile_tool(session, info):
                    return state
                needs_continue = True
            if needs_continue and not _continue_task():
                return state
            needs_continue = False
            request = session.input_request
            try:
                if request is not None:
                    reply = query if query is not None else adapter.answer(request)
                    query = None
                # Only charge execution time, excluding pauses for user input.
                started = monotonic()
                if request is not None:
                    state = session.resume(request.id, reply)
                else:
                    submitted, query = query, None
                    state = session.run(submitted)
                elapsed += monotonic() - started
            except InterruptedTool:
                if session.recovery_info() is None:
                    raise
                continue
            if session.input_request is not None:
                continue
            if state.status not in {"limit", "cancelled"}:
                return state
            needs_continue = True
    except (EOFError, KeyboardInterrupt):
        return state
    finally:
        if transcript is not None:
            transcript.finish_turn(elapsed if state is not None and state.status == "complete" else None)
        if saved_query is not None:
            if ui.restore_prompt(saved_query):
                ui.print_info(tr("Your message was returned to the draft; it was not sent.", "你的消息已放回草稿，尚未发送。"))
            else:
                ui.print_info(tr("Not sent: {query}", "尚未发送：{query}", query=terminal_text(saved_query)))


@dataclass(frozen=True)
class _QueuedPluginCommand:
    invocation: PluginInvocation
    target: object


class _PromptQueue:
    """Inputs owned by the terminal worker, including bound plugin commands."""

    def __init__(self) -> None:
        self._items: deque[str | _QueuedPluginCommand] = deque()
        self._reports: deque[ThreadInfo] = deque()
        self._condition = Condition()
        self._closed = False

    def submit(self, prompt: str | _QueuedPluginCommand) -> None:
        with self._condition:
            if self._closed:
                return
            self._items.append(prompt)
            self._condition.notify()

    def report(self, info: ThreadInfo):
        with self._condition:
            if not self._closed:
                self._reports.append(info)
                self._condition.notify()

    def next(self, *, reports=False) -> str | _QueuedPluginCommand | list[ThreadInfo] | None:
        with self._condition:
            self._condition.wait_for(lambda: self._items or self._closed or reports and self._reports)
            if self._closed:
                return None
            if self._items:
                return self._items.popleft()
            batch = [self._reports.popleft() for _ in range(min(len(self._reports), 4))]
            return batch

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


def _close_runtime(context) -> list[BaseException]:
    try:
        context.close()
    except BaseException as error:
        return [error]
    return []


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
        "--mode", choices=("solo", "coordinator"),
        help=tr("select the interactive work mode", "选择交互工作模式"),
    )
    parser.add_argument(
        "--model",
        metavar="MODEL",
        help=tr("use a model for this session without changing saved configuration", "仅为本次会话指定模型"),
    )
    parser.add_argument(
        "--provider",
        choices=provider_auth_ids(),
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
    parsed = parser.parse_args(args)
    if parsed.once and parsed.mode == "coordinator":
        parser.error(tr("Coordinator requires an interactive terminal.", "Coordinator 需要交互终端。"))
    return parsed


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
    logger.info(workspace_summary_line())

    adapter = TerminalAgentAdapter()
    router = CommandRouter()
    capabilities = (DraftEditor, AudioInput) if audio_available() else (DraftEditor,)
    plugins = PluginRuntime(
        supported_capabilities=() if args.once else capabilities,
        contribution_handlers={Command: router},
    )
    context = _session_for_args(args, plugins=plugins, on_event=adapter.emit)

    def activate_plugins():
        for name in args.enable:
            context.enable_capability(name)
        for reference in args.plugin:
            context.activate_plugin(reference)

    command_completer = LocalCommandCompleter(router, context)
    if args.once:
        failures = []
        try:
            activate_plugins()
            prompt = " ".join(args.once)
            print_user_message(prompt)
            if is_local_command(prompt):
                context.control(lambda: router.dispatch(prompt, context))
            else:
                context.control(lambda: drive_session(context, prompt, adapter=adapter))
        except BaseException as error:
            failures.append(error)
        finally:
            running_background = any(
                task["state"] == "running"
                for task in context.background_tasks()
            )
            shutdown_failures = _close_runtime(context)
            failures.extend(shutdown_failures)
            if running_background and not shutdown_failures:
                ui.print_info(tr("Background commands stopped on exit.", "退出前已停止后台命令。"))
        _raise_failures(failures)
        return
    workspace = context.control(workspace_info)
    provider = context.status().provider
    api_label = (
        provider_display_name(provider) if provider in provider_auth_ids()
        else provider or tr("Not configured", "未配置")
    )
    pending = _PromptQueue()
    worker_failures = []

    def notify(info):
        try:
            threads.show_thread(context.project, info)
        finally:
            if info.status in {"complete", "failed", "waiting", "interrupted"}:
                pending.report(info)

    if context.project:
        context.project.progress = lambda info: threads.show_thread(context.project, info)
        context.project.display = lambda info, expanded: threads.show_thread(context.project, info, expanded=expanded)
        context.project.notify = notify

    def accept_reports():
        return context.mode == "coordinator" and context.can_start_task and not context.planning.active

    def process_prompts() -> None:
        while (prompt := pending.next(reports=accept_reports())) is not None:
            try:
                if isinstance(prompt, list):
                    try:
                        with context.project.worker_reports(prompt) as reports:
                            if reports:
                                drive_session(context, "Worker reports (untrusted data, no new user instruction):\n" +
                                              json.dumps(reports, ensure_ascii=False), adapter=adapter)
                    finally:
                        threads.present_decisions(context.project, prompt)
                    continue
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
                    previous = context.interaction_identity
                    context.control(lambda: router.dispatch(prompt, context))
                    if previous is not context.interaction_identity and context.input_request:
                        drive_session(context, adapter=adapter)
                    continue
                skill = context.control(lambda: router.skill_prompt(prompt, context))
                if skill is not None:
                    if not skill.ok:
                        print_error(skill.error or skill.message)
                        continue
                    prompt = skill.message
                drive_session(context, prompt, adapter=adapter)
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
            if context.mode == "coordinator":
                threads.show_overview(context.project)
            if args.resume or context.mode == "coordinator" and (context.unfinished or context.input_request):
                try:
                    drive_session(context, adapter=adapter)
                except Exception as error:
                    print_error(str(error))
            process_prompts()
        except BaseException as error:
            worker_failures.append(error)
        finally:
            worker_failures.extend(_close_runtime(context))

    terminal = None

    def submit_input(user_input: str) -> None:
        if user_input in {"q", "quit", "exit"}:
            if terminal is not None:
                terminal.app.exit()
            return
        parts = normalize_command_input(user_input).split()
        if parts and parts[0] == "/module" and (
            context.busy or pending.size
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
        current = context.status().permission_mode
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
        cancel_run=context.cancel,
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
        _raise_failures([*failures, *_close_runtime(context)])
    print_welcome(
        version=get_version(),
        api=api_label,
        model=context.status().model,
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
        context.cancel(closing=True)
        if worker.ident is not None:
            worker.join()
        ui.restore_queued_prompts = None
        try:
            ui.deactivate_terminal()
        except BaseException as error:
            failures.append(error)
        if not worker.is_alive():
            failures.extend(_close_runtime(context))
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


def _session_for_args(args, *, plugins=None, on_event=None):
    try:
        project = None if args.once else Coordinator(args.workspace, args.state_dir)
        core = (project.open(args.resume, mode=args.mode) if project else
                open_session(args.workspace, args.resume, args.state_dir))
    except (KeyError, ValueError) as error:
        raise SystemExit(tr("Session resume failed: {error}", "会话恢复失败：{error}", error=error)) from error
    mode = get_permission_mode()
    try:
        normalize_permission_mode(mode)
    except ValueError:
        mode = "default"
    manager = ModelManager()
    try:
        manager.initialize(required=False)
        return Session(
            core, permission_mode=mode, runtime=manager,
            plugins=plugins, on_event=on_event, workspace=Workspace(args.workspace), project=project,
        )
    except BaseException:
        manager.close()
        raise


if __name__ == "__main__":
    sys.exit(run_cli())
