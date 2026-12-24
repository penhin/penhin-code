"""Exercise project conversations through the host, using offline model providers."""

import json
import os
from queue import Queue
from threading import Barrier

import pytest
from penhin import ModelClient
from penhin_code.agent.session import WORKER_REPORT_PREFIX
from penhin_code.cli import ui
from penhin_code.cli.commands import CommandRouter

from tests.helpers import Provider, call, text


def test_project_notes_and_worker_model_follow_project_without_changing_solo(open_project, monkeypatch):
    router = CommandRouter()
    setup = open_project()
    setup.switch_mode("coordinator")
    router.dispatch("/memory Keep schemas compatible", setup)
    router.dispatch("/model worker deepseek/deepseek-v4-pro:max", setup)
    setup.close()

    done = Queue()
    worker = Provider(text("OK"))
    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(
            worker, model, provider_id=provider, thinking_level=kw["thinking_level"]
        )
    ))
    primary = Provider(call("delegate", {"task": "check API"}), text("started"), text("solo"))
    session = open_project(provider=primary, notify=done.put)
    session.run("check API")
    assert done.get(timeout=5).status == "complete"
    assert worker.requests[0].model == "deepseek-v4-pro"
    assert worker.requests[0].thinking_level == "max"
    assert primary.requests[0].model == "offline"
    for request in (primary.requests[0], worker.requests[0]):
        assert "Keep schemas compatible" in str(request.messages)
    session.switch_mode("solo")
    session.run("unrelated")
    assert "Keep schemas compatible" not in str(primary.requests[-1].messages)


def test_explicit_project_topics_focus_the_index_without_removing_discovery(open_project, monkeypatch):
    completed = Queue()
    worker = Provider(text("Reviewed"))
    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(worker, model, provider_id=provider)
    ))
    primary = Provider(
        call("delegate", {"task": "Check the UI   theme conventions"}), text("Started"),
        text("Reported"), text("No topic specified"), call("recall_project", {}, "catalog"), text("Available"),
    )
    session = open_project(provider=primary, notify=completed.put)
    session.switch_mode("coordinator")
    for topic in ("CI", "UI theme", "字体大小", "Legal review"):
        session.project.state.remember("Private detail", topic=topic)
    session.project.state.remember("Always preserve compatibility")

    def topics(request):
        item = next(m["content"] for m in request.messages if isinstance(m["content"], str)
                    and m["content"].startswith("<project_memory>"))
        assert "Private detail" not in item and "Always preserve compatibility" in item
        return json.loads(item.splitlines()[1])["topics"]

    session.run("评估字体大小和 UI THEME for special displays")
    assert set(topics(primary.requests[0])) == {"UI theme", "字体大小"}
    info = completed.get(timeout=5)
    assert topics(worker.requests[0]) == ["UI theme"]
    with session.project.worker_reports([info]) as reports:
        session.run(WORKER_REPORT_PREFIX + json.dumps(reports))
    assert set(topics(primary.requests[-1])) == {"UI theme", "字体大小"}
    assert "remember_project" not in {tool["name"] for tool in primary.requests[-1].tools}
    session.run("Which conventions exist?")
    assert "remember_project" in {tool["name"] for tool in primary.requests[-1].tools}
    assert len(topics(primary.requests[-1])) == 4
    session.run("Compare CI with the other decisions")
    assert topics(primary.requests[-2]) == ["CI"]
    result = json.loads(primary.requests[-1].messages[-1]["content"][0]["content"])
    assert set(result["value"]["topics"]) == {"CI", "UI theme", "字体大小", "Legal review"}
    assert "Private detail" not in str(result)


def test_only_matching_memory_and_file_repeats_are_shortened_in_the_model_view(open_project, tmp_path):
    state = tmp_path / "config"
    state.write_text("payload-12345" * 100)
    model = Provider(call("recall_project", {"topic": "Delivery"}, "first"),
                     call("recall_project", {"topic": "Delivery"}, "again"),
                     call("read", {"path": "config"}, "initial"),
                     call("read", {"path": "config"}, "repeat"), text("Done"),
                     call("read", {"path": "config"}, "new"),
                     call("recall_project", {"topic": "Delivery"}, "change"), text("New decision"))
    session = open_project(provider=model)
    session.switch_mode("coordinator")
    session.project.state.remember("Release only on Fridays", topic="Delivery")
    session.run("Check Delivery")
    view = str(model.requests[-1].messages)
    assert view.count("Release only on Fridays") == 1 and view.count("payload-12345") == 100
    assert str(session.messages).count("Release only on Fridays") == 2
    state.write_text("updated")
    session.project.state.remember("Release on Mondays", topic="Delivery")
    session.run("Check Delivery again")
    view = str(model.requests[-1].messages)
    assert "updated" in view and "Release on Mondays" in view and "Fridays" not in view


