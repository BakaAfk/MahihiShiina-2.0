"""Lightweight, public-safe SQLite activity store for server analytics, dashboard, and year-end recap.

Privacy guarantees:
- Stores ONLY aggregate numeric counters (message counts, content-type counts, voice seconds, dates, active hours).
- NEVER stores message text, URLs, attachments, edits, deletes, or DMs.

Supports atomic, crash-resumable historical message backfilling across all channels
using a disjoint Discord Snowflake boundary so live messages and historical messages
are never double-counted.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any

import config

VN_TZ = timezone(timedelta(hours=7))

CONTENT_FIELDS = (
    "text_only",
    "images",
    "videos",
    "files",
    "stickers",
    "links",
    "replies",
    "mentions",
    "voice_msgs",
)


def classify_chronotype(hourly: list[int]) -> tuple[str, int | None]:
    """Return (chronotype_label, peak_hour) from a 24-element hourly message array."""
    total = sum(hourly)
    if total <= 0:
        return "Chưa xác định", None

    peak_hour = max(range(24), key=lambda h: hourly[h])
    buckets = {
        "Cú đêm (00h-04h)": sum(hourly[0:5]),
        "Dậy sớm (05h-08h)": sum(hourly[5:9]),
        "Ban ngày (09h-17h)": sum(hourly[9:18]),
        "Buổi tối (18h-23h)": sum(hourly[18:24]),
    }
    label = max(buckets.items(), key=lambda item: item[1])[0]
    return label, peak_hour


class ActivityDB:
    def __init__(self, db_path: str | Path | None = None):
        self.db_path = Path(db_path or config.ACTIVITY_DB_FILE)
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
                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS member_stats (
                    guild_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    message_count INTEGER NOT NULL DEFAULT 0,
                    voice_seconds INTEGER NOT NULL DEFAULT 0,
                    first_message_date TEXT,
                    last_message_date TEXT,
                    last_active_ts INTEGER,
                    PRIMARY KEY (guild_id, user_id)
                );

                CREATE TABLE IF NOT EXISTS member_daily (
                    guild_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    day TEXT NOT NULL,
                    message_count INTEGER NOT NULL DEFAULT 0,
                    voice_seconds INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (guild_id, user_id, day)
                );

                CREATE TABLE IF NOT EXISTS guild_hourly (
                    guild_id TEXT NOT NULL,
                    hour INTEGER NOT NULL,
                    message_count INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (guild_id, hour)
                );

                CREATE TABLE IF NOT EXISTS public_channel_stats (
                    guild_id TEXT NOT NULL,
                    channel_id TEXT NOT NULL,
                    channel_name TEXT NOT NULL,
                    message_count INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (guild_id, channel_id)
                );

                CREATE TABLE IF NOT EXISTS member_hourly (
                    guild_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    year INTEGER NOT NULL,
                    hour INTEGER NOT NULL,
                    message_count INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (guild_id, user_id, year, hour)
                );

                CREATE TABLE IF NOT EXISTS member_content_stats (
                    guild_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    year INTEGER NOT NULL,
                    text_only INTEGER NOT NULL DEFAULT 0,
                    images INTEGER NOT NULL DEFAULT 0,
                    videos INTEGER NOT NULL DEFAULT 0,
                    files INTEGER NOT NULL DEFAULT 0,
                    stickers INTEGER NOT NULL DEFAULT 0,
                    links INTEGER NOT NULL DEFAULT 0,
                    replies INTEGER NOT NULL DEFAULT 0,
                    mentions INTEGER NOT NULL DEFAULT 0,
                    voice_msgs INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (guild_id, user_id, year)
                );

                CREATE TABLE IF NOT EXISTS member_channel_yearly (
                    guild_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    year INTEGER NOT NULL,
                    channel_id TEXT NOT NULL,
                    channel_name TEXT NOT NULL,
                    message_count INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (guild_id, user_id, year, channel_id)
                );

                CREATE TABLE IF NOT EXISTS channel_backfill_state (
                    guild_id TEXT NOT NULL,
                    channel_id TEXT NOT NULL,
                    channel_name TEXT NOT NULL DEFAULT '',
                    last_message_id INTEGER NOT NULL DEFAULT 0,
                    cursor_before_id INTEGER NOT NULL DEFAULT 0,
                    cutoff_message_id INTEGER NOT NULL DEFAULT 0,
                    messages_scanned INTEGER NOT NULL DEFAULT 0,
                    completed INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT,
                    PRIMARY KEY (guild_id, channel_id)
                );

                CREATE INDEX IF NOT EXISTS idx_member_daily_guild_day
                    ON member_daily (guild_id, day);
                CREATE INDEX IF NOT EXISTS idx_member_hourly_guild_year
                    ON member_hourly (guild_id, year, hour);
                CREATE INDEX IF NOT EXISTS idx_member_content_guild_year
                    ON member_content_stats (guild_id, year);
                CREATE INDEX IF NOT EXISTS idx_member_channel_yearly_guild
                    ON member_channel_yearly (guild_id, year, user_id);
                """
            )
            # Migrations for existing DBs
            cols = {row["name"] for row in conn.execute("PRAGMA table_info(member_stats)").fetchall()}
            if "first_message_date" not in cols:
                conn.execute("ALTER TABLE member_stats ADD COLUMN first_message_date TEXT")

            bf_cols = {row["name"] for row in conn.execute("PRAGMA table_info(channel_backfill_state)").fetchall()}
            if "cursor_before_id" not in bf_cols:
                conn.execute("ALTER TABLE channel_backfill_state ADD COLUMN cursor_before_id INTEGER NOT NULL DEFAULT 0")

            now_iso = datetime.now(VN_TZ).isoformat()
            conn.execute(
                "INSERT OR IGNORE INTO meta (key, value) VALUES ('tracking_started_at', ?)",
                (now_iso,),
            )

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
            return str(row["value"]) if row else default

    def set_meta(self, key: str, value: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, str(value)),
            )

    def get_or_set_live_boundary(self, guild_id: int, default_snowflake: int) -> int:
        key = f"live_boundary_snowflake:{guild_id}"
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
            if row:
                try:
                    return int(row["value"])
                except ValueError:
                    pass
            conn.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, str(default_snowflake)),
            )
            return int(default_snowflake)

    def get_channel_backfill_state(self, guild_id: int, channel_id: int) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT last_message_id, cursor_before_id, cutoff_message_id, messages_scanned, completed "
                "FROM channel_backfill_state WHERE guild_id = ? AND channel_id = ?",
                (str(guild_id), str(channel_id)),
            ).fetchone()
            return dict(row) if row else None

    def ensure_channel_backfill_row(
        self,
        guild_id: int,
        channel_id: int,
        channel_name: str,
        cutoff_message_id: int,
    ) -> dict[str, Any]:
        now_iso = datetime.now(VN_TZ).isoformat()
        initial_cursor = int(cutoff_message_id) + 1
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO channel_backfill_state
                    (guild_id, channel_id, channel_name, last_message_id, cursor_before_id, cutoff_message_id, messages_scanned, completed, updated_at)
                VALUES (?, ?, ?, 0, ?, ?, 0, 0, ?)
                """,
                (str(guild_id), str(channel_id), channel_name, initial_cursor, int(cutoff_message_id), now_iso),
            )
            row = conn.execute(
                "SELECT last_message_id, cursor_before_id, cutoff_message_id, messages_scanned, completed "
                "FROM channel_backfill_state WHERE guild_id = ? AND channel_id = ?",
                (str(guild_id), str(channel_id)),
            ).fetchone()
            return dict(row)

    def ensure_channels_backfill_rows(
        self,
        guild_id: int,
        channels: list[tuple[int, str]],
        cutoff_message_id: int,
    ) -> None:
        """Pre-register all discovered channels/threads so progress totals (X/N) are accurate immediately."""
        if not channels:
            return
        now_iso = datetime.now(VN_TZ).isoformat()
        initial_cursor = int(cutoff_message_id) + 1
        g_id = str(guild_id)
        with self._lock, self._connect() as conn:
            conn.executemany(
                """
                INSERT OR IGNORE INTO channel_backfill_state
                    (guild_id, channel_id, channel_name, last_message_id, cursor_before_id, cutoff_message_id, messages_scanned, completed, updated_at)
                VALUES (?, ?, ?, 0, ?, ?, 0, 0, ?)
                """,
                [(g_id, str(cid), cname, initial_cursor, int(cutoff_message_id), now_iso) for cid, cname in channels],
            )

    def commit_backfill_batch(
        self,
        guild_id: int,
        channel_id: int,
        channel_name: str,
        *,
        record_channel_id: int | None,
        record_channel_name: str | None,
        member_counts: dict[str, dict[str, Any]],
        daily_counts: dict[tuple[str, str], int],
        hourly_counts: dict[int, int],
        member_hourly_counts: dict[tuple[str, int, int], int] | None = None,
        member_content_counts: dict[tuple[str, int], dict[str, int]] | None = None,
        member_channel_counts: dict[tuple[str, int], int] | None = None,
        channel_msg_delta: int,
        cursor_before_id: int,
        scanned_delta: int,
        completed: bool = False,
    ) -> None:
        """Atomically persist one backward-scan backfill batch and update the channel cursor."""
        g_id = str(guild_id)
        ch_id = str(channel_id)
        now_iso = datetime.now(VN_TZ).isoformat()

        with self._lock, self._connect() as conn:
            if member_counts:
                conn.executemany(
                    """
                    INSERT INTO member_stats
                        (guild_id, user_id, message_count, first_message_date, last_message_date, last_active_ts)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(guild_id, user_id) DO UPDATE SET
                        message_count = message_count + excluded.message_count,
                        first_message_date = CASE
                            WHEN first_message_date IS NULL THEN excluded.first_message_date
                            WHEN excluded.first_message_date IS NULL THEN first_message_date
                            WHEN excluded.first_message_date < first_message_date THEN excluded.first_message_date
                            ELSE first_message_date
                        END,
                        last_message_date = CASE
                            WHEN last_message_date IS NULL THEN excluded.last_message_date
                            WHEN excluded.last_message_date IS NULL THEN last_message_date
                            WHEN excluded.last_message_date > last_message_date THEN excluded.last_message_date
                            ELSE last_message_date
                        END,
                        last_active_ts = CASE
                            WHEN last_active_ts IS NULL THEN excluded.last_active_ts
                            WHEN excluded.last_active_ts IS NULL THEN last_active_ts
                            WHEN excluded.last_active_ts > last_active_ts THEN excluded.last_active_ts
                            ELSE last_active_ts
                        END
                    """,
                    [
                        (
                            g_id,
                            u_id,
                            info["count"],
                            info["first_day"],
                            info["last_day"],
                            info["last_ts"],
                        )
                        for u_id, info in member_counts.items()
                    ],
                )

            if daily_counts:
                conn.executemany(
                    """
                    INSERT INTO member_daily (guild_id, user_id, day, message_count)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(guild_id, user_id, day) DO UPDATE SET
                        message_count = message_count + excluded.message_count
                    """,
                    [(g_id, u_id, day, cnt) for (u_id, day), cnt in daily_counts.items()],
                )

            if hourly_counts:
                conn.executemany(
                    """
                    INSERT INTO guild_hourly (guild_id, hour, message_count)
                    VALUES (?, ?, ?)
                    ON CONFLICT(guild_id, hour) DO UPDATE SET
                        message_count = message_count + excluded.message_count
                    """,
                    [(g_id, hour, cnt) for hour, cnt in hourly_counts.items()],
                )

            if member_hourly_counts:
                conn.executemany(
                    """
                    INSERT INTO member_hourly (guild_id, user_id, year, hour, message_count)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(guild_id, user_id, year, hour) DO UPDATE SET
                        message_count = message_count + excluded.message_count
                    """,
                    [(g_id, u_id, year, hour, cnt) for (u_id, year, hour), cnt in member_hourly_counts.items()],
                )

            if member_content_counts:
                conn.executemany(
                    """
                    INSERT INTO member_content_stats
                        (guild_id, user_id, year, text_only, images, videos, files, stickers, links, replies, mentions, voice_msgs)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(guild_id, user_id, year) DO UPDATE SET
                        text_only  = text_only  + excluded.text_only,
                        images     = images     + excluded.images,
                        videos     = videos     + excluded.videos,
                        files      = files      + excluded.files,
                        stickers   = stickers   + excluded.stickers,
                        links      = links      + excluded.links,
                        replies    = replies    + excluded.replies,
                        mentions   = mentions   + excluded.mentions,
                        voice_msgs = voice_msgs + excluded.voice_msgs
                    """,
                    [
                        (
                            g_id,
                            u_id,
                            year,
                            c.get("text_only", 0),
                            c.get("images", 0),
                            c.get("videos", 0),
                            c.get("files", 0),
                            c.get("stickers", 0),
                            c.get("links", 0),
                            c.get("replies", 0),
                            c.get("mentions", 0),
                            c.get("voice_msgs", 0),
                        )
                        for (u_id, year), c in member_content_counts.items()
                    ],
                )

            if member_channel_counts and record_channel_id is not None and record_channel_name:
                rec_ch_id = str(record_channel_id)
                conn.executemany(
                    """
                    INSERT INTO member_channel_yearly (guild_id, user_id, year, channel_id, channel_name, message_count)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(guild_id, user_id, year, channel_id) DO UPDATE SET
                        channel_name = excluded.channel_name,
                        message_count = message_count + excluded.message_count
                    """,
                    [(g_id, u_id, year, rec_ch_id, record_channel_name, cnt) for (u_id, year), cnt in member_channel_counts.items()],
                )

            if channel_msg_delta > 0 and record_channel_id is not None and record_channel_name:
                conn.execute(
                    """
                    INSERT INTO public_channel_stats (guild_id, channel_id, channel_name, message_count)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(guild_id, channel_id) DO UPDATE SET
                        channel_name = excluded.channel_name,
                        message_count = message_count + excluded.message_count
                    """,
                    (g_id, str(record_channel_id), record_channel_name, int(channel_msg_delta)),
                )

            conn.execute(
                """
                UPDATE channel_backfill_state
                SET channel_name = ?,
                    cursor_before_id = CASE
                        WHEN ? > 0 AND (cursor_before_id = 0 OR ? < cursor_before_id) THEN ?
                        ELSE cursor_before_id
                    END,
                    messages_scanned = messages_scanned + ?,
                    completed = CASE WHEN ? = 1 THEN 1 ELSE completed END,
                    updated_at = ?
                WHERE guild_id = ? AND channel_id = ?
                """,
                (
                    channel_name,
                    int(cursor_before_id),
                    int(cursor_before_id),
                    int(cursor_before_id),
                    int(scanned_delta),
                    1 if completed else 0,
                    now_iso,
                    g_id,
                    ch_id,
                ),
            )

    def reset_message_history_for_rescan(self, guild_id: int, new_boundary_snowflake: int) -> None:
        """Reset message counters and backfill cursors (preserving voice time) for a full clean rescan."""
        g_id = str(guild_id)
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE member_stats SET message_count = 0, first_message_date = NULL, last_message_date = NULL WHERE guild_id = ?",
                (g_id,),
            )
            conn.execute("UPDATE member_daily SET message_count = 0 WHERE guild_id = ?", (g_id,))
            conn.execute("DELETE FROM member_daily WHERE guild_id = ? AND message_count = 0 AND voice_seconds = 0", (g_id,))
            conn.execute("DELETE FROM guild_hourly WHERE guild_id = ?", (g_id,))
            conn.execute("DELETE FROM public_channel_stats WHERE guild_id = ?", (g_id,))
            conn.execute("DELETE FROM member_hourly WHERE guild_id = ?", (g_id,))
            conn.execute("DELETE FROM member_content_stats WHERE guild_id = ?", (g_id,))
            conn.execute("DELETE FROM member_channel_yearly WHERE guild_id = ?", (g_id,))
            conn.execute("DELETE FROM channel_backfill_state WHERE guild_id = ?", (g_id,))
            conn.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (f"live_boundary_snowflake:{guild_id}", str(new_boundary_snowflake)),
            )

    @staticmethod
    def snowflake_to_vn_date(snowflake: int | None) -> str | None:
        if not snowflake or snowflake <= 0:
            return None
        try:
            ts_ms = (int(snowflake) >> 22) + 1420070400000
            dt = datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc).astimezone(VN_TZ)
            return dt.strftime("%Y-%m-%d")
        except Exception:
            return None

    def get_backfill_summary(self, guild_id: int) -> dict[str, Any]:
        g_id = str(guild_id)
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT
                    COUNT(*) AS tracked_channels,
                    COALESCE(SUM(completed), 0) AS completed_channels,
                    COALESCE(SUM(messages_scanned), 0) AS scanned_messages
                FROM channel_backfill_state
                WHERE guild_id = ?
                """,
                (g_id,),
            ).fetchone()
            earliest = conn.execute(
                "SELECT MIN(day) AS min_day FROM member_daily WHERE guild_id = ? AND message_count > 0",
                (g_id,),
            ).fetchone()
            ch_rows = conn.execute(
                """
                SELECT channel_id, channel_name, cursor_before_id, messages_scanned, completed
                FROM channel_backfill_state
                WHERE guild_id = ?
                ORDER BY completed ASC, messages_scanned DESC, channel_name ASC
                """,
                (g_id,),
            ).fetchall()

        tracked = int(row["tracked_channels"]) if row else 0
        completed = int(row["completed_channels"]) if row else 0
        scanned = int(row["scanned_messages"]) if row else 0
        percent = round((completed / tracked) * 100.0, 1) if tracked > 0 else 0.0

        channels = [
            {
                "channel_id": r["channel_id"],
                "name": r["channel_name"] or r["channel_id"],
                "messages_scanned": int(r["messages_scanned"]),
                "completed": bool(r["completed"]),
                "cursor_date": self.snowflake_to_vn_date(r["cursor_before_id"]),
            }
            for r in ch_rows
        ]

        return {
            "tracked_channels": tracked,
            "completed_channels": completed,
            "pending_channels": max(0, tracked - completed),
            "percent": percent,
            "scanned_messages": scanned,
            "completed_all": tracked > 0 and completed >= tracked,
            "earliest_message_date": earliest["min_day"] if earliest else None,
            "channels": channels,
        }

    def record_message(
        self,
        guild_id: int,
        user_id: int,
        *,
        channel_id: int | None = None,
        channel_name: str | None = None,
        content_flags: dict[str, int] | None = None,
        created_at: datetime | None = None,
    ) -> None:
        now = created_at.astimezone(VN_TZ) if created_at else datetime.now(VN_TZ)
        day = now.strftime("%Y-%m-%d")
        year = now.year
        hour = now.hour
        ts = int(now.timestamp())
        g_id = str(guild_id)
        u_id = str(user_id)
        cf = content_flags or {}

        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO member_stats
                    (guild_id, user_id, message_count, first_message_date, last_message_date, last_active_ts)
                VALUES (?, ?, 1, ?, ?, ?)
                ON CONFLICT(guild_id, user_id) DO UPDATE SET
                    message_count = message_count + 1,
                    first_message_date = COALESCE(first_message_date, excluded.first_message_date),
                    last_message_date = excluded.last_message_date,
                    last_active_ts = excluded.last_active_ts
                """,
                (g_id, u_id, day, day, ts),
            )
            conn.execute(
                """
                INSERT INTO member_daily (guild_id, user_id, day, message_count)
                VALUES (?, ?, ?, 1)
                ON CONFLICT(guild_id, user_id, day) DO UPDATE SET
                    message_count = message_count + 1
                """,
                (g_id, u_id, day),
            )
            conn.execute(
                """
                INSERT INTO guild_hourly (guild_id, hour, message_count)
                VALUES (?, ?, 1)
                ON CONFLICT(guild_id, hour) DO UPDATE SET
                    message_count = message_count + 1
                """,
                (g_id, hour),
            )
            conn.execute(
                """
                INSERT INTO member_hourly (guild_id, user_id, year, hour, message_count)
                VALUES (?, ?, ?, ?, 1)
                ON CONFLICT(guild_id, user_id, year, hour) DO UPDATE SET
                    message_count = message_count + 1
                """,
                (g_id, u_id, year, hour),
            )
            if cf:
                conn.execute(
                    """
                    INSERT INTO member_content_stats
                        (guild_id, user_id, year, text_only, images, videos, files, stickers, links, replies, mentions, voice_msgs)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(guild_id, user_id, year) DO UPDATE SET
                        text_only  = text_only  + excluded.text_only,
                        images     = images     + excluded.images,
                        videos     = videos     + excluded.videos,
                        files      = files      + excluded.files,
                        stickers   = stickers   + excluded.stickers,
                        links      = links      + excluded.links,
                        replies    = replies    + excluded.replies,
                        mentions   = mentions   + excluded.mentions,
                        voice_msgs = voice_msgs + excluded.voice_msgs
                    """,
                    (
                        g_id,
                        u_id,
                        year,
                        cf.get("text_only", 0),
                        cf.get("images", 0),
                        cf.get("videos", 0),
                        cf.get("files", 0),
                        cf.get("stickers", 0),
                        cf.get("links", 0),
                        cf.get("replies", 0),
                        cf.get("mentions", 0),
                        cf.get("voice_msgs", 0),
                    ),
                )
            if channel_id is not None and channel_name:
                ch_id = str(channel_id)
                conn.execute(
                    """
                    INSERT INTO public_channel_stats (guild_id, channel_id, channel_name, message_count)
                    VALUES (?, ?, ?, 1)
                    ON CONFLICT(guild_id, channel_id) DO UPDATE SET
                        channel_name = excluded.channel_name,
                        message_count = message_count + 1
                    """,
                    (g_id, ch_id, channel_name),
                )
                conn.execute(
                    """
                    INSERT INTO member_channel_yearly (guild_id, user_id, year, channel_id, channel_name, message_count)
                    VALUES (?, ?, ?, ?, ?, 1)
                    ON CONFLICT(guild_id, user_id, year, channel_id) DO UPDATE SET
                        channel_name = excluded.channel_name,
                        message_count = message_count + 1
                    """,
                    (g_id, u_id, year, ch_id, channel_name),
                )

    def record_voice_seconds(self, guild_id: int, user_id: int, seconds: int) -> None:
        seconds = int(seconds)
        if seconds <= 0:
            return
        now = datetime.now(VN_TZ)
        day = now.strftime("%Y-%m-%d")
        ts = int(time.time())
        g_id = str(guild_id)
        u_id = str(user_id)

        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO member_stats (guild_id, user_id, voice_seconds, last_active_ts)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(guild_id, user_id) DO UPDATE SET
                    voice_seconds = voice_seconds + excluded.voice_seconds,
                    last_active_ts = excluded.last_active_ts
                """,
                (g_id, u_id, seconds, ts),
            )
            conn.execute(
                """
                INSERT INTO member_daily (guild_id, user_id, day, voice_seconds)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(guild_id, user_id, day) DO UPDATE SET
                    voice_seconds = voice_seconds + excluded.voice_seconds
                """,
                (g_id, u_id, day, seconds),
            )

    def get_member_stat(self, guild_id: int, user_id: int) -> dict:
        g_id = str(guild_id)
        u_id = str(user_id)
        cutoff_7d = (datetime.now(VN_TZ) - timedelta(days=6)).strftime("%Y-%m-%d")

        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT message_count, voice_seconds, first_message_date, last_message_date, last_active_ts "
                "FROM member_stats WHERE guild_id = ? AND user_id = ?",
                (g_id, u_id),
            ).fetchone()

            recent = conn.execute(
                "SELECT COALESCE(SUM(message_count), 0) AS msgs_7d "
                "FROM member_daily WHERE guild_id = ? AND user_id = ? AND day >= ?",
                (g_id, u_id, cutoff_7d),
            ).fetchone()

            active_days_row = conn.execute(
                "SELECT COUNT(*) AS days FROM member_daily "
                "WHERE guild_id = ? AND user_id = ? AND (message_count > 0 OR voice_seconds > 0)",
                (g_id, u_id),
            ).fetchone()

            hour_rows = conn.execute(
                "SELECT hour, COALESCE(SUM(message_count), 0) AS cnt "
                "FROM member_hourly WHERE guild_id = ? AND user_id = ? GROUP BY hour",
                (g_id, u_id),
            ).fetchall()

            content_row = conn.execute(
                """
                SELECT
                    COALESCE(SUM(text_only), 0) AS text_only,
                    COALESCE(SUM(images), 0) AS images,
                    COALESCE(SUM(videos), 0) AS videos,
                    COALESCE(SUM(files), 0) AS files,
                    COALESCE(SUM(stickers), 0) AS stickers,
                    COALESCE(SUM(links), 0) AS links,
                    COALESCE(SUM(replies), 0) AS replies,
                    COALESCE(SUM(mentions), 0) AS mentions,
                    COALESCE(SUM(voice_msgs), 0) AS voice_msgs
                FROM member_content_stats
                WHERE guild_id = ? AND user_id = ?
                """,
                (g_id, u_id),
            ).fetchone()

            fav_ch = conn.execute(
                """
                SELECT channel_name, SUM(message_count) AS cnt
                FROM member_channel_yearly
                WHERE guild_id = ? AND user_id = ?
                GROUP BY channel_id
                ORDER BY cnt DESC
                LIMIT 1
                """,
                (g_id, u_id),
            ).fetchone()

        hourly = [0] * 24
        for hr in hour_rows:
            h = int(hr["hour"])
            if 0 <= h < 24:
                hourly[h] = int(hr["cnt"])
        chronotype, peak_hour = classify_chronotype(hourly)
        content = {k: int(content_row[k]) if content_row else 0 for k in CONTENT_FIELDS}

        return {
            "message_count": int(row["message_count"]) if row else 0,
            "voice_seconds": int(row["voice_seconds"]) if row else 0,
            "messages_7d": int(recent["msgs_7d"]) if recent else 0,
            "active_days": int(active_days_row["days"]) if active_days_row else 0,
            "first_message_date": row["first_message_date"] if row else None,
            "last_message_date": row["last_message_date"] if row else None,
            "last_active_ts": row["last_active_ts"] if row else None,
            "hourly": hourly,
            "peak_hour": peak_hour,
            "chronotype": chronotype,
            "night_messages": sum(hourly[0:5]),
            "content": content,
            "favorite_channel": fav_ch["channel_name"] if fav_ch else None,
        }

    def get_all_member_stats(self, guild_id: int) -> dict[str, dict]:
        g_id = str(guild_id)
        cutoff_7d = (datetime.now(VN_TZ) - timedelta(days=6)).strftime("%Y-%m-%d")

        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT user_id, message_count, voice_seconds, first_message_date, last_message_date, last_active_ts "
                "FROM member_stats WHERE guild_id = ?",
                (g_id,),
            ).fetchall()

            recent_rows = conn.execute(
                "SELECT user_id, COALESCE(SUM(message_count), 0) AS msgs_7d "
                "FROM member_daily WHERE guild_id = ? AND day >= ? GROUP BY user_id",
                (g_id, cutoff_7d),
            ).fetchall()

            active_rows = conn.execute(
                "SELECT user_id, COUNT(*) AS active_days "
                "FROM member_daily WHERE guild_id = ? AND (message_count > 0 OR voice_seconds > 0) "
                "GROUP BY user_id",
                (g_id,),
            ).fetchall()

            hour_rows = conn.execute(
                "SELECT user_id, hour, COALESCE(SUM(message_count), 0) AS cnt "
                "FROM member_hourly WHERE guild_id = ? GROUP BY user_id, hour",
                (g_id,),
            ).fetchall()

            content_rows = conn.execute(
                """
                SELECT
                    user_id,
                    COALESCE(SUM(text_only), 0) AS text_only,
                    COALESCE(SUM(images), 0) AS images,
                    COALESCE(SUM(videos), 0) AS videos,
                    COALESCE(SUM(files), 0) AS files,
                    COALESCE(SUM(stickers), 0) AS stickers,
                    COALESCE(SUM(links), 0) AS links,
                    COALESCE(SUM(replies), 0) AS replies,
                    COALESCE(SUM(mentions), 0) AS mentions,
                    COALESCE(SUM(voice_msgs), 0) AS voice_msgs
                FROM member_content_stats
                WHERE guild_id = ?
                GROUP BY user_id
                """,
                (g_id,),
            ).fetchall()

            fav_ch_rows = conn.execute(
                """
                SELECT user_id, channel_name, SUM(message_count) AS cnt
                FROM member_channel_yearly
                WHERE guild_id = ?
                GROUP BY user_id, channel_id
                ORDER BY user_id, cnt DESC
                """,
                (g_id,),
            ).fetchall()

        recent_map = {r["user_id"]: int(r["msgs_7d"]) for r in recent_rows}
        active_map = {r["user_id"]: int(r["active_days"]) for r in active_rows}

        hourly_map: dict[str, list[int]] = {}
        for r in hour_rows:
            uid = r["user_id"]
            h = int(r["hour"])
            if 0 <= h < 24:
                arr = hourly_map.setdefault(uid, [0] * 24)
                arr[h] = int(r["cnt"])

        content_map: dict[str, dict[str, int]] = {}
        for r in content_rows:
            content_map[r["user_id"]] = {k: int(r[k]) for k in CONTENT_FIELDS}

        fav_ch_map: dict[str, str] = {}
        for r in fav_ch_rows:
            uid = r["user_id"]
            if uid not in fav_ch_map:
                fav_ch_map[uid] = r["channel_name"]

        empty_content = {k: 0 for k in CONTENT_FIELDS}
        result: dict[str, dict] = {}
        for row in rows:
            uid = row["user_id"]
            hourly = hourly_map.get(uid, [0] * 24)
            chronotype, peak_hour = classify_chronotype(hourly)
            result[uid] = {
                "message_count": int(row["message_count"]),
                "voice_seconds": int(row["voice_seconds"]),
                "messages_7d": recent_map.get(uid, 0),
                "active_days": active_map.get(uid, 0),
                "first_message_date": row["first_message_date"],
                "last_message_date": row["last_message_date"],
                "last_active_ts": row["last_active_ts"],
                "hourly": hourly,
                "peak_hour": peak_hour,
                "chronotype": chronotype,
                "night_messages": sum(hourly[0:5]),
                "content": content_map.get(uid, dict(empty_content)),
                "favorite_channel": fav_ch_map.get(uid),
            }
        return result

    def get_guild_content_totals(self, guild_id: int, year: int | None = None) -> dict[str, int]:
        g_id = str(guild_id)
        with self._lock, self._connect() as conn:
            if year is not None:
                row = conn.execute(
                    """
                    SELECT
                        COALESCE(SUM(text_only), 0) AS text_only,
                        COALESCE(SUM(images), 0) AS images,
                        COALESCE(SUM(videos), 0) AS videos,
                        COALESCE(SUM(files), 0) AS files,
                        COALESCE(SUM(stickers), 0) AS stickers,
                        COALESCE(SUM(links), 0) AS links,
                        COALESCE(SUM(replies), 0) AS replies,
                        COALESCE(SUM(mentions), 0) AS mentions,
                        COALESCE(SUM(voice_msgs), 0) AS voice_msgs
                    FROM member_content_stats
                    WHERE guild_id = ? AND year = ?
                    """,
                    (g_id, int(year)),
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    SELECT
                        COALESCE(SUM(text_only), 0) AS text_only,
                        COALESCE(SUM(images), 0) AS images,
                        COALESCE(SUM(videos), 0) AS videos,
                        COALESCE(SUM(files), 0) AS files,
                        COALESCE(SUM(stickers), 0) AS stickers,
                        COALESCE(SUM(links), 0) AS links,
                        COALESCE(SUM(replies), 0) AS replies,
                        COALESCE(SUM(mentions), 0) AS mentions,
                        COALESCE(SUM(voice_msgs), 0) AS voice_msgs
                    FROM member_content_stats
                    WHERE guild_id = ?
                    """,
                    (g_id,),
                ).fetchone()
        return {k: int(row[k]) if row else 0 for k in CONTENT_FIELDS}

    def get_guild_daily_series(self, guild_id: int, days: int = 14) -> list[dict]:
        g_id = str(guild_id)
        today = datetime.now(VN_TZ).date()
        date_keys = [(today - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(days - 1, -1, -1)]
        start_day = date_keys[0]

        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    day,
                    COALESCE(SUM(message_count), 0) AS messages,
                    COUNT(DISTINCT CASE WHEN message_count > 0 OR voice_seconds > 0 THEN user_id END) AS active_members,
                    COALESCE(SUM(voice_seconds), 0) AS voice_seconds
                FROM member_daily
                WHERE guild_id = ? AND day >= ?
                GROUP BY day
                """,
                (g_id, start_day),
            ).fetchall()

        by_day = {r["day"]: r for r in rows}
        series: list[dict] = []
        for day in date_keys:
            row = by_day.get(day)
            series.append(
                {
                    "day": day,
                    "label": day[5:],
                    "messages": int(row["messages"]) if row else 0,
                    "active_members": int(row["active_members"]) if row else 0,
                    "voice_minutes": round(int(row["voice_seconds"]) / 60, 1) if row else 0.0,
                }
            )
        return series

    def get_guild_hourly_series(self, guild_id: int, year: int | None = None) -> list[dict]:
        g_id = str(guild_id)
        with self._lock, self._connect() as conn:
            if year is not None:
                rows = conn.execute(
                    "SELECT hour, COALESCE(SUM(message_count), 0) AS message_count "
                    "FROM member_hourly WHERE guild_id = ? AND year = ? GROUP BY hour",
                    (g_id, int(year)),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT hour, message_count FROM guild_hourly WHERE guild_id = ?",
                    (g_id,),
                ).fetchall()
        by_hour = {int(r["hour"]): int(r["message_count"]) for r in rows}
        return [{"hour": h, "label": f"{h:02d}h", "messages": by_hour.get(h, 0)} for h in range(24)]

    def get_public_channel_stats(self, guild_id: int, limit: int = 10, year: int | None = None) -> list[dict]:
        g_id = str(guild_id)
        with self._lock, self._connect() as conn:
            if year is not None:
                rows = conn.execute(
                    """
                    SELECT channel_id, MAX(channel_name) AS channel_name, SUM(message_count) AS message_count
                    FROM member_channel_yearly
                    WHERE guild_id = ? AND year = ?
                    GROUP BY channel_id
                    ORDER BY message_count DESC
                    LIMIT ?
                    """,
                    (g_id, int(year), limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT channel_id, channel_name, message_count
                    FROM public_channel_stats
                    WHERE guild_id = ?
                    ORDER BY message_count DESC
                    LIMIT ?
                    """,
                    (g_id, limit),
                ).fetchall()
        return [
            {
                "channel_id": r["channel_id"],
                "channel_name": r["channel_name"],
                "message_count": int(r["message_count"]),
            }
            for r in rows
        ]

    def get_yearly_recap(self, guild_id: int, year: int) -> dict[str, Any]:
        """Extract complete yearly recap dataset for a given year (e.g. 2026)."""
        g_id = str(guild_id)
        prefix = f"{int(year)}-%"

        with self._lock, self._connect() as conn:
            # Monthly totals
            monthly_rows = conn.execute(
                """
                SELECT
                    SUBSTR(day, 1, 7) AS month,
                    COALESCE(SUM(message_count), 0) AS messages,
                    COALESCE(SUM(voice_seconds), 0) AS voice_seconds,
                    COUNT(DISTINCT CASE WHEN message_count > 0 OR voice_seconds > 0 THEN user_id END) AS active_members
                FROM member_daily
                WHERE guild_id = ? AND day LIKE ?
                GROUP BY month
                ORDER BY month ASC
                """,
                (g_id, prefix),
            ).fetchall()

            peak_day = conn.execute(
                """
                SELECT day, COALESCE(SUM(message_count), 0) AS messages,
                       COUNT(DISTINCT CASE WHEN message_count > 0 THEN user_id END) AS active_members
                FROM member_daily
                WHERE guild_id = ? AND day LIKE ?
                GROUP BY day
                ORDER BY messages DESC
                LIMIT 1
                """,
                (g_id, prefix),
            ).fetchone()

            member_rows = conn.execute(
                """
                SELECT
                    user_id,
                    COALESCE(SUM(message_count), 0) AS messages,
                    COALESCE(SUM(voice_seconds), 0) AS voice_seconds,
                    COUNT(DISTINCT CASE WHEN message_count > 0 OR voice_seconds > 0 THEN day END) AS active_days
                FROM member_daily
                WHERE guild_id = ? AND day LIKE ?
                GROUP BY user_id
                ORDER BY messages DESC
                """,
                (g_id, prefix),
            ).fetchall()

            hour_rows = conn.execute(
                """
                SELECT user_id, hour, message_count
                FROM member_hourly
                WHERE guild_id = ? AND year = ?
                """,
                (g_id, int(year)),
            ).fetchall()

            content_rows = conn.execute(
                """
                SELECT user_id, text_only, images, videos, files, stickers, links, replies, mentions, voice_msgs
                FROM member_content_stats
                WHERE guild_id = ? AND year = ?
                """,
                (g_id, int(year)),
            ).fetchall()

            fav_ch_rows = conn.execute(
                """
                SELECT user_id, channel_name, message_count
                FROM member_channel_yearly
                WHERE guild_id = ? AND year = ?
                ORDER BY user_id, message_count DESC
                """,
                (g_id, int(year)),
            ).fetchall()

        user_hours: dict[str, list[int]] = {}
        for r in hour_rows:
            arr = user_hours.setdefault(r["user_id"], [0] * 24)
            h = int(r["hour"])
            if 0 <= h < 24:
                arr[h] = int(r["message_count"])

        user_content = {r["user_id"]: {k: int(r[k]) for k in CONTENT_FIELDS} for r in content_rows}
        user_fav_ch: dict[str, str] = {}
        for r in fav_ch_rows:
            if r["user_id"] not in user_fav_ch:
                user_fav_ch[r["user_id"]] = r["channel_name"]

        members_recap = []
        for r in member_rows:
            uid = r["user_id"]
            hourly = user_hours.get(uid, [0] * 24)
            chrono, peak_h = classify_chronotype(hourly)
            members_recap.append(
                {
                    "user_id": uid,
                    "messages": int(r["messages"]),
                    "voice_seconds": int(r["voice_seconds"]),
                    "active_days": int(r["active_days"]),
                    "peak_hour": peak_h,
                    "chronotype": chrono,
                    "night_messages": sum(hourly[0:5]),
                    "hourly": hourly,
                    "content": user_content.get(uid, {k: 0 for k in CONTENT_FIELDS}),
                    "favorite_channel": user_fav_ch.get(uid),
                }
            )

        monthly_map = {r["month"]: dict(r) for r in monthly_rows}
        monthly = [
            {
                "month": f"{int(year)}-{m:02d}",
                "messages": int(monthly_map.get(f"{int(year)}-{m:02d}", {}).get("messages", 0)),
                "voice_seconds": int(monthly_map.get(f"{int(year)}-{m:02d}", {}).get("voice_seconds", 0)),
                "active_members": int(monthly_map.get(f"{int(year)}-{m:02d}", {}).get("active_members", 0)),
            }
            for m in range(1, 13)
        ]

        return {
            "year": int(year),
            "total_messages": sum(m["messages"] for m in monthly),
            "total_voice_seconds": sum(m["voice_seconds"] for m in monthly),
            "peak_day": dict(peak_day) if peak_day else None,
            "monthly": monthly,
            "hourly": self.get_guild_hourly_series(guild_id, year=year),
            "content": self.get_guild_content_totals(guild_id, year=year),
            "top_channels": self.get_public_channel_stats(guild_id, limit=10, year=year),
            "members": members_recap,
        }

    def get_guild_totals(self, guild_id: int) -> dict:
        g_id = str(guild_id)
        today = datetime.now(VN_TZ).strftime("%Y-%m-%d")

        with self._lock, self._connect() as conn:
            totals = conn.execute(
                """
                SELECT
                    COALESCE(SUM(message_count), 0) AS total_messages,
                    COALESCE(SUM(voice_seconds), 0) AS total_voice_seconds
                FROM member_stats
                WHERE guild_id = ?
                """,
                (g_id,),
            ).fetchone()

            today_row = conn.execute(
                """
                SELECT
                    COALESCE(SUM(message_count), 0) AS messages_today,
                    COUNT(DISTINCT CASE WHEN message_count > 0 OR voice_seconds > 0 THEN user_id END) AS active_today
                FROM member_daily
                WHERE guild_id = ? AND day = ?
                """,
                (g_id, today),
            ).fetchone()

            meta_row = conn.execute(
                "SELECT value FROM meta WHERE key = 'tracking_started_at'"
            ).fetchone()

        backfill = self.get_backfill_summary(guild_id)
        return {
            "total_messages": int(totals["total_messages"]) if totals else 0,
            "total_voice_seconds": int(totals["total_voice_seconds"]) if totals else 0,
            "messages_today": int(today_row["messages_today"]) if today_row else 0,
            "active_today": int(today_row["active_today"]) if today_row else 0,
            "tracking_started_at": backfill["earliest_message_date"] or (meta_row["value"] if meta_row else None),
            "backfill": backfill,
        }


_DB_INSTANCE: ActivityDB | None = None


def get_activity_db() -> ActivityDB:
    global _DB_INSTANCE
    if _DB_INSTANCE is None:
        _DB_INSTANCE = ActivityDB()
    return _DB_INSTANCE
