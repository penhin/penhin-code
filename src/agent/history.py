"""Read saved conversations without starting a model or changing a checkpoint."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from functools import cached_property
from pathlib import Path

from penhin import FileSessionStore, Session as CoreSession, SessionView, WaitRequest, redact_text
from penhin.session import SessionState, UnsafeSessionPath

from penhin_code.agent.context import (
    WORKER_REPORT_PREFIX, is_snipped, project_snips, retained_snip_markers, task_reports, task_request_positions,
    turn_fingerprint, visible_requests,
)
from penhin_code.agent.report import CodingReport
from penhin_code.atomic_io import UnsafeStatePath, local_state_path
from penhin_code.coordinator.tasks import MAX_TITLE_CHARS
from penhin_code.interaction import ToolCall
from penhin_code.skills import skill_request_text


# The attachment bytes live beside the checkpoint and belong to its session.
IMAGE_REF = re.compile(r"\n\n\[Penhin 图片 ([0-9a-f]{32})\]\Z")
TITLE_FILE = ".title"


def valid_generated_title(value: object) -> bool:
    """A generated label is plain text, including when read back from an untrusted workspace."""
    return (isinstance(value, str) and 1 <= len(value) <= 48 and value.isprintable()
            and value == value.strip() and any(ch.isalnum() for ch in value)
            and not any(ch in value for ch in '<>`{}[]') and not value.startswith(("#", "*", '"', "“"))
            and value == redact_text(value))


def request_title(request: str) -> str:
    title = skill_request_text(IMAGE_REF.sub("", request))
    if not title.strip() and IMAGE_REF.search(request):
        return "[Image]"
    return title


def session_title(state, *, fallback="-") -> str:
    name = state.metadata.get("name")
    if not name and state.metadata.get("coordinator"):
        return "Coordinator"
    if not name:
        first_request = next(visible_requests(state), fallback)
        name = request_title(first_request)
    return redact_text(" ".join(name.split()))[:MAX_TITLE_CHARS]


def clarification_data(wait: WaitRequest | None, metadata: dict) -> dict | None:
    if (wait is None or wait.kind != "tool" or not isinstance(wait.payload, dict)
            or wait.payload.get("kind") != "ask_user"):
        return None
    saved = metadata.get("clarification", {})
    if saved.get("request_id") == wait.id:
        return saved["state"]
    return {"questions": wait.payload["questions"], "awaiting": "question"}


def conversation_status(view: SessionView, metadata: dict) -> str:
    """An answer can be durable before it has reached the next model turn."""
    if view.status in {"running", "interrupted"}:
        return view.status
    if view.waiting:
        question = clarification_data(view.waiting, metadata)
        return "pending" if question is not None and not question.get("awaiting") else "waiting"
    if metadata.get("planning", {}).get("awaiting"):
        return "waiting"
    if metadata.get("planning_submission"):
        return "pending"
    return view.status


def is_solo(metadata: dict) -> bool:
    return not any(metadata.get(field) for field in (
        "coordinator", "coordinator_id", "queued_task", "queued_followup", "task_plan",
    ))


def checkpoint_request(state: SessionState, *, solo: SessionState | None = None) -> str:
    """Project a completed turn for selection. Recheck it before switching history."""
    metadata = state.metadata
    if (state.pending or state.needs_response or state.waiting or metadata.get("planning_submission")
            or metadata.get("worker_report") or metadata.get("planning", {}).get("awaiting")):
        return ""
    # A Solo report opens one revision before its user message. At that point
    # its predecessor's text would be paired with the next task's evidence.
    links = metadata.get("task_reports")
    if (isinstance(links, dict) and metadata.get("coding_report")
            and links.get(str(len(state.messages))) == metadata["coding_report"]):
        return ""
    if solo is not None:
        if (not is_solo(metadata) or metadata.get("archived")
                or metadata.get("workspace") != solo.metadata.get("workspace")):
            return ""
        # A revision saved before a turn was hidden must not reveal that turn
        # through its label or bring it back into the restored conversation.
        if solo.metadata.get("snipped_turns"):
            hidden = retained_snip_markers(state.messages, solo.metadata)
            if any(marker not in metadata.get("snipped_turns", []) for marker in hidden):
                return ""
    # Snip projection annotates messages in place. Keep the raw checkpoint
    # unchanged for comparison with adjacent metadata-only revisions.
    source = state.model_copy(deep=True) if metadata.get("snipped_turns") else state
    request = next(reversed(list(visible_requests(source))), "")
    title = redact_text(" ".join(request_title(request).split()))
    return title[:MAX_TITLE_CHARS] if solo is not None else title


class Conversation:
    """Detached history for display. Execution and replies belong to Session."""

    def __init__(self, core: CoreSession):
        state, self._view = core.snapshot()
        self._state = state
        metadata = state.metadata
        self.id = state.id
        self.revision = state.revision
        self.directory = (
            core.store.session_directory(state.id) if isinstance(core.store, FileSessionStore) else None
        )
        self.workspace = metadata.get("workspace")
        self.solo = is_solo(metadata)
        self.coordinator = bool(metadata.get("coordinator"))
        self.archived = bool(metadata.get("archived"))
        self.compacted = bool(state.messages and state.messages[0].get("_meta", {}).get("compaction_summary"))
        self.status = conversation_status(self._view, metadata)
        self.report_id = metadata.get("coding_report")
        self.permission = state.waiting if state.waiting and state.waiting.kind == "permission" else None
        self.pending_call = None
        if state.pending and (state.waiting or state.pending.executing):
            call = state.pending.calls[state.pending.next]
            self.pending_call = ToolCall(call.name, call.arguments, call.id)

    @cached_property
    def title_input(self) -> tuple[str, str] | None:
        """Only the visible request, never an answer, skill body, attachment or tool result."""
        if not (self.solo or self.coordinator) or self._state.metadata.get("name"):
            return None
        # Only inspect checkpoint links. Projecting the whole transcript would
        # also read reports for later tasks with steering messages.
        state = self._state
        messages = project_snips(state.messages, state.metadata)
        index = next((i for i, item in enumerate(messages)
                      if item["role"] == "user" and isinstance(item["content"], str)
                      and not is_snipped(item) and not item.get("_meta", {}).get("compaction_summary")
                      and not (self.coordinator and item["content"].startswith(WORKER_REPORT_PREFIX))), None)
        if index is None:
            return None
        # Coordinator turns have no Solo report links. The owner and the
        # public request identify them without exposing private report batches.
        report = "coordinator" if self.coordinator else task_reports(state).get(str(index))
        if not report:
            return None
        first = messages[index]
        request = skill_request_text(IMAGE_REF.sub("", first["content"]))
        request = re.sub(r"(?:^|\n\n)(?:引用文件|Referenced files) \[.*\]\Z", "", request)
        if not request.strip() or "\n\n<skill name=" in request:
            return None
        # Identical requests may belong to different tasks after a rewind or snip.
        identity = f"{self.id}/{report}/{turn_fingerprint([first])}"
        prompt = redact_text(request.strip())
        if len(prompt) > 2048:
            # A request may end with the actual task after a long pasted excerpt.
            prompt = prompt[:1024] + "\n…\n" + prompt[-1021:]
        return identity, prompt

    @cached_property
    def _display_title(self) -> tuple[str, str]:
        if self._state.metadata.get("name"):
            return session_title(self._state), "manual"
        if (self.solo or self.coordinator) and self.directory and self.workspace:
            try:
                path = self.directory / TITLE_FILE
                info = local_state_path(Path(self.workspace), path)
                if info and info.st_size <= 1024:
                    record = json.loads(path.read_text(encoding="utf-8"))
                    if (isinstance(record, dict) and valid_generated_title(record.get("title"))
                            and self.title_input and record.get("source") == self.title_input[0]):
                        return record["title"], "generated"
            except (OSError, TypeError, ValueError, RecursionError):
                pass  # The optional label must never prevent history from opening.
        return session_title(self._state, fallback=""), "fallback"

    @property
    def title(self) -> str:
        return self._display_title[0]

    @property
    def title_source(self) -> str:
        return self._display_title[1]

    def task_result(self, report_id: str | None, current: CodingReport | None = None) -> dict:
        """Read a linked report only within this Solo conversation's workspace."""
        _, result = self._task_evidence(report_id, current)
        return result

    def task_versions(self, report_id: str, path: str) -> tuple[str | None, str | None] | None:
        """Host-only fingerprints of a visible task's change. Never send these to a WebView."""
        if not CodingReport.valid_task_id(report_id) or not any(
            message.get("report_id") == report_id for message in self.messages(include_tasks=True)
        ):
            return None
        report, result = self._task_evidence(report_id)
        if report is None or result.get("status") not in ("complete", "failed", "cancelled", "limit"):
            return None
        return report.file_versions(path)

    def _linked_report(self, report_id: str | None, current: CodingReport | None = None) -> CodingReport | None:
        if not self.solo or not self.workspace or not CodingReport.valid_task_id(report_id):
            return None
        if current and report_id == self.report_id:
            if current.path.stem != report_id or current.path.parent.name != self.id or current.root != Path(self.workspace):
                return None
            return current
        return CodingReport(Path(self.workspace), self.id, report_id)

    def _task_evidence(
        self, report_id: str | None, current: CodingReport | None = None,
    ) -> tuple[CodingReport | None, dict]:
        # Inspect the checkpoint and read both the result and file versions from one report load.
        report = self._linked_report(report_id, current)
        if report is None:
            return None, {}
        result = report.task_result()
        if report_id == self.report_id:
            # The checkpoint governs what can be resumed. A restored approval
            # must not inherit the result of a later attempt on the same report.
            if self.status in ("running", "waiting", "interrupted"):
                result["status"] = self.status
            elif self.status == "pending" and result and result.get("status") not in ("failed", "cancelled", "limit"):
                result = {"status": "pending"}
            elif self.status == "complete" and result.get("status") != "complete":
                result = {}
        return report, {"id": report_id, **result}

    def diagnostics(self, event_limit: int) -> dict:
        """Explicit local checkpoint inspection, including raw events. Never send to a WebView."""
        view = self._view
        return {
            "session": self.id,
            "revision": view.revision,
            "status": self.status,
            "waiting": view.waiting.model_dump(mode="json") if view.waiting else None,
            "interrupted": view.interrupted_call_id,
            "messages": self._state.messages[-event_limit:] if event_limit else [],
        }

    def _steering_inputs(self, reports: dict[str, str]) -> dict[int, str]:
        """Only group explicitly recorded batches. Do not infer membership from missing links."""
        markers = {}
        for report_id, positions in task_request_positions(self._state.messages, reports).items():
            if len(positions) < 2 or (report := self._linked_report(report_id)) is None:
                continue
            offset = 1  # The first input is the task itself.
            for ids, fingerprint in report.steering_batches():
                indexes = positions[offset:offset + len(ids)]
                if (len(indexes) != len(ids)
                        or turn_fingerprint([self._state.messages[i] for i in indexes]) != fingerprint):
                    break
                markers.update(zip(indexes, ids))
                offset += len(ids)
        return markers

    def messages(self, *, include_summary: bool = False, include_tasks: bool = False,
                 include_worker_reports: bool = True) -> Iterator[dict]:
        """Omit hidden turns, private reasoning and provider replay data.

        Tool inputs and results are for local inspection. Adapters still select
        and redact the fields appropriate for their audience.
        """
        fields = {
            "text": ("type", "text"),
            "tool_use": ("type", "id", "name", "input"),
            "tool_result": ("type", "tool_name", "tool_use_id", "content", "is_error"),
        }
        state = self._state
        reports = task_reports(state) if include_tasks else {}
        messages = list(project_snips(state.messages, state.metadata))
        steering = self._steering_inputs(reports) if reports else {}
        if state.pending and state.pending.results:
            messages.append({"role": "user", "content": state.pending.results})
        for index, message in enumerate(messages):
            if is_snipped(message) or (not include_summary and message.get("_meta", {}).get("compaction_summary")):
                continue
            content = message["content"]
            if (not include_worker_reports and self.coordinator and message["role"] == "user"
                    and isinstance(content, str) and content.startswith(WORKER_REPORT_PREFIX)):
                # Internal reports are model input. The user sees the public
                # answer and the reporting member's status separately.
                continue
            if isinstance(content, list):
                content = [
                    {key: block[key] for key in fields[block["type"]] if key in block}
                    for block in content if block["type"] in fields
                ]
            if content:
                item = {"role": message["role"], "content": content}
                if message["role"] == "user" and isinstance(content, str) and str(index) in reports:
                    item["report_id"] = reports[str(index)]
                elif index in steering:
                    item["steering_id"] = steering[index]
                yield item