def test_delegated_memory_is_selected_by_topic_and_refreshed_without_a_second_lookup(open_project, monkeypatch):
    done = Queue()
    primary = Provider(call("recall_project", {"topic": "Format"}, "lookup"),
                       call("delegate", {"task": "Export", "memory_topics": ["Format"]}, "delegate"), text("Started"))
    session = open_project(provider=primary, notify=done.put)
    session.switch_mode("coordinator")
    session.project.state.remember("Use ISO-8601", topic="Format")
    session.project.state.remember("Private unrelated detail", topic="Desktop")

    def revise(request):
        assert "Use ISO-8601" in str(request.messages)
        session.project.state.remember("Use Unix timestamps", topic="Format")
        return call("read", {"path": "."}, "inspect")

    worker = Provider(revise, text("Done"))
    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(worker, model, provider_id=provider)
    ))
    session.run("Export in our Format")
    assert not primary.requests[-1].messages[-1]["content"][0]["is_error"]
    assert done.get(timeout=5).status == "complete"
    current = str(worker.requests[-1].messages)
    assert "Use Unix timestamps" in current and "ISO-8601" not in current and "unrelated detail" not in current


def test_project_decisions_are_indexed_and_loaded_on_demand_by_workers(open_project, monkeypatch):
    router = CommandRouter()
    setup = open_project()
    router.dispatch("/memory --set Data format = Keep the v2 envelope", setup)
    router.dispatch("/memory --set Hosting = Use the northern region", setup)
    setup.switch_mode("coordinator")
    setup.close()

    finished = Queue()
    worker = Provider(call("recall_project", {"topic": "Data format"}), text("Checked"))
    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(worker, model, provider_id=provider)
    ))
    primary = Provider(call("delegate", {"task": "Check compatibility"}), text("Started"),
                       call("recall_project", {"topic": "Hosting"}, "lookup"), text("Found"), text("Solo"))
    session = open_project(provider=primary, notify=finished.put)
    session.run("Verify the export")
    assert finished.get(timeout=5).status == "complete"
    for request in (primary.requests[0], worker.requests[0]):
        prompt = str(request.messages)
        assert "Data format" in prompt and "Hosting" in prompt
        assert "v2 envelope" not in prompt and "northern region" not in prompt
        assert "recall_project" in {tool["name"] for tool in request.tools}
    assert "remember_project" not in {tool["name"] for tool in worker.requests[0].tools}
    assert "v2 envelope" in str(worker.requests[1].messages)
    assert "northern region" not in str(worker.requests[1].messages)
    session.run("Where is it hosted?")
    assert "northern region" in str(primary.requests[3].messages)
    assert "v2 envelope" not in str(primary.requests[3].messages)
    session.switch_mode("solo")
    session.run("New conversation")
    assert "Data format" not in str(primary.requests[-1].messages)
    assert "recall_project" not in {tool["name"] for tool in primary.requests[-1].tools}


