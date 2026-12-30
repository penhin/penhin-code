#!/usr/bin/env python3

import argparse
import asyncio
import logging
import os
import sys
from collections import OrderedDict
from dataclasses import dataclass
from itertools import count
from pathlib import Path
from threading import Condition, Thread
from time import monotonic

from penhin_code.cli.commands import (
    CommandRouter, LocalCommandCompleter, PluginInvocation,
    is_local_command,
)
from penhin_code.application import open_interactive
from penhin_code.config import get_version
from penhin_code.interaction import Reply
from penhin_code.coordinator.scheduler import Coordinator
from penhin_code.agent.history import Conversation, workspace_conversations
from penhin_code.agent.session import (
    Session, Steering, load_session, open_session, session_store,
)
from penhin_code.permissions import PERMISSION_CYCLE, configured_permission_mode
from penhin import AuthenticationRequired, InterruptedTool, SessionConflict
from penhin.auth import provider_auth_ids, provider_display_name
from penhin.capabilities import AudioInput, DraftEditor
from penhin_code.models import ModelManager, ProjectConnectionError
from penhin_code.modules import discover_enhancements
from penhin_code.enhancements import SessionPlugins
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

    def answer(self, request) -> Reply:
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
            return ui.prompt_numbered_choice(terminal_text(request.message), options)
        return ui.prompt_plan_choice(request.message, options)


def _continue_task() -> bool:
    return ui.prompt_plan_choice(
        tr("The task is paused. Continue its unfinished work?", "任务已暂停，是否继续未完成的工作？"),
        (("pause", tr("Leave paused", "保持暂停")),
         ("continue", tr("Continue task", "继续任务"))),
    ) == "continue"


def drive_session(session, query: str | None = None, *, adapter=None, retract=None):
    """Review old work first. Only --once can supply a reply as its input."""
    adapter = adapter or TerminalAgentAdapter()
    action = session.next_action()
    # A prompt queued while the user changes modes has no request identity.
    # Only the matching dialog may answer an interactive project's request.
    implicit_reply = action.request is not None and session.project is None
    review_first = not action.can_start_task and not implicit_reply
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
    needs_continue = action.can_continue
    try:
        while True:
            if action.status == "running":
                raise SessionConflict("this Session is already running")
            if action.interrupted_call_id is not None:
                info = session.recovery_info()
                if info is None or info["call_id"] != action.interrupted_call_id:
                    raise SessionConflict("reload the Session before continuing")
                if not outputs.reconcile_tool(session, info):
                    return state
                action = session.next_action()
                needs_continue = True
                continue
            if needs_continue:
                try:
                    if not _continue_task():
                        return state
                except ui.PromptBack:
                    # A fast cancellation may already have shown the pause
                    # menu by the time the terminal receives the second Esc.
                    if retract and state is not None and state.status == "cancelled":
                        retract(from_pause=True)
                    return state
            needs_continue = False
            request = action.request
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
                action = session.next_action()
                if action.interrupted_call_id is None:
                    raise
                continue
            action = session.next_action()
            if action.request is not None:
                continue
            if state.status not in {"limit", "cancelled"}:
                return state
            if state.status == "cancelled" and retract and retract():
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


class _ReportReady:
    """Wake the prompt loop. Report ownership stays with the Coordinator."""


