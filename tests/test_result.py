import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from penhin_code.result import Result
from penhin_code.tools.coding import core_result


def test_result_json() -> None:
    data = json.loads(Result.success("hello", data={"value": 1}).to_json())
    assert data["ok"] is True
    assert data["message"] == "hello"
    assert data["data"] == {"value": 1}
    assert data["error"] == ""

    failed = Result.failure("broken", code="test_error")
    failed_data = json.loads(failed.to_json())
    assert failed.ok is False
    assert failed.error == "broken"
    assert failed_data["ok"] is False
    assert failed_data["meta"]["code"] == "test_error"


def test_result_summary_reports_sizes_without_content() -> None:
    result = Result.success("secret output", data={"value": 1}, cached=True)
    summary = result.summary()

    assert summary == {
        "message_chars": len("secret output"),
        "error_chars": 0,
        "data_type": "dict",
        "meta_keys": ["cached"],
    }
    assert "secret output" not in json.dumps(summary)


def test_native_tool_mapping_preserves_codes_references_and_bounded_payloads() -> None:
    result = Result.failure(
        "command failed", code="process_failed",
        data={"stdout": "x" * 60_000, "output": "output:stdout-1"},
        exit_code=2,
    )
    native = core_result(result)
    assert native.error == "process_failed"
    assert native.value == json.loads(result.to_json())
    assert native.value["data"]["output"] == "output:stdout-1"
    assert native.value["data"]["stdout"].endswith("truncated 10000 chars")
