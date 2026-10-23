"""Instance-owned model transport, retry and usage reporting."""
from __future__ import annotations
import logging
import time
from dataclasses import dataclass, field
from typing import Any
from penhin_code.auth.service import AuthService
from penhin_code.providers.registry import create_provider
from penhin_code.providers.protocols import LLMProvider, LLMRequest, LLMResponse, StreamCallback
from .retry import CircuitBreaker, CircuitBreakerOpen
from penhin_code.auth.models import AuthenticationRequired

logger = logging.getLogger("penhin_code.runtime")

@dataclass
class ModelClient:
    provider: LLMProvider
    model: str
    provider_id: str = ""
    thinking_level: str | None = None
    auth_expires_at: int | None = None
    max_tokens: int = 10000
    context_window: int = 128_000
    compaction_reserve_tokens: int = 16_384
    retry_delays: tuple[int, ...] = (1, 2, 4)
    circuit_breaker: CircuitBreaker | None = None
    compact_circuit_breaker: CircuitBreaker | None = None
    continuation: object | None = None
    auth: AuthService = field(default_factory=AuthService)

    def _call_with_retry(
        self,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int | None = None,
        breaker: CircuitBreaker | None = None,
        label: str = "messages.create",
        stream_callback: StreamCallback | None = None,
    ) -> LLMResponse:
        if self.provider_id and self.auth_expires_at is not None and self.auth_expires_at <= int(time.time()) + 60:
            resolved = self.auth.resolve(self.provider_id)
            if resolved is None:
                raise AuthenticationRequired(f"No credentials for {self.provider_id}. Use /login {self.provider_id} first.")
            self.provider = create_provider(self.provider_id, resolved)
            self.auth_expires_at = getattr(resolved.credential, "expires_at", None)
        retry_errors = self.provider.retry_errors
        delays = self.retry_delays

        if breaker is not None:
            try:
                breaker.before_call()
            except CircuitBreakerOpen as error:
                logger.warning(f"[circuit] {label} skipped: {error}")
                raise

        for attempt in range(len(delays) + 1):
            try:
                request = LLMRequest(
                    model=self.model,
                    system=system,
                    messages=messages,
                    tools=tools,
                    max_tokens=max_tokens or self.max_tokens,
                    thinking_level=self.thinking_level,
                    continuation=self.continuation,
                )
                if stream_callback is None:
                    response = self.provider.create_message(request)
                else:
                    response = self.provider.stream_message(request, stream_callback)
                if breaker is not None:
                    breaker.record_success()
                self.continuation = getattr(response, "continuation", None)
                return response
            except retry_errors as error:
                if attempt == len(delays):
                    if breaker is not None:
                        breaker.record_failure()
                    raise

                delay = delays[attempt]
                logger.warning(
                    f"[retry] {label} failed ({error.__class__.__name__}), "
                    f"retrying in {delay}s...\n"
                    f"[retry] Reconnecting...({attempt + 1}/{len(delays)})"
                )
                time.sleep(delay)

    def call_with_retry(
        self,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int | None = None,
        stream_callback: StreamCallback | None = None,
    ) -> LLMResponse:
        return self._call_with_retry(
            system=system,
            messages=messages,
            tools=tools,
            max_tokens=max_tokens,
            breaker=self.circuit_breaker,
            label="messages.create",
            stream_callback=stream_callback,
        )

    def call_compact_once(
        self,
        system: str,
        user_content: str,
        max_tokens: int | None = None,
    ) -> str:
        continuation, self.continuation = self.continuation, None
        try:
            response = self._call_with_retry(
                system=system,
                messages=[{"role": "user", "content": user_content}],
                max_tokens=max_tokens or self.max_tokens,
                breaker=self.compact_circuit_breaker,
                label="compact.messages.create",
            )
        finally:
            self.continuation = continuation

        log_usage("compact", response)

        return "\n".join(
            block.get("text", "")
            for block in response.content
            if block.get("type") == "text"
        )


def log_usage(label: str, response) -> None:
    usage = response.usage
    logger.info(
        f"[usage:{label}] "
        f"input={usage.input_tokens} "
        f"output={usage.output_tokens} "
        f"total={usage.input_tokens + usage.output_tokens} "
    )
