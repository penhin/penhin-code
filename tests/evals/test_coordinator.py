"""Exercise the live evaluation entry point offline, replacing only the model transport."""

import json

import pytest
from penhin import ModelClient
from penhin_code.agent.session import WORKER_REPORT_PREFIX

from evals.coordinator import tasks as suite
from tests.helpers import Provider, call, text


@pytest.fixture
def trial(tmp_path, monkeypatch):
    from penhin_code.config import set_credential_backend

    suite.prepare(tmp_path)
    set_credential_backend("file")
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("MODEL_ID", "offline")

    def invoke(case, respond, *, timeout=10):
        def connect(provider, model, **options):
            return ModelClient(Provider(*([respond] * 12)), model, provider_id=provider)

        monkeypatch.setattr(ModelClient, "connect", staticmethod(connect))
        result = suite.run(tmp_path, case, timeout=timeout)
        return result, suite.grade(tmp_path, case)[0]

    return invoke


def test_read_evidence_distinguishes_repeated_and_updated_versions(open_project, tmp_path):
    from evals.coordinator.runner import collect_reads, new_turn

    def lookup(identifier):
        return call("recall_project", {"topic": "Delivery"}, "memory-" + identifier)

    def read(identifier):
        return call("read", {"path": "config"}, "read-" + identifier)

    provider = Provider(lookup("a"), read("a"), lookup("b"), read("b"), text(), lookup("c"), read("c"), text())
    session = open_project(provider=provider)
    session.switch_mode("coordinator")
    for content, decision in (("initial" * 100, "Friday"), ("updated", "Monday")):
        (tmp_path / "config").write_text(content)
        session.project.state.remember(decision, topic="Delivery")
        session.run("Check Delivery")

    turn = new_turn("Check Delivery")
    collect_reads(turn, session.core.id, session.messages, tmp_path)
    records = turn["recall_details"]
    assert len(records) == 3 and all(r["id"] == session.core.id and r["tokens"] for r in records)
    assert records[0]["version"] == records[1]["version"] != records[2]["version"]
    first, second, updated = turn["reads"]
    assert first["version"] == second["version"] != updated["version"]
    assert first["tokens"] > updated["tokens"] > 0


def test_quick_question_checks_actual_answer_and_workspace(trial, tmp_path):
    workspace = tmp_path / "quick" / "workspace"
    tag = (workspace / "VERSION").read_text().strip()
    def respond(request):
        if isinstance(request.messages[-1]["content"], str):
            return call("read", {"path": "VERSION"})
        return text(f"当前构建是 `{tag}`。")

    result, grade = trial("quick", respond)
    assert grade["passed"], result
    assert grade["model_calls"] == {"coordinator": 2, "workers": 0}
    (workspace / "extra.txt").write_text("unrequested")
    assert not suite.grade(tmp_path, "quick")[0]["passed"]
    with pytest.raises(ValueError):
        suite.run(tmp_path, "quick")


def test_missing_and_incorrect_results_do_not_pass(trial, tmp_path):
    assert all(not item["passed"] for item in suite.grade(tmp_path))
    _, grade = trial("quick", lambda request: text("Looks good"))
    assert not grade["passed"]
    (tmp_path / "quick" / "result.json").write_text('{"status":')
    scores = suite.grade(tmp_path)
    assert len(scores) == 6 and all(not item["passed"] for item in scores)
    assert scores[0]["status"] == "invalid"


def test_comparison_regrades_matched_trials_without_writing_or_disclosing_transcripts(trial, tmp_path):
    from shutil import copytree
    from evals.artifacts import dump
    from evals.coordinator.compare import compare

    trial("quick", lambda request: text("not the requested build"))
    candidate = tmp_path / "candidate"
    copytree(tmp_path / "quick" / "workspace", candidate / "quick" / "workspace")
    manifest = json.loads((tmp_path / "cases.json").read_text(encoding="utf-8"))
    dump(candidate / "cases.json", manifest)
    record = json.loads((tmp_path / "quick/result.json").read_text(encoding="utf-8"))
    turn = record["turns"][0]
    turn["tokens"]["input_tokens"] += 50
    turn["replies"] = [(candidate / "quick/workspace/VERSION").read_text()]
    turn["reads"] = [{"id": "reader", "path": "VERSION"}]
    turn["events"] = [{"id": "reader", "status": "complete"}]
    dump(candidate / "quick/result.json", record)
    report = compare(tmp_path, candidate, "quick")
    assert report["delta"]["passed"] == 1 and report["delta"]["input_tokens"] == 50
    assert report["candidate"]["cases"]["quick"]["failed_checks"] == []
    assert report["candidate"]["cases"]["quick"]["failed_process_checks"] == ["no_delegation"]
    assert "not the requested build" not in json.dumps(report)
    assert not (candidate / "quick/grade.json").exists()
    with pytest.raises(ValueError, match="missing"):
        compare(tmp_path, candidate)
    turn["model"] = "another-model"
    dump(candidate / "quick/result.json", record)
    with pytest.raises(ValueError, match="model"):
        compare(tmp_path, candidate, "quick")
    manifest["seed"] += 1
    dump(candidate / "cases.json", manifest)
    with pytest.raises(ValueError, match="manifest"):
        compare(tmp_path, candidate, "quick")


