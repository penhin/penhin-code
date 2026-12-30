"""Exercise the embedded desktop protocol against real stores and an offline model."""

import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Timer

import pytest
from penhin import Session
from penhin_code.agent.session import session_store


HOST = Path(__file__).resolve().parents[1] / "host.py"
EXTERNAL_012 = os.getenv("PENHIN_TEST_PYTHON_012")
HOST_PYTHONS = [sys.executable]
HOST_PAIRS = [(sys.executable, sys.executable)]
if EXTERNAL_012:
    HOST_PYTHONS.append(EXTERNAL_012)
    HOST_PAIRS.extend([(EXTERNAL_012, sys.executable), (sys.executable, EXTERNAL_012)])
PIXEL = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/aL8AAAAASUVORK5CYII="
NETWORK_GUARD = r"""
import socket, sys
def prohibit_network(event, args):
    if event not in ("socket.connect", "socket.getaddrinfo", "urllib.Request"):
        return
    # On Windows asyncio uses a loopback socket pair to wake its event loop.
    # Keep blocking even loopback connections made by application code.
    pair = getattr(socket, "_fallback_socketpair", None)
    if (sys.platform == "win32" and event == "socket.connect" and pair
            and sys._getframe(1).f_code is pair.__code__ and args[1][0] == "127.0.0.1"):
        return
    raise RuntimeError("Network access in offline test")
sys.addaudithook(prohibit_network)
"""
OFFLINE = r"""
import json, os
from importlib.metadata import version
from types import SimpleNamespace
from uuid import uuid4
from penhin import AuthenticationRequired, FileSessionStore, ModelClient
from penhin.cancellation import current_cancellation
from penhin.models import LLMResponse, LLMUsage
from penhin_code import models
from penhin_code.tools import shell

if os.getenv("EXPECT_PENHIN_012"):
    assert version("penhin") == "0.1.2"

run_bash = shell.run_bash
def fixture_command(command, *args, **kwargs):
    assert command in {"echo checked", "echo later>state.txt", "exit 7", "echo private-argument >> from-shell.txt",
                       "echo example-key private-output"}
    return run_bash(command, *args, **kwargs)
shell.run_bash = fixture_command

class Offline:
    retry_errors = ()
    def __init__(self, provider):
        self.provider = provider
        self.client = SimpleNamespace(
            responses=SimpleNamespace(create=lambda **kw: kw["input"][-1]["content"][1]["image_url"]),
            messages=SimpleNamespace(stream=lambda **kw: kw["messages"][-1]["content"][1]["source"]["data"]),
            models=SimpleNamespace(generate_content_stream=lambda **kw: kw["contents"][-1].parts[1].inline_data.data),
            stream=lambda **kw: kw["json"]["input"][-1]["content"][1]["image_url"],
        )
    def create_message(self, request):
        assert not request.tools and not request.continuation
        assert len(request.messages) == 1
        try:
            prompt = json.loads(request.messages[0]["content"])
        except json.JSONDecodeError:
            prompt = None
        answer = "离线摘要"
        if isinstance(prompt, dict) and "question" in prompt:
            assert "private" not in prompt["transcript"]
            answer = "旁问答复：" + prompt["question"]
            if '"prompt"' in prompt["question"]:
                assert '"reminder"' not in prompt["question"]
                answer = json.dumps({"prompt": "Which tests should I run next?"})
        return LLMResponse([{"type": "text", "text": answer}], "end_turn",
                           LLMUsage(input_tokens=29, output_tokens=7))
    def stream_message(self, request, callback):
        last = request.messages[-1]["content"]
        if request.model == "vision":
            from penhin.providers import openai, anthropic, gemini
            if hasattr(request, "images"):
                assert isinstance(self.client, SimpleNamespace)
                assert set(request.images) == {len(request.messages) - 1}
                assert "[Penhin 图片" not in last
            if self.provider == "openai":
                image = self.client.responses.create(**openai.request_kwargs(request))
            elif self.provider == "openai-codex":
                image = self.client.stream(json=openai.codex_request_body(request))
            elif self.provider == "anthropic":
                image = self.client.messages.stream(**anthropic.request_kwargs(request))
            else:
                image = self.client.models.generate_content_stream(**gemini.request_kwargs(request))
            assert image.startswith(b"\x89PNG") if isinstance(image, bytes) else "iVBORw0KG" in image
            assert "iVBORw0KG" not in str(request.messages)
        if last == "ordered":
            callback("先检查。")
            response = self.tool("read", {"path": "absent.txt"})
            response.content.insert(0, {"type": "text", "text": "先检查。"})
            return response
        if last == "write":
            return self.tool("write", {"path": "note.txt", "content": "hello\n"})
        if last == "privacy":
            return self.tool("write", {"path": "example-key.txt", "content": "private-body\n"})
        if isinstance(last, list) and request.messages[-3]["content"] == "privacy":
            return self.tool("bash", {"command": "echo example-key private-output"})
        prompt = next(m["content"] for m in reversed(request.messages)
                      if m["role"] == "user" and isinstance(m["content"], str))
        if prompt in ("check then change", "check then edit", "revert", "shell only"):
            results = [b for m in request.messages if isinstance(m["content"], list)
                       for b in m["content"] if b["type"] == "tool_result"]
            n = len(results)
            if prompt == "shell only" and last == prompt:
                return self.tool("bash", {"command": "echo private-argument >> from-shell.txt"})
            if prompt.startswith("check then"):
                if n == 0:
                    return self.tool("write", {"path": "state.txt", "content": "ready\n"})
                if n == 1:
                    return self.tool("bash", {"command": "echo checked"})
                if n == 2 and prompt == "check then edit":
                    return self.tool("write", {"path": "extra.txt", "content": "later\n"})
                if n in (2, 3):
                    return self.tool("bash", {"command": "echo later>state.txt" if n == 2 else "exit 7"})
            if prompt == "revert":
                if n == 0:
                    return self.tool("read", {"path": "note.txt"})
                if n in (1, 2):
                    data = json.loads(last[0]["content"])["value"]["data"]
                    snapshot = (data if n == 1 else data["change_set"][0])["snapshot_id"]
                    old, new = ("draft", "final") if n == 1 else ("final", "draft")
                    return self.tool("edit", dict(path="note.txt", old=old, new=new, snapshot_id=snapshot))
        if last == "batch":
            return self.tool("edit", {"creates": [
                {"path": path, "content": "test"} for path in ("a", "b")
            ]})
        if last in ("replace", "mixed"):
            return self.tool("read", {"path": "note.txt"})
        if isinstance(last, list) and last[0].get("tool_name") == "read" and not last[0].get("is_error"):
            snapshot = json.loads(last[0]["content"])["value"]["data"]["snapshot_id"]
            target = {"path": "note.txt", "snapshot_id": snapshot}
            if request.messages[-3]["content"] == "replace":
                return self.tool("write", {**target, "content": "replacement\n"})
            return self.tool("edit", {
                "edits": [{**target, "old": word, "new": word.upper()} for word in ("one", "two")],
                "creates": [{"path": "new.txt", "content": "created"}],
            })
        if last == "shell":
            return self.tool("bash", {"command": "printf '" + "x" * 12000 + " example-key' > rejected.txt\npwd"})
        if last == "question":
            return self.tool("ask_user", {"questions": [{"question": "目标？", "options": ["A", "B"]}]})
        if last == "offline" and not os.getenv("RESUME"):
            raise RuntimeError("simulated provider outage")
        if last == "pause" and not os.getenv("RESUME"):
            callback("started")
            current_cancellation().wait(5)
        answer = "完成"
        if isinstance(last, list):
            answer = json.loads(last[0]["content"])["error"] or answer
        if last == "split":
            answer = "example-key"
            callback("example-")
            callback("key")
        else:
            callback(answer)
        return LLMResponse([
            {"type": "reasoning", "text": "private"},
            {"type": "text", "text": answer},
        ], "end_turn", LLMUsage(input_tokens=125, output_tokens=17, cache_read_input_tokens=36))
    def tool(self, name, args):
        return LLMResponse([{"type": "tool_use", "id": uuid4().hex, "name": name, "input": args}],
                            "tool_use", LLMUsage())

if os.getenv("FAIL_STORE"):
    save = FileSessionStore.save
    def fail(self, state, **kw):
        if state.messages and state.messages[-1]["role"] == "user":
            raise OSError("test store failed")
        return save(self, state, **kw)
    FileSessionStore.save = fail
models.auth_service = lambda: None
def connect(provider, model, **kw):
    if model == "missing":
        raise AuthenticationRequired("Authentication required")
    return ModelClient(Offline(provider), model, provider_id=provider)
ModelClient.connect = staticmethod(connect)
import runpy, sys
runpy.run_path(sys.argv[1], run_name="__main__")
"""


