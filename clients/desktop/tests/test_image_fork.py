"""A desktop branch must remain a complete conversation when resumed by the CLI."""

import os
import subprocess
import sys

import pytest

from penhin_code.agent.session import session_store
from test_host import HOST_PYTHONS, PIXEL, invoke


OFFLINE_CLI = r"""
import base64, sys
from penhin import ModelClient
from penhin.models import LLMResponse, LLMUsage
from penhin_code import models
from penhin_code.cli.main import main

class Offline:
    retry_errors = ()
    def stream_message(self, request, callback):
        assert set(request.images) == {0}
        image, = request.images[0]
        assert image.data == base64.b64decode(sys.argv[2].split(",")[1])
        assert image.mime_type == "image/png"
        assert request.messages[0]["content"] == "first"
        assert "[Penhin 图片" not in str(request.messages)
        callback("seen")
        return LLMResponse([{"type": "text", "text": "seen"}], "end_turn", LLMUsage())

models.auth_service = lambda: None
ModelClient.connect = staticmethod(lambda provider, model, **kw: ModelClient(Offline(), model, provider_id=provider))
main(["--resume", sys.argv[1], "--once", "follow up"])
"""


@pytest.mark.parametrize("python", HOST_PYTHONS)
def test_desktop_image_branch_survives_source_deletion_and_cli_resume(tmp_path, python):
    first = invoke(tmp_path, "run", python=python, text="first", images=[PIXEL], model="vision")[-1]
    original = first["session"]
    invoke(tmp_path, "run", session=original, text="later")
    history, = invoke(tmp_path, "history", session=original)
    (revision, title), = history["checkpoints"]
    assert title == "first"
    fork, = invoke(tmp_path, "fork", session=original, revision=revision, expected_revision=history["revision"])
    branch = fork["session"]
    assert branch != original and fork["forked_from"] == original
    assert [t["images"] for t in fork["turns"]] == [[PIXEL]]
    invoke(tmp_path, "archive", session=original)
    invoke(tmp_path, "delete", session=original)
    assert session_store(tmp_path).list() == [branch]

    subprocess.run(
        [sys.executable, "-I", "-B", "-X", "utf8", "-c", OFFLINE_CLI, branch, PIXEL],
        env=dict(os.environ, HOME=str(tmp_path), USERPROFILE=str(tmp_path), LLM_PROVIDER="openai", MODEL_ID="offline"),
        cwd=tmp_path, timeout=12, check=True,
    )
    reopened, = invoke(tmp_path, "read", session=branch)
    earlier, later = reopened["turns"]
    assert earlier["question"] == "first" and earlier["images"] == [PIXEL]
    assert later["question"] == "follow up" and later["text"] == ["seen"]
