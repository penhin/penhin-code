from penhin_code.agent.session import Session
from penhin_code.agent.runner import AgentRunner
from tests.test_minimal_planning import ScriptedProvider, call
from penhin_code.result import Result
from penhin_code.tools.catalog import ToolCatalog
from penhin_code.tools.execution import ApprovalFlow, PermissionPolicy, run_tool
from penhin_code.tools.catalog import ToolCategory, ToolSpec


def test_default_session_catalog_hides_and_rejects_retired_model_tools(tmp_path, monkeypatch):
    import json
    from penhin_code.plugins.bootstrap import plugin_runtime_for_session
    from penhin_code.tools.execution import runtime_permission_setup

    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    runtime = plugin_runtime_for_session(cwd=tmp_path)
    policy, approval = runtime_permission_setup("full-access")
    context = Session(messages=[], policy=policy, approval=approval)

    provider = ScriptedProvider(
        [call("compact"), call("plan")], [{"type": "text", "text": "done"}],
    )
    with_runner = AgentRunner(context, provider, plugins=runtime)
    try:
        with_runner.run()
        assert {tool["name"] for tool in provider.requests[0]["tools"]} == {"read", "edit", "bash", "ask_user"}
        results = next(message["content"] for message in context.messages
                       if isinstance(message["content"], list) and message["content"][0]["type"] == "tool_result")
        assert json.loads(results[0]["content"])["meta"]["code"] == "unknown_tool"
        assert json.loads(results[1]["content"])["meta"]["code"] == "unknown_tool"
        assert not context.planning.active
    finally:
        with_runner.close()


def echo(value: str) -> Result:
    return Result.success(value)


def test_injected_catalog_limits_execution_to_its_own_specs() -> None:
    catalog = ToolCatalog([
        ToolSpec(
            name="plugin_echo",
            description="Echo a plugin value.",
            input_schema={"type": "object", "properties": {"value": {"type": "string"}}, "required": ["value"]},
            category=ToolCategory.readonly,
            handler=echo,
        ),
    ])
    policy = PermissionPolicy(allow={"plugin_echo", "read"})

    result = run_tool("plugin_echo", {"value": "hello"}, policy, catalog=catalog)
    absent_builtin = run_tool("read", {"path": "README.md"}, policy, catalog=catalog)

    assert result.result.ok is True
    assert result.result.message == "hello"
    assert absent_builtin.result.meta["code"] == "unknown_tool"


def test_agent_schema_and_tool_calls_share_an_injected_catalog() -> None:
    catalog = ToolCatalog([
        ToolSpec(
            name="plugin_echo",
            description="Echo a plugin value.",
            input_schema={"type": "object", "properties": {"value": {"type": "string"}}, "required": ["value"]},
            category=ToolCategory.readonly,
            handler=echo,
        ),
    ])
    context = Session(
        messages=[],
        policy=PermissionPolicy(allow={"plugin_echo"}),
        approval=ApprovalFlow.preapproved(set()),
    )
    model = ScriptedProvider([call("plugin_echo", value="ok")], [{"type": "text", "text": "done"}])
    AgentRunner(context, model, catalog=catalog).run()
    results = next(message["content"] for message in context.messages
                   if isinstance(message["content"], list) and message["content"][0]["type"] == "tool_result")
    assert '"message": "ok"' in results[0]["content"]
    assert all([tool["name"] for tool in request["tools"]] == ["plugin_echo"] for request in model.requests)


def test_retired_tools_are_unavailable_even_through_default_execution():
    from penhin_code.tools.registry import DEFAULT_TOOL_CATALOG

    retired = {
        'task', 'verify', 'compact', 'snip', 'enter_plan', 'exit_plan',
        'agent_job_start', 'agent_job_show', 'agent_job_list', 'agent_job_cancel',
        'agent_job_wait', 'agent_artifact_show', 'agent_plan_create',
        'agent_dag_show', 'agent_dag_finalize', 'integration_start',
        'integration_show', 'integration_verify', 'write', 'list', 'glob',
        'search', 'workspace', 'load_skill', 'edit_batch',
    }
    assert DEFAULT_TOOL_CATALOG.names() == {'read', 'edit', 'bash', 'ask_user'}
    for name in retired:
        result = run_tool(name, {}, PermissionPolicy(allow={name})).result
        assert result.meta['code'] == 'unknown_tool'
