"""Only decorate the input. Dictionary lookup and prose parsing are shared."""

from penhin_code.editor import dictionary, misspellings
from prompt_toolkit.layout.processors import Processor, Transformation
from prompt_toolkit.layout.utils import explode_text_fragments

__all__ = ["SpellingProcessor", "dictionary", "misspellings"]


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
