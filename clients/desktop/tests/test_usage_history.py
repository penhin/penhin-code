"""Desktop counters use only a private temporary home and synthetic model calls."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, timedelta
import os
import sqlite3
from unittest.mock import Mock

import pytest

from penhin_code import usage_history as history
from penhin_code.usage_history import record_usage, usage_history


@pytest.fixture
def database(tmp_path, monkeypatch):
    folder = tmp_path / "config"
    monkeypatch.setattr(history.config, "CONFIG_DIR", folder)
    monkeypatch.setattr(history, "date", Mock(today=lambda: date(2026, 12, 27)))
    return folder / "desktop-usage.sqlite3"


def test_scopes_dates_and_minimal_storage(database, tmp_path, monkeypatch):
    assert usage_history(None) == [] and not database.exists()
    root = tmp_path / "private-source"
    root.mkdir()
    monkeypatch.setenv("EXAMPLE_API_KEY", "secret-key-for-test")
    sample = dict(input_tokens=110, output_tokens=30, cache_read_input_tokens=100,
                  cache_creation_input_tokens=10, reasoning_tokens=15, context_tokens=140,
                  prompt="private-prompt", api_key="secret-key-for-test", requests=999)
    record_usage(root, "openai", "gpt-6", sample)
    record_usage(root / ".." / root.name, "openai", "gpt-6", sample)
    record_usage(tmp_path, "openai", "gpt-6", sample)
    record_usage(root, "openai", "secret-key-for-test", sample)
    record_usage(root, "openai", str(root), sample)
    assert usage_history(root) == [dict(
        day="2026-12-27", provider="openai", model="gpt-6", input_tokens=220, output_tokens=60,
        cache_read_input_tokens=200, requests=2,
    )]
    assert usage_history(tmp_path)[0]["requests"] == 1
    assert usage_history(None) == [dict(
        day="2026-12-27", provider="openai", model="gpt-6", input_tokens=330, output_tokens=90,
        cache_read_input_tokens=300, requests=3,
    )]
    if os.name != "nt":
        assert not database.stat().st_mode & 0o077
    for private in (b"private-source", b"private-prompt", b"secret-key-for-test"):
        assert private not in database.read_bytes()


def test_provider_normalization_and_grouping(database, tmp_path):
    usage = dict(input_tokens=20, output_tokens=8, cache_read_input_tokens=12,
                 cache_creation_input_tokens=3, reasoning_tokens=2)
    for provider in ("gemini", "anthropic", "deepseek", "openai-codex"):
        record_usage(tmp_path, provider, "same", usage)
    record_usage(tmp_path, "gemini", "other", dict(input_tokens=1, output_tokens=0))
    assert [(r["provider"], r["model"], r["input_tokens"], r["output_tokens"],
             r["cache_read_input_tokens"]) for r in usage_history(None)] == [
        ("anthropic", "same", 35, 8, 12),
        ("deepseek", "same", 20, 8, 12),
        ("gemini", "other", 1, 0, 0),
        ("gemini", "same", 20, 10, 12),
        ("openai-codex", "same", 20, 8, 12),
    ]


def test_thirty_local_days_including_today_and_expiry_without_new_requests(database, tmp_path):
    today = date(2027, 1, 5)
    for offset in (30, 29, 1, 0):
        history.date.today = lambda: today - timedelta(days=offset)
        record_usage(tmp_path, "openai", "model", {"input_tokens": 1})
    assert [row["day"] for row in usage_history(None)] == ["2026-12-07", "2027-01-04", "2027-01-05"]
    history.date.today = lambda: today + timedelta(days=30)
    assert usage_history(None) == []
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("SELECT COUNT(*) FROM daily").fetchone() == (0,)


def test_simultaneous_writers_share_one_counter(database, tmp_path):
    def write(_):
        record_usage(tmp_path, "deepseek", "model", {"input_tokens": 7})

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(write, range(24)))
    assert usage_history(None)[0]["input_tokens"] == 168
    assert usage_history(None)[0]["requests"] == 24


@pytest.mark.parametrize("link", ["folder", "", "-journal", "-wal", "-shm"])
def test_refuse_symlinks_including_journal_files(database, tmp_path, link):
    target = tmp_path / "outside"
    if link == "folder":
        target.mkdir()
        entry = database.parent
    else:
        database.parent.mkdir()
        target.write_bytes(b"untouched")
        entry = database.with_name(database.name + link)
    try:
        entry.symlink_to(target, target_is_directory=link == "folder")
    except OSError:
        pytest.skip("Requires symlinks")
    record_usage(tmp_path, "openai", "model", {"input_tokens": 1})
    assert usage_history(None) == [] and entry.is_symlink()
    if link == "folder":
        assert not list(target.iterdir())
    else:
        assert target.read_bytes() == b"untouched"


def test_malformed_counts_and_damaged_database_do_not_break_chat(database, tmp_path):
    for value in (True, -1, "invalid", 2 ** 80, 1.5):
        record_usage(tmp_path, "openai", "model", {"output_tokens": value})
    assert usage_history(None) == []
    database.parent.mkdir(exist_ok=True)
    database.write_bytes(b"invalid database")
    record_usage(tmp_path, "openai", "model", {"input_tokens": 1})
    assert usage_history(None) == []
    assert database.read_bytes() == b"invalid database"