class _PromptQueue:
    """Inputs owned by the terminal worker, including bound plugin commands."""

    def __init__(self) -> None:
        # Delivery priority changes when a task ends. Submission IDs do not.
        self._identifiers = count(1)
        self._items: OrderedDict[int, str | _QueuedPluginCommand] = OrderedDict()
        self._steering: Steering | None = None
        self._notified = False
        self._condition = Condition()
        self._closed = False
        self._escapes: list[float] | None = None

    def start_task(self) -> Steering:
        with self._condition:
            self._steering = Steering(identifiers=self._identifiers)
            self._escapes = None if self._items else []
            return self._steering

    def finish_task(self, completed: bool) -> list[ui.PendingPrompt]:
        with self._condition:
            assert self._steering is not None
            if completed:
                # A message can arrive while the final reply is being displayed.
                self._items = OrderedDict(self._steering.drain()) | self._items
            remaining = [] if completed else self.restore_all()
            self._steering = None
            self._escapes = None
            return remaining

    def submit(self, prompt: str | _QueuedPluginCommand, *, follow_up=False, urgent=False) -> str | None:
        with self._condition:
            if self._closed:
                return
            # Never withdraw a foreground query once another input has joined it.
            self._escapes = None
            if (self._steering is not None and not follow_up
                    and isinstance(prompt, str) and Steering.accepts(prompt)):
                self._steering.submit(prompt, urgent=urgent)
                return "urgent" if urgent else "steer"
            self._items[next(self._identifiers)] = prompt
            self._condition.notify()
            return "queued" if self._steering is not None else None

    def wake(self):
        with self._condition:
            if not self._closed:
                self._notified = True
                self._condition.notify()

    def next(self, *, reports=False) -> str | _QueuedPluginCommand | _ReportReady | None:
        with self._condition:
            self._condition.wait_for(lambda: self._items or self._closed or reports or self._notified)
            if self._closed:
                return None
            if self._items:
                return self._items.popitem(last=False)[1]
            self._notified = False
            return _ReportReady()

    @staticmethod
    def _follow_up(item: str | _QueuedPluginCommand) -> ui.PendingPrompt:
        text = item.invocation.text if isinstance(item, _QueuedPluginCommand) else item
        return ui.PendingPrompt(text, follow_up=True)

    def snapshot(self) -> list[tuple[int, ui.PendingPrompt]]:
        with self._condition:
            rows = [(key, self._follow_up(item)) for key, item in self._items.items()]
            if self._steering:
                rows.extend((key, ui.PendingPrompt(text)) for key, text in self._steering.snapshot().items())
            return sorted(rows)

    def remove(self, identifier: int) -> ui.PendingPrompt | None:
        with self._condition:
            if (item := self._items.pop(identifier, None)) is not None:
                return self._follow_up(item)
            if self._steering and (text := self._steering.remove(identifier)) is not None:
                return ui.PendingPrompt(text)
            return None

    def take_latest(self) -> ui.PendingPrompt | None:
        with self._condition:
            rows = self.snapshot()
            return self.remove(rows[-1][0]) if rows else None

    def interrupt(self) -> list[ui.PendingPrompt]:
        with self._condition:
            if self._escapes is not None and len(self._escapes) < 2:
                self._escapes.append(monotonic())
            return self.restore_all()

    def requested_retraction(self, *, from_pause=False) -> bool:
        with self._condition:
            if not self._escapes:
                return False
            if len(self._escapes) == 1 and not from_pause:
                return False
            second = self._escapes[1] if len(self._escapes) == 2 else monotonic()
            return second - self._escapes[0] <= 0.6

    def restore_all(self) -> list[ui.PendingPrompt]:
        with self._condition:
            prompts = [ui.PendingPrompt(text) for text in self._steering.take()] if self._steering else []
            prompts.extend(self._follow_up(item) for item in self._items.values())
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
    args.workspace = args.workspace.resolve()
    os.chdir(args.workspace)

    if args.model:
        os.environ["MODEL_ID"] = args.model
        ModelManager.mark_setting_source("MODEL_ID", "Command line")
    if args.provider:
        os.environ["LLM_PROVIDER"] = args.provider
        ModelManager.mark_setting_source("LLM_PROVIDER", "Command line")

    if args.sessions:
        print_session_list(args.workspace, args.state_dir)
        return

    if args.inspect_session:
        print_session_inspect(
            args.inspect_session,
            event_limit=args.events,
            workspace=args.workspace,
            state_dir=args.state_dir,
        )
        return

    setup_logging()

    adapter = TerminalAgentAdapter()
    router = CommandRouter()
    capabilities = (DraftEditor, AudioInput) if audio_available() else (DraftEditor,)
    plugins = SessionPlugins(
        supported_capabilities=() if args.once else capabilities,
        commands=router,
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
                pending.wake()

    if context.project:
        context.project.progress = lambda info: threads.show_thread(context.project, info)
        context.project.display = lambda info, expanded: threads.show_thread(context.project, info, expanded=expanded)
        context.project.notify = notify

    def run_foreground(prompt=None, *, allow_retraction=True):
        def retract(*, from_pause=False):
            if not pending.requested_retraction(from_pause=from_pause):
                return False
            if not context.retract_unanswered(prompt):
                return False
            if ui.restore_prompt(prompt):
                ui.print_info(tr("Message withdrawn and returned to the draft.", "已撤回消息并放回草稿。"))
            else:
                ui.print_info(tr("Withdrawn: {query}", "已撤回：{query}", query=terminal_text(prompt)))
            return True

        completed = False
        try:
            with context.steering(pending.start_task()):
                result = drive_session(
                    context, prompt, adapter=adapter, retract=retract if allow_retraction and prompt else None,
                )
                if result is not None:
                    completed = Steering.disposition(result.status, context.next_action()) == "follow_up"
        finally:
            unsent = pending.finish_task(completed)
            if unsent:
                ui.restore_prompt(unsent)
        if prompt and completed and not pending.size and ui.active_terminal is not None:
            ui.active_terminal.suggest(context)

    def process_prompts() -> None:
        project = context.project
        while (prompt := pending.next(reports=project and project.can_report(context))) is not None:
            try:
                if isinstance(prompt, _ReportReady):
                    project.process_reports(
                        context, drive=lambda query: drive_session(context, query, adapter=adapter),
                        present=lambda updates: threads.present_decisions(project, updates),
                    )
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
                run_foreground(prompt, allow_retraction=skill is None)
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
            if ui.active_terminal is not None:
                ui.active_terminal.start_editor(context, opening=not args.resume)
            if context.mode == "coordinator":
                threads.show_overview(context.project)
            if args.resume or context.mode == "coordinator" and not context.can_start_task:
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

    def submit_input(user_input: str, *, follow_up=False, urgent=False) -> None:
        if user_input in {"q", "quit", "exit"}:
            if terminal is not None:
                terminal.app.exit()
            return
        name = user_input.split(maxsplit=1)[0] if user_input.strip() else ""
        execution = router.execution(name)
        if execution == "immediate" and not (name == "/status" and follow_up):
            # Only opt-in UI commands run here. They must not take the run lock.
            router.dispatch(user_input, context)
            return
        if execution == "idle" and (context.busy or pending.size):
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
        delivery = pending.submit(queued, follow_up=follow_up, urgent=urgent)
        print_user_message(user_input, delivery=delivery)

    def cycle_mode() -> None:
        pending.submit("/mode solo" if context.mode == "coordinator" else "/mode coordinator")

    def cancel_run():
        if context.steering_active and (unsent := pending.interrupt()):
            ui.restore_prompt(unsent)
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
        submit_input, completer=command_completer, cycle_mode=cycle_mode, prompt_queue=pending,
        follow_up=lambda text: submit_input(text, follow_up=True),
        urgent=lambda text: submit_input(text, urgent=True),
        cycle_permission=cycle_permission, cancel_run=cancel_run,
        thread_details=lambda identifier: threads.thread_details(context.project, context.project.thread(identifier)),
    )
    ui.activate_terminal(terminal, context)
    try:
        activate_plugins()
    except BaseException as error:
        failures = [error]
        try:
            terminal.close()
        except BaseException as close_error:
            failures.append(close_error)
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
        workspace=str(args.workspace),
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
    found = False
    for item in workspace_conversations(store, workspace):
        name = item.title or tr("Untitled", "未命名会话")
        print(f"{item.id}  {terminal_text(name, multiline=False)}")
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
    ui.print_json(Conversation(core).diagnostics(event_limit))


