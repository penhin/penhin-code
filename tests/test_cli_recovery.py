"""Paused terminal work resumes through explicit choices, never replayed queries."""

import asyncio

import pytest
from penhin import Plugin, tool
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from penhin_code.cli import agent_adapter as terminal
from tests.helpers import call, text
from tests.test_runner import results


@pytest.fixture
def interaction(monkeypatch):
    lines, restored = [], []
    monkeypatch.setattr(terminal.ui, "print_info", lines.append)
    monkeypatch.setattr(terminal.ui, "restore_prompt", lambda query: restored.append(query) or True)
    monkeypatch.setattr("penhin_code.cli.i18n.get_language", lambda: "en")

    def choose(*answers, observation="Verified one write"):
        replies = iter(answers)

        def select(_title, options):
            # Neither reconciliation nor continuation may default to a mutation.
            assert options[0][0] in {"later", "pause"}
            answer = next(replies)
            if isinstance(answer, BaseException):
                raise answer
            assert answer in dict(options)
            return answer

        def observed(_title):
            if isinstance(observation, BaseException):
                raise observation
            return observation

        monkeypatch.setattr(terminal.ui, "prompt_plan_choice", select)
        monkeypatch.setattr(terminal.ui, "prompt_text", observed)

    return choose, lines, restored


def interrupted_runner(make_runner):
    writes = []

    @tool
    def write_once():
        """Perform a write whose final result cannot be confirmed."""
        writes.append("once")
        raise asyncio.CancelledError()

    runner, provider = make_runner(
        call("fixture__write_once", {}, "write-1"), text("reconciled"),
        mode="full-access",
    )
    runner.control(lambda: runner._loop.run(
        runner.plugins.activate(Plugin("fixture", "1", tools=(write_once,)))
    ))
    assert runner.run("write once").status == "cancelled"
    assert runner.recovery_info()["call_id"] == "write-1"
    return runner, provider, writes


def user_queries(runner):
    return [item["content"] for item in runner.session.messages
            if item["role"] == "user" and isinstance(item["content"], str)]


def test_limit_continues_only_after_selection_without_repeating_tools(make_runner, interaction):
    choose, _lines, restored = interaction
    runner, provider = make_runner(call("read", {"path": "."}), text("finished"))
    runner.agent.max_turns = 1
    choose("continue")

    assert terminal.drive_runner(runner, "inspect").status == "complete"

    assert len(provider.requests) == 2
    assert len(results(runner.session)) == 1
    assert user_queries(runner) == ["inspect"]
    assert restored == []


@pytest.mark.parametrize("answer", ["pause", KeyboardInterrupt(), EOFError()])
def test_reopening_paused_work_can_leave_every_execution_fact_unchanged(
    make_runner, interaction, answer
):
    choose, _lines, restored = interaction
    runner, provider = make_runner(call("read", {"path": "."}), text())
    runner.agent.max_turns = 1
    assert runner.run("inspect").status == "limit"
    before = runner.session.core.state
    choose(answer)

    terminal.drive_runner(runner)

    assert runner.session.core.state == before
    assert len(provider.requests) == 1
    assert restored == []


@pytest.mark.parametrize("answer", ["pause", "continue"])
def test_new_text_is_returned_without_becoming_a_resume_query(
    make_runner, interaction, answer
):
    choose, _lines, restored = interaction
    runner, provider = make_runner(call("read", {"path": "."}), text("finished"))
    runner.agent.max_turns = 1
    assert runner.run("inspect").status == "limit"
    choose(answer)

    terminal.drive_runner(runner, "Now inspect a different project")

    assert restored == ["Now inspect a different project"]
    assert len(provider.requests) == (2 if answer == "continue" else 1)
    assert user_queries(runner) == ["inspect"]


def test_once_preserves_unsent_text_in_feedback_without_a_terminal(
    make_runner, interaction, monkeypatch
):
    choose, lines, _restored = interaction
    runner, _ = make_runner(call("read", {"path": "."}), text())
    runner.agent.max_turns = 1
    runner.run("inspect")
    choose("pause")
    monkeypatch.setattr(terminal.ui, "restore_prompt", lambda _: False)

    terminal.drive_runner(runner, "Keep this new request")

    assert "Not sent: Keep this new request" in lines


@pytest.mark.parametrize("answer", ["pause", "continue"])
def test_cancelled_model_request_requires_explicit_continuation(
    make_runner, interaction, answer
):
    choose, _lines, _restored = interaction

    def cancelled(_request):
        raise asyncio.CancelledError()

    runner, provider = make_runner(cancelled, text("finished"))
    choose(answer)

    result = terminal.drive_runner(runner, "inspect")

    assert result.status == ("complete" if answer == "continue" else "cancelled")
    assert len(provider.requests) == (2 if answer == "continue" else 1)
    assert user_queries(runner) == ["inspect"]


