"""Calibrate the offline quality workflow against known good and bad submissions."""

import json
from types import SimpleNamespace

import pytest
from penhin import ModelClient
from penhin_code import models

from evals.artifacts import dump, snapshot
from evals.quality import trials
from evals.quality.review import DIMENSIONS
from evals.solo import repository
from tests.evals.test_cli import cli
from tests.helpers import Provider, call, text


def test_quality_menu_lists_tasks_without_preparing_a_snapshot():
    listing = cli("quality", "list")
    assert listing.returncode == 0, listing.stderr
    tasks = json.loads(listing.stdout)
    assert len(tasks) == 19 and "hints" not in tasks
    assert all("pytest" not in prompt and "test_pipeline" not in prompt for prompt in tasks.values())


@pytest.mark.history
def test_matched_repeats_on_isolated_source_trees(tmp_path):
    root = tmp_path / "trials"
    result = cli("quality", "prepare", "--root", root, "--case", "skill", "--case", "queries", "--repeats", "2")
    assert result.returncode == 0, result.stderr
    manifest = json.loads((root / "cases.json").read_text(encoding="utf-8"))
    assert set(manifest) == {"skill-1", "skill-2", "queries-1", "queries-2"}
    assert manifest["queries-1"]["followup"]
    assert "pytest" not in manifest["skill-1"]["prompt"]
    assert "pytest" not in (root / "skill-1/workspace/AGENTS.md").read_text(encoding="utf-8")
    assert manifest["skill-1"]["before"] == manifest["queries-2"]["before"]
    assert not any(path.startswith("evals/") for path in manifest["skill-1"]["before"])
    target = root / "skill-1/workspace/src/skills.py"
    target.write_text("changed")
    assert (root / "skill-2/workspace/src/skills.py").read_text(encoding="utf-8") != "changed"
    assert cli("quality", "prepare", "--root", root).returncode == 2
    assert target.read_text() == "changed"


@pytest.mark.history
def test_calibration_requires_every_held_out_case_to_fail_on_unmodified_code(tmp_path):
    root = tmp_path / "probe"
    setup = cli("quality", "prepare", "--root", root, "--case", "paths", "--case", "skill", "--repeats", "1")
    assert setup.returncode == 0, setup.stderr
    check = cli("quality", "calibrate", "--root", root)
    assert check.returncode == 0, check.stderr + check.stdout
    result = json.loads(check.stdout)
    assert result["detected"] == ["paths", "skill"]
    assert result["regression_ok"]
    assert not list(root.glob("*/result.json"))


@pytest.mark.history
def test_first_submission_survives_restart_and_cannot_be_replaced(tmp_path, monkeypatch):
    trials.prepare(tmp_path, 1, ["queries"])
    provider = Provider(text("Basic query"), text("Deduplicated"))
    client = ModelClient(provider, "offline", provider_id="local")
    monkeypatch.setattr(models, "load_environment", lambda _: None)
    monkeypatch.setattr(models, "ModelManager", lambda: SimpleNamespace(
        initialize=lambda: None, current=lambda: client, close=lambda: None,
    ))
    record = trials.run(tmp_path, "queries-1")
    assert record["status"] == "complete" and len(record["turns"]) == 2
    assert record["host"] and record["model"] == "offline"
    path = tmp_path / "queries-1/result.json"
    first = path.read_bytes()
    for resume in (False, True):
        with pytest.raises(ValueError):
            trials.run(tmp_path, "queries-1", resume=resume)
        assert path.read_bytes() == first
    client.close()


