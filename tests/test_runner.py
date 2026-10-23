import json
from unittest.mock import patch

import pytest

from penhin_code.agent.runner import AgentRunner
from penhin_code.agent.session import Session
from penhin_code.agent.session_manager import SessionManager
from penhin_code.agent.runner import TerminalReason
from penhin_code.cli.agent_adapter import TerminalAgentAdapter, drive_runner
from penhin_code.result import Result
from penhin_code.tools.catalog import ToolCatalog
from penhin_code.tools.execution import ApprovalFlow, PermissionPolicy
from penhin_code.tools.catalog import ToolApproval, ToolCategory, ToolSpec
from penhin_code.tools.workspace import Workspace
from tests.test_minimal_planning import ScriptedProvider, call


def make_runner(tmp_path, *responses, approve=True, mode='default', handler=None, events=None):
    catalog = ToolCatalog([ToolSpec(name='bash', description='test command',
        input_schema={'type': 'object', 'properties': {'command': {'type': 'string'}}, 'required': ['command']},
        category=ToolCategory.shell, approval=ToolApproval(requires_approval=True, key=lambda arguments: arguments['command']), handler=handler or (lambda command: Result.success(command)))])
    manager = SessionManager.create(tmp_path / 'sessions')
    session = Session([], PermissionPolicy(allow={'bash'}, mode=mode),
        ApprovalFlow.require_confirmation({'bash'}) if approve else ApprovalFlow.preapproved({'bash'}), session_manager=manager)
    return AgentRunner(session, ScriptedProvider(*responses), catalog=catalog, workspace=Workspace(tmp_path), on_event=events)


DONE = [{'type': 'text', 'text': 'Done'}]


@pytest.mark.parametrize('reply', ['1', '2', '3', '4'])
def test_tool_approval_is_explicit_correlated_and_scoped(tmp_path, reply):
    executed = []
    runner = make_runner(tmp_path, [call('bash', command='pytest tests/a.py')], DONE,
        handler=lambda command: executed.append(command) or Result.success('ok'))
    assert runner.run('check').terminal_reason == TerminalReason.USER_INPUT_REQUIRED
    request = runner.input_request
    assert request.kind == 'tool_approval'
    assert executed == []
    with pytest.raises(ValueError, match='stale'):
        runner.resume('another-session', reply)
    state = runner.resume(request.id, reply)
    assert state.terminal_reason == TerminalReason.END_TURN
    assert executed == ([] if reply == '4' else ['pytest tests/a.py'])
    assert runner.session.approval.is_approved('bash', {'command': 'pytest tests/a.py'}, runner.catalog()) == (reply in {'2', '3'})
    assert runner.session.approval.is_approved('bash', {'command': 'pytest tests/b.py'}, runner.catalog()) == (reply == '3')
    with pytest.raises(ValueError, match='stale'):
        runner.resume(request.id, reply)


def test_eof_preserves_tool_request_and_prevents_execution(tmp_path):
    executed = []
    runner = make_runner(tmp_path, [call('bash', command='touch a')], DONE,
        handler=lambda command: executed.append(command) or Result.success())
    with patch('penhin_code.cli.ui.prompt_select', side_effect=EOFError):
        state = drive_runner(runner, 'go')
    assert state.terminal_reason == TerminalReason.USER_INPUT_REQUIRED
    assert runner.input_request is not None and not executed
    assert not runner.session.approval.is_rejected('bash', {'command': 'touch a'}, runner.catalog())


def test_auto_review_static_command_needs_no_prompt(tmp_path):
    runner = make_runner(tmp_path, [call('bash', command='git status --short')], DONE, mode='auto-review')
    assert runner.run().terminal_reason == TerminalReason.END_TURN
    assert runner.input_request is None


def test_restart_resumes_only_unfinished_tools(tmp_path):
    executed = []
    runner = make_runner(tmp_path, [call('bash', command='one'), call('bash', command='two')],
        handler=lambda command: executed.append(command) or Result.success(command))
    runner.run()
    runner.resume(runner.input_request.id, '1')
    assert executed == ['one']
    manager = SessionManager.open(runner.session.session_path)
    session = Session(manager.build_context(), runner.session.policy, runner.session.approval, session_manager=manager)
    restored = AgentRunner(session, ScriptedProvider(DONE), catalog=runner.catalog(), workspace=Workspace(tmp_path))
    assert restored.resume(restored.input_request.id, '1').terminal_reason == TerminalReason.END_TURN
    assert executed == ['one', 'two']
    manager = SessionManager.open(manager.path)
    assert Session(manager.build_context(), session.policy, session.approval, session_manager=manager).pending_tools is None
    results = session.messages[-2]['content']
    assert [json.loads(item['content'])['message'] for item in results] == ['one', 'two']


