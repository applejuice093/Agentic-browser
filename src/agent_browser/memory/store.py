"""Session memory and history (M7) — in-memory with optional SQLite persist."""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


class MemoryStore:
    """
    Per-session memory: KV pairs, visited URLs, action history, form values.

    Sensitive keys (password, secret, token, …) are masked in history logs.
    """

    SENSITIVE_KEYWORDS = (
        "password",
        "passwd",
        "secret",
        "token",
        "api_key",
        "apikey",
        "credit",
        "credential",  # e.g. X-Amz-Credential in presigned URLs
        "signature",  # e.g. X-Amz-Signature
        "cvv",
        "cvc",
    )

    def __init__(
        self,
        session_id: str | None = None,
        *,
        db_path: str | Path | None = None,
    ) -> None:
        self.session_id = session_id or str(uuid.uuid4())
        self._kv: dict[str, Any] = {}
        self._actions: list[dict[str, Any]] = []
        self._urls: list[dict[str, Any]] = []
        self._forms: dict[str, Any] = {}
        self._db_path = Path(db_path) if db_path else None
        if self._db_path:
            self._init_db()
            self._load_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """Open the DB, commit on success, and always close the connection.

        ``with sqlite3.connect(...)`` only commits/rolls back; it never closes,
        so every write leaked a connection (and kept the file locked on Windows).
        """
        assert self._db_path is not None
        with closing(sqlite3.connect(self._db_path)) as conn, conn:
            yield conn

    def _init_db(self) -> None:
        assert self._db_path is not None
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS memory_kv (
                    session_id TEXT, key TEXT, value TEXT, ts REAL,
                    PRIMARY KEY (session_id, key)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS memory_actions (
                    session_id TEXT, ts REAL, action_json TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS memory_urls (
                    session_id TEXT, ts REAL, url TEXT
                )
                """
            )

    def _load_db(self) -> None:
        assert self._db_path is not None
        with self._connect() as conn:
            for key, value in conn.execute(
                "SELECT key, value FROM memory_kv WHERE session_id=?",
                (self.session_id,),
            ):
                try:
                    self._kv[key] = json.loads(value)
                except json.JSONDecodeError:
                    self._kv[key] = value
            # Restore history too, so a reopened session's summaries include
            # the actions and URLs it already wrote to disk.
            for ts, action_json in conn.execute(
                "SELECT ts, action_json FROM memory_actions WHERE session_id=? ORDER BY ts",
                (self.session_id,),
            ):
                try:
                    action = json.loads(action_json)
                except json.JSONDecodeError:
                    continue
                if isinstance(action, dict):
                    action.setdefault("timestamp", ts)
                    self._actions.append(action)
            for ts, url in conn.execute(
                "SELECT ts, url FROM memory_urls WHERE session_id=? ORDER BY ts",
                (self.session_id,),
            ):
                self._urls.append({"url": url, "timestamp": ts})
            for key, value in self._kv.items():
                if key.startswith("form:") and isinstance(value, dict):
                    self._forms[key[len("form:") :]] = value

    @staticmethod
    def _is_sensitive(key: str) -> bool:
        k = key.lower()
        return any(s in k for s in MemoryStore.SENSITIVE_KEYWORDS)

    @classmethod
    def mask_value(cls, key: str, value: Any) -> Any:
        if cls._is_sensitive(key):
            return "***"
        return value

    def set(self, key: str, value: Any) -> None:
        # Serialise first so a non-JSON value can't leave memory and disk out
        # of sync (previously the dict was updated before json.dumps raised).
        encoded = json.dumps(value, default=str) if self._db_path else None
        self._kv[key] = value
        if self._db_path:
            with self._connect() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO memory_kv(session_id, key, value, ts) VALUES (?,?,?,?)",
                    (self.session_id, key, encoded, time.time()),
                )

    def get(self, key: str, default: Any = None) -> Any:
        return self._kv.get(key, default)

    def delete(self, key: str) -> None:
        self._kv.pop(key, None)
        if key.startswith("form:"):
            # Keep the form index in step with the KV entry that backs it.
            self._forms.pop(key[len("form:") :], None)
        if self._db_path:
            with self._connect() as conn:
                conn.execute(
                    "DELETE FROM memory_kv WHERE session_id=? AND key=?",
                    (self.session_id, key),
                )

    def log_action(self, action: dict[str, Any]) -> None:
        safe = dict(action)
        if "value" in safe and isinstance(safe.get("target"), dict):
            t = safe["target"]
            key = str(t.get("name") or t.get("id") or "")
            if self._is_sensitive(key) or self._is_sensitive(str(safe.get("type", ""))):
                safe["value"] = "***"
        if "value" in safe and self._is_sensitive(str(safe.get("field", ""))):
            safe["value"] = "***"
        safe.setdefault("timestamp", time.time())
        self._actions.append(safe)
        if self._db_path:
            with self._connect() as conn:
                conn.execute(
                    "INSERT INTO memory_actions(session_id, ts, action_json) VALUES (?,?,?)",
                    (self.session_id, safe["timestamp"], json.dumps(safe, default=str)),
                )

    @classmethod
    def mask_url(cls, url: str) -> str:
        """Hide ``user:pass@`` credentials and sensitive query values (``?token=...``) in a URL."""
        try:
            parts = urlsplit(url)
        except ValueError:
            return url
        netloc = parts.netloc
        if "@" in netloc:
            netloc = "***@" + netloc.rsplit("@", 1)[1]
        query = parts.query
        if query:
            pairs = parse_qsl(query, keep_blank_values=True)
            if any(cls._is_sensitive(k) for k, _ in pairs):
                query = urlencode(
                    [(k, "***" if cls._is_sensitive(k) else v) for k, v in pairs], safe="*"
                )
        if netloc == parts.netloc and query == parts.query:
            return url
        return urlunsplit((parts.scheme, netloc, parts.path, query, parts.fragment))

    def log_url(self, url: str) -> None:
        url = self.mask_url(url)
        entry = {"url": url, "timestamp": time.time()}
        self._urls.append(entry)
        if self._db_path:
            with self._connect() as conn:
                conn.execute(
                    "INSERT INTO memory_urls(session_id, ts, url) VALUES (?,?,?)",
                    (self.session_id, entry["timestamp"], url),
                )

    def remember_form(self, form_name: str, fields: dict[str, Any]) -> None:
        masked = {k: self.mask_value(k, v) for k, v in fields.items()}
        self._forms[form_name] = masked
        self.set(f"form:{form_name}", masked)

    def summary(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "keys": list(self._kv.keys()),
            "action_count": len(self._actions),
            "urls": [u["url"] if isinstance(u, dict) else u for u in self._urls],
            "forms": list(self._forms.keys()),
        }

    def memory_summary(self, *, max_actions: int = 20) -> dict[str, Any]:
        """Agent-facing summary with masked secrets."""
        public_kv = {k: self.mask_value(k, v) for k, v in self._kv.items()}
        return {
            "session_id": self.session_id,
            "kv": public_kv,
            # [-0:] would return *every* action, so handle max_actions <= 0 explicitly.
            "recent_actions": self._actions[-max_actions:] if max_actions > 0 else [],
            "visited_urls": [u["url"] if isinstance(u, dict) else u for u in self._urls][-50:],
            "forms": self._forms,
        }

    def actions(self) -> list[dict[str, Any]]:
        return list(self._actions)

    def clear(self) -> None:
        self._kv.clear()
        self._actions.clear()
        self._urls.clear()
        self._forms.clear()
        if self._db_path:
            with self._connect() as conn:
                conn.execute("DELETE FROM memory_kv WHERE session_id=?", (self.session_id,))
                conn.execute("DELETE FROM memory_actions WHERE session_id=?", (self.session_id,))
                conn.execute("DELETE FROM memory_urls WHERE session_id=?", (self.session_id,))
