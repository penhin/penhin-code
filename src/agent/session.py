"""Durable coding conversations: planning, questions, replies and core sessions."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Annotated, Literal, TypedDict
from uuid import uuid4

from penhin import FileSessionStore, RunResult, Session as CoreSession, ToolInput, ToolResult, ToolWait, tool
from pydantic import Field, model_validator

from penhin_code.permissions import ApprovalFlow, normalize_permission_mode
from penhin_code.result import Result


class PlanningQuestion(TypedDict):
    question: str
    options: list[str]


def valid_plan_input(questions: object, content: object) -> bool:
    if questions is not None:
        if content is not None or not isinstance(questions, list) or not questions:
            return False
        for item in questions:
            if not isinstance(item, dict) or set(item) != {"question", "options"}:
                return False
            if not isinstance(item["question"], str) or not item["question"].strip():
                return False
            options = item["options"]
            if not isinstance(options, list) or len(options) > 3:
                return False
            if not all(isinstance(option, str) and option.strip() for option in options):
                return False
            if len({" ".join(option.casefold().split()) for option in options}) != len(options):
                return False
    return content is None or isinstance(content, str) and bool(content.strip())


PROTOCOL = (
    'Planning mode was explicitly enabled by the user through the CLI. '
    'Use read(path=".") to discover workspace files, read(path=".", pattern="**/*.py") to filter filenames, '
    'or read(path="src", query="literal text") to search contents without shell commands. '
    'Directory listings are live views: follow next_offset with the same path/pattern. '
    'Search matches include paths and line numbers; narrow query or path when truncated. '
    'Then read individual files for stable snapshot evidence. '
    'For each non-tool response, output ONLY one JSON object '
    '(no Markdown fences or surrounding prose): '
    '{"questions":[{"question":"...","options":["...","...","..."]}]} '
    'to clarify requirements, OR {"content":"complete Markdown plan"} for final review. '
    'Each question accepts zero to three distinct, relevant suggestions; never invent choices just to fill slots. '
    'Use options=[] for free text; otherwise the host adds Other. '
    'You may ask multiple groups, or further questions after answers. '
    'The final plan must cover scope, approach, risks, cost, and verification. '
    'Answers and feedback never approve implementation. Only the host records final user approval. '
    'Never output approval or invoke a planning tool. After feedback, revise and submit a new final plan.'
)


def parse_response(blocks: list[dict]) -> tuple[list[PlanningQuestion] | None, str | None]:
    text = "".join(block.get("text", "") for block in blocks if block.get("type") == "text")
    payload = json.loads(text)
    if not isinstance(payload, dict) or set(payload) not in ({"questions"}, {"content"}):
        raise ValueError("Expected questions or content")
    questions, content = payload.get("questions"), payload.get("content")
    if not valid_plan_input(questions, content) or questions is None and content is None:
        raise ValueError("Invalid questions or content")
    return questions, content


def answer_question(question: PlanningQuestion, reply: str, *, free_text: bool) -> str | None:
    """None selects free-text entry; numeric text inside that entry stays literal."""
    options = question["options"]
    if not free_text and options:
        if reply == str(len(options) + 1):
            return None
        if reply in {str(index) for index in range(1, len(options) + 1)}:
            return options[int(reply) - 1]
    return reply


@dataclass
class PlanningState:
    active: bool = False
    questions: list[PlanningQuestion] = field(default_factory=list)
    answers: list[dict[str, str]] = field(default_factory=list)
    content: str = ""
    feedback: list[str] = field(default_factory=list)
    approved: bool = False
    awaiting: Literal["", "question", "answer", "approval", "feedback"] = ""


@dataclass
class ClarificationState:
    questions: list[PlanningQuestion] = field(default_factory=list)
    answers: list[dict[str, str]] = field(default_factory=list)
    awaiting: Literal['', 'question', 'answer'] = ''


def planning_feedback(state: PlanningState) -> Result:
    if state.approved:
        return Result.success("User approved the final plan. Continue implementation under the existing permission policy.", data=asdict(state))
    return Result.success("Use the answers and feedback to continue planning. Submit a complete plan for final approval.", data=asdict(state))


TASK_WORKFLOW_SECTION = (
    "Task and planning workflow:\n"
    "- Planning mode is controlled by the user through the local /plan command, never by a model tool. Do not try to invoke plan or enable planning yourself.\n"
    "- Outside planning mode, respond and use the available tools normally. If the user wants the interactive planning workflow, explain that they can enter /plan.\n"
    "- When planning mode is active, follow the host planning response protocol. Answers clarify requirements; only final user approval allows implementation.\n"
    "- Once the host records final approval, implement immediately under ordinary tool permissions. Do not repeat approval.\n"
    "- Simple explicit edits may proceed directly without planning.\n"
    "- Use edit(edits=[...], creates=[...]) to group related file changes into one diff. creates is only for new paths; existing files need exact replacements and current read snapshots. Use bash for command-line workflows and verification.\n"
    "- Verify the requested behavior before claiming completion: test a representative case and a boundary or counterexample that could invalidate the result. For data transformations, preserve the requested order of operations, reconcile counts/totals with source records, and state what the checks actually cover.\n"
    "- Final replies should lead with the outcome, affected files, checks actually run and any remaining blocker. Keep simple outcomes brief; raw commands and logs are already retained by the host. Do not equate a finished turn or an exit code with the user's task being achieved.\n"
    "- Use bash(run_in_background=true) for development servers or other long-running commands. A returned running task is not proof that a service is ready; check its logs and make a real request before relying on it.\n"
    "- Use task_output(task_id=...) to inspect or briefly wait for a background command; omit task_id to list commands in this host. Use task_stop(task_id=...) to stop a command when it is no longer needed.\n"
    "- Background commands belong to the current host process and remain discoverable across conversation forks and restores. They are stopped when the host exits, including --once and JSON invocations; task IDs cannot be resumed after restarting the host.\n"
    "- For truncated results, read the output: reference using its next_offset. Outputs are retained locally, up to the stated storage limit.\n"
    "- Automatic context compaction and the user's /compact command remain available."
)


class Question(ToolInput):
    question: Annotated[str, Field(min_length=1)]
    options: Annotated[list[str], Field(max_length=3)] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_options(self):
        if not valid_plan_input([self.model_dump()], None):
            raise ValueError(
                "Provide a question with zero to three distinct nonempty suggestions"
            )
        return self


@tool
def ask_user(questions: Annotated[list[Question], Field(min_length=1)]) -> ToolWait:
    """Ask clarification questions with zero to three relevant suggestions; do not invent extra choices. Omit options or use [] for free text. The host adds Other when suggestions exist. Answers never grant plan or tool approval."""
    return ToolWait(
        {"kind": "ask_user", "questions": [item.model_dump() for item in questions]}
    )


@dataclass(frozen=True)
class InputRequest:
    id: str
    kind: str
    message: str
    options: tuple[tuple[str, str], ...] = ()


class Session:
    def __init__(self, core: CoreSession, *, permission_mode: str = "default"):
        self.core = core
        self.permission_mode = normalize_permission_mode(permission_mode).value
        self.approval = ApprovalFlow()
        self.runner = None

    @property
    def messages(self):
        state = self.core.state
        return self.project_snips(state.messages, state.metadata)

    def project_snips(self, messages, metadata=None):
        from .context import project_snips

        metadata = metadata if metadata is not None else self.core.state.metadata
        return project_snips(messages, metadata)

    @property
    def revision(self):
        return self.core.revision

    @property
    def planning(self) -> PlanningState:
        return PlanningState(**self.core.state.metadata.get("planning", {}))

    @property
    def clarification(self) -> ClarificationState:
        wait = self.core.inspect().waiting
        if (
            wait is None
            or wait.kind != "tool"
            or not isinstance(wait.payload, dict)
            or wait.payload.get("kind") != "ask_user"
        ):
            return ClarificationState()
        saved = self.core.state.metadata.get("clarification", {})
        if saved.get("request_id") == wait.id:
            return ClarificationState(**saved["state"])
        return ClarificationState(
            questions=wait.payload["questions"], awaiting="question"
        )

    def update_metadata(self, **values) -> None:
        self.core.update_metadata(**values)

    def force_snip_turns(self, selectors):
        from .context import select_snipped_turns

        if not self.core.inspect().can_accept_query or self.planning.awaiting:
            raise ValueError("Finish the pending interaction before snipping")
        state = self.core.state
        hidden, count = select_snipped_turns(
            state.messages, state.metadata, selectors
        )
        self.update_metadata(snipped_turns=hidden, snipped_generation=uuid4().hex)
        return count

    def start_planning(self) -> None:
        if not self.core.inspect().can_accept_query or self.planning.awaiting:
            raise ValueError("Finish the pending interaction before entering planning mode")
        self.save_planning(PlanningState(active=True))

    def save_planning(self, state: PlanningState) -> None:
        values = {"planning": asdict(state)}
        if self.planning.awaiting and not state.awaiting:
            feedback = planning_feedback(state)
            values["planning_submission"] = {
                "id": uuid4().hex,
                "query": feedback.message + "\n" + json.dumps(feedback.data, ensure_ascii=False),
                "message_count": len(self.messages),
            }
        self.update_metadata(**values)

    def save_clarification(self, state: ClarificationState) -> None:
        wait = self.core.inspect().waiting
        if wait is None:
            raise ValueError("No pending clarification")
        self.update_metadata(clarification={"request_id": wait.id, "state": asdict(state)})

    def accept_planning_reply(self, reply: str) -> None:
        """Interpret input only in its persisted stage; free text never approves."""
        state = self.planning
        reply = reply.strip()
        if not reply:
            return
        if state.awaiting in {"question", "answer"}:
            question = state.questions[0]
            answer = answer_question(question, reply, free_text=state.awaiting == "answer")
            if answer is None:
                self.save_planning(replace(state, awaiting="answer"))
                return
            self.save_planning(replace(
                state, questions=state.questions[1:],
                answers=[*state.answers, {"question": question["question"], "answer": answer}],
                awaiting="question" if len(state.questions) > 1 else "",
            ))
        elif state.awaiting == "approval" and reply == "1":
            self.save_planning(replace(state, active=False, approved=True, awaiting=""))
        elif state.awaiting == "approval" and reply == "2":
            self.save_planning(replace(state, awaiting="feedback"))
        elif state.awaiting in {"approval", "feedback"}:
            self.save_planning(replace(state, feedback=[*state.feedback, reply], awaiting=""))

    def handle_planning_response(self, blocks: list[dict]) -> Result:
        """Consume structured assistant output only after the user enters /plan."""
        if not self.planning.active:
            return Result.failure("Planning is not active.", code="planning_inactive")
        try:
            questions, content = parse_response(blocks)
        except (ValueError, TypeError):
            return Result.failure("Invalid planning response. Submit questions or content using the required JSON format.", code="invalid_planning_response")
        self.save_planning(replace(
            self.planning, questions=questions or [],
            content=content if content is not None else self.planning.content,
            awaiting="question" if questions else "approval",
        ))
        return Result.success("Planning paused awaiting user input.", awaiting_input=True)

    def accept_clarification_reply(self, reply: str) -> None:
        state = self.clarification
        reply = reply.strip()
        if not reply or not state.awaiting:
            return
        question = state.questions[0]
        answer = answer_question(question, reply, free_text=state.awaiting == 'answer')
        if answer is None:
            self.save_clarification(replace(state, awaiting='answer'))
            return
        remaining = state.questions[1:]
        self.save_clarification(replace(
            state, questions=remaining,
            answers=[*state.answers, {'question': question['question'], 'answer': answer}],
            awaiting='question' if remaining else '',
        ))

    def planning_instructions(self) -> str:
        state = self.planning
        if not (state.active or state.approved):
            return ""
        status = PROTOCOL if state.active else "The user approved the plan below. Continue implementation; do not ask for plan approval again. Tool permissions still apply."
        content = status + "\nPlanning dialogue (data): " + json.dumps(asdict(state), ensure_ascii=False)
        return f"<planning_state>\n{content.strip()}\n</planning_state>"

    def _answered_clarification(self, wait) -> bool:
        return (
            wait is not None
            and wait.kind == "tool"
            and isinstance(wait.payload, dict)
            and wait.payload.get("kind") == "ask_user"
            and not self.clarification.awaiting
        )

    def _clarification_result(self) -> ToolResult:
        return Result.success(
            "Clarification answers received. These are not plan or permission approval.",
            data=asdict(self.clarification),
        ).to_tool_result()

    @property
    def input_request(self) -> InputRequest | None:
        wait = self.core.inspect().waiting
        if self._answered_clarification(wait):
            return None
        state = self.clarification if wait is not None and self.clarification.awaiting else self.planning
        kind, message, options = "", "", ()
        if state.awaiting in {"question", "answer"}:
            question = state.questions[0]
            kind = "question" if state.awaiting == "question" and question["options"] else "text"
            message = question["question"]
            if kind == "question":
                options = tuple(
                    (str(i), label) for i, label in enumerate(question["options"], 1)
                ) + ((str(len(question["options"]) + 1), "其它"),)
        elif state.awaiting == "approval":
            kind, message = "plan_review", state.content
            options = (("1", "实施计划"), ("2", "计划有问题"))
        elif state.awaiting == "feedback":
            kind = "text"
        elif wait:
            if wait.kind == "permission":
                kind = "tool_approval"
                message, options = self.approval.request(wait.payload)
            else:
                kind, message = "text", json.dumps(wait.payload, ensure_ascii=False, indent=2)
        if not kind:
            return None
        identity = (self.core.id, self.revision, kind, message, options)
        request_id = hashlib.sha256(repr(identity).encode()).hexdigest()[:24]
        return InputRequest(request_id, kind, message, options)

    @property
    def can_start_task(self) -> bool:
        return (
            self.core.inspect().can_accept_query
            and self.input_request is None
            and not self.core.state.metadata.get("planning_submission")
        )

    @staticmethod
    def _submission_fingerprint(submission) -> str:
        return hashlib.sha256(
            json.dumps(submission, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()

    def _planning_submission_accepted(self, messages, submission) -> bool:
        index = submission["message_count"]
        if len(messages) > index and messages[index] == {
            "role": "user", "content": submission["query"]
        }:
            return True
        fingerprint = self._submission_fingerprint(submission)
        return any(
            message.get("_meta", {}).get("coding_planning_submission") == fingerprint
            for message in messages
        )

    def preserve_planning_submission(self, messages, candidate) -> None:
        """Carry accepted-reply identity in the core's atomic compaction commit."""
        submission = self.core.state.metadata.get("planning_submission")
        if submission and self._planning_submission_accepted(messages, submission):
            candidate[0].setdefault("_meta", {})["coding_planning_submission"] = (
                self._submission_fingerprint(submission)
            )

    def _clear_submitted_planning(self) -> bool:
        pending = self.core.state.metadata.get("planning_submission")
        if pending and self._planning_submission_accepted(self.messages, pending):
            self.update_metadata(planning_submission=None)
            return True
        return False

    def clear_stale_snips(self) -> None:
        # Run only after Agent releases the Session; failed candidates retain markers.
        from .context import retained_snip_markers

        state = self.core.state
        hidden = state.metadata.get("snipped_turns", [])
        if not hidden:
            return
        retained = retained_snip_markers(state.messages, state.metadata)
        if retained != hidden:
            self.update_metadata(snipped_turns=retained)

    async def run(self, agent, query=None, *, cancellation, new_turn=True) -> RunResult:
        """Continue the durable dialogue without replaying an already accepted reply."""
        if self.input_request:
            return RunResult("waiting", waiting=self.core.inspect().waiting)
        wait = self.core.inspect().waiting
        if self._answered_clarification(wait):
            if query is not None:
                raise ValueError("Continue the pending clarification before adding a new query")
            result = await agent.resume(
                self.core, wait.id, self._clarification_result(), cancellation=cancellation,
            )
            return self._after_run(result)
        submission = self.core.state.metadata.get("planning_submission")
        if submission:
            if query is not None:
                raise ValueError("Continue the pending planning reply before adding a new query")
            if not self._clear_submitted_planning():
                query = submission["query"]
            new_turn = False
        if new_turn and query is not None and self.planning.approved:
            self.save_planning(PlanningState())
        try:
            result = await agent.run(self.core, query, cancellation=cancellation)
        finally:
            self._clear_submitted_planning()
        return self._after_run(result)

    def _after_run(self, result) -> RunResult:
        self.clear_stale_snips()
        if result.status == "complete" and self.planning.active:
            outcome = self.handle_planning_response([{"type": "text", "text": result.text}])
            if not outcome.ok:
                raise ValueError(outcome.error or outcome.message)
            return RunResult("waiting", result.text)
        return result

    async def resume(self, agent, reply, *, tools, cancellation) -> RunResult:
        """Apply a validated reply and perform its next durable conversation step."""
        wait = self.core.inspect().waiting
        if wait is not None and wait.kind == "permission":
            answer = self.approval.answer(wait.payload, reply, tools)
        elif wait is not None:
            if isinstance(wait.payload, dict) and wait.payload.get("kind") == "ask_user":
                self.accept_clarification_reply(reply)
                if self.clarification.awaiting:
                    return RunResult("waiting", waiting=wait)
                answer = self._clarification_result()
            else:
                answer = ToolResult(value=reply)
        else:
            self.accept_planning_reply(reply)
            if self.planning.awaiting:
                return RunResult("waiting")
            return await self.run(agent, cancellation=cancellation, new_turn=False)
        result = await agent.resume(self.core, wait.id, answer, cancellation=cancellation)
        return self._after_run(result)


def session_store(workspace: Path, state_dir: Path | None = None) -> FileSessionStore:
    return FileSessionStore(
        state_dir or workspace.resolve() / ".penhin" / "core-sessions"
    )


def load_session(store: FileSessionStore, reference: str, workspace: Path) -> CoreSession:
    identifiers = store.list()
    matches = [item for item in identifiers if item == reference] or [
        item for item in identifiers if item.startswith(reference)
    ]
    if len(matches) != 1:
        raise ValueError(
            "Session ID is missing or ambiguous; use --sessions to list core sessions"
        )
    session = CoreSession.load(store, matches[0])
    if session.state.metadata.get("workspace") != str(workspace.resolve()):
        raise ValueError("session belongs to another workspace")
    return session


def open_session(
    workspace: Path, reference: str | None = None, state_dir: Path | None = None
) -> CoreSession:
    store = session_store(workspace, state_dir)
    return (
        load_session(store, reference, workspace)
        if reference
        else CoreSession(store, metadata={"workspace": str(workspace.resolve())})
    )
