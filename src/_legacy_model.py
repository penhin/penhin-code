"""Remove once the minimum Penhin version supports metering, profiles and bounded summaries."""

import json
from collections.abc import Callable

from penhin import ModelClient, ResourceBudget
from penhin.models import LLMRequest, LLMResponse, LLMUsage, ModelProfile


def minimum_level(profile: ModelProfile, default: str | None) -> str | None:
    # Penhin 0.1.2 lists effort levels in ascending order after any special mode.
    return next((level for level in profile.thinking_levels if level != "between_tools"), default)


def metered_text(
    model: ModelClient, *, system: str, prompt: str, max_tokens: int, thinking_level: str | None,
    on_usage: Callable[[LLMUsage], None],
) -> str:
    """Only for Penhin 0.1.2, which cannot return usage from generate_text."""
    class Meter:
        retry_errors = ()
        usage: LLMUsage | None = None

        def create_message(self, request: LLMRequest) -> LLMResponse:
            response = provider.create_message(request)
            self.usage = response.usage
            return response

    with model._borrow_provider() as provider:
        meter = Meter()
        client = ModelClient(
            meter, model.model, provider_id=model.provider_id, thinking_level=thinking_level,
            retry_delays=(), request_options=model.request_options,
        )
        try:
            return client.generate_text(system=system, prompt=prompt, max_tokens=max_tokens)
        finally:
            if meter.usage is not None:
                on_usage(meter.usage)


def _fit_transcript(system, request, low, high, budget, *, window, output):
    """Largest excerpt that fits after JSON escaping and the model's output reserve."""
    def fits(size):
        estimate = budget.estimate_request(
            system, request(size), [], context_window=window, max_tokens=output,
        )
        return estimate.limit is None or estimate.total_tokens <= estimate.limit

    if fits(high):
        return high
    budget.check_request(
        system, request(low), [], context_window=window, max_tokens=output,
    )
    while low < high:
        middle = (low + high + 1) // 2
        if fits(middle):
            low = middle
        else:
            high = middle - 1
    return low


def fit_prompt(budget, system, prompt, *, max_size, context_window, max_tokens):
    def request(size):
        return [{"role": "user", "content": prompt(size)}]

    return _fit_transcript(system, request, 0, max_size, budget, window=context_window, output=max_tokens)


async def summarize_chunks(model, system, messages):
    transcript = json.dumps(
        [{"role": item["role"], "content": item["content"]} for item in messages],
        ensure_ascii=False,
    )
    window = model.context_window
    # Reasoning and visible text share the provider's output allowance. Keep
    # its configured budget; shorten transcript chunks to make room for it.
    output_tokens = model.max_tokens
    budget = ResourceBudget()
    summary, offset = "", 0
    while offset < len(transcript):
        def request(end):
            return [{"role": "user", "content": json.dumps(
                {"previous_summary": summary, "transcript": transcript[offset:end]},
                ensure_ascii=False,
            )}]

        end = _fit_transcript(
            system, request, offset + 1, len(transcript), budget, window=window, output=output_tokens,
        )
        content = request(end)
        budget.check_request(
            system, content, [], context_window=window, max_tokens=output_tokens,
        )
        summary = await model.acompact(system, content[0]["content"], max_tokens=output_tokens)
        if not isinstance(summary, str) or not summary.strip():
            raise ValueError("summarizer must return nonempty text")
        offset = end
    return summary
