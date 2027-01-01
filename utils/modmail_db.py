"""SQLite persistence layer for the Advanced Threaded Modmail system."""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import config

VN_TZ = timezone(timedelta(hours=7))


class ModmailDB:
    def __init__(self, db_path: str | Path | None = None):
        self.db_path = Path(db_path or config.MODMAIL_DB_FILE)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_schema()

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS tickets (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    thread_id TEXT UNIQUE NOT NULL,
                    starter_message_id TEXT,
                    status TEXT NOT NULL DEFAULT 'open',
                    anonymous INTEGER NOT NULL DEFAULT 0,
                    opened_at TEXT NOT NULL,
                    closed_at TEXT,
                    closed_by TEXT,
                    close_reason TEXT
                );

                CREATE TABLE IF NOT EXISTS ticket_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ticket_id INTEGER NOT NULL,
                    sender_type TEXT NOT NULL,
                    author_id TEXT NOT NULL,
                    author_name TEXT NOT NULL,
                    content TEXT NOT NULL,
                    attachments TEXT NOT NULL DEFAULT '',
                    is_note INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS blocked_users (
                    user_id TEXT PRIMARY KEY,
                    reason TEXT NOT NULL,
                    blocked_by TEXT NOT NULL,
                    blocked_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS snippets (
                    name TEXT PRIMARY KEY,
                    content TEXT NOT NULL,
                    created_by TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_tickets_user_status ON tickets (user_id, status);
                CREATE INDEX IF NOT EXISTS idx_ticket_messages_ticket ON ticket_messages (ticket_id, id);
                """
            )

    def create_ticket(
        self,
        guild_id: int,
        user_id: int,
        thread_id: int,
        starter_message_id: int | None = None,
    ) -> dict[str, Any]:
        now = datetime.now(VN_TZ).strftime("%Y-%m-%d %H:%M:%S")
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO tickets (guild_id, user_id, thread_id, starter_message_id, status, anonymous, opened_at)
                VALUES (?, ?, ?, ?, 'open', 0, ?)
                """,
                (
                    str(guild_id),
                    str(user_id),
                    str(thread_id),
                    str(starter_message_id) if starter_message_id else None,
                    now,
                ),
            )
            ticket_id = cur.lastrowid
            row = conn.execute(
                "SELECT * FROM tickets WHERE id = ?", (ticket_id,)
            ).fetchone()
            return dict(row)

    def get_open_ticket_by_user(self, user_id: int) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM tickets WHERE user_id = ? AND status = 'open' ORDER BY id DESC LIMIT 1",
                (str(user_id),),
            ).fetchone()
            return dict(row) if row else None

    def get_ticket_by_thread(
        self, thread_id: int, open_only: bool = True
    ) -> dict[str, Any] | None:
        query = "SELECT * FROM tickets WHERE thread_id = ?"
        if open_only:
            query += " AND status = 'open'"
        with self._lock, self._connect() as conn:
            row = conn.execute(query, (str(thread_id),)).fetchone()
            return dict(row) if row else None

    def get_ticket_by_id(self, ticket_id: int) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM tickets WHERE id = ?", (int(ticket_id),)
            ).fetchone()
            return dict(row) if row else None

    def list_open_tickets(self, guild_id: int | None = None) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            query = "SELECT * FROM tickets WHERE "
            params: tuple[str, ...] = ()
            if guild_id is not None:
                query += "guild_id = ? AND "
                params = (str(guild_id),)
            query += "status = 'open' ORDER BY id DESC"
            rows = conn.execute(query, params).fetchall()
            return [dict(r) for r in rows]

    def toggle_anonymous(self, ticket_id: int) -> bool:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT anonymous FROM tickets WHERE id = ?", (int(ticket_id),)
            ).fetchone()
            if not row:
                return False
            new_val = 0 if int(row["anonymous"]) else 1
            conn.execute(
                "UPDATE tickets SET anonymous = ? WHERE id = ?",
                (new_val, int(ticket_id)),
            )
            return bool(new_val)

    def close_ticket(self, ticket_id: int, closed_by: str, reason: str) -> None:
        now = datetime.now(VN_TZ).strftime("%Y-%m-%d %H:%M:%S")
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE tickets
                SET status = 'closed', closed_at = ?, closed_by = ?, close_reason = ?
                WHERE id = ?
                """,
                (now, closed_by, reason, int(ticket_id)),
            )

    def log_message(
        self,
        ticket_id: int,
        sender_type: str,
        author_id: int,
        author_name: str,
        content: str,
        *,
        attachments: list[str] | None = None,
        is_note: bool = False,
    ) -> None:
        now = datetime.now(VN_TZ).strftime("%Y-%m-%d %H:%M:%S")
        att_str = "\n".join(attachments) if attachments else ""
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO ticket_messages
                    (ticket_id, sender_type, author_id, author_name, content, attachments, is_note, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(ticket_id),
                    sender_type,
                    str(author_id),
                    author_name,
                    content,
                    att_str,
                    1 if is_note else 0,
                    now,
                ),
            )

    def build_transcript(self, ticket_id: int) -> str:
        with self._lock, self._connect() as conn:
            ticket = conn.execute(
                "SELECT * FROM tickets WHERE id = ?", (int(ticket_id),)
            ).fetchone()
            msgs = conn.execute(
                "SELECT * FROM ticket_messages WHERE ticket_id = ? ORDER BY id ASC",
                (int(ticket_id),),
            ).fetchall()

        if not ticket:
            return "Không tìm thấy dữ liệu ticket."

        lines = [
            f"=== MODMAIL TRANSCRIPT #{ticket['id']} ===",
            f"User ID      : {ticket['user_id']}",
            f"Thread ID    : {ticket['thread_id']}",
            f"Trạng thái   : {ticket['status']}",
            f"Mở lúc       : {ticket['opened_at']} (GMT+7)",
            f"Đóng lúc     : {ticket['closed_at'] or 'Chưa đóng'}",
            f"Người đóng   : {ticket['closed_by'] or 'N/A'}",
            f"Lý do đóng   : {ticket['close_reason'] or 'N/A'}",
            "=" * 45,
            "",
        ]
        for m in msgs:
            tag = "NOTE" if m["is_note"] else m["sender_type"].upper()
            lines.append(
                f"[{m['created_at']}] [{tag}] {m['author_name']} ({m['author_id']}):"
            )
            if m["content"]:
                lines.append(f"  {m['content']}")
            if m["attachments"]:
                for url in m["attachments"].splitlines():
                    lines.append(f"  [Attachment] {url}")
            lines.append("")
        return "\n".join(lines)

    # Blocklist
    def is_blocked(self, user_id: int) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM blocked_users WHERE user_id = ?", (str(user_id),)
            ).fetchone()
            return dict(row) if row else None

    def block_user(self, user_id: int, reason: str, blocked_by: str) -> None:
        now = datetime.now(VN_TZ).strftime("%Y-%m-%d %H:%M:%S")
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO blocked_users (user_id, reason, blocked_by, blocked_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    reason = excluded.reason,
                    blocked_by = excluded.blocked_by,
                    blocked_at = excluded.blocked_at
                """,
                (str(user_id), reason, blocked_by, now),
            )

    def unblock_user(self, user_id: int) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM blocked_users WHERE user_id = ?", (str(user_id),)
            )
            return cur.rowcount > 0

    # Snippets
    def save_snippet(self, name: str, content: str, created_by: str) -> None:
        key = name.strip().lower()
        now = datetime.now(VN_TZ).strftime("%Y-%m-%d %H:%M:%S")
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO snippets (name, content, created_by, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(name) DO UPDATE SET
                    content = excluded.content,
                    created_by = excluded.created_by,
                    updated_at = excluded.updated_at
                """,
                (key, content, created_by, now),
            )

    def get_snippet(self, name: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM snippets WHERE name = ?", (name.strip().lower(),)
            ).fetchone()
            return dict(row) if row else None

    def delete_snippet(self, name: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM snippets WHERE name = ?", (name.strip().lower(),)
            )
            return cur.rowcount > 0

    def list_snippets(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM snippets ORDER BY name ASC").fetchall()
            return [dict(r) for r in rows]


_MODMAIL_DB: ModmailDB | None = None


def get_modmail_db() -> ModmailDB:
    global _MODMAIL_DB
    if _MODMAIL_DB is None:
        _MODMAIL_DB = ModmailDB()
    return _MODMAIL_DB
