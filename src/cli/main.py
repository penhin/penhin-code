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
    is_local_command,
)
from penhin_code.config import get_permission_mode, get_version
from penhin_code.coordinator.scheduler import Coordinator, ThreadInfo, thread_name
from penhin_code.agent.session import (
    WORKER_REPORT_PREFIX, Session, Steering, load_session, open_session, session_store,
)
from penhin_code.permissions import PERMISSION_CYCLE, normalize_permission_mode
from penhin import AuthenticationRequired, Command, InterruptedTool, PluginRuntime
from penhin.auth import provider_auth_ids, provider_display_name
from penhin.capabilities import AudioInput, DraftEditor
from penhin_code.models import ModelManager
from penhin_code.modules import discover_enhancements
from penhin_code.tools.workspace import Workspace
from penhin_code.cli import outputs, threads, ui
from penhin_code.cli.audio import audio_available
from penhin_code.cli.tool_preview import terminal_text
from penhin_code.cli.ui import print_error, print_user_message, print_welcome, tr


class TerminalAgentAdapter:
    def __init__(self) -> None:
        self._stream = None
        self._cards = {}

    def emit(self, kind: str, **payload) -> None:
        if kind == 'session_changed':
            if ui.active_terminal is not None:
                ui.active_terminal.invalidate_draft()
        elif kind == "memory_suggested":
            ui.print_info(tr("Memory suggestion pending. Review with /memory.", "有待确认的项目记忆建议，输入 /memory 查看。"))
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
            call = payload['call']
            card = self._cards.pop(call.tool_use_id, None)
            detail = payload.get('detail')
            if card is None and payload.get("error") == "invalid_arguments":
                # Validation precedes tool_started. Never render unchecked arguments.
                card = ui.start_tool_call(call.tool_name, tr(
                    "Invalid arguments. Tool did not run.", "参数无效，工具未执行。",
                ))
            ui.finish_tool_call(card, ok=payload['ok'], detail=detail)
            if card is None and not payload['ok'] and isinstance(detail, dict) and detail.get('meta', {}).get('origin'):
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
            if ui.active_terminal is not None:
                ui.active_terminal.transcript.record_summary(summary)
            fold = summary.get("status") == "complete" and not summary.get("save_error")
            ui.print_info(outputs.report_text(summary), kind="report" if fold else "system")

    def answer(self, request) -> str:
        if request.kind == 'text':
            if ui.active_terminal is not None and request.message:
                ui.print_info(request.message, kind="question")
                return ui.prompt_text("")
            return ui.prompt_text(request.message)
        options = request.display_options(ui.get_language())
        if request.kind in {"tool_approval", "question"} and ui.active_terminal is not None:
            # Commands and diffs must be scrollable, even in a narrow terminal.
            return ui.active_terminal.request_select(
                terminal_text(request.message), options, group_by_prefix=False,
                inline_kind="approval" if request.kind == "tool_approval" else "question",
            )
        if request.kind == 'tool_approval':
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
        self._steering: Steering | None = None
        self._reports: deque[ThreadInfo] = deque()
        self._condition = Condition()
        self._closed = False

    def start_task(self) -> Steering:
        with self._condition:
            self._steering = Steering()
            return self._steering

    def finish_task(self, completed: bool) -> list[str]:
        with self._condition:
            assert self._steering is not None
            remaining = self._steering.take()
            self._steering = None
            if completed:
                # A message can arrive while the final reply is being displayed.
                self._items.extendleft(reversed(remaining))
                return []
            return remaining + self.restore_all()

    def submit(self, prompt: str | _QueuedPluginCommand, *, follow_up=False) -> str | None:
        with self._condition:
            if self._closed:
                return
            if (self._steering is not None and not follow_up
                    and isinstance(prompt, str) and not prompt.startswith("/")):
                self._steering.submit(prompt)
                return "steer"
            self._items.append(prompt)
            self._condition.notify()
            return "queued" if self._steering is not None else None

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

    def restore_all(self) -> list[str]:
        with self._condition:
            prompts = self._steering.take() if self._steering is not None else []
            prompts.extend(
                item.invocation.text if isinstance(item, _QueuedPluginCommand) else item
                for item in self._items
            )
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


class RedactingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        from penhin import redact_text
        return redact_text(super().format(record))


def setup_logging() -> None:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(RedactingFormatter())
    handler.addFilter(lambda _: ui.active_terminal is None)
    app_logger = logging.getLogger("penhin_code")
    app_logger.setLevel(logging.INFO)
    app_logger.handlers.clear()
    app_logger.addHandler(handler)


