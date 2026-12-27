"""Optional prompt insertions. Only accepting an issue can perform a remote lookup."""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess

from penhin import redact_text
from penhin.auth.secrets import scrubbed_environment
from prompt_toolkit.completion import Completion, PathCompleter
from prompt_toolkit.document import Document

from penhin_code.cli.tool_preview import terminal_text
from penhin_code.tools.files import safe_path
from penhin_code.tools.processes import SHELL_PATH
from penhin_code.tools.workspace import run_git, workspace_root


class InlineCompletion(Completion):
    """An optional insertion, never a reason to consume an ordinary Enter."""


class IssueCompletion(InlineCompletion):
    """Preview a locally derived URL. Resolve only the selected repository and number."""

    def __init__(self, repository: str, number: str):
        self.repository = repository
        self.number = number
        super().__init__(
            f"https://github.com/{repository}/issues/{number}", start_position=-len(number) - 1,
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


_GITHUB_ORIGIN = re.compile(
    r"(?:https?://(?:[^/@\s]+@)?github\.com/|ssh://git@github\.com(?::22)?/|git@github\.com:)"
    r"([a-z0-9][a-z0-9-]*/[a-z0-9_.-]+?)(?:\.git)?/?",
    re.IGNORECASE | re.ASCII,
)


def issue_completions(token: str):
    if not re.fullmatch(r"#[1-9][0-9]{0,9}", token):
        return
    result = run_git(["config", "--local", "--get", "remote.origin.url"])
    match = _GITHUB_ORIGIN.fullmatch(result.stdout.strip()) if result else None
    if match and match[1].split("/")[1] not in {".", ".."}:
        yield IssueCompletion(match[1], token[1:])


def emoji_completions(token: str):
    if not re.fullmatch(r":[a-zA-Z0-9_+-]{2,}:?", token):
        return
    # Rich's public Emoji API resolves exact names but does not enumerate them.
    from rich._emoji_codes import EMOJI

    prefix = token.strip(":").lower()
    keys = [name for name in EMOJI if name == prefix or not token.endswith(":") and name.startswith(prefix)]
    for name in sorted(keys, key=len)[:20]:
        yield InlineCompletion(EMOJI[name], start_position=-len(token), display=f":{name}:", display_meta=EMOJI[name])


def _quote_path(path: str) -> str | None:
    shell = SHELL_PATH.name.lower() if SHELL_PATH else ""
    if shell == "cmd.exe":
        if any(char in path for char in '"%!'):
            return None
        return f'"{path}"' if re.search(r"[\s&|<>()^]", path) else path
    if shell in {"pwsh", "pwsh.exe", "powershell.exe"}:
        return "'" + path.replace("'", "''") + "'"
    return shlex.quote(path)


def path_completions(command: str, event):
    """Only list a visible workspace directory, never evaluate shell syntax."""
    # A previously completed, quoted directory can have a new prefix outside
    # its closing quote, as in 'src/my files/'ma.
    match = re.search(r"""(?<!\S)('[^']*(?:'[^'"\s]*)?|"[^"]*(?:"[^'"\s]*)?|[^'"\s]+)\Z""", command)
    if not match:
        return
    raw = match[1]
    path = raw[1:].replace(raw[0], "", 1) if raw.startswith(("'", '"')) else raw
    if "/" not in path or "://" in path or path.startswith(("//", "\\\\")) or not path.isprintable():
        return
    try:
        safe_path(os.path.dirname(path))
        completer = PathCompleter(get_paths=lambda: [str(workspace_root())])
        for item in completer.get_completions(Document(path), event):
            if not item.display_text.isprintable():
                continue
            candidate = path + item.text
            try:
                safe_path(candidate)
            except (OSError, ValueError, RuntimeError):
                continue
            if item.display_text.endswith("/"):
                candidate += "/"
            quoted = _quote_path(candidate)
            if quoted and quoted != raw:
                yield InlineCompletion(quoted, start_position=-len(raw), display=item.display_text)
    except (OSError, ValueError, RuntimeError):
        return
