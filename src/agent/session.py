"""Coding dialogue and permissions around a Penhin-owned conversation."""

from __future__ import annotations

from dataclasses import asdict
from uuid import uuid4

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
        state = self.core.state
        return self.project_snips(state.messages, state.metadata)

    def project_snips(self, messages, metadata=None):
        from penhin_code.agent.context import conversation_turn_ranges, snips_compacted
        from penhin_code.agent.projection import turn_fingerprint

        metadata = metadata if metadata is not None else self.core.state.metadata
        if not metadata.get("snipped_turns") or snips_compacted(messages, metadata):
            return messages
        selected = {
            (item["start"], item["fingerprint"])
            for item in metadata.get("snipped_turns", [])
        }
        for _, start, end, _ in conversation_turn_ranges(messages):
            if (start, turn_fingerprint(messages[start:end])) in selected:
                for message in messages[start:end]:
                    message.setdefault("_meta", {}).update(
                        snipped=True, snip_reason="force_snip"
                    )
        return messages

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
        from penhin_code.agent.context import (
            conversation_turn_ranges,
            selected_turn_numbers,
            snips_compacted,
        )
        from penhin_code.agent.projection import turn_fingerprint

        if not self.core.inspect().can_accept_query or self.planning.awaiting:
            raise ValueError("Finish the pending interaction before snipping")
        selected = selected_turn_numbers(selectors)
        count = 0

        state = self.core.state
        hidden = (
            [] if snips_compacted(state.messages, state.metadata)
            else state.metadata.get("snipped_turns", [])
        )
        for number, start, end, _ in conversation_turn_ranges(state.messages):
            if number in selected:
                marker = {
                    "start": start,
                    "fingerprint": turn_fingerprint(state.messages[start:end]),
                }
                if marker not in hidden:
                    hidden.append(marker)
                count += end - start
        self.update_metadata(snipped_turns=hidden, snipped_generation=uuid4().hex)
        return count

    def save_dialogue(self, kind: str, state) -> None:
        if kind == "planning":
            values = {"planning": asdict(state)}
            if self.planning.awaiting and not state.awaiting:
                from penhin_code.agent.planning import planning_feedback

                feedback = planning_feedback(state)
                import json

                values["planning_submission"] = {
                    "id": uuid4().hex,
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
