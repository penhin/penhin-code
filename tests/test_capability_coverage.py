import json

from penhin.agent.loop import build_agent_deps, run_agent_state_machine
from penhin.skills import SkillLoader
from tests.test_minimal_planning import ScriptedProvider, call, context_for


def test_startup_skill_metadata_delivers_content_through_model_read(tmp_path, monkeypatch):
    from penhin.agent import prompts
    skill = tmp_path / 'skills' / 'release' / 'SKILL.md'
    skill.parent.mkdir(parents=True)
    skill.write_text('---\nname: release\ndescription: Check releases\n---\nRun the release checks.\n')
    loader = SkillLoader(tmp_path / 'skills')
    for module in ('files', 'workspace'):
        monkeypatch.setattr(f'penhin.tools.builtin.{module}.WORKDIR', tmp_path)
    monkeypatch.setattr(prompts, 'SKILL_METADATA', loader.metadata())
    provider = ScriptedProvider([call('read', path=str(skill))], [{'type': 'text', 'text': 'Loaded'}])
    context = context_for(tmp_path, planning=False)
    run_agent_state_machine(context, build_agent_deps(provider))
    system = provider.requests[0]['system']
    assert 'Check releases' in system and str(skill) in system
    assert 'Run the release checks.' not in system
    result = json.loads(context.messages[-2]['content'][0]['content'])
    assert result['ok'] and 'Run the release checks.' in result['message']
    assert 'load_skill' not in {tool['name'] for tool in provider.requests[0]['tools']}


def test_model_edit_validates_all_snapshots_before_writing(tmp_path, monkeypatch):
    from penhin.tools.execution import run_tool
    from penhin.tools.registry import DEFAULT_TOOL_CATALOG
    for module in ('files', 'workspace'):
        monkeypatch.setattr(f'penhin.tools.builtin.{module}.WORKDIR', tmp_path)
    context = context_for(tmp_path, planning=False)

    def invoke(name, **payload):
        return run_tool(name, payload, context.policy, context.approval, context, DEFAULT_TOOL_CATALOG).result

    for name in ('a.txt', 'b.txt'):
        (tmp_path / name).write_text('before\n')
    edits = [dict(path=name, snapshot_id=invoke('read', path=name).data['snapshot_id'], old='before', new='after')
             for name in ('a.txt', 'b.txt')]
    (tmp_path / 'b.txt').write_text('changed\n')
    assert not invoke('edit', edits=edits).ok
    assert 'before' in invoke('read', path='a.txt').message
    edits[1].update(snapshot_id=invoke('read', path='b.txt').data['snapshot_id'], old='changed')
    assert invoke('edit', edits=edits).ok
    assert 'after' in invoke('read', path='a.txt').message
    assert 'after' in invoke('read', path='b.txt').message


def test_progress_management_is_removed_from_execution(tmp_path):
    from penhin.tools.execution import run_tool
    context = context_for(tmp_path, planning=False)
    for name in ('task_start', 'task_show', 'task_complete', 'todo_set', 'todo_show', 'todo_done', 'todo_clear', 'load_skill'):
        result = run_tool(name, {}, context.policy, context.approval, context).result
        assert result.meta['code'] == 'unknown_tool'


def test_clarification_pauses_persists_and_resumes_without_approval(tmp_path, monkeypatch):
    from penhin.agent.context import RunContext
    from penhin.agent.session_manager import SessionManager
    from penhin.agent.state import TerminalReason
    from tests.test_minimal_planning import QUESTIONS
    monkeypatch.setattr('penhin.cli.ui.prompt_plan_choice', lambda *args: (_ for _ in ()).throw(EOFError()))
    context = context_for(tmp_path, planning=False)
    provider = ScriptedProvider([call('ask_user', questions=QUESTIONS[:1]), call('bash', command='touch forbidden')])
    monkeypatch.setattr('penhin.tools.builtin.shell.WORKDIR', tmp_path)
    state = run_agent_state_machine(context, build_agent_deps(provider))
    assert state.terminal_reason == TerminalReason.USER_INPUT_REQUIRED
    assert not (tmp_path / 'forbidden').exists()
    session = SessionManager.open(context.session_manager.path)
    restored = RunContext(messages=session.build_context(), policy=context.policy, approval=context.approval, session_manager=session)
    assert restored.clarification.questions == QUESTIONS[:1]
    restored.add_user_message('保留当前 API')
    assert not restored.clarification.awaiting
    assert not restored.planning.active and not restored.planning.approved
    assert restored.approval == context.approval
    resumed = ScriptedProvider([{'type': 'text', 'text': 'Understood'}])
    assert run_agent_state_machine(restored, build_agent_deps(resumed)).terminal_reason == TerminalReason.END_TURN
    assert '保留当前 API' in json.dumps(resumed.requests[0]['messages'], ensure_ascii=False)


