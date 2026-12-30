"""Desktop actions use the same local host, with no terminal, real model or user configuration."""

import json
from contextlib import closing
from pathlib import Path
import runpy

import pytest

from penhin_code.agent.session import Session, open_session, session_store
from penhin_code.cli.commands import CommandRouter
from penhin_code.coordinator.scheduler import Coordinator
from penhin_code.modules import discover_enhancements, module_catalog
from penhin_code.tools.workspace import Workspace, using_workspace
from test_host import HOST, invoke


CASES = json.loads(Path(__file__).with_name("session-actions.json").read_text(encoding="utf-8"))
validate = runpy.run_path(str(HOST))["validate_workspace_request"]


def test_each_action_has_one_wire_shape():
    for name in CommandRouter().command_names:
        with pytest.raises(ValueError):
            validate(dict(op="run", text=f"{name} private input"))
    for command in CASES["valid"]:
        validate(command)
    for command in CASES["invalid"] + [
        dict(op="list", setting="permission"),
        dict(op="run", text="/work:append never transmit"),
        dict(op="run", text="! git status"),
        dict(op="run", text="/review recent"),
        dict(op="run", text="next", expected_revision=1, queue=True),
        dict(op="run", text="next", initial_name=" "),
        dict(op="run", text="next", initial_name="Override", session="old"),
        dict(op="run", text="next", initial_name="Override", session="old", expected_revision=1, queue=True),
        dict(op="plan", session="old", initial_name="Override"),
        dict(op="generate_title", session="solo", model="offline", provider=" "),
        dict(op="opening_prompt", language="other"),
        dict(op="release", path="input.txt"),
        dict(op="reply", session="s", request="w", decision="approve", feedback="no"),
        dict(op="worker_model", provider="openai"),
        dict(op="resolve", session="s", expected_revision=1, call="c", outcome="success", text="   "),
    ]:
        with pytest.raises(ValueError):
            validate(command)


def test_title_is_detached_from_tasks_and_manual_names_take_priority(tmp_path):
    first = invoke(tmp_path, "run", text="add filters to the list", queue=True)[-1]
    assert first["title_source"] == "fallback"
    key = dict(session=first["session"])
    connection = dict(**key, provider="openai", model="offline")
    generated, = invoke(tmp_path, "generate_title", **connection)
    assert generated == dict(type="result", **key, revision=first["queue"]["revision"], title="离线摘要")
    item, = invoke(tmp_path, "list")[-1]["sessions"]
    reopened, = invoke(tmp_path, "read", **key)
    assert item["title"] == reopened["title"] == generated["title"]
    assert item["title_source"] == reopened["title_source"] == "generated"
    assert reopened["turns"] == first["turns"]
    assert invoke(tmp_path, "status", **key)[-1]["revision"] == generated["revision"]
    usage, = invoke(tmp_path, "usage_history", workspace=True)[-1]["rows"]
    assert (usage["requests"], usage["input_tokens"], usage["output_tokens"]) == (2, 125 + 29, 17 + 7)
    follow = invoke(tmp_path, "run", text="continue", **key, queue=True, expected_revision=generated["revision"])[-1]
    assert follow["title_source"] == "generated"
    manual, = invoke(tmp_path, "rename", text="My title", **key)
    assert manual["title_source"] == "manual"
    assert invoke(tmp_path, "generate_title", **connection)[-1]["title"] is None
    assert invoke(tmp_path, "read", **key)[-1] == manual
    assert invoke(tmp_path, "generate_title", **{**connection, "session": first["session"][:8]})[-1]["type"] == "error"
    invoke(tmp_path, "archive", **key)
    assert invoke(tmp_path, "generate_title", **connection)[-1]["type"] == "error"


def test_explicit_name_survives_first_run_and_planning(tmp_path):
    plan, = invoke(tmp_path, "plan", initial_name="Planning")
    assert plan["title"] == "Planning" and plan["title_source"] == "manual"
    first = invoke(tmp_path, "run", text="first", initial_name="  My name  ", queue=True)[-1]
    assert first["title"] == "My name" and first["title_source"] == "manual"
    key = dict(session=first["session"])
    assert invoke(tmp_path, "run", **key, text="next", initial_name="Override")[-1]["type"] == "error"
    follow = invoke(tmp_path, "run", **key, text="next", queue=True, expected_revision=first["queue"]["revision"])[-1]
    assert follow["title"] == "My name" and len(follow["turns"]) == 2


