"""Invocation-bound draft access and the terminal's owning-thread dispatcher."""

from __future__ import annotations

import asyncio
from concurrent.futures import Future
from dataclasses import dataclass
from threading import Lock, get_ident
from typing import TYPE_CHECKING, Callable, TypeVar

from penhin.capabilities import CapabilityUnavailable, DraftChanged, DraftSnapshot
from penhin.commands import InvocationScope

if TYPE_CHECKING:
    from .ui import TerminalInterface

T = TypeVar("T")


class UiDispatcher:
    """Reject pending requests on close, without waiting for the UI event loop."""

    def __init__(self, loop: Callable) -> None:
        self._loop = loop
        self._owner = get_ident()
        self._lock = Lock()
        self._pending: set[Future] = set()
        self._closed = False

    def submit(self, action: Callable[[], T]) -> Future[T]:
        future: Future[T] = Future()
        with self._lock:
            if self._closed:
                future.set_exception(CapabilityUnavailable("Terminal is closed"))
                return future
            self._pending.add(future)

        def execute():
            with self._lock:
                self._pending.discard(future)
                if future.done() or not future.set_running_or_notify_cancel():
                    return
            try:
                future.set_result(action())
            except BaseException as error:
                future.set_exception(error)

        if get_ident() == self._owner:
            execute()
        else:
            loop = self._loop()
            try:
                if loop is None or loop.is_closed():
                    raise CapabilityUnavailable("Terminal input is not running")
                loop.call_soon_threadsafe(execute)
            except (RuntimeError, CapabilityUnavailable) as error:
                with self._lock:
                    self._pending.discard(future)
                    if not future.done():
                        future.set_exception(error)
        return future

    def call(self, action: Callable[[], T]) -> T:
        return self.submit(action).result()

    async def acall(self, action: Callable[[], T]) -> T:
        return await asyncio.wrap_future(self.submit(action))

    def close(self) -> None:
        with self._lock:
            self._closed = True
            pending, self._pending = self._pending, set()
            for future in pending:
                if not future.done():
                    future.set_exception(CapabilityUnavailable("Terminal is closed"))


@dataclass(frozen=True)
class DraftTarget:
    identity: object
    session: object | None
    core: object | None


class BoundDraftEditor:
    def __init__(self, terminal: TerminalInterface, target: DraftTarget, scope: InvocationScope):
        self._terminal, self._target, self._scope = terminal, target, scope

    def _check(self) -> None:
        self._scope.check()
        self._terminal._check_draft(self._target)

    async def read(self) -> DraftSnapshot:
        def read():
            self._check()
            return DraftSnapshot(self._terminal.composer.text, self._terminal._draft_revision)

        return await self._terminal._ui.acall(read)

    async def replace(self, text: str, *, expected_revision: int) -> None:
        def replace():
            self._check()
            if self._terminal._draft_revision != expected_revision:
                raise DraftChanged("The draft changed; your text was kept")
            self._terminal.composer.text = text
            self._terminal._draft_revision = max(
                self._terminal._draft_revision, expected_revision + 1,
            )
            self._terminal.composer.buffer.cursor_position = len(text)
            self._terminal.app.invalidate()

        await self._terminal._ui.acall(replace)
