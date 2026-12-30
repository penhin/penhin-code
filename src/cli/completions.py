"""Optional prompt insertions. Only accepting an issue can perform a remote lookup."""

from __future__ import annotations

import json
import os
import re
import subprocess

from penhin import redact_text
from penhin.auth.secrets import scrubbed_environment
from penhin_code.cli.tool_preview import terminal_text
from penhin_code.editor import issue_hint, issue_url, path_hints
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
        env = scrubbed_environment()
        for key in ("GH_TOKEN", "GITHUB_TOKEN"):
            if key in os.environ:
                env[key] = os.environ[key]
        env.update(GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1", GH_HOST="github.com")
        try:
            result = subprocess.run(
                ["gh", "issue", "view", self.number, "--repo", self.repository,
                 "--json", "title,body,state"],
                env=env, encoding="utf-8", stdin=subprocess.DEVNULL,
                capture_output=True, timeout=8, check=True,
            )
            issue = json.loads(result.stdout)
            title = issue["title"]
            body = issue.get("body", "")
            state = issue.get("state", "")
            if not all(isinstance(value, str) for value in (title, body, state)):
                return self.text
        except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError):
            return self.text
        # Keep remote prose visibly quoted, bounded and outside command syntax.
        def excerpt(value: str, limit: int) -> str:
            clean = terminal_text(redact_text(value), multiline=False).strip()
            return clean if len(clean) <= limit else clean[:limit] + "…"

        fields = {"title": excerpt(title, 256), "state": excerpt(state, 16), "body": excerpt(body, 1500)}
        if not fields["title"]:
            return self.text
        return f"{self.text} {json.dumps(fields, ensure_ascii=False)}"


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