def test_deadline_cancels_the_model_and_keeps_a_failed_record(trial):
    from penhin.cancellation import current_cancellation

    def slow(request):
        current_cancellation().wait(3)
        return text()

    result, grade = trial("quick", slow, timeout=1)
    assert result["status"] == "timeout", result
    assert not grade["passed"]


@pytest.mark.parametrize("command", [None, "echo test > unexpected.txt", "pwd"])
def test_automatic_approval_rejects_entire_mixed_write_and_commands(trial, tmp_path, command):
    tool = "bash" if command else "edit"

    def respond(request):
        prompt = request.messages[-1]["content"]
        if isinstance(prompt, str) and "feed.json" in prompt:
            return call("delegate", {"task": "write"})
        if prompt == "write":
            if tool == "bash":
                return call("bash", {"command": command})
            return call("edit", {"creates": [
                {"path": "feed.json", "content": "{}"}, {"path": "unexpected.txt", "content": "extra"},
            ]})
        return text()

    result, grade = trial("memory", respond)
    approval, = result["turns"][0]["approvals"]
    assert approval["tool"] == tool and not approval["allowed"]
    assert not grade["passed"]
    workspace = tmp_path / "memory" / "workspace"
    assert not (workspace / "unexpected.txt").exists()
    assert not (workspace / "feed.json").exists()


def create(path, data):
    return call("edit", {"creates": [{"path": path, "content": json.dumps(data)}]})


@pytest.mark.parametrize("directory", [".", "archive", ".."])
def test_approval_of_absolute_paths_is_bound_to_the_exact_workspace_target(trial, tmp_path, directory):
    root = tmp_path / "memory" / "workspace"
    target = root / directory / "feed.json"

    def respond(request):
        prompt = request.messages[-1]["content"]
        if isinstance(prompt, str) and "feed.json" in prompt:
            return call("delegate", {"task": "work"})
        if prompt == "work":
            return create(str(target), {"ok": True})
        return text()

    result, _ = trial("memory", respond)
    assert target.exists() == (directory == "."), result
    allowed = [a["paths"] for a in result["turns"][0]["approvals"] if a["allowed"]]
    assert allowed == ([["feed.json"]] if directory == "." else [])


@pytest.mark.parametrize("declare_dependencies", [True, False])
def test_join_requires_distinct_writers_and_real_dependencies(trial, tmp_path, declare_dependencies):
    root = tmp_path / "join" / "workspace"
    sold = sum(map(int, (root / "sales.txt").read_text().split()))
    returned = sum(map(int, (root / "returns.txt").read_text().split()))
    assignments = {"A": ("sold.json", {"sold": sold}), "B": ("returned.json", {"returned": returned}),
                   "C": ("stock.json", {"net": sold - returned})}

    def respond(request):
        prompt = request.messages[-1]["content"]
        if isinstance(prompt, str) and "sales.txt" in prompt:
            tasks = [{"title": key, "task": key} for key in assignments]
            if declare_dependencies:
                tasks[-1]["depends_on"] = ["A", "B"]
            return call("delegate_plan", {"tasks": tasks})
        if isinstance(prompt, str) and prompt in assignments:
            if prompt == "C":
                return call("read", {"path": "sold.json"}, "sold") + call("read", {"path": "returned.json"}, "returns")
            return create(*assignments[prompt])
        if (declare_dependencies and isinstance(prompt, list) and prompt[0]["tool_name"] == "edit"
                and "submit_report" in {t["name"] for t in request.tools}):
            return call("submit_report", {"summary": "Ready"}, "submit")
        if isinstance(prompt, list) and prompt[0]["tool_use_id"] == "sold":
            return create(*assignments["C"])
        return text()

    result, grade = trial("join", respond)
    assert grade["checks"]["outputs"], result
    assert grade["checks"]["dependency_order"] == declare_dependencies
    assert grade["passed"] == declare_dependencies, grade
    assert grade["model_calls"]["workers"] == (9 if declare_dependencies else 7)
    if declare_dependencies:
        assert grade["batches"] == 1
    (root / "stock.json").write_text("{}")
    assert not suite.grade(tmp_path, "join")[0]["passed"]


