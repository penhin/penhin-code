"""Local daily counters for desktop model calls. No transcripts or workspace names."""

import hashlib
import os
import re
import sqlite3
import stat
from contextlib import closing, contextmanager, suppress
from datetime import date, timedelta
from pathlib import Path

from penhin import redact_text

from . import config


_ERRORS = (OSError, sqlite3.Error, ValueError, OverflowError, RuntimeError)
_SCHEMA = """
    CREATE TABLE IF NOT EXISTS daily (
        day TEXT, workspace BLOB, provider TEXT, model TEXT,
        input_tokens INTEGER, output_tokens INTEGER, cache_read_input_tokens INTEGER, requests INTEGER,
        PRIMARY KEY (day, workspace, provider, model)
    ) WITHOUT ROWID
"""


def _workspace(root: Path) -> bytes:
    return hashlib.sha256(os.fsencode(os.path.normcase(root.resolve()))).digest()


@contextmanager
def _database(*, create: bool):
    folder = config.CONFIG_DIR
    path = folder / "desktop-usage.sqlite3"
    if folder.resolve() != folder.absolute():
        raise OSError("Redirected configuration directory")
    if create:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        with suppress(FileExistsError):
            path.touch(mode=0o600, exist_ok=False)
    elif not path.is_file():
        raise FileNotFoundError

    # SQLite may open its own companion files during journal recovery.
    for suffix in ("", "-journal", "-wal", "-shm"):
        with suppress(FileNotFoundError):
            info = path.with_name(path.name + suffix).lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise OSError("Unsafe usage file")

    with closing(sqlite3.connect(path, timeout=0.25)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA trusted_schema = OFF")
        db.execute("PRAGMA secure_delete = ON")
        # Two first-time writers can race to enable WAL. Either journal mode is safe.
        with suppress(sqlite3.OperationalError):
            db.execute("PRAGMA journal_mode = WAL")
        db.execute("PRAGMA synchronous = NORMAL")
        db.execute("BEGIN IMMEDIATE")
        today = date.today()
        if create:
            db.execute(_SCHEMA)
        db.execute("DELETE FROM daily WHERE day NOT BETWEEN ? AND ?",
                   ((today - timedelta(days=29)).isoformat(), today.isoformat()))
        yield db, today.isoformat()


def _count(usage, name):
    value = usage.get(name)
    if value is None:
        return 0
    if type(value) is not int or not 0 <= value < 2**53:
        raise ValueError("Invalid token count")
    return value


def record_usage(root: Path, provider: str, model: str, usage: dict) -> None:
    """One completed model call. Optional metrics must never interrupt the session."""
    if not isinstance(root, Path) or not isinstance(usage, dict):
        return
    with suppress(*_ERRORS):
        for label in (provider, model):
            if (not isinstance(label, str) or not re.fullmatch(r"[\w][\w.+:/@-]{0,255}", label)
                    or ":/" in label or redact_text(label) != label):
                return
        inputs = _count(usage, "input_tokens")
        outputs = _count(usage, "output_tokens")
        cached = _count(usage, "cache_read_input_tokens")
        # Penhin's Anthropic adapter separates cached input. Gemini separates thinking output.
        if provider == "anthropic":
            inputs += cached + _count(usage, "cache_creation_input_tokens")
        elif provider == "gemini":
            outputs += _count(usage, "reasoning_tokens")
        workspace = _workspace(root)
        with _database(create=True) as (db, today):
            db.execute("""
                INSERT INTO daily VALUES (?, ?, ?, ?, ?, ?, ?, 1)
                ON CONFLICT DO UPDATE SET
                    input_tokens = input_tokens + excluded.input_tokens,
                    output_tokens = output_tokens + excluded.output_tokens,
                    cache_read_input_tokens = cache_read_input_tokens + excluded.cache_read_input_tokens,
                    requests = requests + 1
            """, (today, workspace, provider, model, inputs, outputs, cached))


def usage_history(root: Path | None) -> list[dict]:
    """Aggregate the last 30 local days, optionally restricted to one workspace."""
    with suppress(*_ERRORS):
        workspace = _workspace(root) if root is not None else None
        with _database(create=False) as (db, _):
            rows = db.execute("""
                SELECT day, provider, model, SUM(input_tokens) AS input_tokens,
                       SUM(output_tokens) AS output_tokens, SUM(requests) AS requests,
                       SUM(cache_read_input_tokens) AS cache_read_input_tokens
                FROM daily WHERE (? IS NULL OR workspace = ?)
                GROUP BY day, provider, model ORDER BY day, provider, model
            """, (workspace, workspace))
            return [dict(row) for row in rows]
    return []