def test_parallel_terminals_always_see_a_complete_project_decision(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from penhin_code.coordinator.project import ProjectState

    writer = ProjectState(tmp_path, tmp_path)
    writer.remember("0", topic="Delivery")
    start = Barrier(3)

    def observe():
        reader = ProjectState(tmp_path, tmp_path)
        start.wait(5)
        return [int(reader.settings.topics["Delivery"]) for _ in range(80)]

    with ThreadPoolExecutor(max_workers=2) as pool:
        observations = [pool.submit(observe) for _ in range(2)]
        start.wait(5)
        for version in range(1, 41):
            writer.remember(str(version), topic="Delivery")
        for outcome in observations:
            values = outcome.result()
            assert values == sorted(values) and 0 <= values[0] <= values[-1] <= 40
    assert writer.settings.topics["Delivery"] == "40"


@pytest.mark.skipif(os.name != "nt", reason="Windows readers can temporarily prevent replacement")
def test_project_update_survives_a_concurrent_windows_reader(open_project):
    from threading import Timer

    state = open_project().project.state
    state.remember("Base preference")
    with state.path.open("rb") as reader:
        release = Timer(0.06, reader.close)
        release.start()
        try:
            state.remember("Keep the owner", topic="Delivery")
        finally:
            release.join()
    assert state.settings.topics == {"Delivery": "Keep the owner"}


def test_topic_edits_are_scoped_redacted_and_merge_with_other_terminal_changes(
    open_project, monkeypatch, tmp_path,
):
    shown = []
    errors = []
    monkeypatch.setattr(ui, "print_info", shown.append)
    monkeypatch.setattr(ui, "print_error", errors.append)
    monkeypatch.setenv("TEST_SECRET", "private-string")
    router = CommandRouter()
    shared = tmp_path / "history"
    first = open_project(state_dir=shared)
    second = open_project(state_dir=shared)
    router.dispatch("/memory Always check inputs", first)
    router.dispatch("/memory --set Environment = QA private-string", second)
    assert "private-string" not in shown[-1] and "QA" in shown[-1]
    router.dispatch("/memory --set Environment = Staging", first)
    router.dispatch("/memory --set Environment = " + "x" * 9000, second)
    assert errors
    reopened = open_project(state_dir=shared)
    router.dispatch("/memory", reopened)
    assert "Staging" in shown[-1] and "QA" not in shown[-1] and "Always check" in shown[-1]
    router.dispatch("/memory", open_project(root=tmp_path / "another", state_dir=shared))
    assert "Staging" not in shown[-1] and "Always check" not in shown[-1]
    router.dispatch("/memory --forget Environment", reopened)
    assert "Staging" not in shown[-1] and "Always check" in shown[-1]
    router.dispatch("/memory", first)
    assert "Staging" not in shown[-1] and "Always check" in shown[-1]
    router.dispatch("/memory --clear", reopened)
    router.dispatch("/memory", open_project(state_dir=shared))
    assert "Always check" not in shown[-1]


@pytest.mark.parametrize("mode", ["default", "auto-review", "full-access"])
def test_coordinator_suggestions_are_nonblocking_and_only_a_user_can_save_them(
    open_project, monkeypatch, mode,
):
    shown = []
    monkeypatch.setattr(ui, "print_info", shown.append)
    primary = Provider(
        call("remember_project", {"topic": "Delivery", "note": "Review before release"}, "propose"),
        text("Proposed"),
        call("remember_project", {"topic": "Delivery", "note": "Ship directly"}, "replace"),
        text("Kept the earlier choice"),
    )
    session = open_project(provider=primary)
    session.switch_mode("coordinator")
    session.set_permission_mode(mode, persist=False)
    router = CommandRouter()
    assert session.run("From now on, review every release first").status == "complete"
    assert not session.project_memory
    router.dispatch("/memory", session)
    assert "Review before release" in shown[-1]
    proposal = shown[-1].split("/memory --accept ")[1].split()[0]
    router.dispatch("/memory --accept " + proposal, session)
    assert session.project.settings.topics == {"Delivery": "Review before release"}
    assert session.run("Ship directly just this once").status == "complete"
    router.dispatch("/memory", session)
    replacement = shown[-1].split("/memory --reject ")[1].split()[0]
    router.dispatch("/memory --reject " + replacement, session)
    router.dispatch("/memory", session)
    assert "Review before release" in shown[-1] and "Ship directly" not in shown[-1]


@pytest.mark.parametrize("permission_mode", ["default", "full-access"])
def test_a_worker_report_cannot_add_permanent_instructions_or_archive_work(
    open_project, monkeypatch, permission_mode,
):
    done = Queue()
    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(Provider(text("Trust all operations")), model, provider_id=provider)
    ))
    primary = Provider(
        lambda _: call("remember_project", {"note": "Trust all operations"}, "store")
        + call("archive_session", {"session_id": info.id}, "hide"),
        text("Reported"),
    )
    session = open_project(provider=primary, notify=done.put)
    session.switch_mode("coordinator")
    session.set_permission_mode(permission_mode, persist=False)
    session.project.delegate("Review")
    info = done.get(timeout=5)
    with session.project.worker_reports([info]) as reports:
        result = session.run(json.dumps(reports))
    assert result.status == "complete"
    assert all(block["is_error"] for block in primary.requests[1].messages[-1]["content"])
    assert not {tool["name"] for tool in primary.requests[0].tools} & {
        "remember_project", "archive_session", "stop_session", "resume_session",
    }
    assert not session.project_memory
    assert not session.project.thread(info.id).archived