def session_store(workspace: Path, state_dir: Path | None = None) -> FileSessionStore:
    return FileSessionStore(state_dir or workspace.resolve() / ".penhin" / "core-sessions")


def checked_session_store(workspace: Path) -> FileSessionStore:
    root = workspace.resolve()
    store = session_store(root)
    local_state_path(root, store.directory, directory=True)
    return store


def _load_local_conversation(workspace: Path, identifier: str) -> tuple[CoreSession, Conversation] | None:
    """Load one exact default-store ID without listing, creating or matching a prefix."""
    try:
        core = checked_session_store(workspace).load_local(identifier)
    except UnsafeSessionPath as error:
        raise UnsafeStatePath("Unsafe local session") from error
    item = Conversation(core)
    if item.id != identifier or item.workspace != str(workspace.resolve()):
        return None
    return core, item


def load_solo(workspace: Path, identifier: str) -> tuple[CoreSession, Conversation] | None:
    loaded = _load_local_conversation(workspace, identifier)
    return loaded if loaded and loaded[1].solo else None


def coordinator_id(root: Path) -> str | None:
    """Read the current project owner without creating a session."""
    from penhin_code.coordinator.project import ProjectState

    state = ProjectState.open_local(root, checked_session_store(root).directory)
    return state.settings.coordinator_id if state.path.exists() else None


def open_for_query(root: Path, identifier: str) -> tuple[CoreSession, Conversation]:
    """Allow side queries only on a local Solo conversation or the current lead."""
    loaded = _load_local_conversation(root, identifier)
    if loaded:
        _, item = loaded
        if not item.archived and (item.solo or item.coordinator and identifier == coordinator_id(root)):
            return loaded
    raise ValueError("Expected an active foreground conversation")


def load_for_review(workspace: Path, identifier: str) -> Conversation | None:
    """Review may see only a non-archived Solo snapshot, never its writer."""
    loaded = load_solo(workspace, identifier)
    if loaded is None:
        return None
    _, item = loaded
    return None if item.archived else item


def workspace_conversations(
    store: FileSessionStore, workspace: Path, *, skip_links: bool = False,
) -> Iterator[Conversation]:
    root = workspace.resolve()
    if skip_links:
        if not local_state_path(root, store.directory, directory=True):
            return
        sessions = store.iter_local()
    else:
        sessions = (CoreSession.load(store, identifier) for identifier in store.list())
    for core in sessions:
        try:
            item = Conversation(core)
        except (KeyError, OSError, ValueError):
            if skip_links:
                continue
            raise
        if item.workspace == str(root):
            yield item
