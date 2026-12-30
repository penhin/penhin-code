"""Exercise the same retained workspace and durable store used by the desktop."""
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
from threading import Timer
import time

import pytest

from penhin_code.agent.session import Session, open_session
from test_host import HOST, OFFLINE, invoke


LIVE_OFFLINE = OFFLINE.replace("import runpy, sys", r'''
import runpy, sys
from penhin_code.agent.context import WORKER_REPORT_PREFIX
def offline(event, args):
    if event in ("socket.connect", "socket.getaddrinfo", "urllib.Request"):
        raise RuntimeError("Network access in offline test")
sys.addaudithook(offline)
original = Offline.stream_message
def collaboration(self, request, callback):
    last = request.messages[-1]["content"]
    if last == "save convention":
        return self.tool("remember_project", dict(topic="Tests", note="Use offline fixtures"))
    if last == "start review":
        return self.tool("delegate", dict(title="Slow", task="Wait until paused"))
    if last == "Wait until paused":
        from pathlib import Path
        marker = Path(os.environ["READY_FILE"])
        if not marker.exists():
            marker.touch()
            current_cancellation().wait(8)
            current_cancellation().check()
    if last == "coordinate":
        return self.tool("delegate", dict(task="review notes", title="Notes"))
    if last == "review notes":
        return self.tool("ask_user", {"questions": [{"question": "Which note?"}]})
    if isinstance(last, list) and last[0].get("tool_name") == "ask_user" and "review notes" in [
        m["content"] for m in request.messages
    ]:
        assert "team.txt" in last[0]["content"]
        return self.tool("write", {"path":"team.txt","content":"verified"})
    if isinstance(last, str) and last.startswith(WORKER_REPORT_PREFIX):
        answer = "Team report received"
        callback(answer)
        return LLMResponse([dict(type="text", text=answer)], "end_turn", LLMUsage())
    if last in ("unanswered", "changed before cancel"):
        from pathlib import Path
        if last == "changed before cancel":
            Path("changed.txt").touch()
        Path(os.environ["READY_FILE"]).touch()
        current_cancellation().wait(5)
        current_cancellation().check()
    if last == "check":
        return self.tool("bash", {"command": "echo private-argument >> from-shell.txt"})
    return original(self, request, callback)
Offline.stream_message = collaboration
''')


@pytest.fixture
def exchange(tmp_path):
    marker = tmp_path.with_name(tmp_path.name + ".started")
    env = dict(READY_FILE=str(marker), HOME=str(tmp_path), USERPROFILE=str(tmp_path), PATH=os.environ["PATH"],
               LLM_PROVIDER="openai", MODEL_ID="offline", TEST_SECRET="example-key")
    with subprocess.Popen(
        [sys.executable, "-IBu", "-X", "utf8", "-c", LIVE_OFFLINE, str(HOST), "--workspace-runtime"],
        cwd=tmp_path, env={**os.environ, **env}, stdin=-1, stdout=-1, encoding="utf-8",
    ) as process:
        timer = Timer(25, process.kill)
        timer.start()
        job = 0

        def invoke(op, *, error=False, withdraw=False, **fields):
            nonlocal job
            job += 1

            def send(**packet):
                process.stdin.write(json.dumps(dict(job=job, **packet)) + "\n")
                process.stdin.flush()

            send(command=dict(op=op, **fields))
            while line := process.stdout.readline():
                data = json.loads(line)
                assert data["job"] == job
                event = data["event"]
                if event["type"] == "session" and withdraw:
                    for _ in range(200):
                        if marker.exists():
                            break
                        time.sleep(.01)
                    assert marker.is_file()
                    send(control=dict(op="withdraw"))
                    withdraw = False
                if event["type"] in ("result", "error"):
                    assert event["type"] == ("error" if error else "result"), event
                    return event
            pytest.fail("Workspace exited without a result")

        try:
            yield invoke
        finally:
            process.stdin.close()
            assert process.wait(timeout=6) == 0
            timer.cancel()


