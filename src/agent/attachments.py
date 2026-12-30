"""Project session-owned image references without putting binary data into checkpoints."""

from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from penhin import FileSessionStore, Session as CoreSession
from penhin.models import InputImage

from penhin_code.agent.history import IMAGE_REF
from penhin_code.atomic_io import atomic_write_text, local_state_path

IMAGE_PROVIDERS = ("openai", "openai-codex", "anthropic", "gemini")


def image_parts(images):
    if not isinstance(images, list) or not 1 <= len(images) <= 4:
        raise ValueError("每条消息最多附带 4 张图片。")
    total = 0
    for url in images:
        match = isinstance(url, str) and re.match(r"data:(image/(?:png|jpeg|webp));base64,", url)
        if not match or len(url) > 7_000_000:
            raise ValueError("请选择 5 MiB 以内的 PNG、JPEG 或 WebP 图片。")
        mime, encoded = match[1], url[match.end():]
        try:
            raw = base64.b64decode(encoded, validate=True)
        except ValueError:
            raise ValueError("无法解码图片，请重新添加。") from None
        total += len(raw)
        if len(raw) > 5 * 1024**2 or total > 12 * 1024**2:
            raise ValueError("单张图片不能超过 5 MiB，合计不能超过 12 MiB。")
        if not (mime == "image/png" and raw.startswith(b"\x89PNG\r\n\x1a\n")
                or mime == "image/jpeg" and raw.startswith(b"\xff\xd8\xff")
                or mime == "image/webp" and raw.startswith(b"RIFF") and raw[8:12] == b"WEBP"):
            raise ValueError("图片类型与内容不匹配。")
        yield mime, encoded, raw


def _read_images(root: Path, path: Path):
    try:
        info = local_state_path(root, path)
        if info and info.st_size <= 17_000_000:
            images = json.loads(path.read_text(encoding="utf-8"))
            return images, tuple(image_parts(images))
    except (OSError, ValueError, RecursionError):
        pass
    raise ValueError("Missing, invalid or unsafe image attachment")


def load_attachment(directory: Path, text: str, *, root: Path | None = None):
    match = IMAGE_REF.search(text)
    if not match:
        return text, [], ()
    question = text[:match.start()]
    try:
        images, parts = _read_images(root or directory.parent.parent, directory / (match[1] + ".images"))
        return question, images, parts
    except ValueError:
        # Older forks and partially copied conversations can still display their text.
        return question + "\n\n[图片不可用]", [], ()


@dataclass(frozen=True)
class _ProjectImages:
    directory: Path
    root: Path

    def __call__(self, text: str):
        question, _, parts = load_attachment(self.directory, text, root=self.root)
        return question, tuple(InputImage(raw, mime) for mime, _, raw in parts)


def configure_images(model, directory: Path, *, workspace: Path | None = None) -> None:
    """Bind lookups to this conversation when opening, switching or changing model."""
    if getattr(model, "provider_id", None) not in IMAGE_PROVIDERS or not hasattr(model, "project_user_images"):
        return
    current = model.project_user_images
    if current is not None and not isinstance(current, _ProjectImages):
        return  # Respect an embedder's own projector.
    if workspace is None and current and current.directory == directory:
        return
    root = workspace if workspace and directory.is_relative_to(workspace) else directory.parent.parent
    model.project_user_images = _ProjectImages(directory, root)


class _ForkStore(FileSessionStore):
    """Expose a single source snapshot to Penhin while staging its fork privately."""

    def __init__(self, directory: str, source, images):
        super().__init__(directory)
        self.source = source
        self.images = images

    def load(self, session_id, revision=None):
        if session_id == self.source.id and revision in (None, self.source.revision):
            return self.source.model_copy(deep=True)
        return super().load(session_id, revision)

    def save(self, state, *, expected_revision):
        # Penhin assigns the new ID. Stream copies one at a time before its initial save.
        directory = self.session_directory(state.id)
        for name, urls in self.images:
            atomic_write_text(directory / name, json.dumps(urls), 0o600, exclusive=True)
        super().save(state, expected_revision=expected_revision)


def fork_with_attachments(core: CoreSession, revision: int | None, workspace: Path) -> CoreSession:
    """Publish the fork and all files referenced by its selected checkpoint together."""
    store = core.store
    if not isinstance(store, FileSessionStore):
        return core.fork(revision)
    source = store.session_directory(core.id)
    root = workspace if source.is_relative_to(workspace) else store.directory.parent
    local_state_path(root, source, directory=True)
    state = store.load(core.id, revision)
    names = {
        match[1] + ".images" for item in state.messages
        if item["role"] == "user" and isinstance(item["content"], str)
        and (match := IMAGE_REF.search(item["content"]))
    }
    if not names:
        return core.fork(state.revision)

    # A hidden sibling is not a session ID. Keep normal core fork/save semantics
    # and publish by a single same-filesystem rename only after every copy succeeds.
    with TemporaryDirectory(prefix=".fork-", dir=store.directory) as temporary:
        images = ((name, _read_images(root, source / name)[0]) for name in sorted(names))
        staging = _ForkStore(temporary, state, images)
        branch = CoreSession.load(staging, state.id).fork(state.revision)
        staged = staging.session_directory(branch.id)
        target = store.session_directory(branch.id)
        if local_state_path(root, target, directory=True):
            raise FileExistsError("The new session directory already exists")
        staged.rename(target)
    return CoreSession.load(store, branch.id)