@pytest.mark.parametrize("outcome", ["success", "failure"])
def test_verified_outcome_is_recorded_then_explicitly_continued_without_replay(
    make_runner, interaction, outcome
):
    choose, _lines, _restored = interaction
    runner, provider, writes = interrupted_runner(make_runner)
    choose(outcome, "continue", observation="Observed one write; process stopped")

    assert terminal.drive_runner(runner).status == "complete"

    assert writes == ["once"]
    assert len(provider.requests) == 2
    assert results(runner.session) == [{
        "value": "Observed one write; process stopped",
        "error": "verified_failure" if outcome == "failure" else None,
    }]


@pytest.mark.parametrize(
    ("answer", "observation"),
    [("later", "ignored"), (KeyboardInterrupt(), "ignored"),
     ("success", "   "), ("success", EOFError()), ("failure", KeyboardInterrupt())],
)
def test_unverified_or_dismissed_reconciliation_preserves_the_checkpoint(
    make_runner, interaction, answer, observation
):
    choose, _lines, _restored = interaction
    runner, provider, writes = interrupted_runner(make_runner)
    before = runner.session.core.state
    choose(answer, observation=observation)

    terminal.drive_runner(runner)

    assert runner.session.core.state == before
    assert runner.recovery_info()["call_id"] == "write-1"
    assert writes == ["once"]
    assert len(provider.requests) == 1
    assert results(runner.session) == []


def test_recording_an_outcome_does_not_imply_continuation(make_runner, interaction):
    choose, _lines, restored = interaction
    runner, provider, writes = interrupted_runner(make_runner)
    choose("success", "pause")

    terminal.drive_runner(runner, "New work to keep")

    assert runner.recovery_info() is None
    assert runner.session.core.inspect().can_continue
    assert writes == ["once"]
    assert len(provider.requests) == 1
    assert results(runner.session)[0]["value"] == "Verified one write"
    assert restored == ["New work to keep"]


def test_inspecting_saved_output_does_not_resolve_or_resume_the_tool(
    make_runner, interaction, monkeypatch
):
    from penhin_code.cli import outputs

    choose, _lines, _restored = interaction
    runner, provider, writes = interrupted_runner(make_runner)
    info = runner.recovery_info()
    saved = runner.workspace.outputs.save("one write observed")
    info["commands"] = [{
        "command": "write once",
        "outputs": [{"output": saved["output"], "bytes": saved["saved_bytes"]}],
    }]
    before = runner.session.core.state
    visited = []
    monkeypatch.setattr(runner, "recovery_info", lambda: info)
    monkeypatch.setattr(outputs, "browse_outputs", lambda host, summary: visited.append((host, summary)))
    choose("outputs", "later")

    terminal.drive_runner(runner)

    assert visited == [(runner, info)]
    assert runner.session.core.state == before
    assert len(provider.requests) == 1
    assert writes == ["once"]


def test_ordinary_reply_can_still_answer_a_pending_approval(make_runner, tmp_path):
    runner, provider = make_runner(
        call("bash", {"command": "echo done > created.txt"}), text("finished")
    )
    assert runner.run("create file").status == "waiting"

    assert terminal.drive_runner(runner, "1").status == "complete"

    assert (tmp_path / "created.txt").read_text().strip() == "done"
    assert len(provider.requests) == 2
    assert user_queries(runner) == ["create file"]


def test_real_terminal_returns_new_input_after_dismissing_the_paused_task(
    tmp_path, make_runner, monkeypatch
):
    from penhin_code.cli import main, ui
    from tests.test_cli_plugin_lifecycle import until

    runner, provider = make_runner(call("read", {"path": "."}), text("finished"))
    runner.agent.max_turns = 1
    assert runner.run("inspect").status == "limit"
    before = runner.session.core.state
    failures = []
    monkeypatch.setattr(main.runtime_manager, "initialize", lambda **_: None)
    monkeypatch.setattr(main.runtime_manager, "available", lambda: False)
    monkeypatch.setattr(main.runtime_manager, "configured_provider", lambda: None)
    monkeypatch.setattr(main.runtime_manager, "close", lambda: None)
    monkeypatch.setattr(main, "_session_for_args", lambda _: runner.session)
    monkeypatch.setattr(main, "AgentRunner", lambda *_args, **_kwargs: runner)

    class Terminal(ui.TerminalInterface):
        def run(self, *, on_start):
            async def exercise():
                try:
                    pipe.send_text("Preserve this next request\r")
                    await until(lambda: self._selection is not None)
                    assert self._selection.inline
                    assert self._selection.options[self._selection.selected][0] == "pause"
                    pipe.send_text("\x1b")
                    await until(lambda: self.composer.text == "Preserve this next request")
                    assert self._selection is None
                    assert runner.session.core.state == before
                    assert len(provider.requests) == 1
                except BaseException as error:
                    failures.append(error)
                finally:
                    self.app.exit()

            def start():
                on_start()
                self.app.create_background_task(exercise())

            super().run(on_start=start)

    monkeypatch.setattr(ui, "TerminalInterface", Terminal)
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        main.main(["--workspace", str(tmp_path)])
    assert ui.active_terminal is None
    if failures:
        raise failures[0]
