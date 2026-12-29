"""The embedded Python adapter shares its chat frames with Rust and the WebView."""

import json
from pathlib import Path
import runpy
from threading import Event

import pytest

from test_host import HOST, invoke


CASES = json.loads(Path(__file__).with_name("chat-protocol.json").read_text(encoding="utf-8"))


def running_chat(tmp_path, monkeypatch, response, *, controls=None):
    from penhin import ModelClient
    from penhin_code import config, models
    from tests.helpers import Provider, text

    case = CASES["steering"]
    started, drained, done = Event(), Event(), Event()

    class Pipe:
        lines = [json.dumps(item) + "\n" for item in controls or [case["control"]]]

        def readline(self):
            if self.lines:
                assert started.wait(5)
                return self.lines.pop(0)
            drained.set()
            done.wait(5)
            return ""

    def reading(_):
        started.set()
        assert drained.wait(3)
        return response

    provider = Provider(reading, text("done"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path / ".penhin")
    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(config, "ENV_FILE", tmp_path / ".env")
    monkeypatch.setattr(models, "auth_service", lambda: None)
    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider_id, model, **kw: ModelClient(provider, model, provider_id=provider_id)
    ))
    dispatch = runpy.run_path(str(HOST))["dispatch"]
    try:
        result = dispatch({**case["request"], "provider": "openai", "model": "offline"}, Pipe())
    finally:
        done.set()
    return result, provider.requests


def test_running_chat_accepts_one_update_without_another_request(tmp_path, monkeypatch, capsys):
    from tests.helpers import text

    case = CASES["steering"]
    result, requests = running_chat(tmp_path, monkeypatch, text("reading"), controls=[case["control"]] * 2)
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    start, *progress, final = case["frames"]
    assert events == [{**start, "session": result["session"]}, *progress]
    assert len(requests) == 2
    assert requests[-1].messages[-1] == {"role": "user", "content": case["control"]["text"]}
    turn, = result["turns"]
    assert final["turns"][0].items() <= turn.items()
    assert invoke(tmp_path, "read", session=result["session"])[-1]["turns"] == [turn]


def test_priority_update_stops_an_unapproved_write(tmp_path, monkeypatch):
    from tests.helpers import call

    control = {**CASES["steering"]["control"], "urgent": True}
    result, requests = running_chat(
        tmp_path, monkeypatch, call("write", {"path": "new.txt", "content": "no"}), controls=[control],
    )
    assert result["status"] == "complete" and not (tmp_path / "new.txt").exists()
    assert requests[-1].messages[-1]["content"] == control["text"]
    step, update, _ = result["turns"][0]["blocks"]
    assert step["status"] == "skipped" and update["id"] == control["id"]


def test_recall_only_removes_an_uncommitted_update(tmp_path, monkeypatch, capsys):
    from tests.helpers import text

    control = {**CASES["steering"]["control"], "urgent": True}
    recall = {"op": "recall", "id": control["id"]}
    result, requests = running_chat(
        tmp_path, monkeypatch, text("done"), controls=[control, recall, recall, control],
    )
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [e for e in events if e["type"] == "recalled"] == [{"type": "recalled", "id": control["id"]}]
    assert result["status"] == "complete" and len(requests) == 1
    assert result["turns"][0]["blocks"] == [{"type": "text", "text": "done"}]


def test_pending_update_follows_explicit_approval_across_desktop_processes(tmp_path, monkeypatch):
    from tests.helpers import call

    control = CASES["steering"]["control"]
    waiting, requests = running_chat(tmp_path, monkeypatch, call("write", {"path": "new.txt", "content": "ok"}))
    assert len(requests) == 1
    assert waiting["request"]["kind"] == "tool_approval" and not (tmp_path / "new.txt").exists()
    assert waiting["pending_steering"] == [control["id"]]
    update = {k: v for k, v in control.items() if k != "op"}
    fields = dict(session=waiting["session"], request=waiting["request"]["id"], steering=[update])
    assert invoke(tmp_path, "reply", **fields)[-1]["type"] == "error"
    assert not (tmp_path / "new.txt").exists()
    events = invoke(tmp_path, "reply", decision="approve", **fields)
    assert (tmp_path / "new.txt").read_text() == "ok"
    assert [e["ids"] for e in events if e["type"] == "steering"] == [[control["id"]]]
    turn, = events[-1]["turns"]
    assert [b["type"] for b in turn["blocks"]] == ["step", "steering", "text"]
    assert turn["blocks"][1]["text"] == control["text"]


def test_pending_update_is_neither_a_question_answer_nor_a_grant(tmp_path, monkeypatch):
    from tests.helpers import call

    question = call("ask_user", {"questions": [{"question": "Which target?", "options": ["A", "B"]}]})
    waiting, requests = running_chat(tmp_path, monkeypatch, question)
    assert len(requests) == 1 and waiting["request"]["kind"] == "question"
    control = CASES["steering"]["control"]
    assert waiting["pending_steering"] == [control["id"]]
    fields = dict(session=waiting["session"], steering=[{k: v for k, v in control.items() if k != "op"}])
    request = waiting["request"]["id"]
    assert invoke(tmp_path, "reply", request=request, decision="approve", **fields)[-1]["type"] == "error"
    assert invoke(tmp_path, "reply", request="stale", text="1", **fields)[-1]["type"] == "error"
    result = invoke(tmp_path, "reply", request=request, text="1", **fields)[-1]
    assert result["status"] == "complete"
    turn, = result["turns"]
    assert [b["id"] for b in turn["blocks"] if b["type"] == "steering"] == [control["id"]]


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
