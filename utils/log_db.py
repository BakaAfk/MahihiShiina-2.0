"""Admin-only SQLite store for server audit logs and admin dashboard sessions.

Stored separately from data/dashboard_stats.db to preserve the public-safe privacy
guarantee of ActivityDB.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any

import config

VALID_CATEGORIES = (
    "message",
    "member",
    "moderation",
    "voice",
    "server",
    "economy",
    "config",
    "system",
)
VALID_LEVELS = ("info", "warn", "error")
VALID_SOURCES = ("discord", "web", "system")


class LogDB:
    def __init__(self, db_path: str | Path | None = None):
        self.db_path = Path(db_path or getattr(config, "LOGS_DB_FILE", "data/logs.db"))
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_schema()

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS audit_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id TEXT NOT NULL,
                    created_at INTEGER NOT NULL,
                    category TEXT NOT NULL,
                    action TEXT NOT NULL,
                    level TEXT NOT NULL DEFAULT 'info',
                    source TEXT NOT NULL DEFAULT 'discord',
                    actor_id TEXT,
                    actor_name TEXT,
                    target_id TEXT,
                    target_name TEXT,
                    channel_id TEXT,
                    channel_name TEXT,
                    title TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    details_json TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_logs_guild_time
                    ON audit_logs (guild_id, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_logs_cat_time
                    ON audit_logs (guild_id, category, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_logs_level_time
                    ON audit_logs (guild_id, level, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_logs_actor
                    ON audit_logs (guild_id, actor_id, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_logs_target
                    ON audit_logs (guild_id, target_id, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_logs_channel
                    ON audit_logs (guild_id, channel_id, created_at DESC);

                CREATE TABLE IF NOT EXISTS admin_sessions (
                    session_id TEXT PRIMARY KEY,
                    csrf_token TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    username TEXT NOT NULL,
                    display_name TEXT NOT NULL,
                    avatar_url TEXT,
                    auth_method TEXT NOT NULL,
                    is_owner INTEGER NOT NULL DEFAULT 0,
                    ip_address TEXT,
                    user_agent TEXT,
                    created_at INTEGER NOT NULL,
                    expires_at INTEGER NOT NULL,
                    last_seen_at INTEGER NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_admin_sessions_expires
                    ON admin_sessions (expires_at);
                """
            )

    @staticmethod
    def _row_to_log_dict(row: sqlite3.Row) -> dict[str, Any]:
        details = None
        raw_details = row["details_json"]
        if raw_details:
            try:
                details = json.loads(raw_details)
            except Exception:
                details = {"raw": raw_details}
        ts = int(row["created_at"])
        return {
            "id": int(row["id"]),
            "guild_id": row["guild_id"],
            "created_at": ts,
            "created_at_iso": datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(),
            "category": row["category"],
            "action": row["action"],
            "level": row["level"],
            "source": row["source"],
            "actor_id": row["actor_id"],
            "actor_name": row["actor_name"],
            "target_id": row["target_id"],
            "target_name": row["target_name"],
            "channel_id": row["channel_id"],
            "channel_name": row["channel_name"],
            "title": row["title"],
            "summary": row["summary"],
            "details": details,
        }

    def insert_log(
        self,
        *,
        guild_id: int | str,
        category: str,
        action: str,
        title: str,
        summary: str,
        level: str = "info",
        source: str = "discord",
        actor_id: int | str | None = None,
        actor_name: str | None = None,
        target_id: int | str | None = None,
        target_name: str | None = None,
        channel_id: int | str | None = None,
        channel_name: str | None = None,
        details: dict[str, Any] | None = None,
        created_at: int | None = None,
    ) -> int:
        ts = int(created_at if created_at is not None else time.time())
        cat = category if category in VALID_CATEGORIES else "system"
        lvl = level if level in VALID_LEVELS else "info"
        src = source if source in VALID_SOURCES else "discord"
        details_str = json.dumps(details, ensure_ascii=False, default=str) if details else None

        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO audit_logs (
                    guild_id, created_at, category, action, level, source,
                    actor_id, actor_name, target_id, target_name,
                    channel_id, channel_name, title, summary, details_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(guild_id),
                    ts,
                    cat,
                    str(action)[:80],
                    lvl,
                    src,
                    str(actor_id) if actor_id is not None else None,
                    str(actor_name)[:120] if actor_name else None,
                    str(target_id) if target_id is not None else None,
                    str(target_name)[:120] if target_name else None,
                    str(channel_id) if channel_id is not None else None,
                    str(channel_name)[:120] if channel_name else None,
                    str(title)[:200],
                    str(summary)[:2000],
                    details_str,
                ),
            )
            return int(cur.lastrowid or 0)

    def _build_where(
        self,
        guild_id: int | str,
        *,
        category: str | None = None,
        action: str | None = None,
        level: str | None = None,
        source: str | None = None,
        user_id: str | None = None,
        channel_id: str | None = None,
        search: str | None = None,
        date_from: int | None = None,
        date_to: int | None = None,
    ) -> tuple[str, list[Any]]:
        clauses = ["guild_id = ?"]
        params: list[Any] = [str(guild_id)]

        if category and category != "all":
            clauses.append("category = ?")
            params.append(category)
        if action:
            clauses.append("action = ?")
            params.append(action)
        if level and level != "all":
            clauses.append("level = ?")
            params.append(level)
        if source and source != "all":
            clauses.append("source = ?")
            params.append(source)
        if user_id:
            clauses.append("(actor_id = ? OR target_id = ?)")
            params.extend([str(user_id), str(user_id)])
        if channel_id and channel_id != "all":
            clauses.append("channel_id = ?")
            params.append(str(channel_id))
        if date_from is not None:
            clauses.append("created_at >= ?")
            params.append(int(date_from))
        if date_to is not None:
            clauses.append("created_at <= ?")
            params.append(int(date_to))
        if search:
            q = f"%{search.strip()}%"
            clauses.append(
                "(title LIKE ? OR summary LIKE ? OR actor_name LIKE ? OR target_name LIKE ? "
                "OR actor_id LIKE ? OR target_id LIKE ? OR channel_name LIKE ? OR action LIKE ? OR details_json LIKE ?)"
            )
            params.extend([q] * 9)

        return " AND ".join(clauses), params

    def query_logs(
        self,
        guild_id: int | str,
        *,
        category: str | None = None,
        action: str | None = None,
        level: str | None = None,
        source: str | None = None,
        user_id: str | None = None,
        channel_id: str | None = None,
        search: str | None = None,
        date_from: int | None = None,
        date_to: int | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> dict[str, Any]:
        page = max(1, int(page))
        page_size = max(1, min(200, int(page_size)))
        offset = (page - 1) * page_size

        where_sql, params = self._build_where(
            guild_id,
            category=category,
            action=action,
            level=level,
            source=source,
            user_id=user_id,
            channel_id=channel_id,
            search=search,
            date_from=date_from,
            date_to=date_to,
        )

        with self._lock, self._connect() as conn:
            total = int(conn.execute(f"SELECT COUNT(*) FROM audit_logs WHERE {where_sql}", params).fetchone()[0])
            rows = conn.execute(
                f"SELECT * FROM audit_logs WHERE {where_sql} ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                [*params, page_size, offset],
            ).fetchall()

        total_pages = max(1, (total + page_size - 1) // page_size)
        return {
            "items": [self._row_to_log_dict(r) for r in rows],
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": total_pages,
        }

    def export_logs(
        self,
        guild_id: int | str,
        *,
        category: str | None = None,
        level: str | None = None,
        source: str | None = None,
        user_id: str | None = None,
        channel_id: str | None = None,
        search: str | None = None,
        date_from: int | None = None,
        date_to: int | None = None,
        limit: int = 2000,
    ) -> list[dict[str, Any]]:
        limit = max(1, min(5000, int(limit)))
        where_sql, params = self._build_where(
            guild_id,
            category=category,
            level=level,
            source=source,
            user_id=user_id,
            channel_id=channel_id,
            search=search,
            date_from=date_from,
            date_to=date_to,
        )
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM audit_logs WHERE {where_sql} ORDER BY created_at DESC, id DESC LIMIT ?",
                [*params, limit],
            ).fetchall()
        return [self._row_to_log_dict(r) for r in rows]

    def get_log_stats(self, guild_id: int | str, hours: int = 24) -> dict[str, Any]:
        cutoff = int(time.time()) - max(1, int(hours)) * 3600
        gid = str(guild_id)
        with self._lock, self._connect() as conn:
            total_all = int(conn.execute("SELECT COUNT(*) FROM audit_logs WHERE guild_id = ?", (gid,)).fetchone()[0])
            total_window = int(
                conn.execute(
                    "SELECT COUNT(*) FROM audit_logs WHERE guild_id = ? AND created_at >= ?",
                    (gid, cutoff),
                ).fetchone()[0]
            )
            cat_rows = conn.execute(
                "SELECT category, COUNT(*) AS cnt FROM audit_logs WHERE guild_id = ? AND created_at >= ? GROUP BY category",
                (gid, cutoff),
            ).fetchall()
            lvl_rows = conn.execute(
                "SELECT level, COUNT(*) AS cnt FROM audit_logs WHERE guild_id = ? AND created_at >= ? GROUP BY level",
                (gid, cutoff),
            ).fetchall()

        by_category = {c: 0 for c in VALID_CATEGORIES}
        for r in cat_rows:
            by_category[r["category"]] = int(r["cnt"])

        by_level = {l: 0 for l in VALID_LEVELS}
        for r in lvl_rows:
            by_level[r["level"]] = int(r["cnt"])

        return {
            "window_hours": hours,
            "total_all": total_all,
            "total_window": total_window,
            "by_category": by_category,
            "by_level": by_level,
        }

    def prune_old_logs(self, retention_days: int) -> int:
        days = max(1, int(retention_days))
        cutoff = int(time.time()) - days * 86400
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM audit_logs WHERE created_at < ?", (cutoff,))
            return int(cur.rowcount or 0)

    # --- Admin Sessions ---

    def create_session(
        self,
        *,
        session_id: str,
        csrf_token: str,
        user_id: int | str,
        username: str,
        display_name: str,
        avatar_url: str | None,
        auth_method: str,
        is_owner: bool,
        ip_address: str | None,
        user_agent: str | None,
        ttl_seconds: int = 86400,
    ) -> dict[str, Any]:
        now = int(time.time())
        expires_at = now + max(300, int(ttl_seconds))
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO admin_sessions (
                    session_id, csrf_token, user_id, username, display_name,
                    avatar_url, auth_method, is_owner, ip_address, user_agent,
                    created_at, expires_at, last_seen_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    csrf_token,
                    str(user_id),
                    str(username)[:100],
                    str(display_name)[:120],
                    avatar_url,
                    auth_method,
                    1 if is_owner else 0,
                    (ip_address or "")[:64],
                    (user_agent or "")[:240],
                    now,
                    expires_at,
                    now,
                ),
            )
        return {
            "session_id": session_id,
            "csrf_token": csrf_token,
            "user_id": str(user_id),
            "username": username,
            "display_name": display_name,
            "avatar_url": avatar_url,
            "auth_method": auth_method,
            "is_owner": bool(is_owner),
            "created_at": now,
            "expires_at": expires_at,
            "last_seen_at": now,
        }

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        now = int(time.time())
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM admin_sessions WHERE session_id = ? AND expires_at > ?",
                (session_id, now),
            ).fetchone()
            if row is None:
                return None
            if now - int(row["last_seen_at"]) >= 60:
                conn.execute(
                    "UPDATE admin_sessions SET last_seen_at = ? WHERE session_id = ?",
                    (now, session_id),
                )
            return {
                "session_id": row["session_id"],
                "csrf_token": row["csrf_token"],
                "user_id": row["user_id"],
                "username": row["username"],
                "display_name": row["display_name"],
                "avatar_url": row["avatar_url"],
                "auth_method": row["auth_method"],
                "is_owner": bool(row["is_owner"]),
                "ip_address": row["ip_address"],
                "user_agent": row["user_agent"],
                "created_at": int(row["created_at"]),
                "expires_at": int(row["expires_at"]),
                "last_seen_at": int(row["last_seen_at"]),
            }

    def list_active_sessions(self) -> list[dict[str, Any]]:
        now = int(time.time())
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM admin_sessions WHERE expires_at > ? ORDER BY last_seen_at DESC",
                (now,),
            ).fetchall()
        return [
            {
                "session_id_prefix": r["session_id"][:10],
                "user_id": r["user_id"],
                "username": r["username"],
                "display_name": r["display_name"],
                "auth_method": r["auth_method"],
                "is_owner": bool(r["is_owner"]),
                "ip_address": r["ip_address"],
                "created_at": int(r["created_at"]),
                "expires_at": int(r["expires_at"]),
                "last_seen_at": int(r["last_seen_at"]),
            }
            for r in rows
        ]

    def delete_session(self, session_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM admin_sessions WHERE session_id = ?", (session_id,))
            return int(cur.rowcount or 0) > 0

    def delete_all_sessions(self) -> int:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM admin_sessions")
            return int(cur.rowcount or 0)

    def prune_expired_sessions(self) -> int:
        now = int(time.time())
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM admin_sessions WHERE expires_at <= ?", (now,))
            return int(cur.rowcount or 0)


_LOG_DB_INSTANCE: LogDB | None = None
_LOG_DB_LOCK = threading.Lock()


def get_log_db() -> LogDB:
    global _LOG_DB_INSTANCE
    with _LOG_DB_LOCK:
        if _LOG_DB_INSTANCE is None:
            _LOG_DB_INSTANCE = LogDB()
        return _LOG_DB_INSTANCE
