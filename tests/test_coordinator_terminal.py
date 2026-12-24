"""Run the actual prompt loop against offline model clients."""

import json

from penhin import ModelClient
from penhin_code import config
from penhin_code.cli import main, ui
from prompt_toolkit.application import create_app_session
from prompt_toolkit.formatted_text import to_plain_text
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from tests.helpers import Provider, call, text
from tests.test_cli_plugin_lifecycle import until


def run_project(tmp_path, monkeypatch, primary, worker, scenario):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("MODEL_ID", "offline")
    config.set_credential_backend("file")
    providers = iter([primary])

    def connect(provider, model, **kw):
        return ModelClient(next(providers, worker), model, provider_id=provider)

    monkeypatch.setattr(ModelClient, "connect", staticmethod(connect))
    errors = []

    class Terminal(ui.TerminalInterface):
        def run(self, *, on_start=None):
            async def exercise():
                try:
                    await scenario(self, pipe)
                except BaseException as exc:  # noqa: BLE001 - re-raise outside the terminal event loop
                    errors.append(exc)
                finally:
                    self.app.exit()

            def start():
                on_start()
                self.app.create_background_task(exercise())

            super().run(on_start=start)

    monkeypatch.setattr(ui, "TerminalInterface", Terminal)
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        main.main(["--mode", "coordinator", "--provider", "openai", "--model", "offline"])
    if errors:
        raise errors[0]


def test_footer_shortcuts_switch_modes_without_submitting_the_draft(tmp_path, monkeypatch):
    primary, worker = Provider(), Provider()

    async def scenario(terminal, pipe):
        def footer():
            return to_plain_text(terminal._bottom_toolbar())

        await until(lambda: "Mode: Coordinator (Ctrl+T)" in footer())
        assert "Permissions: Approval (Shift+Tab)" in footer()
        pipe.send_text("未发送的草稿\x14")
        await until(lambda: "Mode: Solo (Ctrl+T)" in footer())
        await until(lambda: "Mode Changed: Coordinator -> Solo" in terminal.transcript.render())
        assert terminal.composer.text == "未发送的草稿"
        pipe.send_text("\x1b[Z")
        await until(lambda: "Permissions: Auto-review (Shift+Tab)" in footer())
        pipe.send_text("\x14")
        await until(lambda: "Mode: Coordinator (Ctrl+T)" in footer())
        await until(lambda: "Mode Changed: Solo -> Coordinator" in terminal.transcript.render())
        transcript = terminal.transcript.render()
        assert transcript.count("◇ Mode Changed") == 2
        assert "◇ Permissions Changed" in transcript
        assert "Permissions Changed: Approval -> Auto-review" in transcript
        changes = ui.Transcript(cards=[card for card in terminal.cards if card.kind in {"mode", "permissions"}])
        narrow = to_plain_text(changes.formatted(39))
        assert "Mode Changed: Solo -> Coordinator" in narrow
        assert "Approval -> Auto-review" in narrow
        assert len(narrow.splitlines()) == 3
        assert all(ui._terminal_width(line) <= 39 for line in narrow.splitlines())
        assert "Permissions: Auto-review (Shift+Tab)" in footer()
        assert terminal.composer.text == "未发送的草稿"
        assert not primary.requests and not worker.requests

    run_project(tmp_path, monkeypatch, primary, worker, scenario)


def test_user_can_review_and_approve_without_leaving_main_conversation(tmp_path, monkeypatch):
    primary = Provider(
        call("delegate", {"task": "create file", "title": "Notes"}),
        text("Dispatched"), text("Checked the result"),
    )
    worker = Provider(
        call("edit", {"creates": [{"path": "notes.txt", "content": "hello"}]}),
        text("Saved notes"),
    )

    async def scenario(terminal, pipe):
        await until(lambda: "Coordinator" in to_plain_text(terminal._bottom_toolbar()))
        pipe.send_text("Please make notes\r")
        await until(lambda: terminal._selection is not None)
        assert not (tmp_path / "notes.txt").exists()
        assert terminal._selection.inline
        transcript = terminal.transcript.render()
        assert "Notes" in transcript and "+hello" in transcript
        assert "Awaiting approval" in transcript and "Approval required" in transcript
        thread, = [card for card in terminal.cards if card.kind == "thread"]
        assert thread.thread_id[:8] not in transcript
        assert "/threads" not in transcript and "delegate" not in transcript
        assert len(primary.requests) == 2
        pipe.send_text("1\r")
        await until(lambda: "Checked the result" in terminal.transcript.render())
        transcript = terminal.transcript.render()
        assert "Saved notes" in transcript and "Approval required" not in transcript
        assert "Approval · " in transcript
        assert "Saved notes" in str(primary.requests[-1].messages)
        report, = json.loads(primary.requests[-1].messages[-1]["content"].split("\n", 1)[1])
        assert report["evidence"] == {
            "commands": 0, "test_pipelines": 0, "nonzero_exits": 0, "tool_failures": 0, "changed_files": 1,
            "edited_files": 1,
        }
        assert (tmp_path / "notes.txt").read_text() == "hello"
        pipe.send_text("/mode solo\r")
        await until(lambda: "Solo" in to_plain_text(terminal._bottom_toolbar()))

    run_project(tmp_path, monkeypatch, primary, worker, scenario)


