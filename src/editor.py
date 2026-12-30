"""Local editor insertions. Finding a candidate never executes it or calls a provider."""

from __future__ import annotations

import os
import re
import shlex
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal

from penhin import redact_text
from penhin_code.interaction import parse_shell
from penhin_code.skills import load_skill
from penhin_code.tools.files import safe_path
from penhin_code.tools.processes import SHELL_PATH
from penhin_code.tools.workspace import Workspace, run_git, using_workspace


@dataclass(frozen=True)
class EditorHint:
    """Replace the exact suffix, independent of the editor's Unicode cursor units."""

    kind: Literal["command", "skill", "path", "issue"]
    replace: str
    text: str
    label: str
    detail: str = ""


def completion_target(before: str, after: str = "") -> tuple[str, str] | None:
    """Identify a token outside examples, links, pasted scripts and arguments."""
    if before.startswith("/") and not any(c.isspace() for c in before):
        return "command", before
    if before.startswith(("$", "!")):
        if "/" in before and (not after or after.isspace()) and parse_shell(before):
            return "path", before[1:]
        return None
    if not before or before[-1].isspace() or before.lstrip().startswith(("/", "!", "$")):
        return None
    if after and not after.isspace() and after not in ".,!?，。！？)]）":
        return None
    token = before.rsplit(maxsplit=1)[-1]
    kind = {"/": "inline", "#": "issue", ":": "emoji"}.get(token[0])
    if not kind or before.count("`") % 2 or before.count("```") % 2 or before.count("~~~") % 2:
        return None
    return kind, token


def command_hints(
    token: str, commands: Mapping[str, str], skills: Mapping[str, str], *, inline: bool = False,
) -> Iterator[EditorHint]:
    """Prefer exact, prefix, then leftmost shortest subsequence matches. Prose uses prefixes only."""
    names = {**commands, **{f"/skill:{key}": " ".join(value.split()) for key, value in skills.items()}}
    query = token[1:].casefold()
    matches = []
    for name in names:
        candidate = name[1:].casefold()
        if inline and (name == token or not candidate.startswith(query)):
            continue
        if not query:
            rank = (0, 0, 0, 0)
        elif candidate.startswith(query):
            rank = (0 if candidate == query else 1, 0, 0, len(name))
        else:
            # Walk once, avoiding regex backtracking on repeated characters.
            first = last = candidate.find(query[0])
            if first == -1:
                continue
            for character in query[1:]:
                last = candidate.find(character, last + 1)
                if last == -1:
                    break
            if last == -1:
                continue
            rank = (2, first, last - first, len(name))
        matches.append((rank, name))
    for _, name in sorted(matches, key=lambda item: item[0]):
        kind = "skill" if name.startswith("/skill:") else "command"
        yield EditorHint(kind, token, name, name, names[name])


_GITHUB_ORIGIN = re.compile(
    r"(?:https?://(?:[^/@\s]+@)?github\.com/|ssh://git@github\.com(?::22)?/|git@github\.com:)"
    r"([a-z0-9][a-z0-9-]*/[a-z0-9_.-]+?)(?:\.git)?/?",
    re.IGNORECASE | re.ASCII,
)


def issue_url(repository: str, number: str) -> str:
    return f"https://github.com/{repository}/issues/{number}"


def issue_hint(token: str, git) -> EditorHint | None:
    if not re.fullmatch(r"#[1-9][0-9]{0,9}", token):
        return None
    result = git(["config", "--local", "--get", "remote.origin.url"])
    match = _GITHUB_ORIGIN.fullmatch(result.stdout.strip()) if result else None
    if not match or match[1].split("/")[1] in {".", ".."}:
        return None
    return EditorHint("issue", token, issue_url(match[1], token[1:]), token, match[1])


def _quote_path(path: str, shell_path: Path | None) -> str | None:
    shell = shell_path.name.lower() if shell_path else ""
    if shell == "cmd.exe":
        if any(char in path for char in '"%!'):
            return None
        return f'"{path}"' if re.search(r"[\s&|<>()^]", path) else path
    if shell in {"pwsh", "pwsh.exe", "powershell.exe"}:
        return "'" + path.replace("'", "''") + "'"
    return shlex.quote(path)


