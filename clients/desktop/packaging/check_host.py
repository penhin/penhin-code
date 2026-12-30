"""Run only trusted builds. Exercise both desktop hosts without real accounts."""

import subprocess

from build_host import DESKTOP


PROBE = """
import io, os, sys, tempfile
from contextlib import chdir
from pathlib import Path

# UNC paths into WSL may not support Win32 locks used by the credential store.
tmp = tempfile.TemporaryDirectory(prefix="penhin-probe-")
home = Path(tmp.name) / "test home"
home.mkdir()
os.environ.update(USERPROFILE=str(home), HOME=str(home), APPDATA=str(home), LOCALAPPDATA=str(home))
assert Path.home() == home and sys.flags.isolated
root = Path(sys.executable).parent if os.name == "nt" else Path(sys.executable).parents[1]
assert all(Path(p).is_relative_to(root) for p in sys.path)

host = {"__name__": "embedded_host"}
exec(compile(sys.stdin.buffer.read(), "host.py", "exec"), host)
assert not {"penhin_code.cli", "prompt_toolkit", "rich", "markdown_it", "pygments"}.intersection(sys.modules)
host["config"].set_credential_backend("file")
for provider in host["provider_auth_ids"]():
    for key in (host["provider_key_name"](provider), host["provider_base_url_key"](provider)):
        if key:
            os.environ.pop(key, None)
os.environ.update(DEEPSEEK_API_KEY="test-only", LLM_PROVIDER="deepseek", MODEL_ID="deepseek-flash")
with chdir(home):
    catalog = host["dispatch"]({"op": "list"}, io.StringIO())
    spelling = host["dispatch"]({"op": "spelling", "text": "Check speling"}, io.StringIO())
assert catalog["models"] and not catalog["sessions"]
assert spelling["available"] and spelling["mistakes"][0]["correction"] == "spelling"
models = {(m["provider"], m["model"]): m for m in catalog["models"]}
assert models["deepseek", "deepseek-flash"]["method"] == "api_key"
for provider in ("openai", "openai-codex"):
    assert "high" in models[provider, "gpt-6.3-astra"]["levels"]
import httpx
from unittest.mock import patch

def balance(request):
    assert str(request.url) == "https://api.deepseek.com/user/balance"
    return httpx.Response(200, json={"balance_infos": [{"currency": "CNY", "total_balance": "1.25"}]})

client = httpx.Client
with chdir(home), patch.object(httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(balance), **kw)):
    usage = host["dispatch"]({"op": "usage", "workspace": True}, io.StringIO())
assert usage["kind"] == "api" and usage["balances"] == [{"currency": "CNY", "amount": "1.25"}]
host["record_usage"](home, "deepseek", "deepseek-flash", {
    "input_tokens": 27, "output_tokens": 9, "cache_read_input_tokens": 13,
})
with chdir(home):
    rows = host["dispatch"]({"op": "usage_history", "workspace": True}, io.StringIO())["rows"]
assert len(rows) == 1 and rows[0]["requests"] == 1
assert rows[0]["input_tokens"] == 27 and rows[0]["cache_read_input_tokens"] == 13
import anthropic, google.genai, openai
if os.name == "nt":
    import keyring.backends.Windows
else:
    import keyring.backends.SecretService, secretstorage
tmp.cleanup()
print("Embedded host, model profiles, offline balance, usage history and provider imports OK")
"""


def check_host(python):
    subprocess.run(
        [python, "-I", "-B", "-X", "utf8", "-u", "-c", PROBE],
        input=(DESKTOP / "host.py").read_bytes(), timeout=300, check=True,
    )