def test_topic_lookup_and_archiving_in_the_main_terminal(tmp_path, monkeypatch):
    def archive(_):
        report, = json.loads(primary.requests[2].messages[-1]["content"].split("\n", 1)[1])
        return call("archive_session", {"session_id": report["session"]}, "archive")

    primary = Provider(
        call("delegate", {"title": "Export", "task": "Check the format"}), text("Dispatched"),
        text("Checked the result"), archive, text("Set aside"),
    )
    worker = Provider(call("recall_project", {"topic": "Data format"}), text("Export verified"))

    async def scenario(terminal, pipe):
        pipe.send_text("/memory --set Data format = UTF-8 without BOM\r")
        await until(lambda: "[Data format]" in terminal.transcript.render())
        assert not primary.requests
        pipe.send_text("Check the export\r")
        await until(lambda: "Checked the result" in terminal.transcript.render())
        assert "without BOM" not in str(worker.requests[0].messages)
        assert "without BOM" in str(worker.requests[1].messages)
        pipe.send_text("The export is resolved, archive it\r")
        await until(lambda: "Set aside" in terminal.transcript.render())
        assert any("Export" in line and "Archived" in line for line in terminal.transcript.render().splitlines())
        assert len(primary.requests) == 5 and len(worker.requests) == 2

    run_project(tmp_path, monkeypatch, primary, worker, scenario)


def test_dependent_work_shows_what_it_waits_for_and_reports_together(tmp_path, monkeypatch):
    from threading import Event

    allow_first, allow_second = Event(), Event()

    def prepare(_):
        assert allow_first.wait(5)
        return call("submit_report", {"summary": "Contract ready"})

    def check(request):
        assert "Contract ready" in str(request.messages)
        assert allow_second.wait(5)
        return text("Contract verified")

    primary = Provider(call("delegate_plan", {"tasks": [
        {"title": "Contract", "task": "Review spec"},
        {"title": "Tests", "task": "Test the contract", "depends_on": ["Contract"]},
    ]}), text("Dispatched"), text("Joint summary"))
    worker = Provider(prepare, text("Submitted"), check)

    async def scenario(terminal, pipe):
        try:
            pipe.send_text("Prepare and test the contract\r")
            await until(lambda: "Dispatched" in terminal.transcript.render())
            transcript = to_plain_text(terminal.transcript.formatted(90))
            assert "Tests" in transcript and "Waiting for Contract" in transcript
            allow_first.set()
            await until(lambda: len(worker.requests) == 3)
            assert "Waiting for Contract" not in to_plain_text(terminal.transcript.formatted(90))
            assert len(primary.requests) == 2
            allow_second.set()
            await until(lambda: "Joint summary" in terminal.transcript.render())
            reports = json.loads(primary.requests[-1].messages[-1]["content"].split("\n", 1)[1])
            assert {report["report"] for report in reports} == {"Contract ready", "Contract verified"}
            assert len(primary.requests) == 3
        finally:
            allow_first.set()
            allow_second.set()

    run_project(tmp_path, monkeypatch, primary, worker, scenario)