def test_failed_message_write_does_not_publish_memory(tmp_path, monkeypatch):
    runner = make_runner(tmp_path, DONE)
    before = list(runner.session.messages)
    def fail(*args, **kwargs):
        raise OSError('disk full')
    monkeypatch.setattr(runner.session.session_manager, 'append_entry', fail)
    with pytest.raises(OSError):
        runner.run('never published')
    assert runner.session.messages == before


def test_workspaces_and_snapshots_are_isolated_between_runners(tmp_path):
    roots = [tmp_path / 'a', tmp_path / 'b']
    runners = []
    for root, text in zip(roots, ['alpha', 'beta']):
        root.mkdir()
        (root / 'data.txt').write_text(text)
        skill = root / 'skills' / text / 'SKILL.md'
        skill.parent.mkdir(parents=True)
        skill.write_text(f'---\nname: {text}\ndescription: Skill {text}\n---\nUse this skill.')
        session = Session([], PermissionPolicy(allow={'read', 'edit'}), ApprovalFlow())
        runner = AgentRunner(session, ScriptedProvider([call('read', path='data.txt')], DONE), workspace=Workspace(root))
        runner.run()
        runners.append(runner)
        assert f'Skill {text}' in runner.model.requests[0]['system']
        other = 'beta' if text == 'alpha' else 'alpha'
        assert f'Skill {other}' not in runner.model.requests[0]['system']
        assert json.loads(session.messages[-2]['content'][0]['content'])['message'].endswith(text)
    assert runners[0].workspace.snapshots is not runners[1].workspace.snapshots
    assert runners[0].workspace.cache is not runners[1].workspace.cache


@pytest.mark.parametrize('error', [RuntimeError('execution failed'), KeyboardInterrupt()])
def test_terminal_tool_card_finishes_on_failure(tmp_path, monkeypatch, error):
    from penhin_code.cli import ui
    terminal = ui.TerminalInterface(lambda _: None)
    monkeypatch.setattr(ui, 'active_terminal', terminal)
    def fail(command):
        raise error
    runner = make_runner(tmp_path, [call('bash', command='work')], DONE, approve=False,
        handler=fail, events=TerminalAgentAdapter().emit)
    if isinstance(error, KeyboardInterrupt):
        with pytest.raises(KeyboardInterrupt):
            runner.run()
    else:
        runner.run()  # Invocation normalizes tool failures into model-visible Result.
    assert terminal.cards[0].status == 'failed'


def test_runner_close_is_idempotent_and_rejects_later_calls(tmp_path):
    runner = make_runner(tmp_path, DONE)
    runner.close()
    runner.close()
    with pytest.raises(RuntimeError, match='closed'):
        runner.run()


def test_completed_side_effect_is_not_repeated_when_checkpoint_write_fails(tmp_path, monkeypatch):
    executed = []
    runner = make_runner(tmp_path, [call('bash', command='once')], DONE, approve=False,
        handler=lambda command: executed.append(command) or Result.success(command))
    manager = runner.session.session_manager
    append = manager.append_entry
    def fail_result_checkpoint(kind, **payload):
        if kind == 'pending_tools' and payload['state']['next'] == 1:
            raise OSError('checkpoint failed')
        return append(kind, **payload)
    monkeypatch.setattr(manager, 'append_entry', fail_result_checkpoint)
    with pytest.raises(OSError, match='checkpoint'):
        runner.run()
    reopened = SessionManager.open(manager.path)
    session = Session(reopened.build_context(), runner.session.policy, runner.session.approval, session_manager=reopened)
    restored = AgentRunner(session, ScriptedProvider(DONE), catalog=runner.catalog())
    with pytest.raises(RuntimeError, match='interrupted'):
        restored.run()
    assert executed == ['once']


def test_commands_wait_for_the_active_turn(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    entered, release, control_started, control_finished = Event(), Event(), Event(), Event()
    runner = make_runner(tmp_path, DONE)
    original = runner.model.call_with_retry
    def blocked(**kwargs):
        entered.set()
        assert release.wait(3)
        return original(**kwargs)
    runner.model.call_with_retry = blocked
    def control():
        control_started.set()
        runner.control(lambda: control_finished.set())
    with ThreadPoolExecutor(max_workers=2) as pool:
        turn = pool.submit(runner.run, 'work')
        assert entered.wait(3)
        command = pool.submit(control)
        assert control_started.wait(3)
        assert not control_finished.is_set()
        release.set()
        turn.result(timeout=3)
        command.result(timeout=3)
    assert control_finished.is_set()