def test_live_wire_contract():
    cases = json.loads(Path(__file__).with_name("live.json").read_text())
    validate = runpy.run_path(str(HOST))["validate_live"]
    for command in cases["valid"]:
        validate(command)
    for command in cases["invalid"]:
        with pytest.raises(ValueError):
            validate(command)


def test_detached_title_preserves_coordinator_and_its_manual_name(exchange, tmp_path):
    owner = exchange("open")["session"]
    connection = dict(session=owner, provider="openai", model="offline")
    first = exchange("chat", mode="coordinator", action=dict(op="run", text="review a list", **connection))
    assert first["title_source"] == "fallback"
    generated, = invoke(tmp_path, "generate_title", **connection)
    assert generated == dict(type="result", session=owner, revision=first["revision"], title="离线摘要")
    current = exchange("chat", mode="coordinator", action=dict(op="read", session=owner))
    assert current["title_source"] == "generated" and current["title"] == generated["title"]
    assert current["turns"] == first["turns"] and current["revision"] == first["revision"]
    manual = exchange("chat", mode="coordinator", action=dict(op="rename", text="Project notes", session=owner))
    assert manual["title_source"] == "manual"
    assert invoke(tmp_path, "generate_title", **connection)[-1]["title"] is None
    item = next(row for row in invoke(tmp_path, "list")[-1]["sessions"] if row["id"] == owner)
    assert item["title"] == "Project notes" and item["title_source"] == "manual"
    assert item["mode"] == "coordinator"


def test_retained_grant_and_local_preview_are_scoped_to_the_foreground(exchange, tmp_path):
    def chat(op, **fields):
        return exchange("chat", mode="solo", action=dict(op=op, **fields))

    result = chat("run", text="check")
    session = result["session"]
    assert result["request"]["allow_session"] and not (tmp_path / "from-shell.txt").exists()
    reply = dict(op="reply", decision="approve", session=session, request=result["request"]["id"])
    exchange("chat", mode="solo", action=reply, for_session=True)
    assert (tmp_path / "from-shell.txt").is_file()
    exchange("chat", mode="solo", action=reply, for_session=True, error=True)
    result = chat("run", session=session, text="check")
    assert not result["request"] and result["status"] == "complete"

    original = result["turns"]
    for prefix in ("!", "$"):
        cmd = dict(mode="solo", session=session, text=prefix + " echo checked", language="en")
        first = exchange("local", **cmd)
        assert first["preview"] == "echo checked"
        chat("read", session=session)
        exchange("local", token=first["token"], error=True)
        preview = exchange("local", **cmd)
        output = exchange("local", token=preview["token"])
        assert "checked" in output["display"] and bool(output["evidence"]) == (prefix == "$")
        exchange("local", token=preview["token"], error=True)
    assert original == chat("read", session=session)["turns"]
    assert chat("run", text="check")["request"]


def test_withdraw_and_reopen_same_checkpoint_from_code(exchange, tmp_path):
    initial = exchange("chat", mode="solo", action=dict(op="run", text="hello"))
    session = initial["session"]
    result = exchange("chat", mode="solo", action=dict(op="run", session=session, text="unanswered"), withdraw=True)
    assert result.get("retracted") and result["turns"] == initial["turns"], result
    terminal = Session(open_session(tmp_path, session))
    try:
        assert terminal.can_start_task
        terminal.rename("Updated in CLI")
    finally:
        terminal.close()
    assert exchange("chat", mode="solo", action=dict(op="read", session=session))["title"] == "Updated in CLI"


def test_first_desktop_mode_switch_preserves_solo_for_terminal_resume(exchange, tmp_path):
    from contextlib import closing

    from penhin_code.application import open_interactive
    from penhin_code.coordinator.scheduler import Coordinator
    from penhin_code.models import ModelManager

    solo = exchange("chat", mode="solo", action=dict(op="run", text="hello"))["session"]
    owner = exchange("open")["session"]
    # Reopen the same project as an independent interactive client. A normal
    # switch back to Solo must not silently start a different conversation.
    project = Coordinator.open_local(tmp_path)
    with closing(open_interactive(project, ModelManager(), permission_mode="default")) as terminal:
        assert terminal.conversation().id == owner
        terminal.switch_mode("solo")
        assert terminal.conversation().id == solo