def non_negative_int(value: str) -> int:
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("must be non-negative")
    return number


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    args = sys.argv[1:] if argv is None else argv
    if args == ["help"]:
        args = ["--help"]

    parser = argparse.ArgumentParser(
        description=tr("Penhin Code command line interface.", "Penhin Code 命令行界面。"),
        epilog=tr(
            "Use /help in a conversation to see commands.",
            "进入会话后，用 /help 查看命令。",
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
            if is_local_command(prompt):
                context.control(lambda: router.dispatch(prompt, context))
            else:
                print_user_message(prompt)
                context.control(lambda: drive_session(context, prompt, adapter=adapter))
        except BaseException as error:
            failures.append(error)
        finally:
            failures.extend(_close_runtime(context))
        _raise_failures(failures)
        return
    pending = _PromptQueue()
    worker_failures = []

    def notify(info):
        try:
            threads.show_thread(context.project, info)
        finally:
            if info.reports:
                pending.report(info)

    if context.project:
        context.project.progress = lambda info: threads.show_thread(context.project, info)
        context.project.display = lambda info, expanded: threads.show_thread(context.project, info, expanded=expanded)
        context.project.notify = notify

    def accept_reports():
        return context.mode == "coordinator" and context.can_start_task and not context.planning.active

    def run_foreground(prompt=None):
        result = None
        try:
            with context.steering(pending.start_task()):
                result = drive_session(context, prompt, adapter=adapter)
        finally:
            unsent = pending.finish_task(result is not None and result.status == "complete")
            if unsent:
                ui.restore_prompt("\n\n".join(unsent))

    def process_prompts() -> None:
        while (prompt := pending.next(reports=accept_reports())) is not None:
            try:
                if isinstance(prompt, list):
                    try:
                        with context.project.worker_reports(prompt) as reports:
                            if reports:
                                drive_session(context, WORKER_REPORT_PREFIX +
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
                        run_foreground()
                    continue
                skill = context.control(lambda: router.skill_prompt(prompt, context))
                if skill is not None:
                    if not skill.ok:
                        print_error(skill.error or skill.message)
                        continue
                    prompt = skill.message
                run_foreground(prompt)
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
                    run_foreground()
                except Exception as error:
                    print_error(str(error))
            process_prompts()
        except BaseException as error:
            worker_failures.append(error)
        finally:
            worker_failures.extend(_close_runtime(context))

    terminal = None

    def submit_input(user_input: str, *, follow_up=False) -> None:
        if user_input in {"q", "quit", "exit"}:
            if terminal is not None:
                terminal.app.exit()
            return
        name = user_input.split(maxsplit=1)[0] if user_input.strip() else ""
        if router.requires_idle(name) and (context.busy or pending.size):
            print_error(tr(
                "An operation is running. Wait for it to finish before using {name}.",
                "请等当前操作结束后再使用 {name}。", name=name,
            ))
            return
        try:
            invocation = router.capture_plugin(user_input)
            if invocation is None and ":" in name and is_local_command(name):
                raise ValueError(tr("Unknown command: {name}", "未知命令：{name}", name=name))
            queued = (
                _QueuedPluginCommand(invocation, terminal.capture_draft(context))
                if invocation is not None else user_input
            )
        except (ValueError, RuntimeError) as error:
            print_error(str(error))
            return
        delivery = pending.submit(queued, follow_up=follow_up)
        print_user_message(user_input, delivery=delivery)

    def cycle_mode() -> None:
        pending.submit("/mode solo" if context.mode == "coordinator" else "/mode coordinator")

    def cancel_run():
        if context.steering_active and (unsent := pending.restore_all()):
            ui.restore_prompt("\n\n".join(unsent))
        context.cancel()

    def cycle_permission() -> None:
        current = context.status().permission_mode
        next_mode = (
            PERMISSION_CYCLE[
                (PERMISSION_CYCLE.index(current) + 1) % len(PERMISSION_CYCLE)
            ]
            if current in PERMISSION_CYCLE
            else PERMISSION_CYCLE[0]
        )
        pending.submit(f"/settings permission {next_mode}")

    terminal = ui.TerminalInterface(
        submit_input, completer=command_completer, cycle_mode=cycle_mode,
        follow_up=lambda text: submit_input(text, follow_up=True),
        cycle_permission=cycle_permission, cancel_run=cancel_run,
        thread_details=lambda identifier: threads.thread_details(context.project, context.project.thread(identifier)),
    )
    ui.restore_queued_prompts = pending.restore_all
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
    status = context.status()
    print_welcome(
        version=get_version(),
        api=provider_display_name(status.provider) if status.provider in provider_auth_ids() else status.provider,
        model=status.model,
        workspace=str(workspace_path),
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
    root = str(workspace.resolve())
    found = False
    for identifier in store.list():
        state = store.load(identifier)
        if state.metadata.get("workspace") != root:
            continue
        name = thread_name(state, fallback=tr("Untitled", "未命名会话"))
        print(f"{identifier}  {terminal_text(name, multiline=False)}")
        found = True
    if not found:
        print(tr("No conversations in this workspace.", "当前工作区暂无会话。"))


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
