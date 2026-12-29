"""
SQLite persistence layer for RhymeGuard Home.
Stores settings, filter rules, sessions, and activity logs.
"""

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import threading
import time
from typing import Any, Dict, List, Optional

from app.presets import (
    DEFAULT_BLOCKED_CHANNELS,
    DEFAULT_BLOCKED_KEYWORDS,
    DEFAULT_HOME_CATEGORIES,
)


def _hash_pin(pin: str, salt: Optional[str] = None) -> str:
    if salt is None:
        salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", pin.encode("utf-8"), salt.encode("utf-8"), 120_000
    ).hex()
    return f"{salt}${digest}"


def _verify_pin(pin: str, stored_hash: str) -> bool:
    try:
        salt, expected = stored_hash.split("$", 1)
    except ValueError:
        return False
    actual = hashlib.pbkdf2_hmac(
        "sha256", pin.encode("utf-8"), salt.encode("utf-8"), 120_000
    ).hex()
    return hmac.compare_digest(actual, expected)


class Database:
    def __init__(self, db_path: str):
        self.db_path = db_path
        parent = os.path.dirname(os.path.abspath(db_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()
        self._seed_defaults()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=15)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS rules (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    rule_type TEXT NOT NULL CHECK(rule_type IN (
                        'block_channel', 'block_keyword', 'allow_channel', 'allow_video'
                    )),
                    value TEXT NOT NULL,
                    is_builtin INTEGER NOT NULL DEFAULT 0,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_at INTEGER NOT NULL,
                    UNIQUE(rule_type, value)
                );

                CREATE TABLE IF NOT EXISTS activity_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at INTEGER NOT NULL,
                    action TEXT NOT NULL,
                    video_id TEXT DEFAULT '',
                    title TEXT DEFAULT '',
                    channel TEXT DEFAULT '',
                    query TEXT DEFAULT '',
                    reason TEXT DEFAULT '',
                    client_ip TEXT DEFAULT ''
                );

                CREATE INDEX IF NOT EXISTS idx_activity_created
                    ON activity_log(created_at DESC);

                CREATE TABLE IF NOT EXISTS sessions (
                    token TEXT PRIMARY KEY,
                    created_at INTEGER NOT NULL,
                    expires_at INTEGER NOT NULL
                );
                """
            )

    def _seed_defaults(self) -> None:
        default_settings = {
            "pin_hash": _hash_pin("1234"),
            "pin_is_default": "true",
            "filter_enabled": "true",
            "strictness": "standard",  # relaxed | standard | strict
            "block_search_queries": "true",
            "youtube_api_key": "",
            "quiet_hours_enabled": "false",
            "quiet_hours_start": "20:00",
            "quiet_hours_end": "07:00",
            "home_categories": json.dumps(DEFAULT_HOME_CATEGORIES),
            "app_name": "RhymeGuard Tube",
        }
        now = int(time.time())
        with self._lock, self._connect() as conn:
            for key, val in default_settings.items():
                conn.execute(
                    "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                    (key, val),
                )

            existing_rules = conn.execute("SELECT COUNT(*) FROM rules").fetchone()[0]
            if existing_rules == 0:
                self._insert_builtin_rules(conn, now)

    def _insert_builtin_rules(self, conn: sqlite3.Connection, now: int) -> None:
        for ch in DEFAULT_BLOCKED_CHANNELS:
            conn.execute(
                """
                INSERT OR IGNORE INTO rules (rule_type, value, is_builtin, enabled, created_at)
                VALUES ('block_channel', ?, 1, 1, ?)
                """,
                (ch, now),
            )
        for kw in DEFAULT_BLOCKED_KEYWORDS:
            conn.execute(
                """
                INSERT OR IGNORE INTO rules (rule_type, value, is_builtin, enabled, created_at)
                VALUES ('block_keyword', ?, 1, 1, ?)
                """,
                (kw, now),
            )

    # ---- Settings ----

    def get_settings(self, include_secrets: bool = False) -> Dict[str, Any]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
        raw = {r["key"]: r["value"] for r in rows}

        def _as_bool(k: str, default: bool = False) -> bool:
            return raw.get(k, str(default).lower()).lower() == "true"

        try:
            categories = json.loads(raw.get("home_categories", "[]"))
        except json.JSONDecodeError:
            categories = DEFAULT_HOME_CATEGORIES

        result: Dict[str, Any] = {
            "app_name": raw.get("app_name", "RhymeGuard Tube"),
            "filter_enabled": _as_bool("filter_enabled", True),
            "strictness": raw.get("strictness", "standard"),
            "block_search_queries": _as_bool("block_search_queries", True),
            "quiet_hours_enabled": _as_bool("quiet_hours_enabled", False),
            "quiet_hours_start": raw.get("quiet_hours_start", "20:00"),
            "quiet_hours_end": raw.get("quiet_hours_end", "07:00"),
            "home_categories": categories,
            "pin_is_default": _as_bool("pin_is_default", True),
            "has_youtube_api_key": bool(raw.get("youtube_api_key", "").strip()),
        }
        if include_secrets:
            result["youtube_api_key"] = raw.get("youtube_api_key", "")
        return result

    def update_settings(self, updates: Dict[str, Any]) -> Dict[str, Any]:
        allowed_bool = {
            "filter_enabled",
            "block_search_queries",
            "quiet_hours_enabled",
        }
        allowed_str = {
            "app_name",
            "strictness",
            "quiet_hours_start",
            "quiet_hours_end",
            "youtube_api_key",
        }
        with self._lock, self._connect() as conn:
            for key, val in updates.items():
                if key in allowed_bool:
                    conn.execute(
                        "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                        (key, "true" if bool(val) else "false"),
                    )
                elif key in allowed_str:
                    str_val = str(val).strip()
                    if key == "strictness" and str_val not in ("relaxed", "standard", "strict"):
                        continue
                    conn.execute(
                        "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                        (key, str_val),
                    )
                elif key == "home_categories" and isinstance(val, list):
                    cleaned = []
                    for item in val:
                        if isinstance(item, dict) and item.get("label") and item.get("query"):
                            cid = str(item.get("id") or item["label"]).lower()
                            cid = "".join(c for c in cid if c.isalnum() or c in "-_") or "cat"
                            cleaned.append(
                                {
                                    "id": cid,
                                    "label": str(item["label"]).strip()[:40],
                                    "query": str(item["query"]).strip()[:120],
                                }
                            )
                    if cleaned:
                        conn.execute(
                            "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                            ("home_categories", json.dumps(cleaned)),
                        )
        return self.get_settings(include_secrets=False)

    def verify_pin(self, pin: str) -> bool:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT value FROM settings WHERE key = 'pin_hash'"
            ).fetchone()
        if not row:
            return False
        return _verify_pin(pin, row["value"])

    def change_pin(self, new_pin: str) -> None:
        pin_hash = _hash_pin(new_pin)
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES ('pin_hash', ?)",
                (pin_hash,),
            )
            conn.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES ('pin_is_default', 'false')"
            )

    # ---- Sessions ----

    def create_session(self, ttl_seconds: int = 86400) -> str:
        token = secrets.token_urlsafe(32)
        now = int(time.time())
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
            conn.execute(
                "INSERT INTO sessions (token, created_at, expires_at) VALUES (?, ?, ?)",
                (token, now, now + ttl_seconds),
            )
        return token

    def validate_session(self, token: Optional[str]) -> bool:
        if not token:
            return False
        now = int(time.time())
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT expires_at FROM sessions WHERE token = ?", (token,)
            ).fetchone()
            if not row:
                return False
            if row["expires_at"] < now:
                conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
                return False
        return True

    def delete_session(self, token: Optional[str]) -> None:
        if not token:
            return
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM sessions WHERE token = ?", (token,))

    # ---- Rules ----

    def list_rules(self, rule_type: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            if rule_type:
                rows = conn.execute(
                    """
                    SELECT id, rule_type, value, is_builtin, enabled, created_at
                    FROM rules WHERE rule_type = ?
                    ORDER BY is_builtin ASC, id DESC
                    """,
                    (rule_type,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT id, rule_type, value, is_builtin, enabled, created_at
                    FROM rules
                    ORDER BY is_builtin ASC, id DESC
                    """
                ).fetchall()
        return [
            {
                "id": r["id"],
                "rule_type": r["rule_type"],
                "value": r["value"],
                "is_builtin": bool(r["is_builtin"]),
                "enabled": bool(r["enabled"]),
                "created_at": r["created_at"],
            }
            for r in rows
        ]

    def add_rule(self, rule_type: str, value: str) -> Dict[str, Any]:
        if rule_type not in ("block_channel", "block_keyword", "allow_channel", "allow_video"):
            raise ValueError("Invalid rule_type")
        clean_val = value.strip()
        if not clean_val:
            raise ValueError("Rule value cannot be empty")
        now = int(time.time())
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO rules (rule_type, value, is_builtin, enabled, created_at)
                VALUES (?, ?, 0, 1, ?)
                ON CONFLICT(rule_type, value) DO UPDATE SET enabled = 1
                """,
                (rule_type, clean_val, now),
            )
            row = conn.execute(
                """
                SELECT id, rule_type, value, is_builtin, enabled, created_at
                FROM rules WHERE rule_type = ? AND value = ?
                """,
                (rule_type, clean_val),
            ).fetchone()
        return {
            "id": row["id"],
            "rule_type": row["rule_type"],
            "value": row["value"],
            "is_builtin": bool(row["is_builtin"]),
            "enabled": bool(row["enabled"]),
            "created_at": row["created_at"],
        }

    def toggle_rule(self, rule_id: int, enabled: bool) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "UPDATE rules SET enabled = ? WHERE id = ?",
                (1 if enabled else 0, rule_id),
            )
            return cur.rowcount > 0

    def delete_rule(self, rule_id: int) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM rules WHERE id = ?", (rule_id,))
            return cur.rowcount > 0

    def reset_builtin_rules(self) -> None:
        now = int(time.time())
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM rules WHERE is_builtin = 1")
            self._insert_builtin_rules(conn, now)

    # ---- Activity Logs ----

    def log_activity(
        self,
        action: str,
        video_id: str = "",
        title: str = "",
        channel: str = "",
        query: str = "",
        reason: str = "",
        client_ip: str = "",
    ) -> None:
        now = int(time.time())
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO activity_log
                    (created_at, action, video_id, title, channel, query, reason, client_ip)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now,
                    action,
                    video_id[:32],
                    title[:200],
                    channel[:120],
                    query[:150],
                    reason[:200],
                    client_ip[:64],
                ),
            )
            # Keep log table bounded to most recent 2,000 rows
            conn.execute(
                """
                DELETE FROM activity_log
                WHERE id NOT IN (
                    SELECT id FROM activity_log ORDER BY id DESC LIMIT 2000
                )
                """
            )

    def get_logs(self, limit: int = 100, action_filter: Optional[str] = None) -> List[Dict[str, Any]]:
        limit = max(1, min(limit, 500))
        with self._lock, self._connect() as conn:
            if action_filter:
                rows = conn.execute(
                    """
                    SELECT * FROM activity_log
                    WHERE action = ?
                    ORDER BY id DESC LIMIT ?
                    """,
                    (action_filter, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM activity_log ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [dict(r) for r in rows]

    def clear_logs(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM activity_log")

    def get_stats(self) -> Dict[str, Any]:
        now = int(time.time())
        start_of_day = now - (now % 86400)
        with self._lock, self._connect() as conn:
            total_blocked = conn.execute(
                "SELECT COUNT(*) FROM activity_log WHERE action LIKE 'blocked_%'"
            ).fetchone()[0]
            blocked_today = conn.execute(
                "SELECT COUNT(*) FROM activity_log WHERE action LIKE 'blocked_%' AND created_at >= ?",
                (start_of_day,),
            ).fetchone()[0]
            watched_today = conn.execute(
                "SELECT COUNT(*) FROM activity_log WHERE action = 'watched' AND created_at >= ?",
                (start_of_day,),
            ).fetchone()[0]
            active_rules = conn.execute(
                "SELECT COUNT(*) FROM rules WHERE enabled = 1"
            ).fetchone()[0]
            top_reasons = conn.execute(
                """
                SELECT reason, COUNT(*) as cnt
                FROM activity_log
                WHERE action LIKE 'blocked_%' AND reason != ''
                GROUP BY reason
                ORDER BY cnt DESC
                LIMIT 5
                """
            ).fetchall()

        return {
            "total_blocked": total_blocked,
            "blocked_today": blocked_today,
            "watched_today": watched_today,
            "active_rules": active_rules,
            "top_reasons": [{"reason": r["reason"], "count": r["cnt"]} for r in top_reasons],
        }
