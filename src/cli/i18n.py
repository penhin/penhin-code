"""Localize host interface text; command IDs and external content stay intact."""

from penhin_code.infrastructure.config import get_language


def tr(english: str, chinese: str, **values) -> str:
    text = chinese if get_language() == "zh" else english
    return text.format(**values) if values else text