def test_failed_command_reaches_coordinator_without_certifying_the_turn(tmp_path, monkeypatch):
    primary = Provider(
        call("delegate", {"task": "open the preview", "title": "Preview"}),
        text("Started"), text("The preview could not be opened"),
    )
    worker = Provider(
        call("bash", {"command": "echo private-preview-diagnostic && exit 2"}),
        text("No HTML handler"),
    )

    async def scenario(terminal, pipe):
        await until(lambda: "Coordinator" in to_plain_text(terminal._bottom_toolbar()))
        pipe.send_text("Open the preview\r")
        await until(lambda: terminal._selection is not None)
        pipe.send_text("1\r")
        await until(lambda: "The preview could not be opened" in terminal.transcript.render())
        thread, = [card for card in terminal.cards if card.kind == "thread"]
        assert thread.status == "complete"
        assert thread.name == "● Turn ended"
        assert "No HTML handler" in terminal.transcript.render()
        assert len(primary.requests) == 3 and len(worker.requests) == 2
        content = primary.requests[-1].messages[-1]["content"]
        assert "private-preview-diagnostic" not in content and "exit 2" not in content
        report, = json.loads(content.split("\n", 1)[1])
        assert report["status"] == "complete" and report["report"] == "No HTML handler"
        assert report["evidence"] == {
            "commands": 1, "test_pipelines": 0, "nonzero_exits": 1, "tool_failures": 1, "changed_files": 0,
            "edited_files": 0,
        }

    run_project(tmp_path, monkeypatch, primary, worker, scenario)


def test_ask_to_expand_and_continue_deferred_work_by_name(tmp_path, monkeypatch):
    def remember_task(request):
        nonlocal task_id
        task_id = json.loads(request.messages[-1]["content"][0]["content"])["value"]["id"]
        return text("Dispatched")

    task_id = ""
    primary = Provider(
        call("delegate", {"task": "Write the release notes", "title": "Release notes"}),
        remember_task,
        lambda _: call("show_session", {"session_id": task_id}, "expand"),
        text("Here are the details"),
        lambda _: call("show_session", {"session_id": task_id, "expanded": False}, "collapse"),
        text("Details collapsed"),
        lambda _: call("resume_session", {"session_id": task_id}, "continue"),
        text("Ready for your decision"), text("All done"),
    )
    worker = Provider(
        call("edit", {"creates": [{"path": "changes.md", "content": "hello"}]}),
        text("Written"),
    )

    async def scenario(terminal, pipe):
        pipe.send_text("Update release notes\r")
        await until(lambda: terminal._selection is not None)
        pipe.send_text("\r")
        await until(lambda: "is waiting" in terminal.transcript.render())
        assert not (tmp_path / "changes.md").exists()
        pipe.send_text("Show me the release notes task\r")
        await until(lambda: "Here are the details" in terminal.transcript.render())
        assert "Write the release notes" in terminal.transcript.render()
        pipe.send_text("Hide those details\r")
        await until(lambda: "Details collapsed" in terminal.transcript.render())
        assert "Write the release notes" not in terminal.transcript.render()
        pipe.send_text("Continue with the release notes\r")
        await until(lambda: terminal._selection is not None)
        assert not (tmp_path / "changes.md").exists()
        assert task_id and task_id[:8] not in terminal.transcript.render()
        pipe.send_text("1\r")
        await until(lambda: "All done" in terminal.transcript.render())
        assert (tmp_path / "changes.md").read_text() == "hello"

    run_project(tmp_path, monkeypatch, primary, worker, scenario)


def test_known_answer_goes_to_worker_and_only_new_decision_reaches_user(tmp_path, monkeypatch):
    def answer_known(request):
        question = json.loads(request.messages[-1]["content"].split("\n", 1)[1])[0]["question"]
        assert question["message"] == "Where should the export go?"
        return call("answer_worker", {"request_id": question["id"], "answer": "reports/"}, "known")

    def leave_open(request):
        assert "Format for export?" in request.messages[-1]["content"]
        return text("Please choose the export format.")

    primary = Provider(
        call("delegate", {"task": "Export", "title": "Monthly export"}),
        text("Started"), answer_known, text("Relayed the directory"), leave_open, text("Export ready"),
    )
    worker = Provider(
        call("ask_user", {"questions": [
            {"question": "Where should the export go?"},
            {"question": "Format for export?", "options": ["CSV", "PDF"]},
        ]}),
        text("Exported successfully"),
    )

    async def scenario(terminal, pipe):
        pipe.send_text("Export to reports/\r")
        await until(lambda: terminal._selection is not None or terminal._input_request is not None)
        assert terminal._input_request is None
        assert terminal._selection.inline and "Format for export?" in terminal._selection.title
        assert "Where should the export go?" not in terminal.transcript.render()
        assert "Relayed the directory" not in terminal.transcript.render()
        assert "Please choose the export format." not in terminal.transcript.render()
        pipe.send_text("2\r")
        await until(lambda: "Export ready" in terminal.transcript.render())
        answers = str(worker.requests[-1].messages[-1])
        assert "reports/" in answers and "PDF" in answers

    run_project(tmp_path, monkeypatch, primary, worker, scenario)