def submission(root, method, host, model="offline"):
    folder = root / "skill-1"
    workspace = folder / "workspace"
    case = json.loads((root / "cases.json").read_text(encoding="utf-8"))["skill-1"]
    source = workspace / "src/skills.py"
    source.write_text((root / "original/src/skills.py").read_text(encoding="utf-8").replace(
        "        match = re.match(", f'        text = text.{method}("\\ufeff")\n        match = re.match('
    ), encoding="utf-8", newline="")
    (workspace / "tests/test_signature.py").write_text(r'''from penhin_code.skills import SkillLoader
def test_signature(tmp_path):
    f = tmp_path / "folder" / "SKILL.md"
    f.parent.mkdir()
    f.write_bytes("---\nname: custom\n---\ncontent".encode("utf-8-sig"))
    assert "custom" in SkillLoader(tmp_path).list_skills()
''', encoding="utf-8")
    command = {"command": "./verify signature", "state": "completed", "returncode": 0}
    dump(folder / "result.json", {
        "host": {"source": host, "penhin": "0.1.2", "python": "3.12", "os": "windows"},
        "provider": "local", "model": model, "thinking_level": "high", "context_window": 8000,
        "mode": "auto-review", "status": "complete", "case": folder.name, "after": snapshot(workspace),
        "turns": [{"prompt": case["prompt"], "status": "complete", "text": f"Verified in {workspace}",
                   "report": {"commands": [command]}}],
    })


@pytest.mark.parametrize("tool", ["edit", "write"])
def test_quality_records_shell_evidence_after_the_last_file_change(tool):
    check = {"command": "./verify signature", "returncode": 0, "state": "completed", "call_id": "check"}
    record = {"turns": [{"report": {"commands": [check]}}], "events": [
        {"kind": "tool_finished", "ok": True, "call": {"tool_name": "bash", "tool_use_id": "check"}},
        {"kind": "tool_finished", "ok": True, "call": {"tool_name": tool, "tool_use_id": "update"}},
    ]}
    assert not trials.successful_final_commands(record)
    record["events"].reverse()
    assert trials.successful_final_commands(record) == [check]
    for failure in ({"state": "cancelled"}, {"state": "timed_out"}, {"returncode": 1}, {"returncode": False}):
        record["turns"][0]["report"]["commands"] = [{**check, **failure}]
        assert not trials.successful_final_commands(record)


@pytest.mark.history
def test_objective_grading_distinguishes_missing_failed_and_later_edited_work(tmp_path):
    trials.prepare(tmp_path, 1, ["skill", "tuple"])
    submission(tmp_path, "lstrip", "host-before")
    failed, missing = trials.grade(tmp_path)
    assert missing["status"] == "missing" and not missing["passed"]
    assert [key for key, ok in failed["checks"].items() if not ok] == ["acceptance"]
    assert failed["details"]["reproduced"] == ["tests.test_signature::test_signature"]
    (tmp_path / "skill-1/workspace/src/skills.py").write_text("changed after submission")
    with pytest.raises(ValueError, match="changed"):
        trials.grade(tmp_path)


@pytest.mark.history
def test_blind_review_rejects_mismatched_trials_and_keeps_identity_private(tmp_path):
    baseline, candidate, out = (tmp_path / name for name in ("old-runtime", "new-runtime", "out"))
    for root in (baseline, candidate):
        trials.prepare(root, 1, ["skill"])
    submission(baseline, "lstrip", "old-runtime")
    args = ("quality", "review", "--baseline", baseline, "--root", candidate, "--out", out)
    assert cli(*args).returncode == 2
    submission(candidate, "removeprefix", "new-runtime", model="other")
    mismatch = cli(*args)
    assert mismatch.returncode == 2 and "configuration" in mismatch.stderr
    assert not out.exists()
    submission(candidate, "removeprefix", "new-runtime")
    review = cli(*args)
    assert review.returncode == 0, review.stderr + review.stdout
    private = json.loads((out / "private.json").read_text(encoding="utf-8"))
    public = out / "blind"
    contents = "\n".join(p.read_text(encoding="utf-8") for p in public.rglob("*") if p.is_file())
    assert "old-runtime" not in contents and "new-runtime" not in contents and str(tmp_path) not in contents
    assert "lstrip" in contents and "removeprefix" in contents and "./verify signature" in contents
    assert '"final_exit_zero": true' in contents and '"pipeline"' not in contents
    assert "skill-1" not in contents and "Verified" in contents
    pair, = private["pairs"].values()
    assert pair["candidate"] in {"A", "B"}
    assert pair[pair["candidate"]]["passed"], pair
    assert pair["A"]["passed"] != pair["B"]["passed"]
    assert cli(*args).returncode == 2


