"""Optional prompt insertions. Only accepting an issue can perform a remote lookup."""

from __future__ import annotations

import re

from penhin_code.editor import fetch_issue, issue_hint, issue_url, path_hints
from penhin_code.tools.processes import SHELL_PATH
from penhin_code.tools.workspace import run_git
from prompt_toolkit.completion import Completion


class InlineCompletion(Completion):
    """An optional insertion, never a reason to consume an ordinary Enter."""


class IssueCompletion(InlineCompletion):
    """Preview a locally derived URL. Resolve only the selected repository and number."""

    def __init__(self, repository: str, number: str):
        self.repository = repository
        self.number = number
        super().__init__(
            issue_url(repository, number), start_position=-len(number) - 1,
            display=f"#{number}", display_meta=f"{repository} · gh issue view",
        )

    def fetch(self) -> str:
        """Return verifiable issue context, falling back to the link when offline."""
        return fetch_issue(self.repository, self.number)


def issue_completions(token: str):
    if hint := issue_hint(token, run_git):
        yield IssueCompletion(hint.detail, token[1:])


def emoji_completions(token: str):
    if not re.fullmatch(r":[a-zA-Z0-9_+-]{2,}:?", token):
        return
    # Rich's public Emoji API resolves exact names but does not enumerate them.
    from rich._emoji_codes import EMOJI

    prefix = token.strip(":").lower()
    keys = [name for name in EMOJI if name == prefix or not token.endswith(":") and name.startswith(prefix)]
    for name in sorted(keys, key=len)[:20]:
        yield InlineCompletion(EMOJI[name], start_position=-len(token), display=f":{name}:", display_meta=EMOJI[name])


def path_completions(command: str, event):
    for hint in path_hints(command, SHELL_PATH):
        yield InlineCompletion(hint.text, start_position=-len(hint.replace), display=hint.label)
