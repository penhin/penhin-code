"""A group of assignments and the handoffs that unblock them."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from typing import Annotated, TYPE_CHECKING
from uuid import UUID

from filelock import FileLock
from penhin import ToolInput, redact_text, safe_value, tool
from penhin_code.atomic_io import atomic_write_text
from penhin_code.tools.shell import bash_command_operations
from penhin_code.tools.workspace import target_path
from pydantic import BaseModel, Field, field_validator

if TYPE_CHECKING:
    from penhin_code.agent.report import CodingReport


# Bound the size of a model-generated batch and the context each member receives.
MAX_PLAN_TASKS = 12
MAX_TITLE_CHARS = 80
MAX_REPORT_CHARS = 4000
MAX_SHARED_CHARS = 2000


class WorkItem(ToolInput):
    worktree: bool = Field(default=False, description=(
        "Only when the user requests Git worktree isolation. List every output in required_edits."
    ))
    memory_topics: list[str] = Field(default_factory=list, max_length=4, description=(
        "Exact project topics needed by this worker. Their current decisions are included automatically."
    ))
    title: str = Field(min_length=1, max_length=MAX_TITLE_CHARS)
    task: str = Field(min_length=1)
    required_edits: list[Annotated[str, Field(min_length=1)]] = Field(
        default_factory=list,
        description="Files this owner must change with edit or write. Omit for analysis, optional edits and command outputs.",
    )
    session_id: str = ""

    @field_validator("title", "task")
    @classmethod
    def nonempty(cls, value):
        if not value.strip():
            raise ValueError("Give each task a title and a concrete assignment")
        return redact_text(value.strip())


class PlanTask(WorkItem):
    depends_on: list[str] = Field(default_factory=list)
    read_only: bool = Field(default=False, description="Only inspect and report. No edits or commands.")
    private_inputs: list[str] = Field(default_factory=list, description=(
        "Files reserved for this reader alone. Requires read_only. Other roles may only use the report."
    ))
    required_check: str | None = Field(
        default=None,
        description=(
            "When downstream work requires a passing check, give its producer the exact standalone "
            "command to run from the project root after editing. Omit for optional diagnostics."
        ),
    )

    @field_validator("required_check")
    @classmethod
    def single_check(cls, value):
        if value is None:
            return None
        command = value.strip()
        operations = bash_command_operations(command)
        if not operations or len(operations) != 1 or redact_text(command) != command:
            raise ValueError("Give one direct command without secrets, pipes, redirections or chained commands")
        return command


class FileWork(WorkItem):
    required_edits: list[Annotated[str, Field(min_length=1)]] = Field(
        min_length=1, description="Exact file paths this owner must write. No other edits are allowed."
    )


def validate_tasks(tasks: list[PlanTask]) -> None:
    graph = {task.title: task.depends_on for task in tasks}
    if len(graph) != len(tasks):
        raise ValueError("Task titles must be unique within a plan")
    producers = {name for parents in graph.values() for name in parents}
    for task in tasks:
        if task.worktree and not task.required_edits:
            raise ValueError("Worktree tasks require explicit output files")
        if task.read_only and (task.required_edits or task.required_check):
            raise ValueError("A read-only worker cannot edit files or execute checks")
        if task.private_inputs and not task.read_only:
            raise ValueError("Assign private inputs to a read-only worker")
        if task.required_check and task.title not in producers and not task.worktree:
            raise ValueError(
                f"Nothing waits for {task.title}'s required_check. Include the separate delivery now "
                "with depends_on, or use delegate_delivery. Put standalone verification in the task."
            )
    for title, parents in graph.items():
        if len(parents) != len(set(parents)) or not set(parents) <= graph.keys():
            raise ValueError(f"Use distinct task titles from this plan in depends_on for {title}")
    try:
        TopologicalSorter(graph).prepare()
    except CycleError as error:
        raise ValueError("Cyclic task dependencies: " + " -> ".join(error.args[1])) from None


def order_writers(tasks: list[PlanTask], root: Path) -> list[PlanTask]:
    """Respect the original graph first so serializing equal paths cannot introduce cycles."""
    ordered = {task.title: task.model_copy(deep=True) for task in tasks}
    previous = {}
    for title in TopologicalSorter({task.title: task.depends_on for task in tasks}).static_order():
        task = ordered[title]
        for name in task.required_edits:
            path = target_path(root, name)
            owner = previous.get(path)
            if owner and owner != title and owner not in task.depends_on:
                task.depends_on.append(owner)
            previous[path] = title
    return list(ordered.values())


class Assignment(BaseModel):
    session_id: str
    depends_on: list[str]
    read_only: bool = False
    worktree: bool = False
    paused: bool = False
    revised: bool = False
    required_edits: list[str] = Field(default_factory=list)
    remaining_edits: list[str] | None = None
    required_check: str | None = None
    report: str | None = None
    evidence: dict[str, int] | None = None
    messages: list[dict[str, str]] = Field(default_factory=list)
    blocker: str | None = None

    @property
    def outstanding(self) -> list[str]:
        return self.required_edits if self.remaining_edits is None else self.remaining_edits


class TaskPlan(BaseModel):
    """The host owns dependencies. Penhin sessions still own execution and recovery."""

    tasks: dict[str, Assignment]
    shared_context: str = ""
    file_delivery: bool = False

    @staticmethod
    def path(directory: Path, identifier: str) -> Path:
        return directory / f".tasks-{UUID(identifier).hex}.json"

    @classmethod
    def load(cls, directory: Path, identifier: str) -> TaskPlan:
        path = cls.path(directory, identifier)
        with FileLock(path.with_suffix(".lock"), timeout=5).acquire(poll_interval=0.005):
            return cls.model_validate_json(path.read_bytes())

    @classmethod
    def pending_for(cls, core) -> str | None:
        """A finished model turn can still owe its group a result."""
        if identifier := core.state.metadata.get("task_plan"):
            plan = cls.load(core.store.directory, identifier)
            if plan.tasks[plan.title(core.id)].report is None:
                return identifier
        return None

    def save(self, directory: Path, identifier: str) -> None:
        atomic_write_text(self.path(directory, identifier), self.model_dump_json(), mode=0o600, shared_state=True)

    @classmethod
    @contextmanager
    def update(cls, directory: Path, identifier: str):
        # Messages and completions from sibling workers can arrive together.
        path = cls.path(directory, identifier)
        with FileLock(path.with_suffix(".lock"), timeout=5).acquire(poll_interval=0.005):
            plan = cls.model_validate_json(path.read_bytes())
            yield plan
            plan.save(directory, identifier)

    def title(self, session_id: str) -> str:
        for title, task in self.tasks.items():
            if task.session_id == session_id:
                return title
        raise ValueError("Session is not a member of this task plan")

    def blocked_by(self, title: str) -> tuple[str, ...]:
        return tuple(name for name in self.tasks[title].depends_on if self.tasks[name].report is None)

    def needs_report(self, title: str) -> bool:
        return any(title in task.depends_on for task in self.tasks.values())

    def pending_context(self) -> dict:
        """Keep routing information without replaying task inputs or private history."""
        pending = []
        completed = []
        for title, task in self.tasks.items():
            if task.report is not None:
                completed.append(title)
                continue
            item: dict = {"name": title, "id": task.session_id}
            if task.paused:
                item["paused"] = True
            if parents := self.blocked_by(title):
                item["blocked_by"] = parents
            if task.blocker:
                item["blocker"] = safe_value(task.blocker, max_string_chars=320)
            if task.required_check:
                item["required_check"] = safe_value(task.required_check, max_string_chars=200)
            pending.append(item)
        return {"pending": pending, "completed": completed}

    def handoff(self, title, session_id, summary, evidence, *, submission=None, check_passed=False) -> str | None:
        task = self.tasks[title]
        if task.session_id != session_id or task.report is not None:
            raise ValueError("Assignment is stale or already complete")
        if task.blocker:
            return task.blocker
        if task.outstanding:
            task.blocker = "This session has not performed all required edits. Check the assigned files."
            return task.blocker
        if task.required_check and not check_passed:
            task.blocker = (
                "No verified pass for the current edits. Only the original owner's exact standalone "
                "check counts. Added shell commands hide the result. Keep dependent work on hold."
            )
            return task.blocker
        if self.needs_report(title):
            if not submission:
                detail = safe_value(summary, max_string_chars=MAX_REPORT_CHARS)
                task.blocker = f"No result was submitted. Dependent work is on hold. Worker reply: {detail}"
                return task.blocker
            summary = submission
        if not summary.strip():
            task.blocker = "Missing handoff"
            return task.blocker
        task.report = safe_value(summary, max_string_chars=MAX_REPORT_CHARS)
        task.evidence = evidence
        return None


@dataclass(frozen=True)
class TeamMember:
    directory: Path
    plan_id: str
    title: str
    status: Callable[[str], str]
    has_followup: Callable[[], bool]
    requires_submission: bool
    allowed_edits: tuple[str, ...] = ()
    file_delivery: bool = False
    read_only: bool = False
    required_check: str | None = None

    def assignment(self, prompt: str) -> str:
        """Keep the original output rule together with the later decision when the recipient starts."""
        if self.file_delivery and not self.required_check and any(
            item.get("verified_revision") for item in self.context()["prerequisites"]
        ):
            return (
                "Original delivery assignment before the input changed:\n" + prompt +
                "\n\nUpdated assignment: the requested input has since changed. Its replacement passed the "
                "required check. Use the current validated input identified by the verified_revision "
                "prerequisite, including wherever the original assignment required the previous value. "
                "Produce the same deliverable now. Keep all other constraints and permissions."
            )
        return prompt

    def context(self) -> dict:
        plan = TaskPlan.load(self.directory, self.plan_id)
        parents = plan.tasks[self.title].depends_on
        limit = MAX_REPORT_CHARS // max(1, len(parents))
        task = plan.tasks[self.title]
        return {
            "your_task": self.title,
            **({"required_edits": task.outstanding} if task.outstanding else {}),
            **({"allowed_edits": self.allowed_edits} if self.allowed_edits else {}),
            **({"required_check": task.required_check} if task.required_check else {}),
            "shared_context": plan.shared_context,
            "messages": task.messages,
            "prerequisites": [
                {"name": name, "report": safe_value(plan.tasks[name].report, max_string_chars=limit),
                 **({"verified_revision": True} if plan.tasks[name].required_check and plan.tasks[name].revised else {}),
                 "evidence": plan.tasks[name].evidence}
                for name in parents
            ],
        }

    def needs_submission(self, report: CodingReport, *, read: bool) -> bool:
        """Request a missing handoff only when the worker has evidence for its dependents."""
        if not self.requires_submission or self.has_followup() or report.submission:
            return False
        if report.user_declined() or report.has_failed_edit():
            return False
        if self.required_check:
            if not report.required_check_passed(self.required_check):
                return False
        elif not read and not report.evidence_counts()["edited_files"]:
            return False
        plan = TaskPlan.load(self.directory, self.plan_id)
        task = plan.tasks[self.title]
        return not task.blocker and not report.outstanding_edits(task.outstanding)

    def tools(self, submit: Callable[[str], None]):
        @tool
        def list_tasks():
            """See task titles, statuses and outstanding prerequisites in your group."""
            plan = TaskPlan.load(self.directory, self.plan_id)
            return [
                {"title": title, "status": "complete" if task.report is not None else self.status(task.session_id),
                 "blocked_by": plan.blocked_by(title)}
                for title, task in plan.tasks.items()
            ]

        @tool
        def send_message(to: str, message: Annotated[str, Field(min_length=1, max_length=MAX_SHARED_CHARS)]):
            """Queue a concise finding for another unfinished task by title. It appears on the next model request and cannot resume work or grant approval."""
            if not message.strip() or to == self.title:
                raise ValueError("Provide a finding and another task's title")
            with TaskPlan.update(self.directory, self.plan_id) as plan:
                recipient = plan.tasks.get(to)
                if recipient is None or recipient.report is not None:
                    raise ValueError("Select an unfinished task from list_tasks")
                note = redact_text(message.strip())
                used = sum(len(item["from"]) + len(item["message"]) for item in recipient.messages)
                if used + len(self.title) + len(note) > MAX_SHARED_CHARS:
                    raise ValueError("Recipient message budget exceeded. Include findings in your report.")
                recipient.messages.append({"from": self.title, "message": note})
            return {"status": "queued for next request"}

        @tool
        def report_blocker(reason: Annotated[str, Field(min_length=1, max_length=MAX_SHARED_CHARS)]):
            """Keep dependent work on hold when this assignment cannot deliver. Give the reason and end the turn. Use ask_user for a missing user decision."""
            if not reason.strip():
                raise ValueError("Describe what prevents completion")
            with TaskPlan.update(self.directory, self.plan_id) as plan:
                plan.tasks[self.title].blocker = redact_text(reason.strip())
            return {"status": "blocked"}

        common = (list_tasks, send_message, report_blocker)
        if not self.requires_submission:
            return common

        @tool
        def submit_report(summary: Annotated[str, Field(min_length=1)]):
            """Submit a completed result to dependent tasks after all edits and checks. Include the actual findings. Use report_blocker for incomplete work or ask_user for a missing user decision."""
            note = redact_text(summary.strip())
            if not note:
                raise ValueError("Describe the completed result for dependent tasks")
            submit(safe_value(note, max_string_chars=MAX_REPORT_CHARS))
            return {"status": "submitted"}

        return (*common, submit_report)