def invoke(workspace, op, /, *, cancel=None, fail=False, home=None, python=sys.executable, **fields):
    command = json.dumps({"op": op, **fields}, ensure_ascii=False)
    if cancel == "immediate":
        command += '\n{"op":"cancel"}'
    home = str(home or workspace)
    env = dict(HOME=home, USERPROFILE=home, PATH=os.environ["PATH"],
               LLM_PROVIDER="openai", MODEL_ID="offline", TEST_SECRET="example-key")
    if python == EXTERNAL_012:
        env["EXPECT_PENHIN_012"] = "1"
    if op == "continue":
        env["RESUME"] = "1"
    if fail:
        env["FAIL_STORE"] = "1"
    with subprocess.Popen(
        [python, "-I", "-B", "-X", "utf8", "-u", "-c", OFFLINE, str(HOST)],
        cwd=workspace, env={**os.environ, **env},
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, encoding="utf-8",
    ) as process:
        timer = Timer(12, process.kill)
        timer.start()
        try:
            process.stdin.write(command + "\n")
            process.stdin.flush()
            events = []
            for line in process.stdout:
                event = json.loads(line)
                if cancel in ("request", "eof") and event["type"] == "delta":
                    if cancel == "eof":
                        process.stdin.close()
                    else:
                        process.stdin.write('{"op":"cancel"}\n')
                        process.stdin.flush()
                events.append(event)
            assert process.wait() == 0
        finally:
            timer.cancel()
    return events


def set_permissions(home, mode):
    config = home / ".penhin" / "config.json"
    config.parent.mkdir(exist_ok=True)
    config.write_text(json.dumps({"permission_mode": mode}), encoding="utf-8")