def test_desktop_recovers_the_terminal_selection_after_startup(exchange, tmp_path):
    from contextlib import closing

    from penhin_code.application import open_interactive
    from penhin_code.coordinator.scheduler import Coordinator
    from penhin_code.models import ModelManager

    project = Coordinator.open_local(tmp_path)
    with closing(open_interactive(project, ModelManager(), permission_mode="default")) as terminal:
        solo = terminal.conversation().id
        terminal.switch_mode("coordinator")
        owner = terminal.conversation().id
    assert exchange("open")["session"] == owner
    assert exchange("solo")["preferred_solo"] == solo


def test_real_delegation_does_not_route_an_approval_to_the_coordinator(exchange, tmp_path):
    owner = exchange("open")["session"]
    connection = dict(session=owner, provider="openai", model="offline")
    exchange("chat", mode="coordinator", action=dict(op="run", text="coordinate", **connection))

    def settled():
        for _ in range(150):
            result = exchange("team")
            if not result["active_workers"]:
                return result["workers"][0]
            time.sleep(.02)
        pytest.fail("Worker did not finish")

    member = settled()["id"]
    exchange("report", **connection)
    question = exchange("member", member=member, session=owner)["member_view"]["request"]
    assert question["message"] == "Which note?"
    exchange("reply_member", **connection, member=member, request=question["id"], text="team.txt")
    assert settled()["status"] == "waiting"
    exchange("reply_member", **connection, member=member, request=question["id"], decision="approve", error=True)
    request = exchange("member", session=owner, member=member)["member_view"]["request"]
    assert request["kind"] == "tool_approval" and not (tmp_path / "team.txt").exists()
    exchange("reply_member", **connection, member=member, request=request["id"], decision="approve")
    assert settled()["status"] == "complete" and (tmp_path / "team.txt").read_text() == "verified"
    result = exchange("report", **connection)
    assert result["owner"] == owner and not result["can_report"]
    assert [turn["question"] for turn in result["turns"]] == ["coordinate"]
    assert "Team report received" in str(result["turns"])
    exchange("solo")
    assert exchange("open")["session"] == owner


def test_withdraw_cannot_discard_a_changed_workspace(exchange, tmp_path):
    result = exchange("chat", mode="solo", action=dict(op="run", text="changed before cancel"), withdraw=True)
    assert not result.get("retracted") and result["cancelled"] and result["status"] == "pending"
    assert (tmp_path / "changed.txt").exists()


def test_discovery_does_not_enable_or_rebind_plugins(exchange):
    session = exchange("chat", mode="solo", action=dict(op="run", text="hello"))["session"]
    scope = dict(mode="solo", session=session)
    result = exchange("capability", action="list", **scope)
    assert result["commands"] == [] and not any(item["enabled"] for item in result["capabilities"])
    exchange("plugin", text="/wrong:cmd", draft="", registration="stale", error=True, **scope)
    exchange("capability", action="disable", name="wrong", error=True, **scope)

def test_pause_resume_requires_current_member_revision_over_the_bridge(exchange, tmp_path):
    owner = exchange("open")["session"]
    scope = dict(session=owner, provider="openai", model="offline")
    exchange("chat", mode="coordinator", action=dict(op="run", text="start review", **scope))

    def wait_for(status):
        for _ in range(200):
            item = exchange("team")["workers"][0]
            if item["status"] == status and tmp_path.with_name(tmp_path.name + ".started").is_file():
                return item
            time.sleep(.01)
        pytest.fail(f"Did not reach {status}")

    running = wait_for("running")
    member = running["id"]
    exchange("pause_member", session=owner, member=member, expected_revision=running["revision"] + 1, error=True)
    exchange("pause_member", session=owner, member=member, expected_revision=running["revision"])
    paused = wait_for("paused")
    exchange("resume_member", **scope, member=member, expected_revision=paused["revision"] + 1, error=True)
    exchange("resume_member", **scope, member=member, expected_revision=paused["revision"])
    assert wait_for("complete")["id"] == member
    assert not exchange("report", **scope)["can_report"]