def path_hints(command: str, shell_path: Path | None) -> Iterator[EditorHint]:
    """Complete a single visible path, including a previously quoted directory."""
    match = re.search(r"""(?<!\S)('[^']*(?:'[^'"\s]*)?|"[^"]*(?:"[^'"\s]*)?|[^'"\s]+)\Z""", command)
    if not match:
        return
    raw = match[1]
    path = raw[1:].replace(raw[0], "", 1) if raw.startswith(("'", '"')) else raw
    if "/" not in path or "://" in path or path.startswith(("//", "\\\\")) or not path.isprintable():
        return
    try:
        directory = safe_path(os.path.dirname(path))
        prefix = os.path.basename(path)
        names = sorted(item.name for item in directory.iterdir() if item.name.startswith(prefix))
        for name in names:
            if not name.isprintable():
                continue
            candidate = path + name[len(prefix):]
            try:
                suffix = "/" if safe_path(candidate).is_dir() else ""
            except (OSError, ValueError, RuntimeError):
                continue
            quoted = _quote_path(candidate + suffix, shell_path)
            if quoted and quoted != raw and redact_text(quoted) == quoted:
                yield EditorHint("path", raw, quoted, name + suffix)
    except (OSError, ValueError, RuntimeError):
        return


def _can_inspect(workspace: Workspace) -> bool:
    # A fresh desktop workspace has no in-memory assignment filters yet.
    from penhin_code.agent.history import checked_session_store
    from penhin_code.coordinator.project import ProjectState

    if workspace.hidden_inputs or workspace.reader_inputs:
        return False
    try:
        state = ProjectState.open_local(workspace.root, checked_session_store(workspace.root).directory)
        return not state.path.exists() or not state.settings.private_inputs
    except (OSError, ValueError, RuntimeError):
        return False


def editor_hints(
    workspace: Workspace, before: str, after: str = "", *, commands: Sequence[str] = (),
) -> list[dict[str, str]]:
    """Bounded, local-only editor protocol. Clients supply their available command names."""
    if len(before) > 2048 or len(after) > 1 or len(commands) > 96:
        return []
    target = completion_target(before, after)
    if not target or target[0] == "emoji":
        return []
    kind, token = target
    with using_workspace(workspace):
        allowed = _can_inspect(workspace)
        if kind in {"command", "inline"}:
            names = {name: "" for name in commands if name.startswith("/") and len(name) <= 96 and name.isprintable()}
            skills = load_skill.list_skills() if allowed and token != "/" else {}
            if token.startswith("/skill:"):
                names.pop("/skill:", None)
            candidates = command_hints(token, names, skills, inline=kind == "inline")
        elif not allowed:
            return []
        elif kind == "path":
            candidates = path_hints(token, SHELL_PATH)
        else:
            issue = issue_hint(token, run_git)
            candidates = iter([issue] if issue else [])
        result = []
        for item in candidates:
            if len(item.text) > 2048 or redact_text(item.text) != item.text:
                continue
            row = asdict(item)
            row["detail"] = redact_text(item.detail)[:240]
            result.append(row)
            if len(result) == 20:
                break
        return result


@lru_cache(maxsize=1)
def dictionary():
    from spellchecker import SpellChecker

    return SpellChecker(language="en", distance=1)


# Consume code before looking for words, including unfinished fences. Check whole
# whitespace-delimited tokens so paths, flags, URLs and identifiers stay intact.
_TOKENS = re.compile(r"```[\s\S]*?(?:```|\Z)|~~~[\s\S]*?(?:~~~|\Z)|`[^`]*(?:`|\Z)|[^\s`]+")
_WORD = re.compile(r"""[("'“‘（【]*([A-Z]?[a-z]{3,40})[.,!?;:)"'”’）】，。！？]*""")


def misspellings(text: str, words) -> Iterator[tuple[int, int]]:
    if len(text) > 16_384 or text.lstrip().startswith(("/", "!", "$")):
        return
    for match in _TOKENS.finditer(text):
        word = _WORD.fullmatch(match[0])
        if word and word[1].lower() not in words:
            yield match.start() + word.start(1), match.start() + word.end(1)


def check_spelling(text: str) -> dict:
    """Offer bounded one-edit corrections. Only the requesting editor may apply one."""
    if not isinstance(text, str) or len(text) > 16_384:
        raise ValueError("Expected a draft of up to 16,384 characters")
    try:
        words = dictionary()
    except (ImportError, OSError, ValueError):
        return {"available": False, "mistakes": []}
    mistakes = []
    for start, end in misspellings(text, words):
        word = text[start:end]
        if redact_text(word) != word:
            continue
        correction = words.correction(word.lower()) if len(word) <= 24 else ""
        if not correction or not correction.isalpha() or correction.casefold() == word.casefold():
            correction = ""
        elif word[0].isupper():
            correction = correction.capitalize()
        mistakes.append({"start": start, "end": end, "word": word, "correction": correction})
        if len(mistakes) == 12:
            break
    return {"available": True, "mistakes": mistakes}