def _show_project_settings(keys: tuple[str, ...]) -> None:
    notice = tr(
        "Connecting with settings from the project .env ({keys})",
        "即将使用项目 .env 中的连接设置（{keys}）",
        keys=", ".join(keys),
    )
    if ui.active_terminal is None:
        print(notice, file=sys.stderr, flush=True)
    else:
        ui.print_info(notice)


def _session_for_args(args, *, plugins=None, on_event=None):
    project = None
    manager = ModelManager(on_project_settings=_show_project_settings)
    try:
        try:
            if not args.once:
                project = Coordinator(args.workspace, args.state_dir)
                return open_interactive(
                    project, manager, reference=args.resume, mode=args.mode,
                    permission_mode=configured_permission_mode(), plugins=plugins, on_event=on_event,
                    initialize=True, on_connection_error=lambda error: print(error, file=sys.stderr, flush=True),
                )
            core = open_session(args.workspace, args.resume, args.state_dir)
        except (KeyError, ValueError) as error:
            raise SystemExit(tr("Session resume failed: {error}", "会话恢复失败：{error}", error=error)) from error
        mode = configured_permission_mode()
        try:
            manager.initialize(required=False)
        except ProjectConnectionError as error:
            if not is_local_command(" ".join(args.once)):
                raise SystemExit(str(error)) from None
            print(error, file=sys.stderr, flush=True)
        return Session(
            core, permission_mode=mode, runtime=manager,
            plugins=plugins, on_event=on_event, workspace=Workspace(args.workspace),
        )
    except BaseException:
        if project:
            project.close()
        manager.close()
        raise


if __name__ == "__main__":
    sys.exit(run_cli())
