"""Background listener + Discord-safe, resumable historical backfill across ALL server channels.

Designed to safely backfill large servers (~1M+ messages) without triggering rate limits,
Cloudflare bans, command lag, or memory spikes:
- Explicit 100-message pages with conservative per-page pacing (~0.75 req/s, < 1.5% of global limit).
- Walks backward (newest -> oldest) so recent 14-day stats appear within minutes while older history
  continues filling safely in the background.
- Disjoint Discord Snowflake boundary guarantees zero double-counting with live messages.
- Adaptive exponential backoff on HTTP 429 / 5xx and immediate skip on 401/403/404 (never repeats invalid requests).
- Pause / resume / rescan controls via `/sync_history` (`/backfill`).
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import random
import re
import time
from typing import Any

import disnake
from disnake.ext import commands, tasks

import config
from utils.activity_db import VN_TZ, get_activity_db
from utils.ui import Theme, format_duration, info_embed, make_embed, progress_bar, send_error, success_embed

PAGE_SIZE = 100
FLUSH_EVERY_PAGES = 5
CHANNEL_COOLDOWN_SECONDS = 2.0
MAX_CONSECUTIVE_ERRORS = 5

IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".avif")
VIDEO_EXTS = (".mp4", ".mov", ".webm", ".mkv", ".avi", ".m4v")

MAX_EMOJIS_PER_MESSAGE = 25
CUSTOM_EMOJI_RE = re.compile(r"<(a?):([a-zA-Z0-9_]{1,64}):(\d{15,22})>")
UNICODE_EMOJI_RE = re.compile(
    r"(?:[\U0001F1E6-\U0001F1FF]{2}"
    r"|[\U0001F300-\U0001FAFF\U00002600-\U000027BF][\U0001F3FB-\U0001F3FF]?\uFE0F?)"
)


def extract_message_emojis(content: str | None) -> list[dict[str, Any]]:
    """Extract custom Discord emojis and standard Unicode emojis from message text (no text stored)."""
    if not content:
        return []

    counts: dict[str, dict[str, Any]] = {}
    total_added = 0

    for animated_flag, name, emoji_id in CUSTOM_EMOJI_RE.findall(content):
        if total_added >= MAX_EMOJIS_PER_MESSAGE:
            break
        key = f"custom:{emoji_id}"
        entry = counts.get(key)
        if entry is None:
            counts[key] = {
                "key": key,
                "name": name,
                "emoji_id": emoji_id,
                "is_animated": bool(animated_flag),
                "count": 1,
            }
        else:
            entry["count"] += 1
        total_added += 1

    if total_added < MAX_EMOJIS_PER_MESSAGE:
        stripped = CUSTOM_EMOJI_RE.sub(" ", content)
        for match in UNICODE_EMOJI_RE.findall(stripped):
            if total_added >= MAX_EMOJIS_PER_MESSAGE:
                break
            normalized = match.replace("\uFE0F", "")
            key = f"unicode:{normalized}"
            entry = counts.get(key)
            if entry is None:
                counts[key] = {
                    "key": key,
                    "name": match,
                    "emoji_id": None,
                    "is_animated": False,
                    "count": 1,
                }
            else:
                entry["count"] += 1
            total_added += 1

    return list(counts.values())


def classify_message_content(message: disnake.Message) -> dict[str, int]:
    """Classify a Discord message into aggregate content-type counters without storing any content."""
    images = 0
    videos = 0
    files = 0
    is_voice = bool(getattr(getattr(message, "flags", None), "voice", False))
    voice_msgs = 1 if is_voice else 0

    for att in getattr(message, "attachments", []) or []:
        if is_voice:
            # Voice message audio blob is counted under voice_msgs, not generic files.
            continue
        ctype = (getattr(att, "content_type", None) or "").lower()
        fname = (getattr(att, "filename", None) or "").lower()
        if ctype.startswith("image/") or fname.endswith(IMAGE_EXTS):
            images += 1
        elif ctype.startswith("video/") or fname.endswith(VIDEO_EXTS):
            videos += 1
        else:
            files += 1

    stickers = len(getattr(message, "stickers", []) or [])
    content = getattr(message, "content", None) or ""
    has_link = ("http://" in content) or ("https://" in content)
    links = 1 if has_link else 0
    replies = 1 if getattr(message, "reference", None) is not None else 0
    mentions = len(getattr(message, "mentions", []) or [])

    has_non_text = bool(images or videos or files or stickers or voice_msgs or links)
    text_only = 1 if (content.strip() and not has_non_text) else 0

    return {
        "text_only": text_only,
        "images": images,
        "videos": videos,
        "files": files,
        "stickers": stickers,
        "links": links,
        "replies": replies,
        "mentions": mentions,
        "voice_msgs": voice_msgs,
    }


class ActivityTracker(commands.Cog):
    """Tracks live activity and safely backfills full historical message stats across all channels."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.db = get_activity_db()
        # (guild_id, user_id) -> session_start_timestamp
        self.voice_sessions: dict[tuple[int, int], float] = {}
        self.live_boundaries: dict[int, int] = {}
        self.backfill_tasks: dict[int, asyncio.Task] = {}
        self.backfill_running: dict[int, bool] = {}
        self.backfill_paused: dict[int, bool] = {}
        self.backfill_current_channel: dict[int, str | None] = {}
        self.backfill_current_channel_id: dict[int, str | None] = {}
        self.backfill_current_channel_scanned: dict[int, int] = {}
        self.backfill_current_cursor_date: dict[int, str | None] = {}
        self.backfill_started_at: dict[int, float] = {}
        self.backfill_session_scanned: dict[int, int] = {}
        self.backfill_last_note: dict[int, str] = {}
        self.flush_voice_sessions.start()

    def cog_unload(self):
        self.flush_voice_sessions.cancel()
        for task in self.backfill_tasks.values():
            if not task.done():
                task.cancel()
        self._flush_all_sync()

    def _page_delay(self) -> float:
        base = float(getattr(config, "BACKFILL_PAGE_DELAY", 1.25))
        return max(0.5, base) + random.uniform(0.0, 0.25)

    def _flush_all_sync(self) -> None:
        now = time.time()
        for (guild_id, user_id), started in list(self.voice_sessions.items()):
            elapsed = int(now - started)
            if elapsed > 0:
                self.db.record_voice_seconds(guild_id, user_id, elapsed)
            self.voice_sessions[(guild_id, user_id)] = now

    def _ensure_boundary(self, guild_id: int) -> int:
        boundary = self.live_boundaries.get(guild_id)
        if boundary is None:
            now_snowflake = disnake.utils.time_snowflake(datetime.now(timezone.utc))
            boundary = self.db.get_or_set_live_boundary(guild_id, now_snowflake)
            self.live_boundaries[guild_id] = boundary
        return boundary

    def _start_backfill_for_guild(self, guild: disnake.Guild) -> bool:
        existing = self.backfill_tasks.get(guild.id)
        if existing is not None and not existing.done():
            return False
        self.backfill_paused[guild.id] = False
        self.backfill_tasks[guild.id] = asyncio.create_task(self._backfill_guild_history(guild))
        return True

    def _can_read_history(self, guild: disnake.Guild, channel) -> bool:
        me = guild.me
        if me is None:
            return True
        try:
            perms = channel.permissions_for(me)
            return bool(perms.view_channel and perms.read_message_history)
        except Exception:
            return False

    async def _collect_scannable_channels(self, guild: disnake.Guild) -> list[Any]:
        targets: list[Any] = []
        seen: set[int] = set()

        def _add(ch) -> None:
            if ch.id not in seen:
                seen.add(ch.id)
                targets.append(ch)

        # 1) All Text Channels (public & private) + active & archived threads
        for ch in guild.text_channels:
            if not self._can_read_history(guild, ch):
                continue
            _add(ch)

            for th in getattr(ch, "threads", []):
                if self._can_read_history(guild, th):
                    _add(th)

            for is_private in (False, True):
                try:
                    async for th in ch.archived_threads(limit=None, private=is_private):
                        if self._can_read_history(guild, th):
                            _add(th)
                    await asyncio.sleep(0.4)
                except (disnake.Forbidden, disnake.HTTPException):
                    pass

        # 2) Forum Channels (active & archived threads)
        for forum in getattr(guild, "forum_channels", []):
            if not self._can_read_history(guild, forum):
                continue
            for th in getattr(forum, "threads", []):
                if self._can_read_history(guild, th):
                    _add(th)
            try:
                async for th in forum.archived_threads(limit=None):
                    if self._can_read_history(guild, th):
                        _add(th)
                await asyncio.sleep(0.4)
            except (disnake.Forbidden, disnake.HTTPException):
                pass

        # 3) Voice & Stage Channels (text-in-voice messages)
        for vc in list(guild.voice_channels) + list(getattr(guild, "stage_channels", [])):
            if hasattr(vc, "history") and self._can_read_history(guild, vc):
                _add(vc)

        return targets

    async def _backfill_single_channel(
        self,
        guild: disnake.Guild,
        channel: Any,
        boundary_snowflake: int,
    ) -> int:
        state = await asyncio.to_thread(
            self.db.ensure_channel_backfill_row,
            guild.id,
            channel.id,
            channel.name,
            boundary_snowflake,
        )
        if state["completed"]:
            return 0

        cutoff_id = int(state["cutoff_message_id"]) or boundary_snowflake
        cursor_before_id = int(state["cursor_before_id"]) or (cutoff_id + 1)
        prior_channel_scanned = int(state["messages_scanned"])
        self.backfill_current_channel_id[guild.id] = str(channel.id)
        self.backfill_current_channel_scanned[guild.id] = prior_channel_scanned
        self.backfill_current_cursor_date[guild.id] = self.db.snowflake_to_vn_date(cursor_before_id)

        parent_obj = channel.parent if isinstance(channel, disnake.Thread) else channel
        record_channel_id = parent_obj.id if parent_obj else channel.id
        record_channel_name = getattr(parent_obj, "name", None) or channel.name

        member_counts: dict[str, dict[str, Any]] = {}
        daily_counts: dict[tuple[str, str], int] = {}
        hourly_counts: dict[int, int] = {}
        member_hourly_counts: dict[tuple[str, int, int], int] = {}
        member_content_counts: dict[tuple[str, int], dict[str, int]] = {}
        member_channel_counts: dict[tuple[str, int], int] = {}
        member_emoji_counts: dict[tuple[str, int, str], dict[str, Any]] = {}
        channel_msg_delta = 0
        batch_scanned = 0
        pages_since_flush = 0
        total_scanned_channel = 0
        consecutive_errors = 0

        async def _flush(mark_completed: bool = False):
            nonlocal member_counts, daily_counts, hourly_counts, member_hourly_counts, member_content_counts, member_channel_counts, member_emoji_counts, channel_msg_delta, batch_scanned, pages_since_flush
            if batch_scanned == 0 and not mark_completed:
                return
            await asyncio.to_thread(
                self.db.commit_backfill_batch,
                guild.id,
                channel.id,
                channel.name,
                record_channel_id=record_channel_id,
                record_channel_name=record_channel_name,
                member_counts=member_counts,
                daily_counts=daily_counts,
                hourly_counts=hourly_counts,
                member_hourly_counts=member_hourly_counts,
                member_content_counts=member_content_counts,
                member_channel_counts=member_channel_counts,
                member_emoji_counts=member_emoji_counts,
                channel_msg_delta=channel_msg_delta,
                cursor_before_id=cursor_before_id,
                scanned_delta=batch_scanned,
                completed=mark_completed,
            )
            member_counts = {}
            daily_counts = {}
            hourly_counts = {}
            member_hourly_counts = {}
            member_content_counts = {}
            member_channel_counts = {}
            member_emoji_counts = {}
            channel_msg_delta = 0
            batch_scanned = 0
            pages_since_flush = 0

        try:
            while True:
                if self.backfill_paused.get(guild.id):
                    await _flush(mark_completed=False)
                    return total_scanned_channel

                try:
                    page = await channel.history(
                        limit=PAGE_SIZE,
                        before=disnake.Object(id=cursor_before_id),
                        oldest_first=False,
                    ).flatten()
                    consecutive_errors = 0
                except (disnake.Forbidden, disnake.NotFound):
                    # Never retry 403/404 to stay well clear of Discord's invalid-request limit.
                    await _flush(mark_completed=True)
                    return total_scanned_channel
                except disnake.HTTPException as exc:
                    if exc.status in (401, 403, 404):
                        await _flush(mark_completed=True)
                        return total_scanned_channel

                    consecutive_errors += 1
                    await _flush(mark_completed=False)
                    if consecutive_errors >= MAX_CONSECUTIVE_ERRORS:
                        print(
                            f"[ActivityBackfill] Tạm dừng quét kênh #{channel.name} sau {consecutive_errors} "
                            f"lỗi HTTP liên tiếp (HTTP {exc.status})."
                        )
                        return total_scanned_channel

                    retry_after = getattr(exc, "retry_after", None)
                    backoff = (float(retry_after) + 5.0) if retry_after else min(60.0, 10.0 * (2 ** (consecutive_errors - 1)))
                    self.backfill_last_note[guild.id] = f"HTTP {exc.status} tại #{channel.name}, đang chờ {backoff:.0f}s"
                    print(f"[ActivityBackfill] HTTP {exc.status} tại #{channel.name}, chờ {backoff:.1f}s rồi thử lại...")
                    await asyncio.sleep(backoff)
                    continue

                if not page:
                    await _flush(mark_completed=True)
                    break

                oldest_in_page = cursor_before_id
                for message in page:
                    if message.id < oldest_in_page:
                        oldest_in_page = message.id
                    batch_scanned += 1
                    total_scanned_channel += 1

                    if not message.author.bot:
                        uid = str(message.author.id)
                        dt_vn = message.created_at.astimezone(VN_TZ)
                        day = dt_vn.strftime("%Y-%m-%d")
                        year = dt_vn.year
                        hour = dt_vn.hour
                        ts = int(dt_vn.timestamp())

                        m_entry = member_counts.get(uid)
                        if m_entry is None:
                            member_counts[uid] = {
                                "count": 1,
                                "first_day": day,
                                "last_day": day,
                                "last_ts": ts,
                            }
                        else:
                            m_entry["count"] += 1
                            if day < m_entry["first_day"]:
                                m_entry["first_day"] = day
                            if day > m_entry["last_day"]:
                                m_entry["last_day"] = day
                            if ts > m_entry["last_ts"]:
                                m_entry["last_ts"] = ts

                        daily_counts[(uid, day)] = daily_counts.get((uid, day), 0) + 1
                        hourly_counts[hour] = hourly_counts.get(hour, 0) + 1
                        member_hourly_counts[(uid, year, hour)] = member_hourly_counts.get((uid, year, hour), 0) + 1
                        member_channel_counts[(uid, year)] = member_channel_counts.get((uid, year), 0) + 1

                        cf = classify_message_content(message)
                        mc_entry = member_content_counts.get((uid, year))
                        if mc_entry is None:
                            member_content_counts[(uid, year)] = cf
                        else:
                            for k, v in cf.items():
                                if v:
                                    mc_entry[k] = mc_entry.get(k, 0) + v

                        for em in extract_message_emojis(getattr(message, "content", None)):
                            e_tuple = (uid, year, em["key"])
                            existing_em = member_emoji_counts.get(e_tuple)
                            if existing_em is None:
                                member_emoji_counts[e_tuple] = {
                                    "name": em["name"],
                                    "emoji_id": em["emoji_id"],
                                    "is_animated": em["is_animated"],
                                    "count": em["count"],
                                }
                            else:
                                existing_em["count"] += em["count"]

                        channel_msg_delta += 1

                # Advance backward cursor safely
                if oldest_in_page >= cursor_before_id:
                    await _flush(mark_completed=True)
                    break
                cursor_before_id = oldest_in_page
                pages_since_flush += 1

                # Update live in-memory telemetry every page (100 msgs)
                self.backfill_session_scanned[guild.id] = self.backfill_session_scanned.get(guild.id, 0) + len(page)
                self.backfill_current_channel_scanned[guild.id] = prior_channel_scanned + total_scanned_channel
                cursor_date = self.db.snowflake_to_vn_date(cursor_before_id)
                self.backfill_current_cursor_date[guild.id] = cursor_date
                self.backfill_last_note[guild.id] = (
                    f"Đang quét #{channel.name} (đến mốc {cursor_date or '...'})"
                )

                reached_start = len(page) < PAGE_SIZE
                if reached_start:
                    await _flush(mark_completed=True)
                    break

                if pages_since_flush >= FLUSH_EVERY_PAGES:
                    await _flush(mark_completed=False)
                    elapsed = max(1.0, time.time() - self.backfill_started_at.get(guild.id, time.time()))
                    rate = self.backfill_session_scanned.get(guild.id, 0) / elapsed
                    print(
                        f"[ActivityBackfill] #{channel.name}: "
                        f"{self.backfill_current_channel_scanned[guild.id]:,} tin (mốc {cursor_date or '?'}) | "
                        f"Phiên này: {self.backfill_session_scanned[guild.id]:,} tin (~{rate:.1f} tin/s)"
                    )

                # Safe pacing between every single 100-message HTTP page
                await asyncio.sleep(self._page_delay())

        except asyncio.CancelledError:
            await _flush(mark_completed=False)
            raise
        except Exception as exc:
            await _flush(mark_completed=False)
            print(f"[ActivityBackfill] Lỗi khi quét kênh #{channel.name} ({channel.id}): {exc}")

        return total_scanned_channel

    async def _backfill_guild_history(self, guild: disnake.Guild) -> None:
        self.backfill_running[guild.id] = True
        self.backfill_started_at[guild.id] = time.time()
        self.backfill_session_scanned[guild.id] = 0
        self.backfill_current_channel[guild.id] = None
        self.backfill_current_channel_id[guild.id] = None
        self.backfill_current_channel_scanned[guild.id] = 0
        self.backfill_current_cursor_date[guild.id] = None
        self.backfill_last_note[guild.id] = "Đang thu thập danh sách kênh và thread..."
        try:
            boundary = await asyncio.to_thread(self._ensure_boundary, guild.id)
            channels = await self._collect_scannable_channels(guild)
            # Pre-register all channels/threads upfront so progress shows X / <real total> right away.
            await asyncio.to_thread(
                self.db.ensure_channels_backfill_rows,
                guild.id,
                [(ch.id, ch.name) for ch in channels],
                boundary,
            )
            print(f"[ActivityBackfill] Bắt đầu đồng bộ lịch sử cho {guild.name}: tổng {len(channels)} kênh/thread.")

            total_new = 0
            for idx, ch in enumerate(channels, start=1):
                if self.backfill_paused.get(guild.id):
                    break
                self.backfill_current_channel[guild.id] = ch.name
                scanned = await self._backfill_single_channel(guild, ch, boundary)
                total_new += scanned
                if scanned > 0:
                    print(
                        f"[ActivityBackfill] [{idx}/{len(channels)}] Xong #{ch.name}: "
                        f"+{scanned:,} tin nhắn (tổng phiên: {total_new:,})."
                    )
                    await asyncio.sleep(CHANNEL_COOLDOWN_SECONDS)
            if total_new > 0:
                status_note = "đã tạm dừng" if self.backfill_paused.get(guild.id) else "hoàn tất"
                self.backfill_last_note[guild.id] = (
                    "Đã tạm dừng theo yêu cầu" if self.backfill_paused.get(guild.id) else "Đã hoàn tất đồng bộ lịch sử"
                )
                print(
                    f"[ActivityBackfill] Đợt đồng bộ lịch sử cho {guild.name} {status_note}: "
                    f"+{total_new:,} tin nhắn trên {len(channels)} kênh/thread."
                )
            else:
                self.backfill_last_note[guild.id] = "Đã hoàn tất đồng bộ lịch sử"
        except asyncio.CancelledError:
            self.backfill_last_note[guild.id] = "Đã dừng tiến trình quét"
            return
        except Exception as exc:
            self.backfill_last_note[guild.id] = f"Lỗi: {exc}"
            print(f"[ActivityBackfill] Lỗi tổng khi đồng bộ guild {guild.id}: {exc}")
        finally:
            self.backfill_running[guild.id] = False
            self.backfill_current_channel[guild.id] = None
            self.backfill_current_channel_id[guild.id] = None

    def get_live_backfill_telemetry(self, guild_id: int) -> dict[str, Any]:
        running = bool(self.backfill_running.get(guild_id, False))
        paused = bool(self.backfill_paused.get(guild_id, False))
        started_at = self.backfill_started_at.get(guild_id)
        elapsed = max(0, int(time.time() - started_at)) if (running and started_at) else 0
        session_scanned = int(self.backfill_session_scanned.get(guild_id, 0))
        rate = round(session_scanned / max(1, elapsed), 1) if (running and elapsed > 0) else 0.0
        return {
            "running": running,
            "paused": paused,
            "current_channel": self.backfill_current_channel.get(guild_id),
            "current_channel_id": self.backfill_current_channel_id.get(guild_id),
            "current_channel_scanned": int(self.backfill_current_channel_scanned.get(guild_id, 0)),
            "current_cursor_date": self.backfill_current_cursor_date.get(guild_id),
            "elapsed_seconds": elapsed,
            "session_scanned": session_scanned,
            "msgs_per_sec": rate,
            "note": self.backfill_last_note.get(guild_id, ""),
        }

    @commands.Cog.listener()
    async def on_ready(self):
        now = time.time()
        for guild in self.bot.guilds:
            await asyncio.to_thread(self._ensure_boundary, guild.id)
            afk_id = guild.afk_channel.id if guild.afk_channel else None
            for vc in list(guild.voice_channels) + list(getattr(guild, "stage_channels", [])):
                if afk_id and vc.id == afk_id:
                    continue
                for member in vc.members:
                    if not member.bot:
                        self.voice_sessions.setdefault((guild.id, member.id), now)

            if not self.backfill_paused.get(guild.id, False):
                self._start_backfill_for_guild(guild)

    @commands.Cog.listener()
    async def on_message(self, message: disnake.Message):
        if message.author.bot or message.guild is None:
            return

        boundary = self.live_boundaries.get(message.guild.id)
        if boundary is None:
            boundary = await asyncio.to_thread(self._ensure_boundary, message.guild.id)
        if message.id <= boundary:
            return

        channel_obj = message.channel.parent if isinstance(message.channel, disnake.Thread) else message.channel
        channel_id = channel_obj.id if channel_obj else message.channel.id
        channel_name = getattr(channel_obj, "name", None) or getattr(message.channel, "name", None)
        content_flags = classify_message_content(message)
        emojis = extract_message_emojis(message.content)

        await asyncio.to_thread(
            self.db.record_message,
            message.guild.id,
            message.author.id,
            channel_id=channel_id,
            channel_name=channel_name,
            content_flags=content_flags,
            emojis=emojis,
            created_at=message.created_at,
        )

    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: disnake.Member,
        before: disnake.VoiceState,
        after: disnake.VoiceState,
    ):
        if member.bot or member.guild is None:
            return

        key = (member.guild.id, member.id)
        afk_id = member.guild.afk_channel.id if member.guild.afk_channel else None

        def _eligible(channel: disnake.VoiceChannel | disnake.StageChannel | None) -> bool:
            if channel is None:
                return False
            if afk_id and channel.id == afk_id:
                return False
            return True

        was_eligible = _eligible(before.channel)
        is_eligible = _eligible(after.channel)
        now = time.time()

        if was_eligible and not is_eligible:
            started = self.voice_sessions.pop(key, None)
            if started is not None:
                elapsed = int(now - started)
                if elapsed > 0:
                    await asyncio.to_thread(self.db.record_voice_seconds, member.guild.id, member.id, elapsed)
        elif not was_eligible and is_eligible:
            self.voice_sessions[key] = now

    @tasks.loop(minutes=5)
    async def flush_voice_sessions(self):
        if not self.voice_sessions:
            return
        await asyncio.to_thread(self._flush_all_sync)

    @flush_voice_sessions.before_loop
    async def before_flush_voice_sessions(self):
        await self.bot.wait_until_ready()

    async def _run_sync_history(self, inter: disnake.ApplicationCommandInteraction, action: str):
        if not inter.guild:
            return

        if action == "pause":
            self.backfill_paused[inter.guild.id] = True
            await inter.response.send_message(
                embed=info_embed(
                    "Đã yêu cầu tạm dừng đồng bộ",
                    "Tiến trình quét lịch sử sẽ lưu checkpoint trang hiện tại và dừng lại an toàn. "
                    "Dùng `/sync_history start` để tiếp tục từ đúng điểm đã dừng.",
                    requester=inter.author,
                ),
                ephemeral=True,
            )
            return

        if action == "rescan":
            self.backfill_paused[inter.guild.id] = False
            existing = self.backfill_tasks.pop(inter.guild.id, None)
            if existing is not None and not existing.done():
                existing.cancel()
                try:
                    await existing
                except asyncio.CancelledError:
                    pass
            new_boundary = disnake.utils.time_snowflake(datetime.now(timezone.utc))
            self.live_boundaries[inter.guild.id] = new_boundary
            await asyncio.to_thread(self.db.reset_message_history_for_rescan, inter.guild.id, new_boundary)
            self._start_backfill_for_guild(inter.guild)
            await inter.response.send_message(
                embed=success_embed(
                    "Đã đặt lại và quét lại toàn bộ lịch sử",
                    "Bot đang đồng bộ chậm và an toàn từ mới đến cũ trên toàn bộ kênh (giữ nguyên thời gian Voice).",
                    requester=inter.author,
                ),
                ephemeral=True,
            )
            return

        if action == "start":
            self.backfill_paused[inter.guild.id] = False
            started = self._start_backfill_for_guild(inter.guild)
            if started:
                embed = success_embed(
                    "Đã tiếp tục đồng bộ lịch sử",
                    "Bot đang quét ngầm an toàn (~100 tin nhắn / 1.3 giây) từ mới đến cũ trên các kênh chưa hoàn tất.",
                    requester=inter.author,
                )
            else:
                embed = info_embed(
                    "Đang đồng bộ sẵn",
                    "Tiến trình quét lịch sử tin nhắn hiện đang chạy ngầm cho server này.",
                    requester=inter.author,
                )
            await inter.response.send_message(embed=embed, ephemeral=True)
            return

        summary = await asyncio.to_thread(self.db.get_backfill_summary, inter.guild.id)
        live = self.get_live_backfill_telemetry(inter.guild.id)
        delay = float(getattr(config, "BACKFILL_PAGE_DELAY", 1.25))

        if live["paused"]:
            status_text = "Đang tạm dừng (dùng `/sync_history start` để tiếp tục)"
        elif live["running"]:
            ch_note = f" — Đang quét `#{live['current_channel']}`" if live["current_channel"] else ""
            status_text = f"Đang quét an toàn (~100 tin / {delay:.2f}s){ch_note}"
        elif summary["completed_all"]:
            status_text = "Hoàn tất toàn bộ kênh đã quét"
        else:
            status_text = "Chưa hoàn tất"

        pct = summary.get("percent", 0.0)
        embed = make_embed(
            title="Tiến trình đồng bộ lịch sử tin nhắn",
            description=(
                f"`{progress_bar(pct, 16)}` **{pct:.1f}%** "
                f"(`{summary['completed_channels']} / {summary['tracked_channels']}` kênh/thread)"
            ),
            color=Theme.SUCCESS if summary["completed_all"] else Theme.INFO,
            requester=inter.author,
        )
        embed.add_field(name="Trạng thái", value=status_text, inline=False)
        embed.add_field(name="Tổng tin nhắn đã quét", value=f"**{summary['scanned_messages']:,}**", inline=True)
        embed.add_field(
            name="Mốc dữ liệu sớm nhất",
            value=summary["earliest_message_date"] or "Chưa có dữ liệu",
            inline=True,
        )
        if live["running"]:
            embed.add_field(
                name="Kênh hiện tại",
                value=(
                    f"`#{live['current_channel'] or '...'}`\n"
                    f"Đã quét: **{live['current_channel_scanned']:,}** tin\n"
                    f"Mốc ngày: `{live['current_cursor_date'] or '...'}`"
                ),
                inline=True,
            )
            embed.add_field(
                name="Tốc độ & Thời gian chạy",
                value=f"`~{live['msgs_per_sec']:.1f}` tin/giây • Đã chạy `{format_duration(live['elapsed_seconds'])}`",
                inline=False,
            )

        await inter.response.send_message(embed=embed, ephemeral=True)

    @commands.slash_command(
        name="sync_history",
        description="Quản lý tiến trình đồng bộ lịch sử tin nhắn an toàn vào DB (Admin)",
    )
    @commands.has_permissions(administrator=True)
    async def sync_history(
        self,
        inter: disnake.ApplicationCommandInteraction,
        action: str = commands.Param(
            default="status",
            choices=["status", "start", "pause", "rescan"],
            description="status: xem tiến độ | start: chạy tiếp | pause: tạm dừng | rescan: quét lại từ đầu",
        ),
    ):
        await self._run_sync_history(inter, action)

    @commands.slash_command(
        name="backfill",
        description="Alias của /sync_history — Quản lý đồng bộ lịch sử tin nhắn an toàn (Admin)",
    )
    @commands.has_permissions(administrator=True)
    async def backfill(
        self,
        inter: disnake.ApplicationCommandInteraction,
        action: str = commands.Param(
            default="status",
            choices=["status", "start", "pause", "rescan"],
            description="status: xem tiến độ | start: chạy tiếp | pause: tạm dừng | rescan: quét lại từ đầu",
        ),
    ):
        await self._run_sync_history(inter, action)

    @sync_history.error
    @backfill.error
    async def sync_history_error(self, inter: disnake.ApplicationCommandInteraction, error):
        if isinstance(error, commands.MissingPermissions):
            await send_error(inter, "Bạn cần quyền `Administrator` để dùng lệnh này.", title="Thiếu quyền hạn")
        else:
            await send_error(inter, f"Đã có lỗi xảy ra: `{error}`")


def setup(bot: commands.Bot):
    bot.add_cog(ActivityTracker(bot))
