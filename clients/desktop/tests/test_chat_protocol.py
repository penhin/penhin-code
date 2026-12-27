"""The embedded Python adapter shares its chat frames with Rust and the WebView."""

import json
from pathlib import Path

import pytest

from test_host import invoke


CASES = json.loads(Path(__file__).with_name("chat-protocol.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", [CASES["complete"], CASES["cancelled"]], ids=["complete", "cancelled"])
def test_chat_returns_one_authoritative_result_even_after_stop(tmp_path, case):
    command = case["request"]
    cancel = "request" if case.get("control") == {"op": "cancel"} else None
    events = invoke(tmp_path, command["op"], text=command["text"], cancel=cancel)
    start, delta, result = case["frames"]
    session = events[0]["session"]
    assert events[:-1] == [{**start, "session": session}, delta]
    saved = events[-1]
    assert saved["session"] == session
    for key in ("type", "status", "request", "cancelled"):
        assert saved[key] == result[key]
    turn, = saved["turns"]
    assert result["turns"][0].items() <= turn.items()
    assert invoke(tmp_path, "read", session=session)[-1]["status"] == saved["status"]


@pytest.mark.parametrize("command", CASES["invalidRequests"], ids=lambda command: command["op"])
def test_ambiguous_requests_are_rejected_before_execution(tmp_path, command):
    op = command["op"]
    if op == "reply":
        saved = invoke(tmp_path, "run", text="write")[-1]
        command = {**command, "session": saved["session"], "request": saved["request"]["id"]}
    elif op == "continue":
        saved = invoke(tmp_path, "run", text="pause", cancel="request")[-1]
        command = {**command, "session": saved["session"]}
    fields = {key: value for key, value in command.items() if key != "op"}
    events = invoke(tmp_path, op, **fields)
    assert not (tmp_path / "note.txt").exists()
    assert [event["type"] for event in events] == ["error"]
    assert events[0]["message"]
    if op == "run":
        assert not invoke(tmp_path, "list")[-1]["sessions"]
    else:
        assert invoke(tmp_path, "read", session=saved["session"])[-1]["status"] == saved["status"]
