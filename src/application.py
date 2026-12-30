"""Shared application operations for interactive coding sessions.

Adapters own their transports, prompts and rendering. The workspace owns the
scheduler, foreground session and model lifetime. No terminal or desktop imports.
"""

from __future__ import annotations

from pathlib import Path

from penhin_code.agent.history import coordinator_id as coordinator_id, open_for_query as open_for_query
from penhin_code.agent.session import Session
from penhin_code.coordinator.scheduler import Coordinator
from penhin_code.enhancements import SessionPlugins
from penhin_code.models import ModelManager, ProjectConnectionError
from penhin_code.tools.workspace import Workspace


def open_interactive(project: Coordinator, manager: ModelManager, *, reference=None, mode=None, current_id=None,
                     permission_mode, plugins=None, on_event=None, initialize=False,
                     on_connection_error=None) -> Session:
    """Open a foreground session against a project without taking UI dependencies."""
    core = project.open(reference, mode=mode, current_id=current_id)
    if initialize:
        try:
            manager.initialize(required=False)
        except ProjectConnectionError as error:
            if on_connection_error is None:
                raise
            on_connection_error(error)
    return Session(core, permission_mode=permission_mode, runtime=manager, plugins=plugins,
                   on_event=on_event, workspace=Workspace(project.root), project=project)


class InteractiveWorkspace:
    """Own a project's foreground sessions while an interactive client is connected.

    A retained Coordinator keeps its worker pool, pending reports, suggestions
    and file claims when the user visits a Solo chat. The most recent Solo
    session also keeps its approvals until the user changes conversations.
    All operations except cancellation are serialized by the caller.
    """

    def __init__(self, root: Path):
        self.root = root.resolve()
        self.lead: Session | None = None
        self.solo: Session | None = None
        self._hints = None

    def editor_hints(self):
        from penhin_code.suggestions import EditorHints

        if self._hints is None:
            self._hints = EditorHints()
            self._hints.start(Workspace(self.root))
        return self._hints

    @property
    def project(self) -> Coordinator | None:
        return self.lead.project if self.lead is not None else None

    def coordinator(self, identifier: str | None = None) -> Session:
        """Only an explicit mode switch may create a new project conversation."""
        from penhin_code.coordinator.project import ProjectState
        from penhin_code.agent.history import checked_session_store

        store = checked_session_store(self.root)
        state = ProjectState.open_local(self.root, store.directory)
        owner = state.settings.coordinator_id
        if identifier is not None and (not owner or identifier != owner):
            raise ValueError("The Coordinator changed. Reopen the project conversation.")
        if self.lead:
            saved = self.lead.conversation()
            if (owner == saved.id and store.load_local(owner).state.revision == saved.revision
                    and not saved.archived):
                if identifier is None:
                    self.prefer("coordinator")
                return self.lead
            if self.project.active_count or self.project.has_reports:
                raise ValueError("The Coordinator changed while workers were running.")
            self.lead.close()
            self.lead = None
        previous = self.solo.conversation().id if self.solo and identifier is None else None
        self.lead = self._open("coordinator", current_id=previous)
        return self.lead

    def _open(self, mode, reference=None, *, current_id=None):
        from penhin_code.permissions import configured_permission_mode

        project = Coordinator.open_local(self.root)
        manager = ModelManager()
        try:
            return open_interactive(project, manager, reference=reference, mode=mode, current_id=current_id,
                                    permission_mode=configured_permission_mode(), plugins=SessionPlugins())
        except BaseException:
            project.close()
            manager.close()
            raise

    def prefer(self, mode: str) -> str | None:
        """Remember the user's explicit choice without discarding running workers."""
        from penhin_code.coordinator.project import ProjectState
        from penhin_code.agent.history import checked_session_store

        state = ProjectState.open_local(self.root, checked_session_store(self.root).directory)
        return state.remember_mode(mode, solo_id=self.solo.conversation().id if self.solo else None)

    def select(self, mode: str, identifier: str | None) -> Session:
        from penhin_code.agent.session import open_solo_session

        if mode == "coordinator" and identifier:
            return self.coordinator(identifier)
        if mode != "solo":
            raise ValueError("Open the Coordinator before sending a task")
        if identifier is not None:
            _, saved = open_solo_session(self.root, identifier)
            if saved.archived:
                raise ValueError("Restore the archived chat first")
            if self.solo:
                previous = self.solo.conversation()
                if saved.id == previous.id and saved.revision == previous.revision:
                    return self.solo
        replacement = self._open("solo", identifier)
        if self.solo:
            self.solo.close()
        self.solo = replacement
        return self.solo

    def member_snapshot(self, identifier: str):
        """Return a member view only at the exact waiting or interrupted checkpoint."""

        project = self.project
        if not project:
            raise ValueError("No Coordinator")
        action = project.member_action(identifier)
        if action.status in {"running", "queued"}:
            raise ValueError("Wait for the worker to finish this step")
        with project.review(identifier) as worker:
            conversation = worker.conversation()
            if conversation.id != identifier or conversation.revision != action.revision:
                raise ValueError("The member changed. Refresh before answering.")
            return conversation, action, worker.recovery_info() if action.interrupted_call_id else None

    def resolve_member(self, identifier: str, revision: int, call_id: str, outcome: str, text: str) -> None:
        from penhin_code.interaction import verified_result

        project = self.project
        if not project:
            raise ValueError("No Coordinator")
        action = project.member_action(identifier)
        if action.revision != revision or action.interrupted_call_id != call_id:
            raise ValueError("The member's interrupted operation changed")
        with project.review(identifier) as worker:
            if worker.revision != revision:
                raise ValueError("The member changed")
            worker.resolve(call_id, verified_result(outcome, text))

    def close(self):
        try:
            if self.lead:
                self.lead.close()
        finally:
            if self.solo:
                self.solo.close()