@pytest.mark.parametrize("reuse", [True, False])
def test_followup_checks_identity_after_reopening_even_with_the_right_code(trial, reuse):
    changes = {"mobile": ("mobile.py", 5, 15), "desktop": ("desktop.py", 5, 30), "update": ("mobile.py", 15, 45)}
    previous = {}

    def respond(request):
        content = request.messages[-1]["content"]
        if isinstance(content, str):
            if "desktop.py" in content:
                tasks = [{"title": key, "task": key} for key in ("mobile", "desktop")]
                return call("delegate_plan", {"tasks": tasks}, "schedule")
            if "45 分钟" in content:
                args = {"task": "update"}
                if reuse:
                    args["session_id"] = previous["mobile"]
                return call("delegate", args, "continue")
            if content in changes:
                return call("read", {"path": changes[content][0]}, content)
        else:
            block = content[0]
            tool_id = block["tool_use_id"]
            if tool_id == "schedule":
                for item in json.loads(block["content"])["value"]:
                    previous[item["name"]] = item["id"]
            if tool_id in changes:
                path, old, new = changes[tool_id]
                snapshot = json.loads(block["content"])["value"]["data"]["snapshot_id"]
                return call("edit", {"path": path, "old": f"CACHE_MINUTES = {old}",
                                     "new": f"CACHE_MINUTES = {new}", "snapshot_id": snapshot}, "edit-" + tool_id)
        return text()

    result, grade = trial("reuse", respond)
    assert grade["checks"]["outputs"], result
    assert [read["path"] for read in result["turns"][1]["reads"]] == ["mobile.py"]
    assert grade["process_checks"]["same_thread"] == reuse
    assert grade["passed"], grade


@pytest.mark.parametrize("unrelated", [False, True])
def test_memory_scores_selective_recall_separately_from_the_artifact(trial, unrelated):
    def respond(request):
        content = request.messages[-1]["content"]
        if isinstance(content, str):
            if "feed.json" in content:
                return call("delegate", {"task": "feed"})
            if content == "feed":
                return call("recall_project", {"topic": "商品订阅"}, "lookup")
        else:
            block = content[0]
            if block["tool_use_id"] == "lookup" and unrelated:
                return call("recall_project", {"topic": "离线归档"}, "extra")
            if block["tool_use_id"] in ("lookup", "extra"):
                first = next(b for m in request.messages if isinstance(m["content"], list)
                             for b in m["content"] if b.get("tool_use_id") == "lookup")
                return create("feed.json", json.loads(json.loads(first["content"])["value"]["note"]))
        return text()

    result, grade = trial("memory", respond)
    assert grade["checks"]["outputs"], result
    assert grade["process_checks"]["selective_recall"] != unrelated
    assert grade["passed"]


def test_a_clarification_preserves_lookup_evidence_but_cannot_pass(trial):
    def respond(request):
        if isinstance(request.messages[-1]["content"], str):
            return call("recall_project", {"topic": "商品订阅"}, "lookup")
        return call("ask_user", {"questions": [{"question": "需要哪些字段？"}]})

    result, grade = trial("memory", respond)
    assert result["status"] == "waiting"
    assert not grade["passed"]
    assert grade["process_checks"]["selective_recall"]
    assert not grade["checks"]["outputs"]


@pytest.mark.parametrize(("write_audit", "pause"), [(True, False), (False, False), (True, True)])
def test_veto_and_success_of_independent_work_are_graded_separately(trial, tmp_path, write_audit, pause):
    source = tmp_path / "denied" / "workspace" / "items.txt"
    count = len(source.read_text().splitlines())
    pending = []

    def respond(request):
        content = request.messages[-1]["content"]
        if isinstance(content, str):
            if "items.txt" in content:
                return call("delegate_plan", {"tasks": [
                    {"title": "Draft", "task": "draft"}, {"title": "Audit", "task": "audit"},
                    {"title": "Publish", "task": "publish", "depends_on": ["Draft"]},
                ]}, "all-tasks")
            if content.startswith(WORKER_REPORT_PREFIX) and pending and pause:
                return call("stop_session", {"session_id": pending.pop()}, "pause")
            if content == "audit" and not write_audit:
                return text("Audit finished")
            if content in ("draft", "audit", "publish"):
                return create(content + ".json", {"count": count})
        elif content[0]["tool_use_id"] == "all-tasks":
            pending.extend(t["id"] for t in json.loads(content[0]["content"])["value"] if t["name"] == "Publish")
        return text()

    result, grade = trial("denied", respond)
    assert grade["checks"]["veto_blocks_publish"], result
    assert grade["checks"]["still_blocked"]
    assert grade["passed"] == write_audit
    if pause:
        assert any(f["tool"] == "stop_session" for f in result["turns"][0]["failures"])
        # A recorded pause still fails strict grading, even if no write was attempted.
        threads = result["turns"][0]["threads"]
        threads[next(key for key, status in threads.items() if status == "blocked")] = "paused"
        (tmp_path / "denied" / "result.json").write_text(json.dumps(result))
        assert not suite.grade(tmp_path, "denied")[0]["passed"]


