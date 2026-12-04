"""SQLite-backed MemoryStore tests (no browser)."""

from __future__ import annotations

import gc

import pytest

from agent_browser.memory import MemoryStore


# An unclosed sqlite3.Connection emits ResourceWarning from __del__, which
# pytest reports as PytestUnraisableExceptionWarning; make that a failure.
@pytest.mark.filterwarnings("error::pytest.PytestUnraisableExceptionWarning")
@pytest.mark.filterwarnings("error::ResourceWarning")
def test_sqlite_connections_are_closed(tmp_path):
    mem = MemoryStore("s1", db_path=tmp_path / "mem.db")
    mem.set("k", {"v": 1})
    mem.log_url("https://example.com")
    mem.log_action({"type": "click", "ref": 3})
    mem.delete("k")
    mem.clear()
    gc.collect()


def test_reopened_session_restores_history(tmp_path):
    db = tmp_path / "mem.db"
    first = MemoryStore("s1", db_path=db)
    first.set("goal", "find docs")
    first.log_url("https://example.com/a")
    first.log_action({"type": "type", "field": "password", "value": "hunter2"})
    first.remember_form("login", {"user": "ana", "password": "hunter2"})

    again = MemoryStore("s1", db_path=db)
    assert again.get("goal") == "find docs"
    summary = again.memory_summary()
    assert summary["visited_urls"] == ["https://example.com/a"]
    assert summary["recent_actions"][0]["value"] == "***"
    assert summary["forms"] == {"login": {"user": "ana", "password": "***"}}

    other = MemoryStore("s2", db_path=db)
    assert other.actions() == [] and other.summary()["urls"] == []


def test_non_json_values_are_persisted_as_text(tmp_path):
    from datetime import datetime
    from pathlib import Path

    mem = MemoryStore("s1", db_path=tmp_path / "mem.db")
    mem.set("when", datetime(2026, 1, 2, 3, 4, 5))
    mem.log_action({"type": "upload", "path": Path("/tmp/file.txt")})
    again = MemoryStore("s1", db_path=tmp_path / "mem.db")
    assert again.get("when") == "2026-01-02 03:04:05"
    assert again.actions()[0]["path"] == "/tmp/file.txt"


def test_memory_summary_max_actions_zero_returns_none():
    mem = MemoryStore("s0")
    for i in range(3):
        mem.log_action({"type": "click", "ref": i})
    assert mem.memory_summary(max_actions=0)["recent_actions"] == []
    assert [a["ref"] for a in mem.memory_summary(max_actions=2)["recent_actions"]] == [1, 2]


def test_delete_form_key_drops_form(tmp_path):
    mem = MemoryStore("s1", db_path=tmp_path / "mem.db")
    mem.remember_form("login", {"user": "a", "password": "p"})
    assert mem.summary()["forms"] == ["login"]
    mem.delete("form:login")
    assert mem.summary()["forms"] == []
    assert MemoryStore("s1", db_path=tmp_path / "mem.db").summary()["forms"] == []


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://a.com/x?q=1&access_token=abc&page=2", "https://a.com/x?q=1&access_token=***&page=2"),
        ("https://user:pw@a.com/path", "https://***@a.com/path"),
        ("https://a.com/p?q=shoes#frag", "https://a.com/p?q=shoes#frag"),
        (
            "https://b.s3.amazonaws.com/f?X-Amz-Credential=AK%2F1&X-Amz-Signature=deadbeef",
            "https://b.s3.amazonaws.com/f?X-Amz-Credential=***&X-Amz-Signature=***",
        ),
        ("about:blank", "about:blank"),
    ],
)
def test_mask_url(url, expected):
    assert MemoryStore.mask_url(url) == expected


def test_log_url_persists_masked_url(tmp_path):
    db = tmp_path / "mem.db"
    MemoryStore("s1", db_path=db).log_url("https://a.com/cb?code=1&client_secret=xyz")
    urls = MemoryStore("s1", db_path=db).summary()["urls"]
    assert urls == ["https://a.com/cb?code=1&client_secret=***"]


@pytest.mark.parametrize("key", ["cvv", "card_cvc", "apiKey", "X-Amz-Signature", "aws_credential"])
def test_extra_sensitive_keys_are_masked(key):
    assert MemoryStore.mask_value(key, "v") == "***"


def test_ordinary_keys_are_not_masked():
    assert MemoryStore.mask_value("author", "Ann") == "Ann"
    assert MemoryStore.mask_value("query", "shoes") == "shoes"
