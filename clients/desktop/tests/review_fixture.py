"""Create two identically titled Solo turns and independent Git changes for browser tests."""

from contextlib import closing
import json
import os
from pathlib import Path
import subprocess
import sys

from penhin import ModelClient
from penhin_code.agent.session import Session, open_session

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from tests.helpers import Provider, call, text  # noqa: E402


SOURCE = """export function formatDuration(seconds: number): string {
  const total = Math.floor(seconds)
  const hours = Math.floor(total / 3600)
  const minutes = Math.floor((total % 3600) / 60)
  const remaining = total % 60

  const parts: string[] = []
  if (hours) parts.push(`${hours} 小时`)
  if (minutes) parts.push(`${minutes} 分钟`)
  if (remaining) parts.push(`${remaining} 秒`)

  return parts.join(' ')
}
"""
TESTS = """import { formatDuration } from '../src/format'

expect(formatDuration(90)).toBe('1 分钟 30 秒')
"""


def git(*args):
    return subprocess.check_output(["git", *args], text=True).strip()


def fixture(root):
    if not root.is_absolute() or root.is_symlink() or any(root.iterdir()):
        raise ValueError("An empty temporary workspace is required")
    os.chdir(root)
    for key in tuple(os.environ):
        if key.startswith("GIT_"):
            del os.environ[key]
    os.environ.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    git("init", "-q", "-b", "main")
    git("config", "user.name", "Fixture")
    git("config", "user.email", "fixture@example.invalid")
    Path("src").mkdir()
    Path("tests").mkdir()
    source, legacy = Path("src/format.ts"), Path("src/legacy.ts")
    tests, notes = Path("tests/format.test.ts"), Path("tests/notes.md")
    Path(".gitignore").write_text(".penhin/\n", encoding="utf-8")
    source.write_text(SOURCE, encoding="utf-8")
    legacy.write_text("export const duration = (seconds: number) => seconds + 's'\n", encoding="utf-8")
    tests.write_text(TESTS, encoding="utf-8")
    git("add", ".")
    git("update-ref", "HEAD", git("commit-tree", git("write-tree"), "-m", "Fixture"))

    def update_source(request):
        snapshot = json.loads(request.messages[-1]["content"][0]["content"])["value"]["data"]["snapshot_id"]
        legacy.unlink()
        return call("edit", {"edits": [
            dict(path="src/format.ts", snapshot_id=snapshot, old=old, new=new)
            for old, new in [
                ("  const total = Math.floor(seconds)", "  if (!Number.isFinite(seconds)) return '—'\n"
                 "  const total = Math.max(0, Math.floor(seconds))"),
                ("return parts.join(' ')", "return parts.join(' ') || '0 秒'"),
            ]
        ]}, "format")

    def update_tests(_request):
        tests.write_text(TESTS + "expect(formatDuration(-1)).toBe('0 秒')\n", encoding="utf-8")
        notes.write_text("负数时长按零秒显示。\n", encoding="utf-8")
        return text("已补上负数用例，并在测试说明中记录预期输出。")

    provider = Provider(
        call("read", {"path": "src/format.ts"}), update_source,
        text("现在负数和零都显示为 **0 秒**。无效时长显示为破折号，旧的格式化函数已删除。"),
        update_tests,
    )
    reports = []
    with ModelClient(provider, "offline") as model, closing(
        Session(open_session(root), model, permission_mode="full-access")
    ) as session:
        for _ in range(2):
            result = session.run("完善时长格式化，覆盖边界情况。")
            assert result.status == "complete" and not session.report.summary()["failures"]
            reports.append(session.conversation().report_id)

    # The index retains the task version of one file. The other is no longer recoverable.
    git("add", tests)
    with tests.open("a", encoding="utf-8") as stream:
        stream.write("expect(formatDuration(NaN)).toBe('—')\n")
    notes.write_text("手动补充的测试备注。\n", encoding="utf-8")
    Path("tests/示例.md").write_text("输入 90 秒，输出 1 分钟 30 秒。\n", encoding="utf-8")
    Path("tests/icon.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00")
    Path("tests/data.txt").write_bytes(b"sample\n" * 200_000)
    return {"session": session.core.id, "reports": reports}


if __name__ == "__main__":
    print(json.dumps(fixture(Path(sys.argv[1]))))
