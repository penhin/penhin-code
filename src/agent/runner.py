"""Terminal-facing coding workflow; Penhin owns the model/tool loop and recovery."""

from __future__ import annotations

import asyncio
import hashlib
import json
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
    Permission,
    PluginRuntime,
    ResourceBudget,
    RunResult,
    Tool,
    ToolResult,
    load_plugin,
    redact_text,
    safe_value,
)
from penhin.context import estimate_text_tokens
from penhin_code.agent import clarification, planning
from penhin_code.agent.context import (
    CodingCompactor,
    conversation_turn_ranges,
    planning_submission_accepted,
    snips_compacted,
    summarize_history,
)
from penhin_code.agent.projection import messages_for_api, turn_fingerprint
from penhin_code.agent.prompts import (
    build_main_system,
    ensure_project_instructions_message,
)
from penhin_code.agent.report import CodingReport
from penhin_code.agent.session import Session
from penhin_code.approval_rules import suggest_bash_prefix
from penhin_code.result import Result
from penhin_code.runtime.enhancements import EnhancementManager
from penhin_code.tools.changes import edit_preview
from penhin_code.tools.coding import CODING_TOOLS, core_result
from penhin_code.tools.output_budget import bound_text
from penhin_code.tools.workspace import Workspace, using_workspace