def test_progress_does_not_scroll_away_from_what_the_user_is_reading():
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        terminal = ui.TerminalInterface(lambda _: None)
        try:
            terminal.transcript.update_thread("worker", "Running", "Tests", "running")
            terminal.output.vertical_scroll = 7
            terminal.transcript.update_thread("worker", "Running", "More tests", "running")
            assert "More tests" in terminal.transcript.render()
            assert terminal.output.vertical_scroll == 7
        finally:
            terminal.close()


def test_worker_question_waits_for_coordinator_and_preserves_the_draft(tmp_path, monkeypatch):
    from threading import Event

    release = Event()

    def ask(_):
        assert release.wait(5)
        return call("ask_user", {"questions": [{"question": "Which project should I use?"}]})

    primary = Provider(
        call("delegate", {"task": "Prepare export", "title": "Export"}),
        text("Export started"), text("Ask the user"), text("Finished export"),
    )
    worker = Provider(ask, text("Export done"))

    async def scenario(terminal, pipe):
        try:
            pipe.send_text("Please export\r")
            await until(lambda: "Export started" in terminal.transcript.render())
            pipe.send_text("/mode solo\r")
            await until(lambda: "Solo" in to_plain_text(terminal._bottom_toolbar()))
            release.set()
            await until(lambda: "Waiting for an answer" in terminal.transcript.render())
            assert terminal._input_request is None
            assert len(primary.requests) == 2
            pipe.send_text("/mode coordinator\rnew draft")
            await until(lambda: terminal._input_request is not None)
            assert "Which project should I use?" in terminal.transcript.render()
            pipe.send_text("Dashboard\r")
            await until(lambda: "Finished export" in terminal.transcript.render())
            assert "Dashboard" in str(worker.requests[-1].messages)
            assert terminal.composer.text == "new draft"
        finally:
            release.set()

    run_project(tmp_path, monkeypatch, primary, worker, scenario)


def test_reopened_terminal_can_route_a_short_correction_to_an_unfinished_group(tmp_path, monkeypatch):
    first = Provider(call("delegate_plan", {"tasks": [
        {"title": "Schedule", "task": "Check 09:10"},
        {"title": "Door slip", "task": "Report opening time", "depends_on": ["Schedule"]},
    ]}), text("Started"), text("Waiting for a new time"))
    scheduler = Provider(call("report_blocker", {"reason": "Hall closed"}), text("Slot unavailable"))

    async def setup(terminal, pipe):
        pipe.send_text("Check 09:10 before preparing the door slip\r")
        await until(lambda: "Waiting for a new time" in terminal.transcript.render())

    with monkeypatch.context() as patch:
        run_project(tmp_path, patch, first, scheduler, setup)
    assignments = json.loads(first.requests[1].messages[-1]["content"][0]["content"])["value"]
    schedule, slip = [item["id"] for item in assignments]

    def correction(request):
        assert "Hall closed" in str(request.messages) and "unfinished_plans" in str(request.messages)
        return call("delegate", {"session_id": schedule, "task": "Use 10:35"}, "change")

    primary = Provider(correction, text("Rechecking"), text("Done including the door slip"))
    worker = Provider(call("submit_report", {"summary": "10:35 available"}, "approved"),
                      text("Confirmed"), text("Doors at 10:20"))

    async def resume(terminal, pipe):
        assert not worker.requests
        pipe.send_text("Then use 10:35\r")
        await until(lambda: "Done including the door slip" in terminal.transcript.render())
        reports = json.loads(primary.requests[-1].messages[-1]["content"].split("\n", 1)[1])
        assert {item["session"] for item in reports} == {schedule, slip}
        assert reports[-1]["completed_plan"] == ["Schedule", "Door slip"]
        assert len(worker.requests) == 3 and "10:35 available" in str(worker.requests[-1].messages)

    run_project(tmp_path, monkeypatch, primary, worker, resume)
