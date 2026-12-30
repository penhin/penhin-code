"""Session-owned image data follows a checkpoint, independently of its parent."""

import base64
import json
from contextlib import closing

import pytest
from penhin import FileSessionStore, ModelClient

from penhin_code.agent import attachments
from penhin_code.agent.session import Session, open_session
from penhin_code.cli.commands import CommandRouter
from tests.helpers import Provider, text


PNG = b"\x89PNG\r\n\x1a\nimage"
URL = "data:image/png;base64," + base64.b64encode(PNG).decode("ascii")


def attach(session, identifier="a"):
    path = session.conversation().directory / (identifier * 32 + ".images")
    path.write_text(json.dumps([URL]), encoding="utf-8")
    session.run(f"look\n\n[Penhin 图片 {path.stem}]")
    return path


@pytest.mark.parametrize("problem", ["missing", "invalid", "hardlink", "symlink", "oversize"])
def test_unrecoverable_image_fails_before_fork_publication(tmp_path, make_runner, monkeypatch, problem):
    session, _ = make_runner(text(), text())
    original = attach(session)
    broken = attach(session, "b")
    saved = session.core.state
    if problem == "missing":
        broken.unlink()
    elif problem == "invalid":
        broken.write_text('["data:image/jpeg;base64,YWJj"]')
    elif problem == "hardlink":
        (tmp_path / "linked").hardlink_to(broken)
    elif problem == "symlink":
        broken.unlink()
        try:
            broken.symlink_to(original)
        except OSError:
            pytest.skip("Cannot create symbolic links on this system")
    else:
        with broken.open("ab") as file:
            file.truncate(17_000_001)
    store = session.core.store
    monkeypatch.setattr(FileSessionStore, "save", lambda *_a, **_kw: pytest.fail("saved incomplete branch"))
    with pytest.raises(ValueError, match="image"):
        session.switch_checkpoint(saved.revision, expected_revision=saved.revision, fork=True)
    assert session.core.state == saved == store.load(saved.id)
    assert list(store.directory.iterdir()) == [original.parent]
    assert json.loads(original.read_text()) == [URL]


@pytest.mark.parametrize("failure", ["copy", "checkpoint", "publish"])
def test_staging_error_never_publishes_a_partial_branch(make_runner, monkeypatch, failure):
    session, _ = make_runner(text())
    stored = attach(session)
    before = session.core.state
    store = session.core.store
    assert isinstance(store, FileSessionStore)

    def fail(*_args, **_kwargs):
        assert store.list() == [before.id]
        raise OSError("disk error")

    if failure == "copy":
        monkeypatch.setattr(attachments, "atomic_write_text", fail)
    elif failure == "checkpoint":
        monkeypatch.setattr(FileSessionStore, "save", fail)
    else:
        monkeypatch.setattr(attachments.Path, "rename", fail)
    with pytest.raises(OSError, match="disk error"):
        session.fork_session()
    assert session.core.state == before == store.load(before.id)
    assert list(store.directory.iterdir()) == [stored.parent]
    assert json.loads(stored.read_text()) == [URL]


def test_cli_fork_rebinds_projection_and_only_copies_the_selected_snapshot(tmp_path):
    provider = Provider(text(), text(), text())
    with ModelClient(provider, "offline", provider_id="openai") as model, closing(
        Session(open_session(tmp_path), model)
    ) as session:
        earlier = attach(session)
        revision = session.revision
        later = attach(session, "b")
        source = session.core
        assert CommandRouter().dispatch(f"/chat fork {revision}", session)
        branch = session.core
        assert branch.id != source.id and branch.store is source.store
        assert branch.state.metadata["forked_from"] == {"session_id": source.id, "revision": revision}
        copied, = session.conversation().directory.glob("*.images")
        assert copied.name == earlier.name and not copied.samefile(earlier)
        assert copied.read_bytes() == earlier.read_bytes()
        earlier.unlink()
        assert later.is_file()
        session.run("follow up")
        request = provider.requests[-1]
        assert request.messages[0]["content"] == "look" and set(request.images) == {0}
        image, = request.images[0]
        assert image.data == PNG and image.mime_type == "image/png"
        assert "[Penhin 图片" in session.messages[0]["content"] and URL not in str(session.messages)
