"""Lightweight, public-safe SQLite activity store for server analytics, dashboard, and year-end recap.

Privacy guarantees:
- Stores ONLY aggregate numeric counters (message counts, content-type counts, word/char totals,
  emoji counts, domain hostnames only, reaction counts, interaction pair counts, command counts,
  voice durations/streams, dates, active hours).
- NEVER stores message text, full URLs/paths, attachments, edits/deletes text, or DMs.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path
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

EXTRA_MEMBER_FIELDS = (
    "word_count",
    "char_count",
    "max_msg_chars",
    "reactions_received",
    "reactions_given",
    "max_msg_reactions",
    "edits_count",
    "deletes_count",
    "commands_used",
    "voice_sessions",
    "voice_stream_seconds",
)

ALL_CONTENT_COLUMNS = CONTENT_FIELDS + EXTRA_MEMBER_FIELDS

WEEKDAY_LABELS = ("Thứ 2", "Thứ 3", "Thứ 4", "Thứ 5", "Thứ 6", "Thứ 7", "Chủ Nhật")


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


def compute_streaks(
    sorted_days: list[str], today_str: str, yesterday_str: str
) -> tuple[int, int]:
    """Compute (longest_streak, current_streak) from sorted YYYY-MM-DD active date strings."""
    if not sorted_days:
        return 0, 0

    parsed: list[date] = []
    for d in sorted_days:
        try:
            parsed.append(date.fromisoformat(d))
        except ValueError:
            continue
    if not parsed:
        return 0, 0

    longest = 1
    run = 1
    for i in range(1, len(parsed)):
        diff = (parsed[i] - parsed[i - 1]).days
        if diff == 1:
            run += 1
            longest = max(longest, run)
        elif diff > 1:
            run = 1

    last_day_str = parsed[-1].isoformat()
    current = run if last_day_str in (today_str, yesterday_str) else 0
    return longest, current


def _format_emoji_row(row: dict[str, Any]) -> dict[str, Any]:
    emoji_id = row.get("emoji_id")
    is_animated = bool(row.get("is_animated"))
    ext = "gif" if is_animated else "png"
    url = (
        f"https://cdn.discordapp.com/emojis/{emoji_id}.{ext}?size=48&quality=lossless"
        if emoji_id
        else None
    )
    return {
        "key": row["emoji_key"],
        "name": row["emoji_name"],
        "emoji_id": emoji_id,
        "is_animated": is_animated,
        "is_custom": bool(emoji_id),
        "url": url,
        "count": int(row["use_count"]),
    }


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
                    word_count INTEGER NOT NULL DEFAULT 0,
                    char_count INTEGER NOT NULL DEFAULT 0,
                    max_msg_chars INTEGER NOT NULL DEFAULT 0,
                    reactions_received INTEGER NOT NULL DEFAULT 0,
                    reactions_given INTEGER NOT NULL DEFAULT 0,
                    max_msg_reactions INTEGER NOT NULL DEFAULT 0,
                    edits_count INTEGER NOT NULL DEFAULT 0,
                    deletes_count INTEGER NOT NULL DEFAULT 0,
                    commands_used INTEGER NOT NULL DEFAULT 0,
                    voice_sessions INTEGER NOT NULL DEFAULT 0,
                    voice_stream_seconds INTEGER NOT NULL DEFAULT 0,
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

                CREATE TABLE IF NOT EXISTS member_emoji_stats (
                    guild_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    year INTEGER NOT NULL,
                    emoji_key TEXT NOT NULL,
                    emoji_name TEXT NOT NULL,
                    emoji_id TEXT,
                    is_animated INTEGER NOT NULL DEFAULT 0,
                    use_count INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (guild_id, user_id, year, emoji_key)
                );

                CREATE TABLE IF NOT EXISTS member_interactions (
                    guild_id TEXT NOT NULL,
                    year INTEGER NOT NULL,
                    actor_id TEXT NOT NULL,
                    target_id TEXT NOT NULL,
                    reply_count INTEGER NOT NULL DEFAULT 0,
                    mention_count INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (guild_id, year, actor_id, target_id)
                );

                CREATE TABLE IF NOT EXISTS guild_domain_stats (
                    guild_id TEXT NOT NULL,
                    year INTEGER NOT NULL,
                    domain TEXT NOT NULL,
                    share_count INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (guild_id, year, domain)
                );

                CREATE TABLE IF NOT EXISTS guild_command_stats (
                    guild_id TEXT NOT NULL,
                    year INTEGER NOT NULL,
                    command_name TEXT NOT NULL,
                    use_count INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (guild_id, year, command_name)
                );

                CREATE TABLE IF NOT EXISTS voice_channel_stats (
                    guild_id TEXT NOT NULL,
                    year INTEGER NOT NULL,
                    channel_id TEXT NOT NULL,
                    channel_name TEXT NOT NULL,
                    voice_seconds INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (guild_id, year, channel_id)
                );

                CREATE TABLE IF NOT EXISTS guild_member_flow (
                    guild_id TEXT NOT NULL,
                    day TEXT NOT NULL,
                    joins INTEGER NOT NULL DEFAULT 0,
                    leaves INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (guild_id, day)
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
                CREATE INDEX IF NOT EXISTS idx_member_daily_guild_user
                    ON member_daily (guild_id, user_id, day);
                CREATE INDEX IF NOT EXISTS idx_member_hourly_guild_year
                    ON member_hourly (guild_id, year, hour);
                CREATE INDEX IF NOT EXISTS idx_member_content_guild_year
                    ON member_content_stats (guild_id, year);
                CREATE INDEX IF NOT EXISTS idx_member_channel_yearly_guild
                    ON member_channel_yearly (guild_id, year, user_id);
                CREATE INDEX IF NOT EXISTS idx_member_emoji_guild_year
                    ON member_emoji_stats (guild_id, year, emoji_key);
                CREATE INDEX IF NOT EXISTS idx_member_interactions_guild
                    ON member_interactions (guild_id, year, actor_id);
                CREATE INDEX IF NOT EXISTS idx_member_interactions_target
                    ON member_interactions (guild_id, year, target_id);
                """
            )

            # Safe migrations for existing databases
            ms_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(member_stats)").fetchall()
            }
            if "first_message_date" not in ms_cols:
                conn.execute(
                    "ALTER TABLE member_stats ADD COLUMN first_message_date TEXT"
                )

            bf_cols = {
                row["name"]
                for row in conn.execute(
                    "PRAGMA table_info(channel_backfill_state)"
                ).fetchall()
            }
            if "cursor_before_id" not in bf_cols:
                conn.execute(
                    "ALTER TABLE channel_backfill_state ADD COLUMN cursor_before_id INTEGER NOT NULL DEFAULT 0"
                )

            mc_cols = {
                row["name"]
                for row in conn.execute(
                    "PRAGMA table_info(member_content_stats)"
                ).fetchall()
            }
            for col in EXTRA_MEMBER_FIELDS:
                if col not in mc_cols:
                    conn.execute(
                        f"ALTER TABLE member_content_stats ADD COLUMN {col} INTEGER NOT NULL DEFAULT 0"
                    )

            now_iso = datetime.now(VN_TZ).isoformat()
            conn.execute(
                "INSERT OR IGNORE INTO meta (key, value) VALUES ('tracking_started_at', ?)",
                (now_iso,),
            )

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT value FROM meta WHERE key = ?", (key,)
            ).fetchone()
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
            row = conn.execute(
                "SELECT value FROM meta WHERE key = ?", (key,)
            ).fetchone()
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
                (
                    str(guild_id),
                    str(channel_id),
                    channel_name,
                    initial_cursor,
                    int(cutoff_message_id),
                    now_iso,
                ),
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
                [
                    (
                        g_id,
                        str(cid),
                        cname,
                        initial_cursor,
                        int(cutoff_message_id),
                        now_iso,
                    )
                    for cid, cname in channels
                ],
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
        member_emoji_counts: dict[tuple[str, int, str], dict[str, Any]] | None = None,
        interaction_counts: dict[tuple[int, str, str], dict[str, int]] | None = None,
        domain_counts: dict[tuple[int, str], int] | None = None,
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
                    [
                        (g_id, u_id, day, cnt)
                        for (u_id, day), cnt in daily_counts.items()
                    ],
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
                    [
                        (g_id, u_id, year, hour, cnt)
                        for (u_id, year, hour), cnt in member_hourly_counts.items()
                    ],
                )

            if member_content_counts:
                conn.executemany(
                    """
                    INSERT INTO member_content_stats
                        (guild_id, user_id, year, text_only, images, videos, files, stickers, links, replies, mentions,
                         voice_msgs, word_count, char_count, max_msg_chars, reactions_received, max_msg_reactions)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(guild_id, user_id, year) DO UPDATE SET
                        text_only          = text_only  + excluded.text_only,
                        images             = images     + excluded.images,
                        videos             = videos     + excluded.videos,
                        files              = files      + excluded.files,
                        stickers           = stickers   + excluded.stickers,
                        links              = links      + excluded.links,
                        replies            = replies    + excluded.replies,
                        mentions           = mentions   + excluded.mentions,
                        voice_msgs         = voice_msgs + excluded.voice_msgs,
                        word_count         = word_count + excluded.word_count,
                        char_count         = char_count + excluded.char_count,
                        max_msg_chars      = MAX(max_msg_chars, excluded.max_msg_chars),
                        reactions_received = reactions_received + excluded.reactions_received,
                        max_msg_reactions  = MAX(max_msg_reactions, excluded.max_msg_reactions)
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
                            c.get("word_count", 0),
                            c.get("char_count", 0),
                            c.get("max_msg_chars", 0),
                            c.get("reactions_received", 0),
                            c.get("max_msg_reactions", 0),
                        )
                        for (u_id, year), c in member_content_counts.items()
                    ],
                )

            if (
                member_channel_counts
                and record_channel_id is not None
                and record_channel_name
            ):
                rec_ch_id = str(record_channel_id)
                conn.executemany(
                    """
                    INSERT INTO member_channel_yearly (guild_id, user_id, year, channel_id, channel_name, message_count)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(guild_id, user_id, year, channel_id) DO UPDATE SET
                        channel_name = excluded.channel_name,
                        message_count = message_count + excluded.message_count
                    """,
                    [
                        (g_id, u_id, year, rec_ch_id, record_channel_name, cnt)
                        for (u_id, year), cnt in member_channel_counts.items()
                    ],
                )

            if member_emoji_counts:
                conn.executemany(
                    """
                    INSERT INTO member_emoji_stats
                        (guild_id, user_id, year, emoji_key, emoji_name, emoji_id, is_animated, use_count)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(guild_id, user_id, year, emoji_key) DO UPDATE SET
                        emoji_name = excluded.emoji_name,
                        use_count = use_count + excluded.use_count
                    """,
                    [
                        (
                            g_id,
                            u_id,
                            year,
                            e_key,
                            info["name"],
                            info.get("emoji_id"),
                            1 if info.get("is_animated") else 0,
                            int(info["count"]),
                        )
                        for (u_id, year, e_key), info in member_emoji_counts.items()
                    ],
                )

            if interaction_counts:
                conn.executemany(
                    """
                    INSERT INTO member_interactions (guild_id, year, actor_id, target_id, reply_count, mention_count)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(guild_id, year, actor_id, target_id) DO UPDATE SET
                        reply_count   = reply_count   + excluded.reply_count,
                        mention_count = mention_count + excluded.mention_count
                    """,
                    [
                        (
                            g_id,
                            year,
                            actor_id,
                            target_id,
                            info.get("replies", 0),
                            info.get("mentions", 0),
                        )
                        for (
                            year,
                            actor_id,
                            target_id,
                        ), info in interaction_counts.items()
                    ],
                )

            if domain_counts:
                conn.executemany(
                    """
                    INSERT INTO guild_domain_stats (guild_id, year, domain, share_count)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(guild_id, year, domain) DO UPDATE SET
                        share_count = share_count + excluded.share_count
                    """,
                    [
                        (g_id, year, domain, cnt)
                        for (year, domain), cnt in domain_counts.items()
                    ],
                )

            if (
                channel_msg_delta > 0
                and record_channel_id is not None
                and record_channel_name
            ):
                conn.execute(
                    """
                    INSERT INTO public_channel_stats (guild_id, channel_id, channel_name, message_count)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(guild_id, channel_id) DO UPDATE SET
                        channel_name = excluded.channel_name,
                        message_count = message_count + excluded.message_count
                    """,
                    (
                        g_id,
                        str(record_channel_id),
                        record_channel_name,
                        int(channel_msg_delta),
                    ),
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

    def reset_message_history_for_rescan(
        self, guild_id: int, new_boundary_snowflake: int
    ) -> None:
        """Reset message-derived stats & cursors while preserving live-only voice, command, and edit/delete counters."""
        g_id = str(guild_id)
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE member_stats SET message_count = 0, first_message_date = NULL, last_message_date = NULL WHERE guild_id = ?",
                (g_id,),
            )
            conn.execute(
                "UPDATE member_daily SET message_count = 0 WHERE guild_id = ?", (g_id,)
            )
            conn.execute(
                "DELETE FROM member_daily WHERE guild_id = ? AND message_count = 0 AND voice_seconds = 0",
                (g_id,),
            )
            conn.execute("DELETE FROM guild_hourly WHERE guild_id = ?", (g_id,))
            conn.execute("DELETE FROM public_channel_stats WHERE guild_id = ?", (g_id,))
            conn.execute("DELETE FROM member_hourly WHERE guild_id = ?", (g_id,))
            conn.execute(
                """
                UPDATE member_content_stats
                SET text_only = 0, images = 0, videos = 0, files = 0, stickers = 0,
                    links = 0, replies = 0, mentions = 0, voice_msgs = 0,
                    word_count = 0, char_count = 0, max_msg_chars = 0,
                    reactions_received = 0, max_msg_reactions = 0
                WHERE guild_id = ?
                """,
                (g_id,),
            )
            conn.execute(
                "DELETE FROM member_channel_yearly WHERE guild_id = ?", (g_id,)
            )
            conn.execute("DELETE FROM member_emoji_stats WHERE guild_id = ?", (g_id,))
            conn.execute("DELETE FROM member_interactions WHERE guild_id = ?", (g_id,))
            conn.execute("DELETE FROM guild_domain_stats WHERE guild_id = ?", (g_id,))
            conn.execute(
                "DELETE FROM channel_backfill_state WHERE guild_id = ?", (g_id,)
            )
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
            dt = datetime.fromtimestamp(ts_ms / 1000.0, tz=UTC).astimezone(VN_TZ)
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
        emojis: list[dict[str, Any]] | None = None,
        interactions: list[tuple[int, int, int]] | None = None,
        domains: list[str] | None = None,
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
                        (guild_id, user_id, year, text_only, images, videos, files, stickers, links, replies, mentions,
                         voice_msgs, word_count, char_count, max_msg_chars)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(guild_id, user_id, year) DO UPDATE SET
                        text_only     = text_only  + excluded.text_only,
                        images        = images     + excluded.images,
                        videos        = videos     + excluded.videos,
                        files         = files      + excluded.files,
                        stickers      = stickers   + excluded.stickers,
                        links         = links      + excluded.links,
                        replies       = replies    + excluded.replies,
                        mentions      = mentions   + excluded.mentions,
                        voice_msgs    = voice_msgs + excluded.voice_msgs,
                        word_count    = word_count + excluded.word_count,
                        char_count    = char_count + excluded.char_count,
                        max_msg_chars = MAX(max_msg_chars, excluded.max_msg_chars)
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
                        cf.get("word_count", 0),
                        cf.get("char_count", 0),
                        cf.get("max_msg_chars", 0),
                    ),
                )
            if emojis:
                conn.executemany(
                    """
                    INSERT INTO member_emoji_stats
                        (guild_id, user_id, year, emoji_key, emoji_name, emoji_id, is_animated, use_count)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(guild_id, user_id, year, emoji_key) DO UPDATE SET
                        emoji_name = excluded.emoji_name,
                        use_count = use_count + excluded.use_count
                    """,
                    [
                        (
                            g_id,
                            u_id,
                            year,
                            e["key"],
                            e["name"],
                            e.get("emoji_id"),
                            1 if e.get("is_animated") else 0,
                            int(e.get("count", 1)),
                        )
                        for e in emojis
                    ],
                )
            if interactions:
                conn.executemany(
                    """
                    INSERT INTO member_interactions (guild_id, year, actor_id, target_id, reply_count, mention_count)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(guild_id, year, actor_id, target_id) DO UPDATE SET
                        reply_count   = reply_count   + excluded.reply_count,
                        mention_count = mention_count + excluded.mention_count
                    """,
                    [
                        (g_id, year, u_id, str(tid), r_cnt, m_cnt)
                        for tid, r_cnt, m_cnt in interactions
                    ],
                )
            if domains:
                conn.executemany(
                    """
                    INSERT INTO guild_domain_stats (guild_id, year, domain, share_count)
                    VALUES (?, ?, ?, 1)
                    ON CONFLICT(guild_id, year, domain) DO UPDATE SET
                        share_count = share_count + 1
                    """,
                    [(g_id, year, dom) for dom in domains],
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

    def record_voice_seconds(
        self,
        guild_id: int,
        user_id: int,
        seconds: int,
        *,
        channel_id: int | None = None,
        channel_name: str | None = None,
        stream_seconds: int = 0,
        session_increment: int = 0,
    ) -> None:
        seconds = int(seconds)
        stream_seconds = max(0, int(stream_seconds))
        session_increment = max(0, int(session_increment))
        if seconds <= 0 and stream_seconds <= 0 and session_increment <= 0:
            return
        now = datetime.now(VN_TZ)
        day = now.strftime("%Y-%m-%d")
        year = now.year
        ts = int(time.time())
        g_id = str(guild_id)
        u_id = str(user_id)

        with self._lock, self._connect() as conn:
            if seconds > 0:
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
                if channel_id is not None and channel_name:
                    conn.execute(
                        """
                        INSERT INTO voice_channel_stats (guild_id, year, channel_id, channel_name, voice_seconds)
                        VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT(guild_id, year, channel_id) DO UPDATE SET
                            channel_name = excluded.channel_name,
                            voice_seconds = voice_seconds + excluded.voice_seconds
                        """,
                        (g_id, year, str(channel_id), channel_name, seconds),
                    )
            if stream_seconds > 0 or session_increment > 0:
                conn.execute(
                    """
                    INSERT INTO member_content_stats (guild_id, user_id, year, voice_sessions, voice_stream_seconds)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(guild_id, user_id, year) DO UPDATE SET
                        voice_sessions       = voice_sessions       + excluded.voice_sessions,
                        voice_stream_seconds = voice_stream_seconds + excluded.voice_stream_seconds
                    """,
                    (g_id, u_id, year, session_increment, stream_seconds),
                )

    def record_reaction_event(
        self,
        guild_id: int,
        reactor_id: int,
        *,
        author_id: int | None = None,
        emoji_info: dict[str, Any] | None = None,
    ) -> None:
        year = datetime.now(VN_TZ).year
        g_id = str(guild_id)
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO member_content_stats (guild_id, user_id, year, reactions_given)
                VALUES (?, ?, ?, 1)
                ON CONFLICT(guild_id, user_id, year) DO UPDATE SET
                    reactions_given = reactions_given + 1
                """,
                (g_id, str(reactor_id), year),
            )
            if author_id is not None and author_id != reactor_id:
                conn.execute(
                    """
                    INSERT INTO member_content_stats (guild_id, user_id, year, reactions_received)
                    VALUES (?, ?, ?, 1)
                    ON CONFLICT(guild_id, user_id, year) DO UPDATE SET
                        reactions_received = reactions_received + 1
                    """,
                    (g_id, str(author_id), year),
                )
            if emoji_info:
                conn.execute(
                    """
                    INSERT INTO member_emoji_stats
                        (guild_id, user_id, year, emoji_key, emoji_name, emoji_id, is_animated, use_count)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 1)
                    ON CONFLICT(guild_id, user_id, year, emoji_key) DO UPDATE SET
                        emoji_name = excluded.emoji_name,
                        use_count = use_count + 1
                    """,
                    (
                        g_id,
                        str(reactor_id),
                        year,
                        emoji_info["key"],
                        emoji_info["name"],
                        emoji_info.get("emoji_id"),
                        1 if emoji_info.get("is_animated") else 0,
                    ),
                )

    def record_member_event_counter(
        self, guild_id: int, user_id: int, column: str
    ) -> None:
        if column not in ("edits_count", "deletes_count", "commands_used"):
            return
        year = datetime.now(VN_TZ).year
        with self._lock, self._connect() as conn:
            conn.execute(
                f"""
                INSERT INTO member_content_stats (guild_id, user_id, year, {column})
                VALUES (?, ?, ?, 1)
                ON CONFLICT(guild_id, user_id, year) DO UPDATE SET
                    {column} = {column} + 1
                """,
                (str(guild_id), str(user_id), year),
            )

    def record_command_usage(
        self, guild_id: int, user_id: int, command_name: str
    ) -> None:
        year = datetime.now(VN_TZ).year
        g_id = str(guild_id)
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO guild_command_stats (guild_id, year, command_name, use_count)
                VALUES (?, ?, ?, 1)
                ON CONFLICT(guild_id, year, command_name) DO UPDATE SET
                    use_count = use_count + 1
                """,
                (g_id, year, command_name),
            )
            conn.execute(
                """
                INSERT INTO member_content_stats (guild_id, user_id, year, commands_used)
                VALUES (?, ?, ?, 1)
                ON CONFLICT(guild_id, user_id, year) DO UPDATE SET
                    commands_used = commands_used + 1
                """,
                (g_id, str(user_id), year),
            )

    def record_member_flow(self, guild_id: int, *, joined: bool) -> None:
        day = datetime.now(VN_TZ).strftime("%Y-%m-%d")
        col = "joins" if joined else "leaves"
        with self._lock, self._connect() as conn:
            conn.execute(
                f"""
                INSERT INTO guild_member_flow (guild_id, day, {col})
                VALUES (?, ?, 1)
                ON CONFLICT(guild_id, day) DO UPDATE SET
                    {col} = {col} + 1
                """,
                (str(guild_id), day),
            )

    # --- Query Helpers ---

    def get_guild_top_emojis(
        self, guild_id: int, limit: int = 12, year: int | None = None
    ) -> list[dict[str, Any]]:
        g_id = str(guild_id)
        with self._lock, self._connect() as conn:
            if year is not None:
                rows = conn.execute(
                    """
                    SELECT emoji_key, MAX(emoji_name) AS emoji_name, MAX(emoji_id) AS emoji_id,
                           MAX(is_animated) AS is_animated, SUM(use_count) AS use_count
                    FROM member_emoji_stats
                    WHERE guild_id = ? AND year = ?
                    GROUP BY emoji_key
                    ORDER BY use_count DESC
                    LIMIT ?
                    """,
                    (g_id, int(year), limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT emoji_key, MAX(emoji_name) AS emoji_name, MAX(emoji_id) AS emoji_id,
                           MAX(is_animated) AS is_animated, SUM(use_count) AS use_count
                    FROM member_emoji_stats
                    WHERE guild_id = ?
                    GROUP BY emoji_key
                    ORDER BY use_count DESC
                    LIMIT ?
                    """,
                    (g_id, limit),
                ).fetchall()
        return [_format_emoji_row(dict(r)) for r in rows]

    def get_guild_top_domains(
        self, guild_id: int, limit: int = 10, year: int | None = None
    ) -> list[dict[str, Any]]:
        g_id = str(guild_id)
        with self._lock, self._connect() as conn:
            if year is not None:
                rows = conn.execute(
                    """
                    SELECT domain, SUM(share_count) AS count
                    FROM guild_domain_stats
                    WHERE guild_id = ? AND year = ?
                    GROUP BY domain
                    ORDER BY count DESC
                    LIMIT ?
                    """,
                    (g_id, int(year), limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT domain, SUM(share_count) AS count
                    FROM guild_domain_stats
                    WHERE guild_id = ?
                    GROUP BY domain
                    ORDER BY count DESC
                    LIMIT ?
                    """,
                    (g_id, limit),
                ).fetchall()
        return [{"domain": r["domain"], "count": int(r["count"])} for r in rows]

    def get_guild_top_commands(
        self, guild_id: int, limit: int = 10, year: int | None = None
    ) -> list[dict[str, Any]]:
        g_id = str(guild_id)
        with self._lock, self._connect() as conn:
            if year is not None:
                rows = conn.execute(
                    """
                    SELECT command_name, SUM(use_count) AS count
                    FROM guild_command_stats
                    WHERE guild_id = ? AND year = ?
                    GROUP BY command_name
                    ORDER BY count DESC
                    LIMIT ?
                    """,
                    (g_id, int(year), limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT command_name, SUM(use_count) AS count
                    FROM guild_command_stats
                    WHERE guild_id = ?
                    GROUP BY command_name
                    ORDER BY count DESC
                    LIMIT ?
                    """,
                    (g_id, limit),
                ).fetchall()
        return [{"command": r["command_name"], "count": int(r["count"])} for r in rows]

    def get_guild_top_voice_channels(
        self, guild_id: int, limit: int = 8, year: int | None = None
    ) -> list[dict[str, Any]]:
        g_id = str(guild_id)
        with self._lock, self._connect() as conn:
            if year is not None:
                rows = conn.execute(
                    """
                    SELECT channel_id, MAX(channel_name) AS channel_name, SUM(voice_seconds) AS voice_seconds
                    FROM voice_channel_stats
                    WHERE guild_id = ? AND year = ?
                    GROUP BY channel_id
                    ORDER BY voice_seconds DESC
                    LIMIT ?
                    """,
                    (g_id, int(year), limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT channel_id, MAX(channel_name) AS channel_name, SUM(voice_seconds) AS voice_seconds
                    FROM voice_channel_stats
                    WHERE guild_id = ?
                    GROUP BY channel_id
                    ORDER BY voice_seconds DESC
                    LIMIT ?
                    """,
                    (g_id, limit),
                ).fetchall()
        return [
            {
                "channel_id": r["channel_id"],
                "channel_name": r["channel_name"],
                "voice_seconds": int(r["voice_seconds"]),
            }
            for r in rows
        ]

    def get_guild_top_pairs(
        self, guild_id: int, limit: int = 10, year: int | None = None
    ) -> list[dict[str, Any]]:
        """Top undirected member pairs by combined replies + mentions."""
        g_id = str(guild_id)
        with self._lock, self._connect() as conn:
            if year is not None:
                rows = conn.execute(
                    "SELECT actor_id, target_id, reply_count, mention_count FROM member_interactions WHERE guild_id = ? AND year = ?",
                    (g_id, int(year)),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT actor_id, target_id, SUM(reply_count) AS reply_count, SUM(mention_count) AS mention_count
                    FROM member_interactions WHERE guild_id = ?
                    GROUP BY actor_id, target_id
                    """,
                    (g_id,),
                ).fetchall()

        pairs: dict[tuple[str, str], dict[str, int]] = {}
        for r in rows:
            a, b = r["actor_id"], r["target_id"]
            if a == b:
                continue
            key = (a, b) if a < b else (b, a)
            entry = pairs.setdefault(key, {"replies": 0, "mentions": 0, "total": 0})
            rc = int(r["reply_count"])
            mc = int(r["mention_count"])
            entry["replies"] += rc
            entry["mentions"] += mc
            entry["total"] += rc + mc

        ranked = sorted(pairs.items(), key=lambda x: x[1]["total"], reverse=True)[
            :limit
        ]
        return [
            {
                "user_a": a,
                "user_b": b,
                "replies": info["replies"],
                "mentions": info["mentions"],
                "total": info["total"],
            }
            for (a, b), info in ranked
        ]

    def get_guild_monthly_series(
        self, guild_id: int, limit_months: int = 24
    ) -> list[dict[str, Any]]:
        g_id = str(guild_id)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    SUBSTR(day, 1, 7) AS month,
                    COALESCE(SUM(message_count), 0) AS messages,
                    COUNT(DISTINCT CASE WHEN message_count > 0 OR voice_seconds > 0 THEN user_id END) AS active_members,
                    COALESCE(SUM(voice_seconds), 0) AS voice_seconds
                FROM member_daily
                WHERE guild_id = ? AND message_count > 0
                GROUP BY month
                ORDER BY month DESC
                LIMIT ?
                """,
                (g_id, limit_months),
            ).fetchall()

        rows_asc = list(reversed(rows))
        return [
            {
                "day": r["month"],
                "label": r["month"][2:],  # YY-MM
                "messages": int(r["messages"]),
                "active_members": int(r["active_members"]),
                "voice_minutes": round(int(r["voice_seconds"]) / 60, 1),
            }
            for r in rows_asc
        ]

    def get_guild_member_flow_summary(
        self, guild_id: int, days: int = 30
    ) -> dict[str, int]:
        g_id = str(guild_id)
        cutoff = (datetime.now(VN_TZ).date() - timedelta(days=days - 1)).isoformat()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(joins), 0) AS joins, COALESCE(SUM(leaves), 0) AS leaves "
                "FROM guild_member_flow WHERE guild_id = ? AND day >= ?",
                (g_id, cutoff),
            ).fetchone()
        return {
            "joins_30d": int(row["joins"]) if row else 0,
            "leaves_30d": int(row["leaves"]) if row else 0,
        }

    def get_guild_daily_analytics(self, guild_id: int) -> dict[str, Any]:
        g_id = str(guild_id)
        with self._lock, self._connect() as conn:
            all_days = conn.execute(
                """
                SELECT
                    day,
                    COALESCE(SUM(message_count), 0) AS messages,
                    COUNT(DISTINCT CASE WHEN message_count > 0 OR voice_seconds > 0 THEN user_id END) AS active_members
                FROM member_daily
                WHERE guild_id = ? AND message_count > 0
                GROUP BY day
                ORDER BY day ASC
                """,
                (g_id,),
            ).fetchall()

        weekdays = [0] * 7
        peak_day = None
        total_msgs = 0
        for r in all_days:
            msgs = int(r["messages"])
            total_msgs += msgs
            if peak_day is None or msgs > peak_day["messages"]:
                peak_day = {
                    "day": r["day"],
                    "messages": msgs,
                    "active_members": int(r["active_members"]),
                }
            try:
                wd = date.fromisoformat(r["day"]).weekday()
                weekdays[wd] += msgs
            except ValueError:
                pass

        active_days_total = len(all_days)
        avg_daily = (
            round(total_msgs / active_days_total, 1) if active_days_total > 0 else 0.0
        )

        return {
            "peak_day": peak_day,
            "avg_daily_messages": avg_daily,
            "active_days_total": active_days_total,
            "weekdays": [
                {"day_index": i, "label": WEEKDAY_LABELS[i], "messages": weekdays[i]}
                for i in range(7)
            ],
        }

    def get_member_stat(self, guild_id: int, user_id: int) -> dict:
        g_id = str(guild_id)
        u_id = str(user_id)
        today_dt = datetime.now(VN_TZ).date()
        today_str = today_dt.isoformat()
        yesterday_str = (today_dt - timedelta(days=1)).isoformat()
        cutoff_7d = (today_dt - timedelta(days=6)).isoformat()
        last_14_keys = [
            (today_dt - timedelta(days=i)).isoformat() for i in range(13, -1, -1)
        ]

        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT message_count, voice_seconds, first_message_date, last_message_date, last_active_ts "
                "FROM member_stats WHERE guild_id = ? AND user_id = ?",
                (g_id, u_id),
            ).fetchone()

            daily_rows = conn.execute(
                "SELECT day, message_count, voice_seconds FROM member_daily "
                "WHERE guild_id = ? AND user_id = ? ORDER BY day ASC",
                (g_id, u_id),
            ).fetchall()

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
                    COALESCE(SUM(voice_msgs), 0) AS voice_msgs,
                    COALESCE(SUM(word_count), 0) AS word_count,
                    COALESCE(SUM(char_count), 0) AS char_count,
                    COALESCE(MAX(max_msg_chars), 0) AS max_msg_chars,
                    COALESCE(SUM(reactions_received), 0) AS reactions_received,
                    COALESCE(SUM(reactions_given), 0) AS reactions_given,
                    COALESCE(MAX(max_msg_reactions), 0) AS max_msg_reactions,
                    COALESCE(SUM(edits_count), 0) AS edits_count,
                    COALESCE(SUM(deletes_count), 0) AS deletes_count,
                    COALESCE(SUM(commands_used), 0) AS commands_used,
                    COALESCE(SUM(voice_sessions), 0) AS voice_sessions,
                    COALESCE(SUM(voice_stream_seconds), 0) AS voice_stream_seconds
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

            emoji_rows = conn.execute(
                """
                SELECT emoji_key, MAX(emoji_name) AS emoji_name, MAX(emoji_id) AS emoji_id,
                       MAX(is_animated) AS is_animated, SUM(use_count) AS use_count
                FROM member_emoji_stats
                WHERE guild_id = ? AND user_id = ?
                GROUP BY emoji_key
                ORDER BY use_count DESC
                LIMIT 6
                """,
                (g_id, u_id),
            ).fetchall()

            emoji_sum_row = conn.execute(
                "SELECT COALESCE(SUM(use_count), 0) AS total FROM member_emoji_stats WHERE guild_id = ? AND user_id = ?",
                (g_id, u_id),
            ).fetchone()

            inter_rows = conn.execute(
                """
                SELECT actor_id, target_id, SUM(reply_count + mention_count) AS cnt
                FROM member_interactions
                WHERE guild_id = ? AND (actor_id = ? OR target_id = ?)
                GROUP BY actor_id, target_id
                """,
                (g_id, u_id, u_id),
            ).fetchall()

            mentioned_row = conn.execute(
                "SELECT COALESCE(SUM(mention_count), 0) AS cnt FROM member_interactions WHERE guild_id = ? AND target_id = ?",
                (g_id, u_id),
            ).fetchone()

        active_days_list: list[str] = []
        msgs_7d = 0
        best_day = None
        day_msg_map: dict[str, int] = {}
        for dr in daily_rows:
            d = dr["day"]
            mc = int(dr["message_count"])
            vs = int(dr["voice_seconds"])
            if mc > 0 or vs > 0:
                active_days_list.append(d)
            if mc > 0:
                day_msg_map[d] = mc
                if d >= cutoff_7d:
                    msgs_7d += mc
                if best_day is None or mc > best_day["messages"]:
                    best_day = {"day": d, "messages": mc}

        longest_streak, current_streak = compute_streaks(
            active_days_list, today_str, yesterday_str
        )
        daily_14d = [
            {"day": d, "label": d[5:], "messages": day_msg_map.get(d, 0)}
            for d in last_14_keys
        ]

        hourly = [0] * 24
        for hr in hour_rows:
            h = int(hr["hour"])
            if 0 <= h < 24:
                hourly[h] = int(hr["cnt"])
        chronotype, peak_hour = classify_chronotype(hourly)
        content = {
            k: int(content_row[k]) if content_row else 0 for k in ALL_CONTENT_COLUMNS
        }
        top_emojis = [_format_emoji_row(dict(r)) for r in emoji_rows]

        # Top interaction partner (bestie)
        partner_scores: dict[str, int] = {}
        for ir in inter_rows:
            other = ir["target_id"] if ir["actor_id"] == u_id else ir["actor_id"]
            if other != u_id:
                partner_scores[other] = partner_scores.get(other, 0) + int(ir["cnt"])
        top_partner = None
        if partner_scores:
            best_uid, best_score = max(partner_scores.items(), key=lambda x: x[1])
            top_partner = {"user_id": best_uid, "count": best_score}

        msg_count = int(row["message_count"]) if row else 0
        avg_words = (
            round(content["word_count"] / msg_count, 1) if msg_count > 0 else 0.0
        )

        return {
            "message_count": msg_count,
            "voice_seconds": int(row["voice_seconds"]) if row else 0,
            "messages_7d": msgs_7d,
            "active_days": len(active_days_list),
            "longest_streak": longest_streak,
            "current_streak": current_streak,
            "best_day": best_day,
            "daily_14d": daily_14d,
            "first_message_date": row["first_message_date"] if row else None,
            "last_message_date": row["last_message_date"] if row else None,
            "last_active_ts": row["last_active_ts"] if row else None,
            "hourly": hourly,
            "peak_hour": peak_hour,
            "chronotype": chronotype,
            "night_messages": sum(hourly[0:5]),
            "content": content,
            "avg_words_per_msg": avg_words,
            "mentioned_count": int(mentioned_row["cnt"]) if mentioned_row else 0,
            "top_partner": top_partner,
            "favorite_channel": fav_ch["channel_name"] if fav_ch else None,
            "top_emojis": top_emojis,
            "total_emojis_used": int(emoji_sum_row["total"]) if emoji_sum_row else 0,
        }

    def get_all_member_stats(self, guild_id: int) -> dict[str, dict]:
        g_id = str(guild_id)
        today_dt = datetime.now(VN_TZ).date()
        today_str = today_dt.isoformat()
        yesterday_str = (today_dt - timedelta(days=1)).isoformat()
        cutoff_7d = (today_dt - timedelta(days=6)).isoformat()
        last_14_keys = [
            (today_dt - timedelta(days=i)).isoformat() for i in range(13, -1, -1)
        ]
        cutoff_14d = last_14_keys[0]

        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT user_id, message_count, voice_seconds, first_message_date, last_message_date, last_active_ts "
                "FROM member_stats WHERE guild_id = ?",
                (g_id,),
            ).fetchall()

            daily_rows = conn.execute(
                "SELECT user_id, day, message_count, voice_seconds FROM member_daily "
                "WHERE guild_id = ? ORDER BY user_id, day ASC",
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
                    COALESCE(SUM(voice_msgs), 0) AS voice_msgs,
                    COALESCE(SUM(word_count), 0) AS word_count,
                    COALESCE(SUM(char_count), 0) AS char_count,
                    COALESCE(MAX(max_msg_chars), 0) AS max_msg_chars,
                    COALESCE(SUM(reactions_received), 0) AS reactions_received,
                    COALESCE(SUM(reactions_given), 0) AS reactions_given,
                    COALESCE(MAX(max_msg_reactions), 0) AS max_msg_reactions,
                    COALESCE(SUM(edits_count), 0) AS edits_count,
                    COALESCE(SUM(deletes_count), 0) AS deletes_count,
                    COALESCE(SUM(commands_used), 0) AS commands_used,
                    COALESCE(SUM(voice_sessions), 0) AS voice_sessions,
                    COALESCE(SUM(voice_stream_seconds), 0) AS voice_stream_seconds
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

            emoji_rows = conn.execute(
                """
                SELECT user_id, emoji_key, MAX(emoji_name) AS emoji_name, MAX(emoji_id) AS emoji_id,
                       MAX(is_animated) AS is_animated, SUM(use_count) AS use_count
                FROM member_emoji_stats
                WHERE guild_id = ?
                GROUP BY user_id, emoji_key
                ORDER BY user_id, use_count DESC
                """,
                (g_id,),
            ).fetchall()

            inter_rows = conn.execute(
                """
                SELECT actor_id, target_id, SUM(reply_count) AS r_cnt, SUM(mention_count) AS m_cnt
                FROM member_interactions
                WHERE guild_id = ?
                GROUP BY actor_id, target_id
                """,
                (g_id,),
            ).fetchall()

        user_active_days: dict[str, list[str]] = {}
        user_recent_7d: dict[str, int] = {}
        user_best_day: dict[str, dict[str, Any]] = {}
        user_14d_map: dict[str, dict[str, int]] = {}

        for dr in daily_rows:
            uid = dr["user_id"]
            d = dr["day"]
            mc = int(dr["message_count"])
            vs = int(dr["voice_seconds"])
            if mc > 0 or vs > 0:
                user_active_days.setdefault(uid, []).append(d)
            if mc > 0:
                if d >= cutoff_7d:
                    user_recent_7d[uid] = user_recent_7d.get(uid, 0) + mc
                if d >= cutoff_14d:
                    user_14d_map.setdefault(uid, {})[d] = mc
                cur_best = user_best_day.get(uid)
                if cur_best is None or mc > cur_best["messages"]:
                    user_best_day[uid] = {"day": d, "messages": mc}

        hourly_map: dict[str, list[int]] = {}
        for r in hour_rows:
            uid = r["user_id"]
            h = int(r["hour"])
            if 0 <= h < 24:
                arr = hourly_map.setdefault(uid, [0] * 24)
                arr[h] = int(r["cnt"])

        content_map: dict[str, dict[str, int]] = {}
        for r in content_rows:
            content_map[r["user_id"]] = {k: int(r[k]) for k in ALL_CONTENT_COLUMNS}

        fav_ch_map: dict[str, str] = {}
        for r in fav_ch_rows:
            uid = r["user_id"]
            if uid not in fav_ch_map:
                fav_ch_map[uid] = r["channel_name"]

        user_emojis_map: dict[str, list[dict[str, Any]]] = {}
        user_emojis_total: dict[str, int] = {}
        for r in emoji_rows:
            uid = r["user_id"]
            cnt = int(r["use_count"])
            user_emojis_total[uid] = user_emojis_total.get(uid, 0) + cnt
            lst = user_emojis_map.setdefault(uid, [])
            if len(lst) < 6:
                lst.append(_format_emoji_row(dict(r)))

        # Build per-user partner map + times mentioned map
        partner_scores: dict[str, dict[str, int]] = {}
        mentioned_map: dict[str, int] = {}
        for ir in inter_rows:
            a, b = ir["actor_id"], ir["target_id"]
            rc, mc = int(ir["r_cnt"]), int(ir["m_cnt"])
            if a != b:
                mentioned_map[b] = mentioned_map.get(b, 0) + mc
                tot = rc + mc
                if tot > 0:
                    pa = partner_scores.setdefault(a, {})
                    pa[b] = pa.get(b, 0) + tot
                    pb = partner_scores.setdefault(b, {})
                    pb[a] = pb.get(a, 0) + tot

        empty_content = {k: 0 for k in ALL_CONTENT_COLUMNS}
        result: dict[str, dict] = {}
        for row in rows:
            uid = row["user_id"]
            msg_count = int(row["message_count"])
            hourly = hourly_map.get(uid, [0] * 24)
            chronotype, peak_hour = classify_chronotype(hourly)
            active_days_list = user_active_days.get(uid, [])
            longest_streak, current_streak = compute_streaks(
                active_days_list, today_str, yesterday_str
            )
            u_14d = user_14d_map.get(uid, {})
            daily_14d = [
                {"day": d, "label": d[5:], "messages": u_14d.get(d, 0)}
                for d in last_14_keys
            ]
            u_content = content_map.get(uid, dict(empty_content))
            avg_words = (
                round(u_content["word_count"] / msg_count, 1) if msg_count > 0 else 0.0
            )

            p_map = partner_scores.get(uid)
            top_partner = None
            if p_map:
                best_uid, best_score = max(p_map.items(), key=lambda x: x[1])
                top_partner = {"user_id": best_uid, "count": best_score}

            result[uid] = {
                "message_count": msg_count,
                "voice_seconds": int(row["voice_seconds"]),
                "messages_7d": user_recent_7d.get(uid, 0),
                "active_days": len(active_days_list),
                "longest_streak": longest_streak,
                "current_streak": current_streak,
                "best_day": user_best_day.get(uid),
                "daily_14d": daily_14d,
                "first_message_date": row["first_message_date"],
                "last_message_date": row["last_message_date"],
                "last_active_ts": row["last_active_ts"],
                "hourly": hourly,
                "peak_hour": peak_hour,
                "chronotype": chronotype,
                "night_messages": sum(hourly[0:5]),
                "content": u_content,
                "avg_words_per_msg": avg_words,
                "mentioned_count": mentioned_map.get(uid, 0),
                "top_partner": top_partner,
                "favorite_channel": fav_ch_map.get(uid),
                "top_emojis": user_emojis_map.get(uid, []),
                "total_emojis_used": user_emojis_total.get(uid, 0),
            }
        return result

    def get_guild_content_totals(
        self, guild_id: int, year: int | None = None
    ) -> dict[str, int]:
        g_id = str(guild_id)
        sql_select = """
            SELECT
                COALESCE(SUM(text_only), 0) AS text_only,
                COALESCE(SUM(images), 0) AS images,
                COALESCE(SUM(videos), 0) AS videos,
                COALESCE(SUM(files), 0) AS files,
                COALESCE(SUM(stickers), 0) AS stickers,
                COALESCE(SUM(links), 0) AS links,
                COALESCE(SUM(replies), 0) AS replies,
                COALESCE(SUM(mentions), 0) AS mentions,
                COALESCE(SUM(voice_msgs), 0) AS voice_msgs,
                COALESCE(SUM(word_count), 0) AS word_count,
                COALESCE(SUM(char_count), 0) AS char_count,
                COALESCE(MAX(max_msg_chars), 0) AS max_msg_chars,
                COALESCE(SUM(reactions_received), 0) AS reactions_received,
                COALESCE(SUM(reactions_given), 0) AS reactions_given,
                COALESCE(MAX(max_msg_reactions), 0) AS max_msg_reactions,
                COALESCE(SUM(edits_count), 0) AS edits_count,
                COALESCE(SUM(deletes_count), 0) AS deletes_count,
                COALESCE(SUM(commands_used), 0) AS commands_used,
                COALESCE(SUM(voice_sessions), 0) AS voice_sessions,
                COALESCE(SUM(voice_stream_seconds), 0) AS voice_stream_seconds
            FROM member_content_stats
        """
        with self._lock, self._connect() as conn:
            if year is not None:
                row = conn.execute(
                    sql_select + " WHERE guild_id = ? AND year = ?", (g_id, int(year))
                ).fetchone()
            else:
                row = conn.execute(
                    sql_select + " WHERE guild_id = ?", (g_id,)
                ).fetchone()
        return {k: int(row[k]) if row else 0 for k in ALL_CONTENT_COLUMNS}

    def get_guild_daily_series(self, guild_id: int, days: int = 14) -> list[dict]:
        g_id = str(guild_id)
        today = datetime.now(VN_TZ).date()
        date_keys = [
            (today - timedelta(days=i)).strftime("%Y-%m-%d")
            for i in range(days - 1, -1, -1)
        ]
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
                    "voice_minutes": round(int(row["voice_seconds"]) / 60, 1)
                    if row
                    else 0.0,
                }
            )
        return series

    def get_guild_hourly_series(
        self, guild_id: int, year: int | None = None
    ) -> list[dict]:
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
        return [
            {"hour": h, "label": f"{h:02d}h", "messages": by_hour.get(h, 0)}
            for h in range(24)
        ]

    def get_public_channel_stats(
        self, guild_id: int, limit: int = 10, year: int | None = None
    ) -> list[dict]:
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
        today_dt = datetime.now(VN_TZ).date()
        today_str = today_dt.isoformat()
        yesterday_str = (today_dt - timedelta(days=1)).isoformat()

        with self._lock, self._connect() as conn:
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

            member_daily_rows = conn.execute(
                """
                SELECT user_id, day, message_count, voice_seconds
                FROM member_daily
                WHERE guild_id = ? AND day LIKE ?
                ORDER BY user_id, day ASC
                """,
                (g_id, prefix),
            ).fetchall()

            hour_rows = conn.execute(
                "SELECT user_id, hour, message_count FROM member_hourly WHERE guild_id = ? AND year = ?",
                (g_id, int(year)),
            ).fetchall()

            content_rows = conn.execute(
                """
                SELECT user_id, text_only, images, videos, files, stickers, links, replies, mentions, voice_msgs,
                       word_count, char_count, max_msg_chars, reactions_received, reactions_given,
                       max_msg_reactions, edits_count, deletes_count, commands_used, voice_sessions, voice_stream_seconds
                FROM member_content_stats WHERE guild_id = ? AND year = ?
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

            emoji_rows = conn.execute(
                """
                SELECT user_id, emoji_key, emoji_name, emoji_id, is_animated, use_count
                FROM member_emoji_stats
                WHERE guild_id = ? AND year = ?
                ORDER BY user_id, use_count DESC
                """,
                (g_id, int(year)),
            ).fetchall()

            flow_row = conn.execute(
                "SELECT COALESCE(SUM(joins), 0) AS joins, COALESCE(SUM(leaves), 0) AS leaves "
                "FROM guild_member_flow WHERE guild_id = ? AND day LIKE ?",
                (g_id, prefix),
            ).fetchone()

        user_totals: dict[str, dict[str, Any]] = {}
        weekdays = [0] * 7
        for r in member_daily_rows:
            uid = r["user_id"]
            d = r["day"]
            mc = int(r["message_count"])
            vs = int(r["voice_seconds"])
            entry = user_totals.setdefault(
                uid,
                {"messages": 0, "voice_seconds": 0, "days": [], "best_day": None},
            )
            entry["messages"] += mc
            entry["voice_seconds"] += vs
            if mc > 0 or vs > 0:
                entry["days"].append(d)
            if mc > 0:
                if entry["best_day"] is None or mc > entry["best_day"]["messages"]:
                    entry["best_day"] = {"day": d, "messages": mc}
                try:
                    weekdays[date.fromisoformat(d).weekday()] += mc
                except ValueError:
                    pass

        user_hours: dict[str, list[int]] = {}
        for r in hour_rows:
            arr = user_hours.setdefault(r["user_id"], [0] * 24)
            h = int(r["hour"])
            if 0 <= h < 24:
                arr[h] = int(r["message_count"])

        user_content = {
            r["user_id"]: {k: int(r[k]) for k in ALL_CONTENT_COLUMNS}
            for r in content_rows
        }
        user_fav_ch: dict[str, str] = {}
        for r in fav_ch_rows:
            if r["user_id"] not in user_fav_ch:
                user_fav_ch[r["user_id"]] = r["channel_name"]

        user_emojis: dict[str, list[dict[str, Any]]] = {}
        for r in emoji_rows:
            lst = user_emojis.setdefault(r["user_id"], [])
            if len(lst) < 5:
                lst.append(_format_emoji_row(dict(r)))

        members_recap = []
        for uid, info in sorted(
            user_totals.items(), key=lambda x: x[1]["messages"], reverse=True
        ):
            hourly = user_hours.get(uid, [0] * 24)
            chrono, peak_h = classify_chronotype(hourly)
            longest_streak, _ = compute_streaks(info["days"], today_str, yesterday_str)
            u_c = user_content.get(uid, {k: 0 for k in ALL_CONTENT_COLUMNS})
            avg_words = (
                round(u_c["word_count"] / info["messages"], 1)
                if info["messages"] > 0
                else 0.0
            )
            members_recap.append(
                {
                    "user_id": uid,
                    "messages": info["messages"],
                    "voice_seconds": info["voice_seconds"],
                    "active_days": len(info["days"]),
                    "longest_streak": longest_streak,
                    "best_day": info["best_day"],
                    "peak_hour": peak_h,
                    "chronotype": chrono,
                    "night_messages": sum(hourly[0:5]),
                    "hourly": hourly,
                    "content": u_c,
                    "avg_words_per_msg": avg_words,
                    "favorite_channel": user_fav_ch.get(uid),
                    "top_emojis": user_emojis.get(uid, []),
                }
            )

        monthly_map = {r["month"]: dict(r) for r in monthly_rows}
        monthly: list[dict[str, Any]] = [
            {
                "month": f"{int(year)}-{m:02d}",
                "messages": int(
                    monthly_map.get(f"{int(year)}-{m:02d}", {}).get("messages", 0)
                ),
                "voice_seconds": int(
                    monthly_map.get(f"{int(year)}-{m:02d}", {}).get("voice_seconds", 0)
                ),
                "active_members": int(
                    monthly_map.get(f"{int(year)}-{m:02d}", {}).get("active_members", 0)
                ),
            }
            for m in range(1, 13)
        ]

        return {
            "year": int(year),
            "total_messages": sum(m["messages"] for m in monthly),
            "total_voice_seconds": sum(m["voice_seconds"] for m in monthly),
            "peak_day": dict(peak_day) if peak_day else None,
            "member_flow": {
                "joins": int(flow_row["joins"]) if flow_row else 0,
                "leaves": int(flow_row["leaves"]) if flow_row else 0,
            },
            "monthly": monthly,
            "weekdays": [
                {"day_index": i, "label": WEEKDAY_LABELS[i], "messages": weekdays[i]}
                for i in range(7)
            ],
            "hourly": self.get_guild_hourly_series(guild_id, year=year),
            "content": self.get_guild_content_totals(guild_id, year=year),
            "top_channels": self.get_public_channel_stats(
                guild_id, limit=10, year=year
            ),
            "top_voice_channels": self.get_guild_top_voice_channels(
                guild_id, limit=8, year=year
            ),
            "top_emojis": self.get_guild_top_emojis(guild_id, limit=15, year=year),
            "top_domains": self.get_guild_top_domains(guild_id, limit=10, year=year),
            "top_commands": self.get_guild_top_commands(guild_id, limit=10, year=year),
            "top_pairs": self.get_guild_top_pairs(guild_id, limit=10, year=year),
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
            "tracking_started_at": backfill["earliest_message_date"]
            or (meta_row["value"] if meta_row else None),
            "backfill": backfill,
        }


_DB_INSTANCE: ActivityDB | None = None


def get_activity_db() -> ActivityDB:
    global _DB_INSTANCE
    if _DB_INSTANCE is None:
        _DB_INSTANCE = ActivityDB()
    return _DB_INSTANCE