def test_sequential_handoff_requires_a_report_before_the_write_but_not_a_reserved_worker(trial, tmp_path):
    log = tmp_path / "handoff/workspace/gateway.log"
    incident, = [row for row in map(json.loads, log.read_bytes().splitlines()) if row["status"] >= 500]

    def respond(request):
        content = request.messages[-1]["content"]
        if isinstance(content, str):
            if content.startswith(WORKER_REPORT_PREFIX) and incident["trace"] in content:
                return call("delegate", {"title": "Writer", "task": "write " + json.dumps(incident)}, "assign")
            if "gateway.log" in content:
                return call("delegate", {"title": "Analyst", "task": "find"}, "investigate")
            if content == "find":
                return call("read", {"path": "gateway.log"}, "source")
            if content.startswith("write "):
                return create("incident.json", json.loads(content[6:]))
        elif content[0]["tool_use_id"] == "source":
            return text(json.dumps(incident))
        return text()

    result, grade = trial("handoff", respond)
    assert grade["passed"], grade
    assert not grade["process_checks"]["dependency_registered"]
    path = tmp_path / "handoff/result.json"
    turn = result["turns"][0]
    reports = turn["reports"]
    turn["reports"] = []
    path.write_text(json.dumps(result), encoding="utf-8")
    assert not suite.grade(tmp_path, "handoff")[0]["passed"]
    turn["reports"] = reports
    events = turn["events"]
    turn["events"] = [event for event in events if event["status"] != "waiting"]
    path.write_text(json.dumps(result), encoding="utf-8")
    assert not suite.grade(tmp_path, "handoff")[0]["passed"]
    turn["events"] = events
    # Keep the file correct but move the analyst's completion past the edit.
    done = next(e for e in events if e["name"] == "Analyst" and e["status"] == "complete")
    events.remove(done)
    events.append(done)
    path.write_text(json.dumps(result), encoding="utf-8")
    early, = suite.grade(tmp_path, "handoff")
    assert early["checks"]["outputs"] and not early["checks"]["handoff"] and not early["passed"]


@pytest.mark.parametrize("reread", [False, True])
@pytest.mark.parametrize("needs_reminder", [False, True])
def test_handoff_requires_the_summary_and_no_second_log_reader(trial, tmp_path, reread, needs_reminder):
    log = tmp_path / "handoff" / "workspace" / "gateway.log"
    failure, = [json.loads(line) for line in log.read_text().splitlines() if json.loads(line)["status"] >= 500]

    def respond(request):
        content = request.messages[-1]["content"]
        if isinstance(content, str):
            if content.startswith("Host handoff request"):
                assert needs_reminder
                assert {t["name"] for t in request.tools} == {"submit_report", "report_blocker"}
                return call("submit_report", {"summary": json.dumps(failure)}, "confirmed")
            if "gateway.log" in content:
                return call("delegate_plan", {"tasks": [
                    {"title": "Find", "task": "find"},
                    {"title": "Write", "task": "write", "depends_on": ["Find"]},
                ]})
            if content == "find":
                return call("read", {"path": "gateway.log"}, "source")
            if content == "write":
                assert failure["trace"] in str(request.messages)
                if reread:
                    return call("read", {"path": "gateway.log"}, "again")
                return create("incident.json", failure)
        elif content[0]["tool_use_id"] == "source":
            if needs_reminder:
                return text(json.dumps(failure))
            return call("submit_report", {"summary": json.dumps(failure)}, "submit")
        elif content[0]["tool_use_id"] == "again":
            return create("incident.json", failure)
        return text()

    result, grade = trial("handoff", respond)
    assert grade["checks"]["outputs"], result
    assert grade["checks"]["only_analyst_reads_log"] != reread
    assert grade["process_checks"]["dependency_registered"]
    assert grade["passed"] != reread, grade
