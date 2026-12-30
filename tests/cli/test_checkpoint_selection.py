"""Interactive Solo choices follow the same checked checkpoint path as desktop."""

from unittest.mock import Mock

import pytest
from penhin_code.cli import commands

from tests.helpers import call, text


@pytest.fixture
def terminal(monkeypatch):
    info, errors = [], []
    monkeypatch.setattr(commands.ui, "active_terminal", object())
    monkeypatch.setattr(commands.ui, "print_info", info.append)
    monkeypatch.setattr(commands.ui, "print_error", errors.append)
    monkeypatch.setattr(commands.ui, "prompt_confirm", lambda *_a, **_k: True)
    return info, errors


@pytest.mark.parametrize(("action", "current"), [("restore", False), ("fork", False), ("fork", True)])
def test_solo_history_selection_uses_only_the_visible_turns_and_the_displayed_head(
    make_runner, monkeypatch, terminal, action, current,
):
    session, provider = make_runner(text(), text("reviewed"), text("latest"))
    session.run("hidden request")
    session.force_snip_turns([1])
    session.run("check files")
    earlier = session.revision
    session.run("read tests")
    head = session.revision
    saved = session.conversation().id
    expected = head if current else earlier
    info, errors = terminal
    router = commands.CommandRouter()
    checked = Mock(wraps=session.switch_checkpoint)
    monkeypatch.setattr(session, "switch_checkpoint", checked)
    assert router.dispatch("/chat history", session)
    assert f"#{earlier}  check files" in info[-1] and "hidden request" not in info[-1]
    assert router.dispatch("/chat history all", session)
    assert "  ".join(map(str, session.history()["history"])) in info[-1] and "check files" not in info[-1]

    def choose(_title, items, **_options):
        assert {key for key, _ in items} == ({str(earlier), "current"} if action == "fork" else {str(earlier)})
        assert "check files" in str(items) and "hidden request" not in str(items)
        return "current" if current else str(earlier)

    monkeypatch.setattr(commands.ui, "prompt_select", choose)
    assert router.dispatch(f"/chat {action}", session)
    checked.assert_called_once_with(expected, expected_revision=head, fork=action == "fork")
    assert not errors and len(provider.requests) == 3
    assert (saved != session.conversation().id) == (action == "fork")
    assert session.messages[-1]["content"] == text("latest" if current else "reviewed")


@pytest.mark.parametrize("action", ["restore", "fork"])
def test_change_during_selection_never_switches_a_different_head(make_runner, monkeypatch, terminal, action):
    session, _ = make_runner(text("first"), text("second"))
    session.run("one")
    earlier = session.revision
    session.run("two")
    original = session.conversation().id

    def select(_title, _items, **_options):
        session.rename("new head")
        return str(earlier)

    monkeypatch.setattr(commands.ui, "prompt_select", select)
    commands.CommandRouter().dispatch(f"/chat {action}", session)
    _, errors = terminal
    assert len(errors) == 1 and session.status().name == "new head"
    assert session.messages[-1]["content"] == text("second") and session.core.store.list() == [original]


@pytest.mark.parametrize("action", ["restore", "fork"])
def test_pending_approval_cannot_be_discarded_by_the_menu(make_runner, monkeypatch, terminal, action):
    session, _ = make_runner(text("previous"), call("write", {"path": "note", "content": "test"}))
    session.run("one")
    earlier = session.revision
    session.run("write")
    original = session.input_request
    monkeypatch.setattr(commands.ui, "prompt_select", lambda *_a, **_k: str(earlier))
    commands.CommandRouter().dispatch(f"/chat {action}", session)
    _, errors = terminal
    assert len(errors) == 1 and session.input_request == original


def test_numbered_commands_and_scripted_current_fork_keep_raw_history_semantics(make_runner, monkeypatch):
    session, _ = make_runner(text("done"))
    session.run("task")
    snapshot = session.conversation()
    monkeypatch.setattr(commands.ui, "active_terminal", None)
    monkeypatch.setattr(commands.ui, "print_info", lambda *_: None)
    monkeypatch.setattr(commands.ui, "prompt_select", lambda *_a, **_k: pytest.fail("prompted in script"))
    monkeypatch.setattr(session, "switch_checkpoint", lambda *_a, **_k: pytest.fail("expected raw revision"))
    router = commands.CommandRouter()
    assert router.dispatch("/chat fork", session)
    assert session.conversation().id != snapshot.id and session.messages[-1]["content"] == text("done")
    branch = session.conversation().id
    assert router.dispatch("/chat fork 0", session)
    assert session.conversation().id != branch
    assert router.dispatch("/chat restore 0", session)
