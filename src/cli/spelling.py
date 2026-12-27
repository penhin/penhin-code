"""Underline English prose with an optional, fully local dictionary."""

import re
from functools import lru_cache

from prompt_toolkit.layout.processors import Processor, Transformation
from prompt_toolkit.layout.utils import explode_text_fragments


@lru_cache(maxsize=1)
def dictionary():
    from spellchecker import SpellChecker

    return SpellChecker(language="en")


# Consume code before looking for words, including unfinished fences. Check whole
# whitespace-delimited tokens so paths, flags, URLs and identifiers stay intact.
_TOKENS = re.compile(r"```[\s\S]*?(?:```|\Z)|~~~[\s\S]*?(?:~~~|\Z)|`[^`]*(?:`|\Z)|[^\s`]+")
_WORD = re.compile(r"""[("'“‘（【]*([A-Z]?[a-z]{3,40})[.,!?;:)"'”’）】，。！？]*""")


def misspellings(text, words):
    if len(text) > 16_384 or text.lstrip().startswith(("/", "!", "$")):
        return
    for match in _TOKENS.finditer(text):
        word = _WORD.fullmatch(match[0])
        if word and word[1].lower() not in words:
            yield match.start() + word.start(1), match.start() + word.end(1)


class SpellingProcessor(Processor):
    """Decorate only. Never rewrite input or run correction searches."""

    def __init__(self):
        self.words = None
        self._text = None
        self._errors = ()

    def apply_transformation(self, ti):
        if self.words is None:
            return Transformation(ti.fragments)
        doc = ti.document
        if self._text != doc.text:
            self._text = doc.text
            self._errors = tuple(misspellings(doc.text, self.words))
        start = doc.translate_row_col_to_index(ti.lineno, 0)
        fragments = explode_text_fragments(ti.fragments)
        for left, right in self._errors:
            if start <= left < start + len(fragments) and not left <= doc.cursor_position <= right:
                for index in range(left - start, right - start):
                    style, *rest = fragments[index]
                    fragments[index] = (style + " underline", *rest)
        return Transformation(fragments)
