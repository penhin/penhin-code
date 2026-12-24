"""Exercise project conversations through the host, using offline model providers."""

import os
import subprocess
import sys
from queue import Queue
from threading import Event

import pytest
from penhin import ModelClient
from penhin_code.cli.commands import CommandRouter
from penhin_code.tools.workspace import Workspace

from tests.helpers import Provider, call, delivered, submission, text


def test_worktree_requires_a_git_root_and_an_explicit_output_before_dispatch(open_project):
    provider = Provider(
        call("delegate", {"task": "Try", "worktree": True}, "no-files"),
        call("delegate", {"task": "Try", "worktree": True, "required_edits": ["file"]}, "no-repo"),
        text("Cannot isolate"),
    )
    session = open_project(provider=provider)
    session.switch_mode("coordinator")
    session.run("Use separate worktrees")
    assert all(request.messages[-1]["content"][0]["is_error"] for request in provider.requests[1:])
    assert not [t for t in session.project.sessions() if t.managed]


@pytest.mark.parametrize("conflict", [False, True])
def test_worktree_publishes_declared_files_only_after_verification_and_detects_conflicts(
    open_project, tmp_path, monkeypatch, conflict,
):
    def git(*args):
        return subprocess.run(["git", *args], cwd=tmp_path, check=True, text=True, capture_output=True).stdout

    git("init", "-q")
    target = tmp_path / "value.txt"
    target.write_text("base")
    (tmp_path / "verify.py").write_text("from pathlib import Path\nassert Path('value.txt').read_text() == 'draft2'")
    git("add", "value.txt", "verify.py")
    git("-c", "user.name=T", "-c", "user.email=t@example.invalid", "commit", "-qm", "base")
    target.write_text("draft1")
    (tmp_path / "personal.txt").write_text("unrelated")
    done = Queue()
    worker = Provider(
        call("edit", {"path": "value.txt", "old": "draft1", "new": "draft2"}, "write"),
        call("run_required_check", {}, "verify"), text("Ready"),
    )
    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(worker, model, provider_id=provider)
    ))
    command = ("python" if os.name == "nt" else "python3") + " verify.py"
    primary = Provider(call("delegate", {"task": "Update", "worktree": True,
                                         "required_edits": ["value.txt"], "required_check": command}), text("Started"))
    session = open_project(provider=primary, notify=done.put)
    session.switch_mode("coordinator")
    session.run("Verify this change in a worktree")
    assert not primary.requests[-1].messages[-1]["content"][0]["is_error"]
    waiting = done.get(timeout=8)
    assert waiting.status == "waiting", waiting
    session.project.reply(waiting.id, waiting.request_id, "permission.allow_once")
    checking = done.get(timeout=8)
    assert checking.status == "waiting", checking
    assert target.read_text() == "draft1" and git("worktree", "list").count("detached") == 1
    session.close()
    if conflict:
        target.write_text("outside")
    reopened = open_project(provider=Provider(), notify=done.put)
    reopened.project.reply(checking.id, checking.request_id, "permission.allow_once")
    result = done.get(timeout=8)
    assert result.evidence["commands"] == 1 and result.evidence["nonzero_exits"] == 0
    if conflict:
        assert result.status == "failed" and "conflict" in result.summary.lower()
        assert target.read_text() == "outside" and "detached" in git("worktree", "list")
    else:
        assert result.delivery == "delivered", result
        assert target.read_text() == "draft2" and "detached" not in git("worktree", "list")
    assert (tmp_path / "personal.txt").read_text() == "unrelated"
    assert git("diff", "--cached") == ""


