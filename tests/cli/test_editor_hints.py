"""Exercise optional editor hints through the real terminal's input bindings."""

import json
import subprocess
from threading import Event, current_thread

import pytest

from penhin_code import config
from penhin_code.cli import ui
from tests.helpers import Provider, text
from tests.terminal import run_project, screen_lines, until


PROMPT = "Can we check empty rows?"
REMINDER = "The file was only checked on Linux."


def suggested_reply():
    return text(json.dumps({"prompt": PROMPT, "reminder": REMINDER}))


def test_default_git_opening_is_local_and_requires_an_explicit_send(tmp_path, monkeypatch):
    def git(*args):
        return subprocess.run(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.org",
             "-c", "commit.gpgsign=false", *args],
            cwd=tmp_path, check=True, capture_output=True, text=True,
        ).stdout.strip()

    git("init", "-q")
    (tmp_path / "input.csv").write_text("column")
    git("add", "input.csv")
    git("commit", "-qm", "Keep headers")
    commit = git("rev-parse", "--short", "HEAD")
    primary, side = Provider(text("Review complete")), Provider()

    async def scenario(terminal, pipe):
        await until(lambda: any("Tab" in line and commit in line for line in screen_lines(terminal)))
        prompt = terminal.hints.prompt
        assert "Keep headers" in prompt and not terminal.composer.text
        pipe.send_text("\t")
        await until(lambda: terminal.composer.text == prompt)
        assert not primary.requests and not side.requests
        pipe.send_text("\r")
        await until(lambda: "Review complete" in terminal.transcript.render() and not ui.status_context.steering_active)
        assert len(primary.requests) == 1 and primary.requests[0].messages[-1]["content"] == prompt
        assert not side.requests and not terminal.hints.reminder
        assert terminal.hints.policy.calls == terminal.hints.policy.acceptances == 0

    run_project(tmp_path, monkeypatch, primary, side, scenario, mode="solo")


def test_suggestions_are_opt_in_and_tab_leaves_an_editable_draft(tmp_path, monkeypatch):
    primary = Provider(text("Verified headers."), text("Verified empty rows."))
    side = Provider(suggested_reply())

    async def scenario(terminal, pipe):
        pipe.send_text("/settings editor suggestions on\r")
        await until(lambda: config.load_config().get("editor", {}).get("suggestions") is True)
        pipe.send_text("Review import\r")
        await until(lambda: any("Tab" in line and PROMPT in line for line in screen_lines(terminal)))
        assert not terminal.hints.reminder and not terminal.composer.text
        assert len(side.requests) == 1 and not side.requests[0].tools
        pipe.send_text("\t")
        await until(lambda: terminal.composer.text == PROMPT)
        assert len(primary.requests) == 1
        assert terminal.hints.policy.calls == terminal.hints.policy.acceptances == 1
        pipe.send_text(" Include whitespace.\r")
        await until(lambda: "Verified empty rows." in terminal.transcript.render())
        assert len(primary.requests) == 2 and len(side.requests) == 1
        assert primary.requests[-1].messages[-1]["content"] == PROMPT + " Include whitespace."
        assert REMINDER not in str(primary.requests[-1].messages)

    run_project(tmp_path, monkeypatch, primary, side, scenario, mode="solo")


def test_delayed_suggestion_cannot_replace_or_resurface_after_draft_edits(tmp_path, monkeypatch):
    config.save_config({"editor": {"suggestions": True, "reminders": True}})
    release = Event()
    workers = []

    def hold(_):
        workers.append(current_thread())
        assert release.wait(8)
        return suggested_reply()

    primary, side = Provider(text("Done.")), Provider(hold)

    async def scenario(terminal, pipe):
        try:
            pipe.send_text("Check input\r")
            await until(lambda: workers)
            pipe.send_text("my draft\x1b[D")
            await until(lambda: terminal.composer.text == "my draft" and terminal.composer.buffer.cursor_position == 7)
            draft = terminal.composer.buffer.document
        finally:
            release.set()
        await until(lambda: not workers[0].is_alive())
        assert terminal.composer.buffer.document == draft
        assert not terminal.hints.prompt and not terminal.hints.reminder
        pipe.send_text("\x05\x15")
        await until(lambda: not terminal.composer.text)
        assert not terminal.hints.prompt and not terminal.hints.reminder
        assert len(primary.requests) == len(side.requests) == 1

    run_project(tmp_path, monkeypatch, primary, side, scenario, mode="solo")


@pytest.mark.parametrize("key", ["k", "d", "i"])
def test_reminders_only_stay_hidden_after_marking_known(tmp_path, monkeypatch, key):
    config.save_config({"editor": {"suggestions": True, "reminders": True}})
    primary, side = Provider(text("Checked input.")), Provider(suggested_reply())

    async def first(terminal, pipe):
        pipe.send_text("Inspect input\r")
        await until(lambda: any("Alt+r" in line and REMINDER in line for line in screen_lines(terminal)))
        assert not terminal.hints.expanded
        pipe.send_text("\x1br")
        await until(lambda: any("Alt+i" in line and "Alt+k" in line and "Alt+d" in line for line in screen_lines(terminal)))
        assert terminal.hints.expanded
        pipe.send_text("\x1b" + key)
        await until(lambda: not terminal.hints.reminder)
        if key == "i":
            assert REMINDER in terminal.composer.text
        else:
            assert not terminal.composer.text
        assert len(primary.requests) == len(side.requests) == 1
        assert REMINDER not in config.CONFIG_FILE.read_text(encoding="utf-8")

    async def restart(terminal, pipe):
        pipe.send_text("Inspect input again\r")
        await until(lambda: terminal.hints.prompt == PROMPT)
        assert terminal.hints.reminder == ("" if key == "k" else REMINDER)
        assert not terminal.composer.text

    with monkeypatch.context() as patch:
        run_project(tmp_path, patch, primary, side, first, mode="solo")
    with monkeypatch.context() as patch:
        run_project(tmp_path, patch, Provider(text("Done.")), Provider(suggested_reply()), restart, mode="solo")
