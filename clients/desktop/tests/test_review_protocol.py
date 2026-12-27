"""Read real offline task reports through the desktop's one-shot review protocol."""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from test_host import invoke, set_permissions


REVIEW = Path(__file__).resolve().parents[1] / "review.py"


def preview(root, **request):
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-X", "utf8", "-u", str(REVIEW)],
        cwd=root, env={**os.environ, "HOME": str(root.parent), "USERPROFILE": str(root.parent)},
        input=json.dumps({"op": "task", **request}) + "\n", encoding="utf-8",
        capture_output=True, check=True, timeout=12,
    )
    return json.loads(result.stdout)


@pytest.fixture
def saved_task(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    set_permissions(tmp_path, "full-access")
    saved = invoke(root, "run", text="write", home=tmp_path)[-1]
    task = saved["turns"][0]["task"]
    assert task["status"] == "complete"
    return root, dict(session=saved["session"], report=task["id"], file="note.txt")


def test_review_only_returns_verified_contents_for_the_exact_reloaded_turn(saved_task):
    root, request = saved_task
    reopened = invoke(root, "read", session=request["session"], home=root.parent)[-1]
    assert reopened["turns"][0]["task"]["id"] == request["report"]
    assert preview(root, **request) == {
        "type": "result", "state": "ok", "patch": "@@ -0,0 +1 @@\n+hello\n", "added": 1, "removed": 0,
    }

    other = invoke(root, "run", text="hello", home=root.parent)[-1]
    for wrong in (
        {"session": other["session"]},
        {"report": other["turns"][0]["task"]["id"]},
        {"session": request["session"][:12]},
        {"file": "other.txt"},
    ):
        assert preview(root, **{**request, **wrong}) == {"type": "result", "state": "history"}
    (root / "note.txt").write_text("later private edit", encoding="utf-8")
    assert preview(root, **request) == {"type": "result", "state": "unavailable"}


@pytest.mark.parametrize("target,linked_state", [("report", "history"), ("checkpoint", "unsafe")])
def test_missing_or_redirected_evidence_never_exposes_contents(saved_task, target, linked_state):
    root, request = saved_task
    session = request["session"]
    if target == "report":
        path = root / ".penhin" / "reports" / session / (request["report"] + ".json")
    else:
        folder = root / ".penhin" / "core-sessions" / session
        path = max(folder.glob("*.json"), key=lambda entry: int(entry.stem))
    # Move the valid evidence outside the project. Following the link would
    # still yield a valid preview, so a success here would indicate a leak.
    outside = root.parent / "private-evidence.json"
    path.rename(outside)
    assert preview(root, **request) == {"type": "result", "state": "history"}
    try:
        path.symlink_to(outside)
    except OSError:
        pytest.skip("Creating symbolic links is not permitted")
    assert preview(root, **request) == {"type": "result", "state": linked_state}


@pytest.mark.parametrize("entry", ["checkpoint", ".head", "anchor"])
@pytest.mark.parametrize("link", ["hardlink", "symlink"])
def test_history_readers_reject_redirected_checkpoints_before_loading(saved_task, entry, link):
    root, request = saved_task
    session = request["session"]
    directory = root / ".penhin/core-sessions" / session
    path = directory / ({"anchor": "0.json", ".head": ".head"}.get(entry) or
                        max(directory.glob("*.json"), key=lambda p: int(p.stem)).name)
    outside = root.parent / "outside"
    path.rename(outside)
    original = outside.read_bytes()
    try:
        if link == "hardlink":
            path.hardlink_to(outside)
        else:
            path.symlink_to(outside)
    except OSError:
        pytest.skip("Unable to create link")

    assert preview(root, **request)["state"] == "unsafe"
    assert invoke(root, "read", session=session, home=root.parent)[-1]["type"] == "error"
    assert invoke(root, "list", home=root.parent)[-1]["sessions"] == []
    assert invoke(root, "rename", session=session, text="changed", home=root.parent)[-1]["type"] == "error"
    assert outside.read_bytes() == original


def test_archived_turn_stays_readable_but_unavailable_for_review(saved_task):
    root, request = saved_task
    session = request["session"]
    directory = root / ".penhin/core-sessions" / session
    invoke(root, "archive", session=session, home=root.parent)
    before = {p.name: p.read_bytes() for p in directory.iterdir()}
    assert preview(root, **request)["state"] == "unavailable"
    assert invoke(root, "read", session=session, home=root.parent)[-1]["type"] == "result"
    assert invoke(root, "read", session=session[:12], home=root.parent)[-1]["type"] == "error"
    assert {p.name: p.read_bytes() for p in directory.iterdir()} == before
