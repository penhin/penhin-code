"""Penhin 0.1.2 only. Remove when the minimum core exposes InputBatch and explicit denials."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from penhin import Agent, Permission, PluginRuntime


@dataclass(frozen=True)
class InputBatch:
    messages: tuple[str, ...]
    restore: Callable[[], None]


class LegacyAgent(Agent):
    take_input: Callable[[], InputBatch | None] | None = None
    _denial: tuple[str, Permission] | None = None

    _approved_call: str | None = None

    def is_approved(self, context):
        return self._approved_call is not None and context.invocation_id == self._approved_call

    async def resume(self, session, request_id, answer, *, cancellation=None):
        if answer is True:
            wait = session.inspect().waiting
            if wait and wait.kind == "permission" and wait.id == request_id:
                self._approved_call = wait.call_id
                try:
                    return await super().resume(session, request_id, answer, cancellation=cancellation)
                finally:
                    self._approved_call = None
        if not isinstance(answer, Permission) or answer.kind != "deny":
            return await super().resume(session, request_id, answer, cancellation=cancellation)
        self._denial = (request_id, answer)
        try:
            return await super().resume(session, request_id, False, cancellation=cancellation)
        finally:
            self._denial = None

    async def _finish_call(self, session, result):
        if self._denial and result.error == "permission_denied" and result.value is None:
            request_id, decision = self._denial
            wait = session.inspect().waiting
            if wait and wait.id == request_id and wait.kind == "permission":
                result = result.model_copy(update={"value": decision.payload})
        await super()._finish_call(session, result)

    async def _model_turn(self, session, token):
        if self.take_input is not None:
            await self._accept_input(session, token)
        await super()._model_turn(session, token)
        if self.take_input is not None and not session.state.pending:
            await self._accept_input(session, token)

    async def _accept_input(self, session, token):
        token.check()
        batch = self.take_input()
        if batch is None:
            return

        def append(state):
            state.messages.extend({"role": "user", "content": text} for text in batch.messages)
            state.needs_response = True

        revision = session.revision
        try:
            await session._acommit(append)
        finally:
            if session.revision == revision:
                batch.restore()
        token.check()

    def catalog(self):
        return self._catalog()


class PluginHooks:
    """Keep active plugin lifecycle and context hooks when plugin tools are unavailable."""

    def __init__(self, runtime: PluginRuntime):
        self.runtime = runtime

    @property
    def active(self):
        return self.runtime.active

    def lease(self):
        return self.runtime.lease()

    def catalog(self):
        return {}