@dataclass(frozen=True)
class InputRequest:
    id: str
    kind: str
    message: str
    options: tuple[tuple[str, str], ...] = ()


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
        session = self.session
        if session.planning.active and item.name not in {"read", "ask_user"}:
            return Permission("deny", "Implementation waits for final plan approval")
        if session.permission_mode == "auto-review" and item.name == "edit":
            return Permission("deny", "Denied by permission policy")
        if (
            item.name in {"read", "ask_user"}
            or session.permission_mode == "full-access"
            or session.approval.is_approved(item, arguments)
        ):
            return Permission()
        if session.permission_mode == "auto-review" and item.name == "bash":
            from penhin_code.tools.auto_review import ALLOW, review_bash

            if review_bash(arguments.get("command"), self.model).decision == ALLOW:
                return Permission()
        preview = ""
        if item.name == "edit":
            try:
                preview = redact_text(edit_preview(arguments))
                if len(preview.encode("utf-8")) > 12_000:
                    saved = self.workspace.outputs.save(preview)
                    preview = (
                        bound_text(preview, max_bytes=12_000).text
                        + f"\nFull diff: {saved['output']}"
                    )
            except (OSError, ValueError, KeyError, TypeError) as error:
                preview = f"Preview unavailable: {redact_text(str(error))}"
        return Permission(
            "wait",
            {
                "tool": item.name,
                "arguments": arguments,
                "fingerprint": item.fingerprint,
                "preview": preview,
            },
        )

    def _context(self, context: Context) -> Context:
        messages = messages_for_api(self.session.project_snips(context.messages))
        # Old sessions and reducer failures may contain large completed results.
        # Reduce only the model projection; never replay the original invocation.
        for message in messages:
            if isinstance(message.get("content"), list):
                for block in message["content"]:
                    if (
                        block.get("type") == "tool_result"
                        and len(block.get("content", "").encode("utf-8")) > 64 * 1024
                    ):
                        original = ToolResult.model_validate_json(block["content"])
                        block["content"] = self._reduce_result(
                            original, None
                        ).model_dump_json()
        ensure_project_instructions_message(messages)
        system = build_main_system(self.tools, self.session.planning)
        estimated = estimate_text_tokens(
            json.dumps(
                {
                    "system": system,
                    "messages": messages,
                    "tools": [item.descriptor() for item in self.tools],
                },
                ensure_ascii=False,
                separators=(",", ":"),
            )
        )
        self.context_usage = {
            "estimated_input_tokens": estimated,
            "reserve_output_tokens": self.model.max_tokens if self.model else 0,
            "context_window": self.model.context_window if self.model else None,
            "scope": "last request's host projection; plugin transforms may add context",
        }
        return Context(system, messages)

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
        session = self.session
        wait = session.core.inspect().waiting
        if self._answered_clarification(wait):
            return None
        state = (
            session.clarification
            if wait is not None and session.clarification.awaiting
            else session.planning
        )
        kind, message, options = "", "", ()
        if state.awaiting in {"question", "answer"}:
            kind = "question" if state.awaiting == "question" else "text"
            if kind == "question":
                message = state.questions[0]["question"]
                options = tuple(
                    (str(i), label)
                    for i, label in enumerate(state.questions[0]["options"], 1)
                ) + (("4", "其它"),)
        elif state.awaiting == "approval":
            kind, message = "plan_review", state.content
            options = (("1", "实施计划"), ("2", "计划有问题"))
        elif state.awaiting == "feedback":
            kind = "text"
        elif wait:
            if wait.kind == "permission":
                kind = "tool_approval"
                preview = wait.payload.get("preview")
                message = (
                    preview
                    or bound_text(
                        json.dumps(
                            safe_value(
                                {
                                    key: wait.payload[key]
                                    for key in ("tool", "arguments")
                                }
                            ),
                            ensure_ascii=False,
                            indent=2,
                        ),
                        max_bytes=12_000,
                    ).text
                )
                options = (
                    ("1", "allow once"),
                    ("2", "allow this invocation for this session"),
                )
                payload = wait.payload
                prefix = (
                    suggest_bash_prefix(str(payload["arguments"].get("command", "")))
                    if payload["tool"] == "bash"
                    else None
                )
                if prefix:
                    options += (("3", f"allow command prefix this session: {prefix}"),)
                options += (("4", "reject"),)
            else:
                kind, message = (
                    "text",
                    json.dumps(wait.payload, ensure_ascii=False, indent=2),
                )
        if not kind:
            return None
        identity = (session.core.id, session.revision, kind, message, options)
        request_id = hashlib.sha256(repr(identity).encode()).hexdigest()[:24]
        return InputRequest(request_id, kind, message, options)

    def _drive(self, operation, *, new_query=False):
        report_id = (
            self.session.core.id,
            self.session.core.state.metadata.get("coding_report", "latest"),
        )
        if self._report_id != report_id:
            self._report_id = report_id
            self.report = CodingReport(self.workspace.root, *report_id)
        if (
            new_query
            and self.session.core.inspect().can_accept_query
            and not self.input_request
        ):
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

    def _answered_clarification(self, wait):
        return (
            wait is not None
            and wait.kind == "tool"
            and isinstance(wait.payload, dict)
            and wait.payload.get("kind") == "ask_user"
            and not self.session.clarification.awaiting
        )

    def _clarification_result(self):
        return core_result(
            Result.success(
                "Clarification answers received. These are not plan or permission approval.",
                data=asdict(self.session.clarification),
            )
        )

    def _clear_submitted_planning(self):
        pending = self.session.core.state.metadata.get("planning_submission")
        if pending and planning_submission_accepted(self.session.messages, pending):
            self.session.update_metadata(planning_submission=None)
            return True
        return False

    def _clear_stale_snips(self):
        # Compaction changes message indexes. Discard obsolete projection markers
        # only after Agent releases the Session; failed candidates retain theirs.
        state = self.session.core.state
        hidden = state.metadata.get("snipped_turns", [])
        if not hidden:
            return
        current = {
            (start, turn_fingerprint(state.messages[start:end]))
            for _, start, end, _ in conversation_turn_ranges(state.messages)
        }
        retained = [] if snips_compacted(state.messages, state.metadata) else [
            marker for marker in hidden
            if (marker["start"], marker["fingerprint"]) in current
        ]
        if retained != hidden:
            self.session.update_metadata(snipped_turns=retained)

    async def _run(self, query=None, *, new_turn=True):
        if self.input_request:
            return RunResult("waiting", waiting=self.session.core.inspect().waiting)
        self._prepare()
        wait = self.session.core.inspect().waiting
        if self._answered_clarification(wait):
            if query is not None:
                raise ValueError(
                    "Continue the pending clarification before adding a new query"
                )
            result = await self.agent.resume(
                self.session.core,
                wait.id,
                self._clarification_result(),
                cancellation=self.cancellation,
            )
            return self._after_run(result)
        submission = self.session.core.state.metadata.get("planning_submission")
        if submission:
            if query is not None:
                raise ValueError(
                    "Continue the pending planning reply before adding a new query"
                )
            # A crash after core accepted the reply must not append it twice.
            if not self._clear_submitted_planning():
                query = submission["query"]
            new_turn = False
        if new_turn and query is not None and self.session.planning.approved:
            self.session.save_dialogue("planning", planning.PlanningState())
        try:
            result = await self.agent.run(
                self.session.core, query, cancellation=self.cancellation
            )
        finally:
            self._clear_submitted_planning()
        return self._after_run(result)

    def _prepare(self):
        if self._closing.is_set():
            raise RuntimeError("Agent runner is closing")
        if self.model is None:
            raise AuthenticationRequired(
                "No authenticated model is available. Use /login first."
            )
        self.agent.model = self.model
        self.cancellation = CancellationToken()
        self._clear_stale_snips()
        self.agent.budget = ResourceBudget(
            context_tokens=self.model.context_window,
            reserve_output_tokens=self.model.max_tokens,
            tool_result_bytes=64 * 1024,
        )

    def _after_run(self, result):
        self._clear_stale_snips()
        if result.status == "complete" and self.session.planning.active:
            outcome = planning.handle_planning_response(
                self.session, [{"type": "text", "text": result.text}]
            )
            if not outcome.ok:
                raise ValueError(outcome.error or outcome.message)
            return RunResult("waiting", result.text)
        return result

    def resume(self, request_id: str, reply: str) -> RunResult:
        return self.control(
            lambda: self._drive(lambda: self._resume(request_id, reply))
        )

    async def _resume(self, request_id, reply):
        request = self.input_request
        if request is None or request.id != request_id:
            raise ValueError("Input request is stale or belongs to another session")
        self._prepare()
        wait = self.session.core.inspect().waiting
        if wait is not None and wait.kind == "permission":
            payload = wait.payload
            name, arguments = payload["tool"], payload["arguments"]
            current = next(
                (item for item in self.tools if item.name == name),
                None,
            )
            same_contract = current is not None and current.fingerprint == payload.get(
                "fingerprint"
            )
            if reply in {"2", "ys"}:
                if same_contract:
                    self.session.approval.approve(current, arguments)
            elif (
                reply in {"3", "yp"}
                and name == "bash"
                and (prefix := suggest_bash_prefix(arguments["command"]))
            ):
                if same_contract:
                    self.session.approval.bash_prefixes.add(prefix)
            elif reply not in {"1", "y", "4", "n"}:
                raise ValueError("Choose one of the offered approval options")
            answer = reply not in {"4", "n"}
        elif wait is not None:
            if (
                isinstance(wait.payload, dict)
                and wait.payload.get("kind") == "ask_user"
            ):
                clarification.accept_reply(self.session, reply)
                if self.session.clarification.awaiting:
                    return RunResult("waiting", waiting=wait)
                answer = self._clarification_result()
            else:
                answer = ToolResult(value=reply)
        else:
            planning.accept_reply(self.session, reply)
            if self.session.planning.awaiting:
                return RunResult("waiting")
            return await self._run(new_turn=False)
        result = await self.agent.resume(
            self.session.core, wait.id, answer, cancellation=self.cancellation
        )
        return self._after_run(result)

    def _compactor(self, hint=None, *, manual=False):
        async def summarize(messages):
            return await summarize_history(self.model, messages, hint)

        return CodingCompactor(
            summarize,
            keep_recent_turns=1 if manual else 2,
            keep_recent_exchanges=1 if manual else 2,
            session=self.session,
            include_latest=manual and self.session.core.inspect().can_accept_query,
        )

    async def _compact(self, hint=None):
        if self.input_request:
            raise ValueError("Answer the pending request before compacting")
        before = self.session.core.state.messages
        await self.agent.compact(
            self.session.core, self._compactor(hint, manual=True), cancellation=self.cancellation
        )
        self._clear_stale_snips()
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
