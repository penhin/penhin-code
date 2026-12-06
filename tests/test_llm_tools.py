import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from penhin_code.result import Result
from penhin_code.agent.session import CODING_TOOLS
from penhin import ToolContext, CancellationToken
import asyncio

try:
    from dotenv import dotenv_values
except ModuleNotFoundError:
    dotenv_values = None


SYSTEM = (
    "You are testing tool use. "
    "When the user asks for a specific tool, call that tool exactly once. "
    "Do not answer with text before calling the tool."
)

TOOL_PROMPTS = {
    "bash": "Call bash with command exactly `printf llm_tool_test`.",
    "read": "Call read with path exactly `README.md` and limit 1.",
    "edit": "Call edit with path `.llm_tool_test_edit.txt`, old `old`, and new `new`.",
    "ask_user": 'Call ask_user with questions [{"question":"Target?","options":["A","B","C"]}].',
}

EXECUTE_HANDLER_TOOLS = {"bash", "read", "edit"}


def text_blocks(content) -> str:
    parts = []
    for block in content:
        if isinstance(block, dict):
            if block.get("type") == "text":
                parts.append(block.get("text", ""))
        elif getattr(block, "type", None) == "text":
            parts.append(block.text)
    return "\n".join(parts)


def require_real_llm_enabled() -> bool:
    if dotenv_values is not None:
        # Real-model tests may opt into local credentials, but must not import
        # database or other product configuration into the pytest process.
        values = dotenv_values()
        for name in ("ANTHROPIC_API_KEY", "MODEL_ID", "LLM_PROVIDER"):
            if values.get(name):
                os.environ.setdefault(name, str(values[name]))

    if os.getenv("RUN_LLM_TOOL_TESTS") != "1":
        print("skipped: set RUN_LLM_TOOL_TESTS=1 to run real LLM tool tests")
        return False

    missing = [name for name in ("ANTHROPIC_API_KEY", "MODEL_ID") if not os.getenv(name)]
    if missing:
        print(f"skipped: missing {', '.join(missing)}")
        return False

    return True


def assert_registered_tool(expected_tool: str) -> None:
    tool_names = {item.name for item in CODING_TOOLS}
    if expected_tool not in tool_names:
        raise AssertionError(f"{expected_tool} is not in CODING_TOOLS")


def run_spec_handler(tool_name: str, **kwargs) -> Result:
    item = next(item for item in CODING_TOOLS if item.name == tool_name)
    result = asyncio.run(item.invoke(kwargs, ToolContext("test", "test-call", CancellationToken())))
    return Result(**result.value)


def tool_test_names() -> list[str]:
    requested = os.getenv("LLM_TOOL_TEST_NAME")
    if requested:
        return [requested]
    requested_many = os.getenv("LLM_TOOL_TEST_NAMES")
    if requested_many:
        return [name.strip() for name in requested_many.split(",") if name.strip()]
    return [item.name for item in CODING_TOOLS]


def call_expected_tool(runtime, expected_tool: str):
    from penhin.models.client import log_usage

    assert_registered_tool(expected_tool)
    messages = [
        {
            "role": "user",
            "content": TOOL_PROMPTS.get(
                expected_tool,
                f"Call the `{expected_tool}` tool now. Use valid minimal input. Do not call any other tool.",
            ),
        }
    ]
    response = runtime.call_with_retry(
        system=SYSTEM,
        messages=messages,
        tools=[item.descriptor() for item in CODING_TOOLS],
        max_tokens=256,
    )
    log_usage("llm-tool-request", response)

    tool_uses = [block for block in response.content if dict.get(block, "type") == "tool_use"]
    if len(tool_uses) != 1:
        raise AssertionError(f"expected one tool_use, got {len(tool_uses)}: {text_blocks(response.content)}")

    tool_use = tool_uses[0]
    if dict.get(tool_use, "name") != expected_tool:
        raise AssertionError(f"expected {expected_tool}, got {dict.get(tool_use, 'name')}")

    return tool_use, response, messages


def restore_handler_state() -> None:
    for path in (Path(".llm_tool_test.txt"), Path(".llm_tool_test_edit.txt")):
        path.unlink(missing_ok=True)

def execute_handler(tool_use) -> Result:
    tool_name = dict.get(tool_use, "name")
    if tool_name == "edit":
        Path(".llm_tool_test_edit.txt").write_text("old", encoding="utf-8")

    return run_spec_handler(tool_name, **dict.get(tool_use, "input", {}))


def test_llm_calls_requested_tool() -> None:
    if not require_real_llm_enabled():
        return

    from penhin_code.runtime.models import RuntimeManager

    runtime_manager = RuntimeManager()
    runtime_manager.initialize()
    runtime = runtime_manager.current()

    try:
        for expected_tool in tool_test_names():
            print(f"[llm-tool-test] requesting {expected_tool}")
            tool_use, _, _ = call_expected_tool(runtime, expected_tool)
            tool_name = dict.get(tool_use, "name")
            if tool_name in EXECUTE_HANDLER_TOOLS:
                handler_result = execute_handler(tool_use)
                if handler_result.ok is False:
                    raise AssertionError(f"{tool_name} handler failed: {handler_result.to_json()}")
    finally:
        runtime_manager.close()
        restore_handler_state()


def test_llm_calls_requested_tool_and_finishes() -> None:
    if not require_real_llm_enabled():
        return
    if os.getenv("RUN_LLM_TOOL_FINAL_TEST") != "1":
        return

    from penhin_code.runtime.models import RuntimeManager
    from penhin.models.client import log_usage

    runtime_manager = RuntimeManager()
    runtime_manager.initialize()
    runtime = runtime_manager.current()
    try:
        expected_tool = os.getenv("LLM_TOOL_TEST_NAME", "read")
        tool_use, response, messages = call_expected_tool(runtime, expected_tool)
        handler_result = run_spec_handler(tool_use["name"], **tool_use["input"])
        messages.append({"role": "assistant", "content": response.content})
        messages.append(
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": dict.get(tool_use, "id"),
                        "content": handler_result.to_json(),
                    }
                ],
            }
        )

        final_response = runtime.call_with_retry(
            system=SYSTEM,
            messages=messages,
            tools=[item.descriptor() for item in CODING_TOOLS],
            max_tokens=256,
        )
        log_usage("llm-tool-final", final_response)

        if final_response.stop_reason == "tool_use":
            raise AssertionError("expected final text after tool_result, got another tool_use")
        if not text_blocks(final_response.content).strip():
            raise AssertionError("expected non-empty final text")
    finally:
        runtime_manager.close()



def main() -> None:
    test_llm_calls_requested_tool()
    print("ok")


if __name__ == "__main__":
    main()
