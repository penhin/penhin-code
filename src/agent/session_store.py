"""Workspace selection for the core's durable session store."""

from pathlib import Path

from penhin import FileSessionStore, Session


def session_store(workspace: Path, state_dir: Path | None = None) -> FileSessionStore:
    return FileSessionStore(
        state_dir or workspace.resolve() / ".penhin" / "core-sessions"
    )


def load_session(store: FileSessionStore, reference: str, workspace: Path) -> Session:
    identifiers = store.list()
    matches = [item for item in identifiers if item == reference] or [
        item for item in identifiers if item.startswith(reference)
    ]
    if len(matches) != 1:
        raise ValueError(
            "Session ID is missing or ambiguous; use --sessions to list core sessions"
        )
    session = Session.load(store, matches[0])
    if session.state.metadata.get("workspace") != str(workspace.resolve()):
        raise ValueError("session belongs to another workspace")
    return session


def open_session(
    workspace: Path, reference: str | None = None, state_dir: Path | None = None
) -> Session:
    store = session_store(workspace, state_dir)
    return (
        load_session(store, reference, workspace)
        if reference
        else Session(store, metadata={"workspace": str(workspace.resolve())})
    )
