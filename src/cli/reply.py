"""Translate Markdown replies into width-aware, interactive terminal fragments."""

from __future__ import annotations

import re
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path
from urllib.parse import unquote

from markdown_it import MarkdownIt
from prompt_toolkit.formatted_text import FormattedText, PygmentsTokens, to_formatted_text
from prompt_toolkit.utils import get_cwidth
from pygments.lexers import get_lexer_by_name
from pygments.util import ClassNotFound

from penhin_code.cli.tool_preview import terminal_text
from penhin_code.tools.files import safe_path
from penhin_code.tools.workspace import using_workspace

_PARSER = MarkdownIt("commonmark")
_BODY = "class:card-content"
_MUTED = "class:prompt-label"
_CODE = "class:mark"
_PATH = "class:prompt underline"
_CODE_LINES = 12
# Only make source-like references interactive. A Markdown link's label is
# never used as a command. Resolve the actual target on click, not on redraw.
_FILE = re.compile(
    r"(?<![\w:/.~-])(?:\.?/)?(?:[\w.-]+/)*[\w.-]+\.[a-zA-Z][\w-]{0,14}"
    r"(?:(?::\d+){1,2}|#L\d+)?(?![\w/-])"
)
_LOCATION = re.compile(r"(?::|#L)(\d+)(?::(\d+))?$")


def open_file(workspace, target: str) -> None:
    """Open an existing, permitted workspace file with VS Code, without a shell."""
    location = _LOCATION.search(target)
    name = target[:location.start()] if location else target
    if not name.isprintable() or ":" in name or ".." in Path(name).parts or name.startswith(("-", "//")):
        raise ValueError(target)
    with using_workspace(workspace):
        path = safe_path(name)
    if not path.is_file():
        raise ValueError(target)
    editor = shutil.which("code")
    if not editor:
        raise FileNotFoundError("code")
    suffix = "".join(":" + n for n in location.groups() if n) if location else ""
    subprocess.run(
        [editor, "--goto", str(path) + suffix], check=True, timeout=15,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


def wrap(spans, width: int, *, prefix=("", "  "), repeat_prefix=False) -> FormattedText:
    """Wrap one styled line, keeping click handlers on all parts of a span."""
    inset = get_cwidth(prefix[1])
    continuation = prefix if repeat_prefix else ("", " " * inset)
    result = FormattedText([prefix])
    used = inset
    for style, text, *handler in spans:
        start = 0
        for index, character in enumerate(text):
            size = get_cwidth(character)
            if used + size > width or character == "\n":
                if index > start:
                    result.append((style, text[start:index], *handler))
                result.extend((("", "\n"), continuation))
                start = index + (character == "\n")
                used = inset
            used += size if character != "\n" else 0
        if start < len(text):
            result.append((style, text[start:], *handler))
    result.append(("", "\n"))
    return result


def diff_style(line):
    if line.startswith("+"):
        return "class:success"
    if line.startswith("-"):
        return "class:error"
    if line.startswith("@@"):
        return "class:prompt"
    return _BODY


def _span(style, text, handler):
    return (style, text, handler) if handler else (style, text)


def _inline(tokens, heading, action):
    styles = ["class:prompt" if heading else _BODY]
    link = ""
    for token in tokens:
        kind = token.type
        if kind in {"strong_open", "em_open"}:
            styles.append("bold" if kind == "strong_open" else "italic")
        elif kind in {"strong_close", "em_close"}:
            styles.pop()
        elif kind == "link_open":
            link = unquote(token.attrGet("href") or "")
        elif kind == "link_close":
            if link and not _FILE.fullmatch(link):
                yield _MUTED, " (" + terminal_text(link, multiline=False) + ")"
            link = ""
        elif kind in {"softbreak", "hardbreak"}:
            yield "", "\n"
        else:
            text = terminal_text(token.content)
            style = _CODE if kind == "code_inline" else " ".join(styles)
            if link:
                if _FILE.fullmatch(link):
                    yield _span(_PATH, text, action("file", link))
                else:
                    yield style, text
                continue
            start = 0
            for match in _FILE.finditer(text):
                yield style, text[start:match.start()]
                yield _span(_PATH, match[0], action("file", match[0]))
                start = match.end()
            yield style, text[start:]


@lru_cache(maxsize=32)
def _highlight(language: str, code: str):
    if language in {"diff", "patch"}:
        return [(diff_style(line), line) for line in code.splitlines(keepends=True)]
    if language and len(code) < 32_000:
        try:
            lexer = get_lexer_by_name(language, stripnl=False, ensurenl=False)
            return to_formatted_text(PygmentsTokens(list(lexer.get_tokens(code))))
        except ClassNotFound:
            pass
    return [(_CODE, code)]


@lru_cache(maxsize=64)
def _parse(content):
    return _PARSER.parse(content)


def render(content: str, width: int, expanded, action, tr) -> FormattedText:
    """Keep paragraph spacing, literal code, and soft breaks in streamed text."""
    result = FormattedText()
    lists = []
    bullet = ""
    heading = False
    end = 0
    for index, token in enumerate(_parse(content)):
        kind = token.type
        if kind == "heading_open":
            heading = True
        elif kind == "heading_close":
            heading = False
        elif kind in {"bullet_list_open", "ordered_list_open"}:
            lists.append(token.attrs.get("start", 1) if kind == "ordered_list_open" else None)
        elif kind in {"bullet_list_close", "ordered_list_close"}:
            lists.pop()
        elif kind == "list_item_open":
            bullet = "• " if lists[-1] is None else f"{lists[-1]}. "
            if lists[-1] is not None:
                lists[-1] += 1
        elif kind in {"inline", "html_block", "fence", "code_block", "hr"}:
            start, stop = token.map
            if start > end and result:
                result.append(("", "\n"))
            end = stop
            indent = min(max(0, len(lists) - 1) * 2, width - 6)
            if kind == "inline":
                spans = list(_inline(token.children, heading, action))
                if bullet:
                    spans.insert(0, ("class:prompt", bullet))
                result.extend(wrap(spans, width, prefix=("", " " * (indent + 2))))
            elif kind == "hr":
                result.append(("class:border", "  " + "─" * (width - 2) + "\n"))
            elif kind == "html_block":
                result.extend(wrap([(_BODY, token.content.removesuffix("\n"))], width))
            else:
                language = (token.info.split() or [""])[0].lower()
                lines = token.content.removesuffix("\n").split("\n")
                if len(lines) > _CODE_LINES:
                    opened = index in expanded
                    label = ("▾ " if opened else "▸ ") + (language or tr("Code", "代码"))
                    label += tr(" · {n} lines", " · {n} 行", n=len(lines))
                    label += tr(" · Collapse", " · 收起") if opened else tr(" · Expand", " · 展开")
                    result.extend(wrap([_span(_MUTED, label, action("code", index))], width))
                    if not opened:
                        lines = lines[:_CODE_LINES]
                elif language:
                    result.extend(wrap([(_MUTED, language)], width))
                result.extend(wrap(
                    _highlight(language, "\n".join(lines)), width, prefix=(_MUTED, "  │ "), repeat_prefix=True,
                ))
            bullet = ""
    return result