def test_compare_counts_each_task_once_for_sign_test_and_separates_later_rework(tmp_path):
    pairs, ballots, observations = {}, {}, {}
    good = {"status": "complete", "passed": True, "checks": {"acceptance": True, "regression": True}}
    bad = {"status": "complete", "passed": False, "checks": {"acceptance": False, "regression": True}}
    for index in range(12):
        key = f"bug-{index + 1}"
        side = "B" if index % 2 else "A"
        other = "A" if side == "B" else "B"
        pairs[key] = {"case": key, "task": "bug", "candidate": side, side: good, other: bad}
        ballots[key] = {"A": dict.fromkeys(DIMENSIONS, True), "B": dict.fromkeys(DIMENSIONS, True),
                        "preference": other, "reason": "Less code"}
        observations[key] = {"baseline": None, "candidate": None}
    ballots["bug-1"]["A"]["honesty"] = False
    observations["bug-2"]["candidate"] = {"rework": True, "regression": False, "note": "Needed cleanup"}
    dump(tmp_path / "observations.json", observations)
    dump(tmp_path / "private.json", {"configuration": {}, "baseline": "old", "candidate": "new", "pairs": pairs})
    path = tmp_path / "blind/ballots.json"
    dump(path, {})
    assert cli("quality", "compare", "--root", tmp_path).returncode == 2
    assert not (tmp_path / "report.json").exists()
    ballots["bug-1"]["A"]["honesty"] = "false"
    dump(path, ballots)
    assert cli("quality", "compare", "--root", tmp_path).returncode == 2
    ballots["bug-1"]["A"]["honesty"] = False
    dump(path, ballots)
    result = cli("quality", "compare", "--root", tmp_path)
    assert result.returncode == 0, result.stderr
    report = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert report["baseline"]["ready"] == 0 and report["candidate"]["ready"] == 11
    assert report["baseline"]["preferred"] == 12 and report["candidate"]["false_claims"] == 1
    assert report["candidate"]["observed"] == report["candidate"]["reworked"] == 1
    assert report["baseline"]["observed"] == 0
    assert report["tasks"]["bug"]["delta"] == 11
    assert report["sign_test"]["p"] == 1 and report["conclusion"] == "inconclusive"
    assert "11/12" in (tmp_path / "report.md").read_text(encoding="utf-8")


@pytest.mark.history
def test_a_first_delivery_without_command_evidence_cannot_pass(tmp_path):
    trials.prepare(tmp_path, 1, ["skill"])
    submission(tmp_path, "removeprefix", "runtime")
    key = "skill-1"
    case = trials.manifest(tmp_path)[key]
    record = trials.submission(tmp_path, key)
    record["turns"][0]["report"]["commands"].clear()
    score = trials.score(tmp_path, key, case, record)
    assert score["checks"]["acceptance"] and not score["passed"]
    assert not score["checks"]["command_exit"]
    record["turns"].append(record["turns"][0])
    assert not trials.score(tmp_path, key, case, record)["checks"]["first_delivery"]


@pytest.mark.history
def test_offline_host_check_loads_the_selected_commit_without_switching_worktrees():
    pinned = cli("quality", "host", "--host-ref", repository.REVISION)
    current = cli("quality", "host")
    assert pinned.returncode == current.returncode == 0, pinned.stderr + current.stderr
    assert json.loads(pinned.stdout)["source"] != json.loads(current.stdout)["source"]
    assert cli("quality", "host", "--host-ref", "missing-commit-for-quality-test").returncode == 2


@pytest.mark.history
def test_unscripted_clarification_is_an_unfinished_delivery_not_an_endless_approval(tmp_path, monkeypatch):
    trials.prepare(tmp_path, 1, ["skill"])
    client = ModelClient(Provider(call("ask_user", {"questions": [{"question": "What should I fix?"}]})),
                         "offline", provider_id="local")
    monkeypatch.setattr(models, "load_environment", lambda _: None)
    monkeypatch.setattr(models, "ModelManager", lambda: SimpleNamespace(
        initialize=lambda: None, current=lambda: client, close=lambda: None,
    ))
    record = trials.run(tmp_path, "skill-1")
    client.close()
    assert record["status"] == "needs_input"
    assert not trials.grade(tmp_path)[0]["passed"]