def test_usage_history_counts_only_new_responses(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    args = {"home": tmp_path, "text": "hello"}
    result = invoke(first, "run", **args)[-1]
    invoke(first, "read", home=tmp_path, session=result["session"])
    invoke(second, "run", **args)
    history, = invoke(first, "usage_history", home=tmp_path, workspace=True)
    local, = history["rows"]
    assert history["provider_names"][local["provider"]] == "OpenAI"
    assert local["model"] == "offline" and local["requests"] == 1
    assert (local["input_tokens"], local["output_tokens"], local["cache_read_input_tokens"]) == (125, 17, 36)
    total, = invoke(first, "usage_history", home=tmp_path)[0]["rows"]
    assert total["requests"] == 2 and total["output_tokens"] == 34


@pytest.mark.parametrize("mode", ["auto-review", "full-access"])
def test_ordinary_create_respects_saved_permissions(tmp_path, mode):
    set_permissions(tmp_path, mode)
    workspace = tmp_path / "project"
    workspace.mkdir()
    catalog, = invoke(workspace, "list", home=tmp_path)
    assert catalog["permission"] == mode
    result = invoke(workspace, "run", home=tmp_path, text="write")[-1]
    assert result["permission"] == mode
    assert result["status"] == "complete" and result["request"] is None
    assert (workspace / "note.txt").read_text() == "hello\n"
    assert result["turns"][0]["files"] == [["note.txt", 1, 0]]


def test_changed_permissions_do_not_answer_saved_requests(tmp_path):
    set_permissions(tmp_path, "invalid")
    waiting = invoke(tmp_path, "run", text="write")[-1]
    assert waiting["permission"] == "default" and waiting["status"] == "waiting"
    set_permissions(tmp_path, "full-access")
    pending = invoke(tmp_path, "read", session=waiting["session"])[-1]
    assert pending["permission"] == "full-access" and pending["request"] == waiting["request"]
    assert not (tmp_path / "note.txt").exists()
    invoke(tmp_path, "reply", session=waiting["session"], request=pending["request"]["id"], decision="deny")
    assert not (tmp_path / "note.txt").exists()


@pytest.mark.parametrize("decision", ["approve", "deny"])
@pytest.mark.parametrize(("writer", "reader"), HOST_PAIRS)
def test_tool_decision_survives_restart(tmp_path, decision, writer, reader):
    first = invoke(tmp_path, "run", text="write", python=writer)
    waiting = first[-1]
    assert waiting["status"] == "waiting"
    session = first[0]["session"]
    fields = dict(session=session, request=waiting["request"]["id"])
    assert waiting["request"]["kind"] == "tool_approval"
    assert waiting["request"]["action"] == "create"
    assert waiting["request"]["paths"] == ["note.txt"]
    assert waiting["request"]["preview_stats"] == {"files": 1, "added": 1, "removed": 0}
    assert waiting["request"]["tool"] == "write" and waiting["request"]["command"] == ""
    assert waiting["turns"][0]["blocks"][-1]["status"] == "waiting"
    assert invoke(tmp_path, "list", python=reader)[-1]["sessions"][0]["status"] == "waiting"
    assert "+hello" in waiting["request"]["message"]
    assert waiting["request"] == invoke(tmp_path, "read", python=reader, session=session)[-1]["request"]
    assert invoke(tmp_path, "reply", python=reader, **fields, text="approve")[-1]["type"] == "error"
    assert not (tmp_path / "note.txt").exists()
    events = invoke(tmp_path, "reply", python=reader, **fields, decision=decision)
    result = events[-1]
    assert result["status"] == "complete"
    reopened = invoke(tmp_path, "read", python=writer, session=session)[-1]
    if writer != reader:
        # Legacy packages cannot project the title origin or the elapsed time.
        for snapshot in (result, reopened):
            assert snapshot.pop("title_source", "fallback") == "fallback"
            elapsed = snapshot["turns"][0]["task"].pop("elapsed_ms", None)
            assert elapsed is None or type(elapsed) is int and elapsed >= 0
    assert result == reopened
    assert invoke(tmp_path, "reply", python=writer, **fields, decision="approve")[-1]["type"] == "error"
    turn, = result["turns"]
    assert "private" not in str(events)
    if decision == "approve":
        assert turn["blocks"][0]["status"] == "done"
        assert (tmp_path / "note.txt").read_text() == "hello\n"
        assert turn["files"] == [["note.txt", 1, 0]]
        assert "hello" not in str(events)
    else:
        assert turn["blocks"][0]["status"] == "denied"
        assert not (tmp_path / "note.txt").exists()
        assert turn["files"] == []
        assert "已拒绝" in turn["steps"][0]


@pytest.mark.parametrize(("tool", "decision", "outcome"), [
    ("write", "approve", "done"), ("write", "deny", "denied"), ("edit", "approve", "error"),
])
def test_resume_penhin_012_approval(tmp_path, tool, decision, outcome):
    # Frozen base, delta and report from Code v0.1.2 (edit) and 19ea2bf (write).
    # Preserve the original tool fingerprints, relocating only the workspace.
    path = Path(__file__).with_name("fixtures") / f"penhin-0.1.2-{tool}.json"
    saved = json.loads(path.read_bytes())
    base, checkpoint = saved["base"], saved["checkpoint"]
    base["metadata"]["workspace"] = str(tmp_path.resolve())
    session, report = base["id"], base["metadata"]["coding_report"]
    directory = tmp_path / ".penhin" / "core-sessions" / session
    reports = tmp_path / ".penhin" / "reports" / session
    directory.mkdir(parents=True)
    reports.mkdir(parents=True)
    (reports / f"{report}.json").write_text(json.dumps(saved["report"]), encoding="utf-8")
    original = {}
    for state in (base, checkpoint):
        file = directory / f"{state['revision']}.json"
        original[file] = json.dumps(state).encode()
        file.write_bytes(original[file])
    head = directory / ".head"
    head.write_text(str(checkpoint["revision"]), encoding="ascii")

    pending = invoke(tmp_path, "read", session=session)[-1]
    request = checkpoint["updates"]["waiting"]["id"]
    assert pending["status"] == "waiting" and pending["request"]["id"] == request
    assert pending["request"]["paths"] == ["note.txt"] and not (tmp_path / "note.txt").exists()
    assert head.read_text() == str(checkpoint["revision"])
    fields = dict(session=session, request=request, decision=decision)
    result = invoke(tmp_path, "reply", **fields)[-1]
    assert result["status"] == "complete" and result["request"] is None
    turn, = result["turns"]
    assert turn["blocks"][0]["status"] == outcome
    if tool == "edit":
        assert turn["text"][0].startswith("tool_changed")
    revision = head.read_bytes()
    assert invoke(tmp_path, "reply", **fields)[-1]["type"] == "error"
    assert invoke(tmp_path, "read", session=session)[-1] == result
    assert head.read_bytes() == revision
    assert all(file.read_bytes() == contents for file, contents in original.items())
    if outcome == "done":
        assert (tmp_path / "note.txt").read_text() == "hello\n"
    else:
        assert not (tmp_path / "note.txt").exists()


def test_batch_does_not_invent_per_file_counts(tmp_path):
    waiting = invoke(tmp_path, "run", text="batch")[-1]
    assert waiting["request"]["action"] == "create"
    assert waiting["request"]["paths"] == ["a", "b"]
    assert waiting["request"]["preview_stats"] == {"files": 2, "added": 2, "removed": 0}
    assert "added" not in waiting["request"] and "removed" not in waiting["request"]
    result = invoke(tmp_path, "reply", session=waiting["session"],
                    request=waiting["request"]["id"], decision="approve")[-1]
    assert result["turns"][0]["files"] == [["a", None, None], ["b", None, None]]


@pytest.mark.parametrize(("text", "action", "paths", "stats"), [
    ("replace", "replace", ["note.txt"], {"files": 1, "added": 1, "removed": 1}),
    ("mixed", "edit", ["new.txt", "note.txt"], {"files": 2, "added": 2, "removed": 1}),
])
def test_approval_uses_saved_targets_without_reopening_files(tmp_path, text, action, paths, stats):
    note = tmp_path / "note.txt"
    note.write_text("one two\n")
    waiting = invoke(tmp_path, "run", text=text)[-1]
    request = waiting["request"]
    assert request["action"] == action and sorted(request["paths"]) == paths
    assert request["preview_stats"] == stats
    assert "snapshot_id" not in str(request) and "arguments" not in request
    note.write_text("changed since preview\n")
    assert invoke(tmp_path, "read", session=waiting["session"])[-1]["request"] == request


def test_saved_approval_stays_answerable_without_valid_preview_stats(tmp_path):
    waiting = invoke(tmp_path, "run", text="batch")[-1]
    session = waiting["session"]
    expected = waiting["request"]
    stats = expected.pop("preview_stats")
    assert expected["message"].startswith("2 file(s), +2 / -0: a, b\n\n")
    store = session_store(tmp_path)
    for invalid in ({**stats, "added": "private"}, {**stats, "removed": False},
                    {**stats, "files": 1}, {"files": 2}, None):
        state = store.load(session)
        if invalid is None:  # A checkpoint written before the optional field existed.
            del state.waiting.payload["preview_stats"]
        else:
            state.waiting.payload["preview_stats"] = invalid
        state.revision += 1
        store.save(state, expected_revision=state.revision - 1)
        assert invoke(tmp_path, "read", session=session)[-1]["request"] == expected
    result = invoke(tmp_path, "reply", session=session, request=expected["id"], decision="approve")[-1]
    assert result["status"] == "complete" and result["turns"][0]["files"] == [["a", None, None], ["b", None, None]]


def test_shell_approval_has_complete_redacted_command_and_can_be_declined(tmp_path):
    waiting = invoke(tmp_path, "run", text="shell")[-1]
    request = waiting["request"]
    assert request["tool"] == "bash" and request["action"] == "command"
    assert request["paths"] == [] and "example-key" not in str(request)
    assert request["command"] == "printf '" + "x" * 12000 + " <redacted>' > rejected.txt\npwd"
    fields = dict(session=waiting["session"], request=request["id"])
    stopped = invoke(tmp_path, "reply", **fields, decision="deny", cancel="immediate")[-1]
    assert stopped["cancelled"] and stopped["request"] == request
    denied = invoke(tmp_path, "reply", **fields, decision="deny")[-1]
    assert denied["status"] == "complete" and denied["request"] is None
    assert not (tmp_path / "rejected.txt").exists()


def test_multiple_turns_keep_file_changes_with_their_request(tmp_path):
    first = invoke(tmp_path, "run", text="write")[-1]
    session = first["session"]
    invoke(tmp_path, "reply", session=session, request=first["request"]["id"], decision="approve")
    second = invoke(tmp_path, "run", session=session, text="question")[-1]
    assert second["request"]["kind"] == "question"
    result = invoke(tmp_path, "reply", session=session, request=second["request"]["id"], text="1")[-1]
    edit, question = result["turns"]
    assert edit["files"] == [["note.txt", 1, 0]]
    assert question["files"] == [] and question["text"] == ["完成"]
    assert edit["task"]["status"] == question["task"]["status"] == "complete"
    assert edit["task"]["id"] == first["turns"][0]["task"]["id"]
    assert edit["task"]["id"] != question["task"]["id"]
    assert edit["task"]["changes"] == [
        {"path": "note.txt", "operation": "created", "preexisting_change": None}
    ]
    assert question["task"]["changes"] == []
    (tmp_path / "note.txt").unlink()
    assert invoke(tmp_path, "read", session=session)[-1]["turns"] == [edit, question]


@pytest.mark.parametrize(("prompt", "comparison"), [("check then change", "changed"), ("check then edit", "before_edit")])
def test_commands_belong_to_their_invocation_and_task_snapshot(tmp_path, prompt, comparison):
    set_permissions(tmp_path, "full-access")
    events = invoke(tmp_path, "run", text=prompt)
    result = events[-1]
    turn, = result["turns"]
    steps = [b for b in turn["blocks"] if b.get("tool") == "bash"]
    live = [e for e in events if e.get("tool") == "bash" and e["status"] != "running"]
    assert [e["command"]["exit_code"] for e in live] == [0] * (len(steps) - 1) + [7]
    assert all(e["command"]["comparison"] == "unknown" for e in live)
    assert steps[0]["command"] == {"number": 1, "exit_code": 0, "comparison": comparison}
    assert steps[-1]["command"] == {"number": len(steps), "exit_code": 7, "comparison": "same"}
    assert steps[-1]["status"] == "error"
    assert turn["task"]["status"] == "complete"
    assert "echo checked" not in str(events) and "stdout" not in str(events)
    later = invoke(tmp_path, "run", text="shell only", session=result["session"])[-1]
    first, second = later["turns"]
    assert first == turn
    assert second["files"] == []
    assert [c["path"] for c in second["task"]["changes"]] == ["from-shell.txt"]
    assert second["blocks"][0]["command"] == {"number": 1, "exit_code": 0, "comparison": "unknown"}
    assert "private-argument" not in str(later)
    assert invoke(tmp_path, "read", session=result["session"])[-1]["turns"] == later["turns"]


def test_embedded_script_can_resume_with_an_older_session_api(tmp_path):
    import runpy
    from types import SimpleNamespace

    execute = runpy.run_path(str(HOST))["execute"]
    saved = SimpleNamespace(status="interrupted")
    legacy = SimpleNamespace(
        conversation=lambda: saved, can_start_task=False, unfinished=True,
        input_request=None, run=lambda: "continued",
    )
    with pytest.raises(ValueError, match="核对"):
        execute(legacy, {"op": "continue"}, tmp_path)
    saved.status = "waiting"
    legacy.input_request = object()
    with pytest.raises(ValueError, match="没有可继续"):
        execute(legacy, {"op": "continue"}, tmp_path)
    saved.status = "pending"
    legacy.input_request = None
    assert execute(legacy, {"op": "continue"}, tmp_path) == "continued"


def test_elapsed_time_only_projects_safe_integer_milliseconds():
    import runpy

    task = runpy.run_path(str(HOST))["task_details"]
    assert "elapsed_ms" not in task({})
    for invalid in (None, False, -1, 2**53, 1.5, "200"):
        assert "elapsed_ms" not in task({"elapsed_ms": invalid})
    for elapsed in (0, 500, 2**53 - 1):
        assert task({"elapsed_ms": elapsed}) == {"status": "unknown", "changes": None, "elapsed_ms": elapsed}


def test_embedded_script_accepts_external_host_without_report_projections(monkeypatch):
    import runpy
    from penhin_code.agent import report

    for name in ("file_facts", "match_command"):
        monkeypatch.delattr(report, name, raising=False)
    adapter = runpy.run_path(str(HOST))
    changes = [{"path": "note.txt", "operation": "created", "preexisting_change": None}]
    task = adapter["task_details"]
    assert task({"status": "complete", "changes": changes})["changes"] == changes
    assert task({"status": "complete", "changes": []})["changes"] == []
    assert task({"status": "pending", "changes": changes})["changes"] is None
    assert task({"status": "complete", "changes": [*changes, {}]})["changes"] is None
    step = adapter["finished_step"]
    command = {"number": 2, "comparison": "changed", "exit_code": 7}
    recorded = {**command, "outputs": ["private output"]}
    assert step("id", "bash", {}, "failed", {}, recorded)["command"] == command
    assert step("id", "bash", {}, None, {"data": {"returncode": 0}}, command)["command"] == {
        "exit_code": 0, "comparison": "unknown",
    }


def test_partial_report_preserves_tool_exits_and_later_command_number(tmp_path):
    set_permissions(tmp_path, "full-access")
    saved = invoke(tmp_path, "run", text="check then change")[-1]
    session = saved["session"]
    task = saved["turns"][0]["task"]
    report = tmp_path / ".penhin" / "reports" / session / (task["id"] + ".json")
    payload = json.loads(report.read_text(encoding="utf-8"))
    payload["changes"].append({"path": "../outside", "operation": "created"})
    first, second, last = payload["commands"]
    del second["returncode"]
    for recorded in ({}, {"returncode": 9}, {"returncode": False}):
        # Ambiguous and unlinked entries still occupy their original positions.
        payload["commands"] = [first, first, {}, {**second, **recorded}, last]
        report.write_text(json.dumps(payload), encoding="utf-8")
        turn, = invoke(tmp_path, "read", session=session)[-1]["turns"]
        assert turn["task"] == {**task, "changes": None}
        assert [b["command"] for b in turn["blocks"] if b.get("tool") == "bash"] == [
            {"exit_code": 0, "comparison": "unknown"},
            {"exit_code": 0, "comparison": "unknown"},
            {"number": 5, "exit_code": 7, "comparison": "same"},
        ]


def test_restored_content_has_edit_activity_but_no_net_change(tmp_path):
    set_permissions(tmp_path, "full-access")
    note = tmp_path / "note.txt"
    note.write_text("draft\n", encoding="utf-8", newline="\n")
    result = invoke(tmp_path, "run", text="revert")[-1]
    turn, = result["turns"]
    assert note.read_bytes() == b"draft\n"
    assert turn["files"] == [["note.txt", 2, 2]]
    assert turn["task"]["changes"] == []
    assert invoke(tmp_path, "read", session=result["session"])[-1]["turns"] == [turn]


def test_legacy_or_missing_evidence_never_borrows_another_turns_report(tmp_path):
    set_permissions(tmp_path, "full-access")
    first = invoke(tmp_path, "run", text="write")[-1]
    session = first["session"]
    # Same saved format as a pre-index conversation, with just a latest report.
    Session.load(session_store(tmp_path), session).update_metadata(task_reports=None)
    result = invoke(tmp_path, "run", text="shell only", session=session)[-1]
    old, new = result["turns"]
    assert old["task"] == {"status": "unknown", "changes": None}
    assert old["files"] == [["note.txt", 1, 0]]
    assert new["task"]["changes"][0]["path"] == "from-shell.txt"
    reports = tmp_path / ".penhin" / "reports" / session
    wrong = reports / (first["turns"][0]["task"]["id"] + ".json")
    current = reports / (new["task"]["id"] + ".json")
    for value in (wrong.read_bytes(), b"{", None):
        if value:
            current.write_bytes(value)
        else:
            current.unlink()
        previous, missing = invoke(tmp_path, "read", session=session)[-1]["turns"]
        assert previous == old and missing["task"]["changes"] is None
        assert missing["task"]["status"] == "unknown"
        assert missing["blocks"][0]["command"] == {"exit_code": 0, "comparison": "unknown"}


def test_task_fields_do_not_copy_tool_payloads_or_secrets(tmp_path):
    set_permissions(tmp_path, "full-access")
    events = invoke(tmp_path, "run", text="privacy")
    saved = events[-1]
    session = saved["session"]
    turn, = saved["turns"]
    task = turn["task"]
    assert type(task["elapsed_ms"]) is int and 0 <= task["elapsed_ms"] < 2**53
    assert task == {
        "id": task["id"], "status": "complete", "elapsed_ms": task["elapsed_ms"],
        "changes": [{"path": "<redacted>.txt", "operation": "created", "preexisting_change": None}],
    }
    run = turn["blocks"][1]
    assert run["text"] == "echo" and set(run["command"]) == {"number", "exit_code", "comparison"}
    assert run["command"]["exit_code"] == 0
    history = invoke(tmp_path, "read", session=session)
    assert history[-1]["turns"] == [turn]
    for secret in ("private-body", "private-output", "example-key", "baseline", "stdout", "edited_targets"):
        assert secret not in json.dumps([events, history])
    state = Session.load(session_store(tmp_path), session).state
    assert state.metadata["task_reports"] == {"0": task["id"]}
    report = tmp_path / ".penhin" / "reports" / session / (task["id"] + ".json")
    assert json.loads(report.read_text(encoding="utf-8"))["identity"] == [session, task["id"]]
    if os.name != "nt":
        files = (tmp_path / ".penhin" / "core-sessions" / session).glob("*.json")
        assert all(path.stat().st_mode & 0o077 == 0 for path in [report, *files])


def test_linked_report_does_not_supply_a_task_result(tmp_path):
    saved = invoke(tmp_path, "run", text="hello")[-1]
    task = saved["turns"][0]["task"]
    report = tmp_path / ".penhin" / "reports" / saved["session"] / (task["id"] + ".json")
    (tmp_path / "alias").hardlink_to(report)
    reopened = invoke(tmp_path, "read", session=saved["session"])[-1]
    assert reopened["turns"][0]["task"]["status"] == "unknown"
    assert reopened["turns"][0]["task"]["changes"] is None


def test_untrusted_report_does_not_expand_the_file_or_command_preview(tmp_path):
    set_permissions(tmp_path, "full-access")
    saved = invoke(tmp_path, "run", text="shell only")[-1]
    task = saved["turns"][0]["task"]
    report = tmp_path / ".penhin" / "reports" / saved["session"] / (task["id"] + ".json")
    payload = json.loads(report.read_text(encoding="utf-8"))
    payload["changes"][0]["content"] = "untrusted-file-body"
    payload["commands"][0]["outputs"] = ["untrusted-command-output"]
    payload["commands"].append(dict(payload["commands"][0]))
    report.write_text(json.dumps(payload), encoding="utf-8")
    turn, = invoke(tmp_path, "read", session=saved["session"])[-1]["turns"]
    assert "untrusted-" not in str(turn)
    assert turn["task"] == task
    assert turn["blocks"][0]["command"] == {"exit_code": 0, "comparison": "unknown"}
    for path in (r"..\outside", "/private", r"C:\private", ".penhin/reports/other", ".env.local",
                 r"\\server\share\file", r"C:relative", r"src\.GIT\config", "src/../file", "x:stream"):
        payload["changes"][0]["path"] = path
        report.write_text(json.dumps(payload), encoding="utf-8")
        current, = invoke(tmp_path, "read", session=saved["session"])[-1]["turns"]
        assert current["task"] == {**task, "changes": None}
        assert current["blocks"][0]["command"] == {"exit_code": 0, "comparison": "unknown"}


def test_ambiguous_task_links_do_not_reuse_the_latest_result(tmp_path):
    first = invoke(tmp_path, "run", text="hello")[-1]
    session = first["session"]
    latest = invoke(tmp_path, "run", session=session, text="hello")[-1]
    core = Session.load(session_store(tmp_path), session)
    links = dict.fromkeys(core.state.metadata["task_reports"], latest["turns"][-1]["task"]["id"])
    core.update_metadata(task_reports={**links, "invalid": ["unexpected metadata"]})
    turns = invoke(tmp_path, "read", session=session)[-1]["turns"]
    assert [turn["task"] for turn in turns] == [{"status": "unknown", "changes": None}] * 2
    following = invoke(tmp_path, "run", session=session, text="next")[-1]
    current = following["turns"][-1]["task"]
    assert current["status"] == "complete"
    state = Session.load(session_store(tmp_path), session).state
    assert list(state.metadata["task_reports"].values()) == [current["id"]]


@pytest.mark.skipif(os.name == "nt", reason="Directory symlinks may require privileges")
def test_reports_do_not_follow_a_redirected_directory(tmp_path):
    root, outside = tmp_path / "project", tmp_path / "outside"
    (root / ".penhin").mkdir(parents=True)
    outside.mkdir()
    (root / ".penhin" / "reports").symlink_to(outside, target_is_directory=True)
    saved = invoke(root, "run", text="hello")[-1]
    assert not list(outside.iterdir())
    assert saved["turns"][0]["task"]["changes"] is None


def test_redact_across_streamed_chunks(tmp_path):
    events = invoke(tmp_path, "run", text="split")
    text = "".join(event["text"] for event in events if event["type"] == "delta")
    assert "example-key" not in text and "redacted" in text
    assert "example-key" not in str(events[-1])


def test_auth_failure_explains_login_before_creating_session(tmp_path):
    error, = invoke(tmp_path, "run", text="hi", model="missing")
    assert error["type"] == "error" and "/login" in error["message"]
    assert not session_store(tmp_path).list()


def test_clarification_cannot_grant_permission(tmp_path):
    result = invoke(tmp_path, "run", text="question")[-1]
    assert result["request"]["kind"] == "question"
    fields = dict(session=result["session"], request=result["request"]["id"])
    assert invoke(tmp_path, "reply", **fields, decision="approve")[-1]["type"] == "error"
    events = invoke(tmp_path, "reply", **fields, text="1")
    assert {"type": "delta", "text": "完成"} in events
    assert events[-1]["turns"][0]["text"] == ["完成"]


def test_only_solo_sessions_and_public_text(tmp_path):
    store = session_store(tmp_path)
    hidden = Session(store, metadata={"workspace": str(tmp_path), "coordinator_id": "worker"})
    Session(store, metadata={"workspace": str(tmp_path / "other")})
    assert invoke(tmp_path, "read", session=hidden.id)[-1]["type"] == "error"
    result = invoke(tmp_path, "run", text="示例 example-key")[-1]
    assert "example-key" not in str(result)
    renamed = invoke(tmp_path, "rename", session=result["session"], text="新的标题")[-1]
    catalog, = invoke(tmp_path, "list")
    item, = catalog["sessions"]
    assert item["title"] == renamed["title"] == "新的标题"
    assert any(m["provider"] == "openai" and m["model"] == "offline" for m in catalog["models"])


@pytest.mark.parametrize("cancel", ["eof", "request"])
def test_cancel_then_explicitly_continue(tmp_path, cancel):
    result = invoke(tmp_path, "run", text="pause", cancel=cancel)[-1]
    assert result["cancelled"] and result["status"] == "pending"
    stopped = result["turns"][0]["task"]
    assert stopped["status"] == "cancelled"
    assert invoke(tmp_path, "read", session=result["session"])[-1]["turns"][0]["task"] == stopped
    row, = invoke(tmp_path, "list")[-1]["sessions"]
    assert row["status"] == "pending" and row["outcome"] == "cancelled"
    resumed = invoke(tmp_path, "continue", session=result["session"])[-1]
    assert resumed["status"] == "complete"
    assert resumed["turns"][0]["text"] == ["完成"]
    assert resumed["turns"][0]["task"]["status"] == "complete"
    assert resumed["turns"][0]["task"]["id"] == stopped["id"]


def test_provider_failure_is_durable_and_distinct_from_a_failed_step(tmp_path):
    first = invoke(tmp_path, "run", text="ordered")[-1]
    session = first["session"]
    failure = invoke(tmp_path, "run", session=session, text="offline")[-1]
    assert failure["type"] == "error" and "simulated provider outage" in failure["message"]
    saved = invoke(tmp_path, "read", session=session)[-1]
    completed, failed = saved["turns"]
    assert completed["blocks"][1]["status"] == "error"
    assert completed["task"]["status"] == "complete"
    assert failed["task"]["status"] == "failed"
    assert saved["status"] == "pending"
    assert invoke(tmp_path, "list")[-1]["sessions"][0]["outcome"] == "failed"
    resumed = invoke(tmp_path, "continue", session=session)[-1]
    assert resumed["turns"][0] == completed
    assert resumed["turns"][1]["task"]["id"] == failed["task"]["id"]
    assert resumed["turns"][1]["task"]["status"] == "complete"


def test_immediate_cancel(tmp_path):
    result = invoke(tmp_path, "run", text="pause", cancel="immediate")[-1]
    assert result["type"] == "result" and result["cancelled"]


def test_large_utf8_lines(tmp_path):
    question = "项目🐧\n" * 4096
    result = invoke(tmp_path, "run", text=question)[-1]
    assert result["turns"][0]["question"] == question


def test_unknown_tool_is_not_replayed(tmp_path):
    waiting = invoke(tmp_path, "run", text="write")[-1]
    session = waiting["session"]
    result = invoke(tmp_path, "reply", session=session, request=waiting["request"]["id"],
                    decision="approve", fail=True)[-1]
    assert result["type"] == "error"
    assert (tmp_path / "note.txt").read_text() == "hello\n"
    interrupted = invoke(tmp_path, "read", session=session)[-1]
    assert interrupted["status"] == "interrupted"
    assert interrupted["turns"][0]["task"]["status"] == "interrupted"
    assert interrupted["turns"][0]["task"]["changes"] is None
    assert interrupted["turns"][0]["blocks"][-1]["status"] == "interrupted"
    assert invoke(tmp_path, "continue", session=session)[-1]["type"] == "error"


@pytest.mark.parametrize("missing_report", [False, True])
def test_interrupted_command_needs_reconciliation_then_explicit_continue(tmp_path, missing_report):
    waiting = invoke(tmp_path, "run", text="shell only")[-1]
    session = waiting["session"]
    failure = invoke(tmp_path, "reply", session=session, request=waiting["request"]["id"],
                     decision="approve", fail=True)[-1]
    assert failure == {"type": "error", "message": "test store failed"}
    output = tmp_path / "from-shell.txt"
    written = output.read_bytes()
    assert written.strip() == b"private-argument"
    report_id = waiting["turns"][0]["task"]["id"]
    if missing_report:
        (tmp_path / ".penhin" / "reports" / session / (report_id + ".json")).unlink()

    interrupted, = invoke(tmp_path, "read", session=session)
    step, = interrupted["turns"][0]["blocks"]
    assert interrupted["status"] == step["status"] == "interrupted" and "command" not in step
    blocked = invoke(tmp_path, "continue", session=session)[-1]
    assert blocked["type"] == "error" and "核对" in blocked["message"]
    recorded = subprocess.run(
        [sys.executable, "-I", "-B", "-m", "penhin_code.core_host", "--session", session,
         "--resolve", step["id"], "--result", '{"value":"verified file contents"}'],
        cwd=tmp_path, env=dict(os.environ, HOME=str(tmp_path), USERPROFILE=str(tmp_path)),
        capture_output=True, check=True, timeout=12,
    )
    pending, = invoke(tmp_path, "read", session=session)
    assert json.loads(recorded.stdout)["status"] == pending["status"] == "pending"
    assert pending["request"] is None and pending["turns"][0]["text"] == []
    assert pending["turns"][0]["task"]["changes"] is None

    resumed = invoke(tmp_path, "continue", session=session)[-1]
    assert resumed["status"] == "complete" and output.read_bytes() == written
    turn, = resumed["turns"]
    assert turn["task"]["id"] == report_id and turn["blocks"][0]["id"] == step["id"]
    if missing_report:
        assert turn["task"]["status"] == "unknown" and turn["task"]["changes"] is None
        assert turn["blocks"][0]["command"] == {"exit_code": None, "comparison": "unknown"}
    else:
        assert turn["task"]["status"] == "complete"
        assert [change["path"] for change in turn["task"]["changes"]] == ["from-shell.txt"]
        assert turn["blocks"][0]["command"] == {"number": 1, "exit_code": 0, "comparison": "unknown"}
    assert invoke(tmp_path, "read", session=session) == [resumed]


def test_interleaved_progress_matches_saved_history(tmp_path):
    events = invoke(tmp_path, "run", text="ordered")
    live = [item for item in events if item["type"] == "step"]
    assert [item["status"] for item in live] == ["running", "error"]
    assert live[0]["id"] == live[1]["id"] and live[0]["text"] == "absent.txt"
    saved = invoke(tmp_path, "read", session=events[-1]["session"])[-1]
    before, step, after = saved["turns"][0]["blocks"]
    assert before == {"type": "text", "text": "先检查。"}
    assert step == live[-1] and after["type"] == "text"


def test_archive_restore_delete_only_idle_solo(tmp_path):
    session = invoke(tmp_path, "run", text="archive this")[-1]["session"]
    other = invoke(tmp_path, "run", text="write")[-1]["session"]
    assert invoke(tmp_path, "archive", session=other)[-1]["type"] == "error"
    assert invoke(tmp_path, "delete", session=session)[-1]["type"] == "error"
    result = invoke(tmp_path, "archive", session=session)[-1]
    assert [item["id"] for item in result["archived"]] == [session]
    assert [item["id"] for item in result["sessions"]] == [other]
    assert invoke(tmp_path, "run", session=session, text="no")[-1]["type"] == "error"
    assert not invoke(tmp_path, "restore", session=session)[-1]["archived"]
    assert invoke(tmp_path, "read", session=session)[-1]["turns"][0]["question"] == "archive this"
    invoke(tmp_path, "archive", session=session)
    assert invoke(tmp_path, "delete", session=session[:8])[-1]["type"] == "error"
    assert not invoke(tmp_path, "delete", session=session)[-1]["archived"]
    assert session_store(tmp_path).list() == [other]
    assert not (tmp_path / ".penhin" / "reports" / session).exists()


def test_delete_rejects_foreign_files_and_managed_sessions(tmp_path):
    store = session_store(tmp_path)
    meta = {"workspace": str(tmp_path), "archived": True}
    hidden = Session(store, metadata={**meta, "coordinator_id": "managed"})
    solo = Session(store, metadata=meta)
    unexpected = store.directory / solo.id / "private"
    unexpected.write_text("preserve")
    for identifier in (hidden.id, solo.id):
        assert invoke(tmp_path, "delete", session=identifier)[-1]["type"] == "error"
    assert unexpected.read_text() == "preserve" and len(store.list()) == 2


@pytest.mark.parametrize("python", HOST_PYTHONS)
def test_astra_is_available_once_for_both_openai_connections(tmp_path, python):
    models = invoke(tmp_path, "list", python=python)[-1]["models"]
    for provider in ("openai", "openai-codex"):
        item, = [m for m in models if m["provider"] == provider and m["model"] == "gpt-6.3-astra"]
        assert item["levels"] == ["low", "medium", "high", "xhigh", "max"]
        assert item["thinking"] == "high"


@pytest.mark.parametrize("provider", ["openai", "anthropic", "openai-codex", "gemini"])
@pytest.mark.parametrize("python", HOST_PYTHONS)
def test_images_reach_native_payload_and_survive_reopen(tmp_path, provider, python):
    result = invoke(tmp_path, "run", python=python, text="看图", model="vision", provider=provider, images=[PIXEL])[-1]
    assert result["type"] == "result", result.get("message")
    turn, = result["turns"]
    assert turn["images"] == [PIXEL] and turn["question"] == result["title"] == "看图"
    checkpoint = Session.load(session_store(tmp_path), result["session"])
    assert "[Penhin 图片" in checkpoint.state.messages[0]["content"]
    assert "iVBORw0KG" not in str(checkpoint.state.messages)
    assert invoke(tmp_path, "read", session=result["session"])[-1] == result


def test_images_follow_a_text_only_turn_on_reopen(tmp_path):
    session = invoke(tmp_path, "run", text="hello")[-1]["session"]
    result = invoke(tmp_path, "run", session=session, text="看图", provider="gemini", model="vision",
                    images=[PIXEL])[-1]
    assert result["type"] == "result", result.get("message")
    earlier, latest = result["turns"]
    assert earlier["question"] == "hello" and not earlier.get("images")
    assert latest["images"] == [PIXEL]


def test_invalid_images_never_start_a_session(tmp_path):
    for images in ([PIXEL] * 5, ["https://example.invalid/"], ["data:image/png;base64,YWJj"]):
        assert invoke(tmp_path, "run", text="", images=images)[-1]["type"] == "error"
    assert invoke(tmp_path, "run", text="", provider="deepseek", images=[PIXEL])[-1]["type"] == "error"
    assert not session_store(tmp_path).list()


def test_failed_checkpoint_does_not_leave_image_data(tmp_path):
    failure = invoke(tmp_path, "run", text="图片", model="vision", images=[PIXEL], fail=True)[-1]
    assert failure["type"] == "error" and "test store failed" in failure["message"]
    assert not list(session_store(tmp_path).directory.glob("*/*.images"))


def test_archiving_preserves_images_and_delete_removes_them(tmp_path):
    result = invoke(tmp_path, "run", text="", model="vision", images=[PIXEL])[-1]
    session = result["session"]
    directory = session_store(tmp_path).directory / session
    stored, = directory.glob("*.images")
    invoke(tmp_path, "archive", session=session)
    assert invoke(tmp_path, "read", session=session)[-1]["turns"][0]["images"] == [PIXEL]
    invoke(tmp_path, "restore", session=session)
    assert invoke(tmp_path, "read", session=session)[-1] == result
    invoke(tmp_path, "archive", session=session)
    assert stored.exists()
    assert invoke(tmp_path, "delete", session=session)[-1]["archived"] == []
    assert not directory.exists()


def test_linked_image_is_unavailable_without_hiding_the_turn(tmp_path):
    saved = invoke(tmp_path, "run", text="看图", model="vision", images=[PIXEL])[-1]
    session = saved["session"]
    stored, = (session_store(tmp_path).directory / session).glob("*.images")
    (tmp_path / "other").hardlink_to(stored)
    turn, = invoke(tmp_path, "read", session=session)[-1]["turns"]
    assert "看图" in turn["question"] and "图片不可用" in turn["question"]
    assert not turn.get("images")