def test_private_reader_is_read_only_and_only_reports_reach_the_team(open_project, tmp_path, monkeypatch):
    (tmp_path / "incident.log").write_text("private123")
    (tmp_path / "public.txt").write_text("public123")
    done = Queue()
    reader = Provider(call("read", {"path": "incident.log"}, "readraw"), *delivered("One incident"))
    writer = Provider(call("read", {"path": ".", "query": "123"}, "scan"),
                      call("read", {"path": ".", "pattern": "*"}, "ls"),
                      call("read", {"path": "./incident.log"}, "bypass"), text("Received"))
    workers = iter([reader, writer])
    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(next(workers), model, provider_id=provider)
    ))
    primary = Provider(
        call("read", {"path": "incident.log"}, "premature"),
        call("delegate_plan", {"tasks": [
            {"title": "Analyst", "task": "Diagnose", "read_only": True, "private_inputs": ["incident.log"]},
            {"title": "Writer", "task": "Use the report", "depends_on": ["Analyst"]},
        ]}, "assign"), text("Started"),
        call("read", {"path": ".", "query": "123"}, "scan"), text("Finished"),
    )
    session = open_project(provider=primary, notify=done.put)
    session.switch_mode("coordinator")
    session.set_permission_mode("full-access", persist=False)
    assert CommandRouter().dispatch("/access --reserve incident.log", session)
    session.run("Only the analyst can read the log")
    assert primary.requests[1].messages[-1]["content"][0]["is_error"]
    assert {done.get(timeout=5).status, done.get(timeout=5).status} == {"complete"}
    session.run("Check")
    assert "private123" in str(reader.requests[-1].messages)
    assert not {"edit", "write", "bash"} & {t["name"] for t in reader.requests[0].tools}
    assert "write" in {t["name"] for t in writer.requests[0].tools}
    assert "inspect_session" not in {t["name"] for t in primary.requests[-1].tools}
    assert "delegate_delivery" not in str(primary.requests[-1].tools) + primary.requests[-1].system
    assert "bash" not in {t["name"] for t in writer.requests[0].tools}
    assert writer.requests[-1].messages[-1]["content"][0]["is_error"]
    assert "One incident" in str(writer.requests[0].messages)
    for request in [primary.requests[-1], writer.requests[-1]]:
        assert "private123" not in str(request.messages) and "public123" in str(request.messages)
    assert "incident.log" not in writer.requests[2].messages[-1]["content"][0]["content"]
    assert session.project.settings.private_inputs
    CommandRouter().dispatch("/access --release incident.log", session)
    assert not session.project.settings.private_inputs


def test_same_file_workers_are_serialized_and_other_terminals_cannot_edit_the_reserved_file(
    open_project, tmp_path, monkeypatch,
):
    from penhin_code.tools.files import run_edit
    from penhin_code.tools.workspace import using_workspace

    done = Queue()
    target = tmp_path / "guide"
    target.write_text("base")
    worker = Provider(
        call("edit", {"path": "guide", "old": "base", "new": "first"}, "write1"),
        *delivered("Wrote first"),
        call("edit", {"path": "guide", "old": "first", "new": "second"}, "write2"),
        text("Done"),
    )
    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(worker, model, provider_id=provider)
    ))
    primary = Provider(call("delegate_plan", {"tasks": [
        {"title": "First", "task": "Write first", "required_edits": ["guide"]},
        {"title": "Second", "task": "Revise", "required_edits": ["./guide"]},
    ]}), text("Started"))
    session = open_project(provider=primary, notify=done.put)
    session.switch_mode("coordinator")
    session.run("Edit the guide in two steps")
    first = done.get(timeout=5)
    second = next(i for i in session.project.sessions() if i.name == "Second")
    assert second.blocked_by == ("First",)
    with using_workspace(Workspace(tmp_path)):
        assert not run_edit("guide", "base", "intruder").ok
    probe = subprocess.run([sys.executable, "-c", """
import sys
from pathlib import Path
from penhin_code.tools.workspace import Workspace, using_workspace
from penhin_code.tools.files import run_edit

with using_workspace(Workspace(Path(sys.argv[1]))):
    print(run_edit('guide', 'base', 'another process').error)
""", str(tmp_path)], capture_output=True, text=True, check=True, timeout=12)
    assert "Another task owns" in probe.stdout and target.read_text() == "base"
    session.project.reply(first.id, first.request_id, "permission.allow_once")
    assert done.get(timeout=5).delivery == "delivered"
    request = done.get(timeout=5)
    assert request.id == second.id
    session.project.reply(second.id, request.request_id, "permission.allow_once")
    assert done.get(timeout=5).delivery == "delivered"
    assert target.read_text() == "second"
    with using_workspace(Workspace(tmp_path)):
        assert run_edit("guide", "second", "free").ok