def test_title_capability_is_absent_on_older_packages(monkeypatch):
    adapter = runpy.run_path(str(HOST))
    assert "generate_title" in adapter["capabilities"]()
    monkeypatch.delattr(Session, "generate_title")
    assert "generate_title" not in adapter["capabilities"]()
    with pytest.raises(ValueError, match="请更新"):
        adapter["dispatch"](dict(op="generate_title", session="solo", model="offline", provider="openai"), None)


def test_draft_cannot_inspect_private_inputs_or_run_a_task(tmp_path):
    assert invoke(tmp_path, "opening_prompt", language="zh")[-1]["draft"] == ""
    (tmp_path / "secret.md").write_text("private")
    invoke(tmp_path, "reserve", path="secret.md")
    assert invoke(tmp_path, "opening_prompt", language="en")[-1]["draft"] == ""
    assert not session_store(tmp_path).list()


def test_plan_and_usage_match_a_reopened_terminal_session(tmp_path):
    saved, = invoke(tmp_path, "plan")
    assert saved["planning"] and not saved["turns"]
    identifier = saved["session"]
    with closing(Session(open_session(tmp_path, identifier))) as cli:
        assert cli.status().planning and {tool.name for tool in cli.tools} == {"read", "ask_user"}
        status, = invoke(tmp_path, "status", session=identifier)
        assert status["revision"] == cli.revision
        assert status["estimated_input_tokens"] == cli.status().estimated_input_tokens
        assert status["planning"] and status["latest_usage"] is None
        assert not {"messages", "report", "waiting", "arguments", "turns"} & status.keys()
    waiting = invoke(tmp_path, "run", text="write")[-1]
    key = dict(session=waiting["session"])
    assert invoke(tmp_path, "plan", **key)[-1]["type"] == "error"
    assert invoke(tmp_path, "read", **key)[-1] == waiting


def test_permission_feedback_crosses_process_boundary_and_cannot_approve(tmp_path):
    waiting = invoke(tmp_path, "run", text="write")[-1]
    fields = dict(session=waiting["session"], request=waiting["request"]["id"], feedback="1")
    assert invoke(tmp_path, "reply", **fields, decision="approve")[-1]["type"] == "error"
    denied = invoke(tmp_path, "reply", **fields, decision="deny")[-1]
    assert denied["turns"][0]["blocks"][0]["status"] == "denied"
    assert not (tmp_path / "note.txt").exists()
    assert invoke(tmp_path, "reply", **fields, decision="deny")[-1]["type"] == "error"
    with closing(Session(open_session(tmp_path, waiting["session"]))) as cli:
        assert cli.next_action().can_start_task
        assert "user_feedback" in str(cli.messages)


def test_skill_is_expanded_once_and_failed_lookup_does_not_create_a_session(tmp_path):
    skill = tmp_path / "skills" / "review" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: review\ndescription: Check tests\n---\nInspect files", encoding="utf-8")
    assert invoke(tmp_path, "skills")[-1]["skills"] == {"review": "Check tests"}
    assert invoke(tmp_path, "run", text="/skill:absent")[-1]["type"] == "error"
    assert not session_store(tmp_path).list()
    prompt = "/skill:review inspect"
    with using_workspace(Workspace(tmp_path)):
        expected = CommandRouter().skill_prompt(prompt).message
    saved = invoke(tmp_path, "run", text=prompt)[-1]
    with closing(Session(open_session(tmp_path, saved["session"]))) as cli:
        assert cli.messages[0]["content"] == expected
        assert cli.status().latest_usage == {"input_tokens": 125, "output_tokens": 17}


def test_aside_and_history_do_not_mutate_chat_and_stale_write_is_refused(tmp_path):
    first = invoke(tmp_path, "run", text="first")[-1]
    key = dict(session=first["session"])
    second = invoke(tmp_path, "run", **key, text="second")[-1]
    history, = invoke(tmp_path, "history", **key)
    (revision, title), = history["checkpoints"]
    assert title == "first" and "private" not in str(history)
    aside, = invoke(tmp_path, "aside", **key, text="explain")
    assert aside["revision"] == history["revision"] and "explain" in aside["answer"]
    assert invoke(tmp_path, "read", **key)[-1] == second
    selected = dict(**key, revision=revision, expected_revision=history["revision"])
    fork, = invoke(tmp_path, "fork", **selected)
    assert fork["session"] != first["session"] and fork["forked_from"] == first["session"]
    assert [t["question"] for t in fork["turns"]] == ["first"]
    with closing(Session(open_session(tmp_path, first["session"]))) as cli:
        cli.rename("CLI changed the conversation")
    assert invoke(tmp_path, "rewind", **selected)[-1]["type"] == "error"
    assert invoke(tmp_path, "read", **key)[-1]["turns"] == second["turns"]
    fresh = invoke(tmp_path, "history", **key)[-1]
    selected["expected_revision"] = fresh["revision"]
    restored, = invoke(tmp_path, "rewind", **selected)
    assert restored["turns"] == first["turns"]
    with closing(Session(open_session(tmp_path, first["session"]))) as cli:
        assert cli.history()["prompts"] == 1