def test_clarification_choices_and_free_text_preserve_plan_gate(tmp_path, monkeypatch):
    from tests.test_minimal_planning import QUESTIONS, PLAN, proposal
    choices = iter(['4', '2'])
    monkeypatch.setattr('penhin.cli.ui.prompt_plan_choice', lambda *args: next(choices))
    monkeypatch.setattr('penhin.cli.ui.prompt_text', lambda _: '1')
    monkeypatch.setattr('penhin.tools.builtin.shell.WORKDIR', tmp_path)
    context = context_for(tmp_path)

    class Provider(ScriptedProvider):
        def call_with_retry(self, **kwargs):
            if len(self.requests) == 1:
                assert context.planning.active and not context.planning.approved
                assert context.clarification.answers == [
                    {'question': QUESTIONS[0]['question'], 'answer': '1'},
                    {'question': QUESTIONS[1]['question'], 'answer': 'Python 3.12'},
                ]
                monkeypatch.setattr('penhin.cli.ui.prompt_plan_choice', lambda *args: (_ for _ in ()).throw(KeyboardInterrupt()))
            return super().call_with_retry(**kwargs)

    provider = Provider([call('ask_user', questions=QUESTIONS)], [call('bash', command='touch premature')], [proposal(content=PLAN)])
    run_agent_state_machine(context, build_agent_deps(provider))
    assert context.planning.awaiting == 'approval'
    assert not (tmp_path / 'premature').exists()


def test_clarification_pending_question_survives_fork(tmp_path, monkeypatch):
    from penhin.agent.context import RunContext
    from tests.test_minimal_planning import QUESTIONS
    monkeypatch.setattr('penhin.cli.ui.prompt_plan_choice', lambda *args: (_ for _ in ()).throw(KeyboardInterrupt()))
    context = context_for(tmp_path, planning=False)
    run_agent_state_machine(context, build_agent_deps(ScriptedProvider([call('ask_user', questions=QUESTIONS)])))
    fork = context.session_manager.fork(tmp_path / 'forks')
    restored = RunContext(messages=fork.build_context(), policy=context.policy, approval=context.approval, session_manager=fork)
    assert restored.clarification.questions == QUESTIONS
    assert restored.clarification.awaiting == 'question'


def test_model_creates_explores_edits_and_runs_checks(tmp_path, monkeypatch):
    for module in ('files', 'workspace', 'shell'):
        monkeypatch.setattr(f'penhin.tools.builtin.{module}.WORKDIR', tmp_path)
    context = context_for(tmp_path, planning=False)

    class Provider(ScriptedProvider):
        def call_with_retry(self, **kwargs):
            if len(self.requests) == 3:
                snapshot = json.loads(context.messages[-1]['content'][0]['content'])['data']['snapshot_id']
                self.responses = iter([
                    [call('edit', edits=[dict(path='answer.txt', snapshot_id=snapshot, old='41', new='42')])],
                    [call('bash', command="test \"$(cat answer.txt)\" = 42")],
                    [{'type': 'text', 'text': 'Verified'}],
                ])
            return super().call_with_retry(**kwargs)

    provider = Provider(
        [call('bash', command="printf '41\n' > answer.txt")],
        [call('read', path='.', pattern='*.txt')],
        [call('read', path='answer.txt')],
    )
    run_agent_state_machine(context, build_agent_deps(provider))
    results = [json.loads(b['content']) for m in context.messages if isinstance(m['content'], list)
               for b in m['content'] if b['type'] == 'tool_result']
    assert len(results) == 5 and all(r['ok'] for r in results)
    assert results[1]['data']['paths'] == ['answer.txt']
    assert (tmp_path / 'answer.txt').read_text() == '42\n'


def test_edit_rejects_newline_only_snapshot_change(tmp_path, monkeypatch):
    from penhin.tools.execution import run_tool
    from penhin.tools.registry import DEFAULT_TOOL_CATALOG
    for module in ('files', 'workspace'):
        monkeypatch.setattr(f'penhin.tools.builtin.{module}.WORKDIR', tmp_path)
    context = context_for(tmp_path, planning=False)
    target = tmp_path / 'line.txt'
    target.write_bytes(b'before\n')
    snapshot = run_tool('read', {'path': 'line.txt'}, context.policy, context.approval, context, DEFAULT_TOOL_CATALOG).result.data['snapshot_id']
    target.write_bytes(b'before\r\n')
    result = run_tool('edit', {'edits': [dict(path='line.txt', snapshot_id=snapshot, old='before', new='after')]},
                      context.policy, context.approval, context, DEFAULT_TOOL_CATALOG).result
    assert not result.ok
    assert target.read_bytes() == b'before\r\n'