def test_shared_workspace_changes_cannot_fulfil_a_workers_promised_edit(open_project, monkeypatch, tmp_path):
    done = Queue()
    started, written = Event(), Event()
    relative = "translations/labels.csv"

    def respond(request):
        prompt = request.messages[-1]["content"]
        if prompt == "Translate":
            started.set()
            assert written.wait(5)
            return text("Already updated")
        if prompt == "Import":
            assert started.wait(5)
            return call("edit", {"creates": [{"path": relative, "content": "bonjour"}]})
        if prompt == "Correct":
            return call("edit", {"path": relative, "old": "bonjour", "new": "salut"}, "correction")
        if isinstance(prompt, list):
            if prompt[0]["is_error"]:
                # The peer cannot claim the owner's target. An outside writer can still change it.
                assert "Another task owns" in prompt[0]["content"]
                assert not (tmp_path / relative).exists()
                (tmp_path / relative).parent.mkdir(exist_ok=True)
                (tmp_path / relative).write_text("bonjour")
            written.set()
            if prompt[0]["tool_use_id"] == "correction":
                return submission("Corrected")
        return text("Delivered")

    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(Provider(respond, respond, text("Corrected")), model, provider_id=provider)
    ))
    primary = Provider(call("delegate_plan", {"tasks": [
        {"title": "Language", "task": "Translate", "required_edits": [relative]},
        {"title": "Catalog", "task": "Import"},
        {"title": "QA", "task": "Proofread", "depends_on": ["Language"]},
    ]}), text("Started"))
    session = open_project(provider=primary, notify=done.put)
    session.switch_mode("coordinator")
    session.run("Prepare the catalog")
    assert not primary.requests[-1].messages[-1]["content"][0]["is_error"]
    project = session.project
    replies = {item.name: item for item in (done.get(timeout=5), done.get(timeout=5))}
    failed = replies["Language"]
    assert failed.status == "failed" and failed.evidence["changed_files"] == 1
    assert failed.evidence["edited_files"] == 0
    assert replies["Catalog"].evidence["edited_files"] == 0
    assert replies["Catalog"].evidence["tool_failures"] == 1
    assert next(t for t in project.sessions() if t.name == "QA").status == "blocked"
    project.delegate("Correct", session_id=failed.id)
    waiting = done.get(timeout=5)
    project.reply(waiting.id, waiting.request_id, "permission.allow_once")
    assert {done.get(timeout=5).status, done.get(timeout=5).status} == {"complete"}
    assert (tmp_path / relative).read_text() == "salut"


def test_a_queued_followup_keeps_edits_already_delivered_by_its_owner(open_project, monkeypatch):
    done = Queue()
    started, release = Event(), Event()

    def draft(_):
        started.set()
        assert release.wait(5)
        return call("edit", {"creates": [{"path": "guide.md", "content": "guide"}]})

    owner = Provider(draft, text("Saved"),
                     *delivered("Verified the heading"), text("Published"))
    monkeypatch.setattr(ModelClient, "connect", staticmethod(
        lambda provider, model, **kw: ModelClient(owner, model, provider_id=provider)
    ))
    primary = Provider(call("delegate_plan", {"tasks": [
        {"title": "Guide", "task": "Write guide", "required_edits": ["guide.md"]},
        {"title": "Site", "task": "Build site", "depends_on": ["Guide"]},
    ]}), text("Started"))
    session = open_project(provider=primary, notify=done.put)
    session.switch_mode("coordinator")
    session.run("Update site")
    project = session.project
    try:
        assert started.wait(5)
        identifier = next(t.id for t in project.sessions() if t.name == "Guide")
        project.delegate("Also verify the heading", session_id=identifier)
    finally:
        release.set()
    waiting = done.get(timeout=5)
    project.reply(waiting.id, waiting.request_id, "permission.allow_once")
    first = done.get(timeout=5)
    assert first.status == "complete"
    assert {first.summary, done.get(timeout=5).summary} == {"Verified the heading", "Published"}


def test_shell_and_edit_take_turns_but_reads_are_parallel(tmp_path):
    import sys
    from concurrent.futures import ThreadPoolExecutor
    from time import monotonic, sleep

    from penhin_code.tools.files import run_edit, run_read
    from penhin_code.tools.shell import run_bash
    from penhin_code.tools.workspace import using_workspace

    note = tmp_path / "note"
    note.write_text("before")
    script = tmp_path / "writer.py"
    script.write_text(
        "from pathlib import Path\nfrom time import sleep\n"
        "Path('ready').touch()\n"
        "for _ in range(500):\n"
        "    if Path('finish').exists(): break\n"
        "    sleep(.01)\n"
        "Path('note').write_text('shell')\n"
    )

    def invoke(operation, *args):
        with using_workspace(Workspace(tmp_path)):
            return operation(*args)

    with ThreadPoolExecutor(max_workers=3) as pool:
        writer = pool.submit(invoke, run_bash, f'"{sys.executable}" writer.py')
        deadline = monotonic() + 5
        while not (tmp_path / "ready").exists():
            assert monotonic() < deadline
            sleep(.01)
        change = pool.submit(invoke, run_edit, "note", "shell", "edited")
        try:
            assert "before" in pool.submit(invoke, run_read, "note").result(2).message
        finally:
            (tmp_path / "finish").touch()
        assert writer.result(5).ok
        assert change.result(5).ok
    assert note.read_text() == "edited"
