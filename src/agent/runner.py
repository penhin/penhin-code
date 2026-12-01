"""Terminal-facing coding workflow; Penhin owns the model/tool loop and recovery."""

from __future__ import annotations

import asyncio
import hashlib
from dataclasses import asdict, dataclass
from pathlib import Path
from threading import Event, RLock
from uuid import uuid4

from penhin import (
    Agent,
    AuthenticationRequired,
    AutoCompaction,
    CancellationToken,
    Context,
    PluginRuntime,
    ResourceBudget,
    RunResult,
    Tool,
    ToolResult,
    load_plugin,
    redact_text,
)
from penhin_code.agent.context import create_compactor, prepare_context
from penhin_code.agent.report import CodingReport
from penhin_code.agent.session import InputRequest, Session, ask_user
from penhin_code.runtime.enhancements import EnhancementManager
from penhin_code.tools.files import edit, read
from penhin_code.tools.shell import bash
from penhin_code.tools.outputs import bound_text
from penhin_code.tools.workspace import Workspace, using_workspace


CODING_TOOLS = (read, edit, bash, ask_user)


@dataclass(frozen=True)
class ToolCall:
    tool_name: str
    tool_input: dict
    tool_use_id: str


class AgentRunner:
    def __init__(
        self,
        session: Session,
        model,
        *,
        plugins=None,
        on_event=None,
        workspace: Workspace | None = None,
    ):
        self.workspace = workspace or Workspace(Path.cwd().resolve())
        self.session, self.model = session, model
        self.plugins = plugins if plugins is not None else PluginRuntime()
        self.enhancements = EnhancementManager(self.plugins)
        self.on_event = on_event or (lambda *_args, **_kwargs: None)
        self._loop = asyncio.Runner()
        self._lock = RLock()
        self._closed = False
        self._closing = Event()
        self._busy = Event()
        self._control_depth = 0
        self._streamed = False
        self.cancellation = CancellationToken()
        report_id = session.core.state.metadata.get("coding_report", "latest")
        self._report_id = (session.core.id, report_id)
        self.report = CodingReport(self.workspace.root, *self._report_id)
        self.context_usage = {}
        self._reduced_results = {}
        self.workspace.on_output = lambda **data: self._notify("tool_output", **data)
        self.workspace.on_command = lambda data: self.report.record("commands", data)
        self.agent = Agent(
            model,
            tools=CODING_TOOLS,
            plugins=self.plugins,
            permission=self._permission,
            transform_context=self._context,
            observe=self._observe,
            reduce_tool_result=self._reduce_result,
            auto_compaction=AutoCompaction(self._compactor()),
        )
        session.runner = self

    @property
    def tools(self) -> tuple[Tool, ...]:
        return (*self.agent.tools, *self.plugins.catalog().values())

    def _permission(self, item, arguments, _context):
        return self.session.approval.permission(
            item, arguments,
            mode=self.session.permission_mode,
            planning_active=self.session.planning.active,
            runtime=self.model,
            workspace=self.workspace,
        )

    def _context(self, context: Context) -> Context:
        prepared, self.context_usage = prepare_context(
            self.session, self.model, self.tools, context, self._reduce_result,
        )
        return prepared

    def _reduce_result(self, result, _context):
        content = result.model_dump_json()
        key = hashlib.sha256(content.encode("utf-8")).hexdigest()
        if key not in self._reduced_results:
            saved = self.workspace.outputs.save(content)
            self.report.record("outputs", saved)
            preview = bound_text(
                redact_text(content), max_bytes=4_000, max_lines=80
            ).text
            self._reduced_results[key] = ToolResult(
                value={
                    "summary": preview,
                    **saved,
                    "truncated": True,
                    "read_hint": "Use read(path=output, offset=1); follow next_offset for more.",
                },
                error=redact_text(result.error)[:500] if result.error else None,
            )
        return self._reduced_results[key]

    def _call(self, call_id, name) -> ToolCall:
        for message in reversed(self.session.messages):
            if message["role"] == "assistant" and isinstance(message["content"], list):
                for block in message["content"]:
                    if block.get("type") == "tool_use" and block.get("id") == call_id:
                        return ToolCall(
                            name or block.get("name", ""),
                            block.get("input", {}),
                            call_id,
                        )
        return ToolCall(name, {}, call_id)

    async def _observe(self, event):
        if event.kind == "compact_end" and event.data["changed"]:
            stats = {
                "before_tokens": event.data["before_tokens"],
                "after_tokens": event.data["after_tokens"],
            }
            self.report.record("compactions", stats)
            self._notify("context_compacted", **stats)
        if event.kind == "model_end":
            self.report.record("usage", asdict(event.data))
            self._notify(
                "model_usage", usage=asdict(event.data), context=self.context_usage
            )
        if event.kind == "tool_end" and event.data["result"].error:
            self.report.record(
                "failures",
                {
                    "call_id": event.call_id,
                    "tool": event.data["name"],
                    "error": event.data["result"].error,
                },
            )
        if event.kind == "text_delta" and not self.session.planning.active:
            if not self._streamed:
                self._notify("assistant_started")
                self._streamed = True
            self._notify("text_delta", text=event.data)
        elif (
            event.kind in {"model_end", "model_error", "run_end", "run_error"}
            and self._streamed
        ):
            usage = event.data if event.kind == "model_end" else None
            tokens = (usage.input_tokens + usage.output_tokens) if usage else None
            self._notify("assistant_finished", tokens=tokens)
            self._streamed = False
        elif event.kind in {"tool_start", "tool_end"}:
            call = self._call(event.call_id, event.data["name"])
            if event.kind == "tool_start":
                self._notify("tool_started", call=call)
            else:
                self._notify(
                    "tool_finished", call=call, ok=event.data["result"].error is None
                )

    @property
    def input_request(self) -> InputRequest | None:
        return self.session.input_request

    def _drive(self, operation, *, new_query=False):
        report_id = (
            self.session.core.id,
            self.session.core.state.metadata.get("coding_report", "latest"),
        )
        if self._report_id != report_id:
            self._report_id = report_id
            self.report = CodingReport(self.workspace.root, *report_id)
        if new_query and self.session.can_start_task:
            report_id = uuid4().hex
            report = CodingReport(self.workspace.root, self.session.core.id, report_id)
            report.start()
            self.session.update_metadata(coding_report=report_id)
            self.report = report
            self._report_id = (self.session.core.id, report_id)
        try:
            result = self._loop.run(operation())
        except BaseException:
            self.report.finish(self.session.core.inspect().status)
            raise
        summary = self.report.finish(result.status)
        if summary and result.status in {"complete", "cancelled", "limit"}:
            self._notify("run_summary", summary=summary)
        return result

    def _notify(self, kind, **payload):
        try:
            self.on_event(kind, **payload)
        except Exception:
            pass  # Display/observer failures cannot change a completed operation.

    def run(self, query: str | None = None) -> RunResult:
        return self.control(
            lambda: self._drive(lambda: self._run(query), new_query=query is not None)
        )

    async def _run(self, query=None):
        if self.input_request:
            return RunResult("waiting", waiting=self.session.core.inspect().waiting)
        self._prepare()
        return await self.session.run(self.agent, query, cancellation=self.cancellation)

    def _prepare(self):
        if self._closing.is_set():
            raise RuntimeError("Agent runner is closing")
        if self.model is None:
            raise AuthenticationRequired(
                "No authenticated model is available. Use /login first."
            )
        self.agent.model = self.model
        self.cancellation = CancellationToken()
        self.session.clear_stale_snips()
        self.agent.budget = ResourceBudget(
            context_tokens=self.model.context_window,
            reserve_output_tokens=self.model.max_tokens,
            tool_result_bytes=64 * 1024,
        )

    def resume(self, request_id: str, reply: str) -> RunResult:
        return self.control(
            lambda: self._drive(lambda: self._resume(request_id, reply))
        )

    async def _resume(self, request_id, reply):
        request = self.input_request
        if request is None or request.id != request_id:
            raise ValueError("Input request is stale or belongs to another session")
        self._prepare()
        return await self.session.resume(
            self.agent, reply, tools=self.tools, cancellation=self.cancellation,
        )

    def _compactor(self, hint=None, *, manual=False):
        return create_compactor(self.session, lambda: self.model, hint, manual=manual)

    async def _compact(self, hint=None):
        if self.input_request:
            raise ValueError("Answer the pending request before compacting")
        before = self.session.core.state.messages
        await self.agent.compact(
            self.session.core, self._compactor(hint, manual=True), cancellation=self.cancellation
        )
        self.session.clear_stale_snips()
        if self.session.core.state.messages == before:
            raise ValueError(
                "No completed history to compact; the current request is kept intact"
            )

    def compact(self, hint=None):
        def execute():
            self._prepare()
            try:
                return self._loop.run(self._compact(hint))
            finally:
                self.refresh_context_usage()

        return self.control(execute)

    def refresh_context_usage(self):
        def refresh():
            self._context(Context("", self.session.messages))
            self.context_usage["scope"] = (
                "current session's host projection; plugin transforms may add context"
            )
            return dict(self.context_usage)

        return self.control(refresh)

    def capability_status(self):
        return self.control(self.enhancements.snapshot)

    def enable_capability(self, name):
        return self.control(lambda: self._loop.run(self.enhancements.enable(name)))

    def disable_capability(self, name):
        return self.control(lambda: self._loop.run(self.enhancements.disable(name)))

    def activate_plugin(self, reference):
        """Developer entry point for direct Penhin plugin references."""
        def activate():
            plugin = load_plugin(reference)
            self._loop.run(self.plugins.activate(plugin))
            return plugin.name

        return self.control(activate)

    def deactivate_plugin(self, name):
        def deactivate():
            try:
                return self._loop.run(self.plugins.deactivate(name))
            finally:
                self.enhancements.reconcile()

        return self.control(deactivate)

    def invoke_command(self, command, *, args=(), bind_capabilities=None):
        """Run a local plugin operation on the existing serialized event loop."""
        def invoke():
            self.cancellation = CancellationToken()
            if self._closing.is_set():
                self.cancellation.cancel()
            return self._loop.run(command.invoke(
                args=tuple(args), bind_capabilities=bind_capabilities,
                cancellation=self.cancellation,
            ))

        return self.control(invoke)

    @property
    def busy(self):
        return self._busy.is_set()

    def resolve(self, call_id, result):
        return self.control(
            lambda: self._loop.run(
                self.agent.resolve_interrupted_async(self.session.core, call_id, result)
            )
        )

    def recovery_info(self):
        view = self.session.core.inspect()
        if view.status != "interrupted":
            return None
        call = self._call(view.interrupted_call_id, "")
        return {
            "call_id": view.interrupted_call_id,
            "tool": call.tool_name,
            "arguments": call.tool_input,
            "commands": [
                item
                for item in self.report.summary().get("commands", [])
                if item["call_id"] == view.interrupted_call_id
            ],
        }

    def control(self, action):
        with self._lock, using_workspace(self.workspace):
            if self._closed or self._closing.is_set():
                raise RuntimeError("Agent runner is closed")
            self._control_depth += 1
            self._busy.set()
            try:
                return action()
            finally:
                self._control_depth -= 1
                if not self._control_depth:
                    self._busy.clear()

    def cancel(self, *, closing=False):
        if closing:
            self._closing.set()
        self.cancellation.cancel()

    def close(self):
        with self._lock, using_workspace(self.workspace):
            if self._closed:
                return
            try:
                self._loop.run(self.plugins.close())
            finally:
                self._loop.close()
                self._closed = True
