"""Coding dialogue and permissions around a Penhin-owned conversation."""

from __future__ import annotations

from dataclasses import asdict

from penhin import Session as CoreSession

from penhin_code.agent.clarification import ClarificationState
from penhin_code.agent.planning import PlanningState
from penhin_code.permissions import ApprovalFlow, normalize_permission_mode


class Session:
    def __init__(self, core: CoreSession, *, permission_mode: str = "default"):
        self.core = core
        self.permission_mode = normalize_permission_mode(permission_mode).value
        self.approval = ApprovalFlow()
        self.runner = None

    @property
    def messages(self):
        return self.core.state.messages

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

    def _update(self, change) -> None:
        """Commit host data through the public store's revision contract, only between runs."""
        core = self.core
        with core.exclusive():
            state = core.state
            change(state)
            state.revision += 1
            core.store.save(state, expected_revision=core.revision)
            self.core = CoreSession.load(core.store, core.id)

    def update_metadata(self, **values) -> None:
        self._update(lambda state: state.metadata.update(values))

    def force_snip_turns(self, selectors):
        from penhin_code.agent.context import (
            conversation_turn_ranges,
            selected_turn_numbers,
        )
        from penhin_code.agent.projection import mark_message_snipped

        if not self.core.inspect().can_accept_query or self.planning.awaiting:
            raise ValueError("Finish the pending interaction before snipping")
        selected = selected_turn_numbers(selectors)
        count = 0

        def change(state):
            nonlocal count
            for number, start, end, _ in conversation_turn_ranges(state.messages):
                if number in selected:
                    for message in state.messages[start:end]:
                        mark_message_snipped(message, reason="force_snip")
                        count += 1

        self._update(change)
        return count

    def save_dialogue(self, kind: str, state) -> None:
        if kind == "planning":
            values = {"planning": asdict(state)}
            if self.planning.awaiting and not state.awaiting:
                from penhin_code.agent.planning import planning_feedback

                feedback = planning_feedback(state)
                import json

                values["planning_submission"] = {
                    "query": feedback.message
                    + "\n"
                    + json.dumps(feedback.data, ensure_ascii=False),
                    "message_count": len(self.messages),
                }
            self.update_metadata(**values)
        elif kind == "clarification":
            wait = self.core.inspect().waiting
            if wait is None:
                raise ValueError("No pending clarification")
            self.update_metadata(
                clarification={"request_id": wait.id, "state": asdict(state)}
            )
        else:
            raise ValueError(f"Unknown dialogue: {kind}")