def test_recording_a_verified_result_does_not_rerun_or_resume_the_tool(tmp_path):
    waiting = invoke(tmp_path, "run", text="shell only")[-1]
    key = dict(session=waiting["session"])
    failed = invoke(tmp_path, "reply", **key, request=waiting["request"]["id"], decision="approve", fail=True)
    assert failed[-1]["type"] == "error"
    output = tmp_path / "from-shell.txt"
    original = output.read_bytes()
    interrupted, = invoke(tmp_path, "read", **key)
    recovery = interrupted["recovery"]
    assert set(recovery) == {"tool", "id", "status", "text", "revision"}
    assert "private-argument" not in str(recovery)
    request = dict(**key, outcome="success", text="verified", expected_revision=recovery["revision"])
    assert invoke(tmp_path, "resolve", **request, call="wrong")[-1]["type"] == "error"
    assert invoke(tmp_path, "read", **key)[-1] == interrupted
    *progress, recorded = invoke(tmp_path, "resolve", **request, call=recovery["id"])
    assert all(frame["type"] == "step" and frame["id"] == recovery["id"] for frame in progress)
    assert recorded["status"] == "pending" and recorded["recovery"] is None
    assert invoke(tmp_path, "resolve", **request, call=recovery["id"])[-1]["type"] == "error"
    assert invoke(tmp_path, "continue", **key)[-1]["status"] == "complete"
    assert output.read_bytes() == original


def test_project_controls_share_cli_settings_without_enabling_modules_or_workers(tmp_path):
    owner = Coordinator(tmp_path)
    try:
        owner.state.remember("Original")
        settings, = invoke(tmp_path, "project")
        assert settings["notes"] == ["Original"]
        invoke(tmp_path, "remember", topic="Exports", text="Keep columns")
        invoke(tmp_path, "reserve", path="work.log")
        assert owner.settings.topics == {"Exports": "Keep columns"}
        assert owner.settings.private_inputs == {"work.log": ""}
        assert invoke(tmp_path, "reserve", path="../outside")[-1]["type"] == "error"
        invoke(tmp_path, "release_input", path="work.log")
        invoke(tmp_path, "forget", topic="Exports")
        invoke(tmp_path, "clear_memory")
        assert not owner.settings.notes and not owner.settings.topics and not owner.settings.private_inputs
        assert invoke(tmp_path, "workers")[-1]["workers"] == []
        selected = invoke(tmp_path, "worker_model", provider="openai", model="gpt-5")[-1]
        assert tuple(selected["worker_model"]) == owner.settings.worker_model
        assert invoke(tmp_path, "worker_model")[-1]["worker_model"] is None
        assert owner.settings.mode == "solo" and not owner.store.list()
        modules, = invoke(tmp_path, "modules")
        assert modules["modules"] == module_catalog()
        assert modules["capabilities"] == list(discover_enhancements())
    finally:
        owner.close()


def test_follow_up_requires_the_confirmed_complete_checkpoint(tmp_path):
    first = invoke(tmp_path, "run", text="first", queue=True)[-1]
    key = dict(session=first["session"])
    assert first["queue"]["action"] == "follow_up"
    revision = first["queue"]["revision"]
    assert revision == invoke(tmp_path, "status", **key)[-1]["revision"]
    follow = dict(**key, expected_revision=revision, queue=True)
    assert invoke(tmp_path, "run", text="/plan", **follow)[-1]["type"] == "error"
    waiting = invoke(tmp_path, "run", text="write", **follow)[-1]
    assert waiting["queue"]["action"] == "reply"
    assert waiting["request"]["kind"] == "tool_approval"
    assert invoke(tmp_path, "run", text="1", **follow)[-1]["type"] == "error"
    resumed = invoke(tmp_path, "reply", **key, request=waiting["request"]["id"], decision="deny", queue=True)[-1]
    assert resumed["queue"]["action"] == "follow_up"
    assert not (tmp_path / "note.txt").exists()
    assert invoke(tmp_path, "run", text="stale task", **follow)[-1]["type"] == "error"
    persisted = invoke(tmp_path, "read", **key)[-1]
    assert "queue" not in persisted and persisted["turns"] == resumed["turns"]
