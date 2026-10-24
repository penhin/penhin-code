from __future__ import annotations

from dataclasses import dataclass


from penhin.auth.providers import provider_auth_ids
from penhin.models import model_profiles


@dataclass(frozen=True)
class ModelOption:
    id: str
    name: str
    thinking_levels: tuple[str, ...] = ()
    context_window: int | None = None


# Capability data is maintained by Penhin; this module only shapes CLI choices.
MODEL_CATALOG = {
    provider: tuple(
        ModelOption(
            profile.model,
            profile.model,
            profile.thinking_levels,
            profile.context_window,
        )
        for profile in model_profiles(
            "openai" if provider == "openai-codex" else provider
        )
    )
    for provider in provider_auth_ids()
}


def model_options(provider: str) -> tuple[ModelOption, ...]:
    return MODEL_CATALOG.get(provider, ())


def model_option(provider: str, model: str) -> ModelOption | None:
    return next((item for item in model_options(provider) if item.id == model), None)


def model_context_window(provider: str, model: str) -> int:
    option = model_option(provider, model)
    if option is not None and option.context_window is not None:
        return option.context_window
    return 128_000


def model_thinking_levels(provider: str, model: str) -> tuple[str, ...]:
    option = model_option(provider, model)
    return option.thinking_levels if option is not None else ()


def parse_model_reference(
    reference: str, current_provider: str
) -> tuple[str, str, str | None]:
    """Resolve Pi-style ``provider/model:thinking`` model references."""
    value = reference.strip()
    if not value:
        raise ValueError("model reference cannot be empty")

    def resolve(candidate: str) -> tuple[str, str] | None:
        if "/" in candidate:
            provider, model = candidate.split("/", 1)
            return (
                (provider, model) if model_option(provider, model) is not None else None
            )
        current = model_option(current_provider, candidate)
        if current is not None:
            return current_provider, current.id
        matches = [
            (provider, item.id)
            for provider, options in MODEL_CATALOG.items()
            for item in options
            if item.id == candidate
        ]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise ValueError(f"Ambiguous model {candidate!r}; use provider/model")
        return None

    exact = resolve(value)
    if exact is not None:
        return exact[0], exact[1], None

    base, separator, level = value.rpartition(":")
    resolved = resolve(base) if separator else None
    if resolved is None:
        raise ValueError(f"Unknown model: {value}")
    levels = model_thinking_levels(*resolved)
    if level not in levels:
        choices = ", ".join(levels) or "none"
        raise ValueError(
            f"Thinking level {level!r} is not supported by {resolved[0]}/{resolved[1]}; choose {choices}"
        )
    return resolved[0], resolved[1], level


def supports_custom_model(provider: str) -> bool:
    return provider in provider_auth_ids()


def validate_model(provider: str, model: str) -> None:
    if provider not in provider_auth_ids() or not model.strip():
        raise ValueError("Choose a supported provider and a nonempty model ID")
