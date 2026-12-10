"""Background listener + resumable historical backfill for public-safe server activity.

Strict privacy rules:
- Ignores bots and DMs.
- Ignores sensitive channels (VENT_CHANNEL_ID, LOG_CHANNEL_ID, DM_DUMP_CHANNEL_ID) and all their threads.
- Only records channel names in public_channel_stats if @everyone can view the channel.
- Never stores message content.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import time
from typing import Any

import disnake
from disnake.ext import commands, tasks

import config
from utils.activity_db import VN_TZ, get_activity_db
from utils.ui import Theme, info_embed, make_embed, send_error, success_embed


def _excluded_channel_ids() -> set[int]:
    return {
        config.VENT_CHANNEL_ID,
        config.LOG_CHANNEL_ID,
        config.DM_DUMP_CHANNEL_ID,
    }


def is_excluded_channel(channel: disnake.abc.GuildChannel | disnake.Thread) -> bool:
    excluded = _excluded_channel_ids()
    if channel.id in excluded:
        return True
    if isinstance(channel, disnake.Thread) and channel.parent_id in excluded:
        return True
    return False


def is_public_channel(channel: disnake.abc.GuildChannel | disnake.Thread) -> bool:
    if is_excluded_channel(channel):
        return False
    parent = channel.parent if isinstance(channel, disnake.Thread) else channel
    if parent is None or not hasattr(parent, "guild"):
        return False
    if parent.id in _excluded_channel_ids():
        return False
    try:
        perms = parent.permissions_for(parent.guild.default_role)
        return bool(perms.view_channel)
    except Exception:
        return False


class ActivityTracker(commands.Cog):
    """Tracks live activity and backfills full historical message stats since server creation."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.db = get_activity_db()
        # (guild_id, user_id) -> session_start_timestamp
        self.voice_sessions: dict[tuple[int, int], float] = {}
        self.live_boundaries: dict[int, int] = {}
        self.backfill_tasks: dict[int, asyncio.Task] = {}
        self.backfill_running: dict[int, bool] = {}
        self.flush_voice_sessions.start()

    def cog_unload(self):
        self.flush_voice_sessions.cancel()
        for task in self.backfill_tasks.values():
            if not task.done():
                task.cancel()
        self._flush_all_sync()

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
        self.backfill_tasks[guild.id] = asyncio.create_task(self._backfill_guild_history(guild))
        return True

    async def _collect_scannable_channels(self, guild: disnake.Guild) -> list[disnake.TextChannel | disnake.Thread]:
        me = guild.me
        targets: list[disnake.TextChannel | disnake.Thread] = []
        seen: set[int] = set()

        for ch in guild.text_channels:
            if is_excluded_channel(ch):
                continue
            if me is not None:
                perms = ch.permissions_for(me)
                if not (perms.view_channel and perms.read_message_history):
                    continue
            if ch.id not in seen:
                seen.add(ch.id)
                targets.append(ch)

            # Active threads in this channel
            for th in getattr(ch, "threads", []):
                if th.id not in seen and not is_excluded_channel(th):
                    seen.add(th.id)
                    targets.append(th)

            # Public archived threads (safe, ignores private threads)
            try:
                async for th in ch.archived_threads(limit=None, private=False):
                    if th.id not in seen and not is_excluded_channel(th):
                        seen.add(th.id)
                        targets.append(th)
            except (disnake.Forbidden, disnake.HTTPException):
                pass

        return targets

    async def _backfill_single_channel(
        self,
        guild: disnake.Guild,
        channel: disnake.TextChannel | disnake.Thread,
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

        last_id = int(state["last_message_id"])
        cutoff_id = int(state["cutoff_message_id"]) or boundary_snowflake

        public_ch = is_public_channel(channel)
        parent_obj = channel.parent if isinstance(channel, disnake.Thread) else channel
        public_channel_id = parent_obj.id if (public_ch and parent_obj) else None
        public_channel_name = getattr(parent_obj, "name", None) if (public_ch and parent_obj) else None

        member_counts: dict[str, dict[str, Any]] = {}
        daily_counts: dict[tuple[str, str], int] = {}
        hourly_counts: dict[int, int] = {}
        public_msg_delta = 0
        batch_scanned = 0
        total_scanned_channel = 0
        newest_id = last_id

        after_obj = disnake.Object(id=last_id) if last_id > 0 else None
        before_obj = disnake.Object(id=cutoff_id + 1)

        async def _flush(mark_completed: bool = False):
            nonlocal member_counts, daily_counts, hourly_counts, public_msg_delta, batch_scanned
            if batch_scanned == 0 and not mark_completed:
                return
            await asyncio.to_thread(
                self.db.commit_backfill_batch,
                guild.id,
                channel.id,
                channel.name,
                is_public_channel=public_ch,
                public_channel_id=public_channel_id,
                public_channel_name=public_channel_name,
                member_counts=member_counts,
                daily_counts=daily_counts,
                hourly_counts=hourly_counts,
                public_msg_delta=public_msg_delta,
                last_message_id=newest_id,
                scanned_delta=batch_scanned,
                completed=mark_completed,
            )
            member_counts = {}
            daily_counts = {}
            hourly_counts = {}
            public_msg_delta = 0
            batch_scanned = 0

        try:
            async for message in channel.history(
                limit=None,
                after=after_obj,
                before=before_obj,
                oldest_first=True,
            ):
                newest_id = max(newest_id, message.id)
                batch_scanned += 1
                total_scanned_channel += 1

                if not message.author.bot:
                    uid = str(message.author.id)
                    dt_vn = message.created_at.astimezone(VN_TZ)
                    day = dt_vn.strftime("%Y-%m-%d")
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
                    if public_ch:
                        public_msg_delta += 1

                if batch_scanned >= 500:
                    await _flush(mark_completed=False)
                    await asyncio.sleep(0.25)

            await _flush(mark_completed=True)
        except (disnake.Forbidden, disnake.NotFound):
            # Mark inaccessible channels completed so we don't spin on them forever.
            await _flush(mark_completed=True)
        except asyncio.CancelledError:
            await _flush(mark_completed=False)
            raise
        except Exception as exc:
            await _flush(mark_completed=False)
            print(f"[ActivityBackfill] Lỗi khi quét kênh #{channel.name} ({channel.id}): {exc}")

        return total_scanned_channel

    async def _backfill_guild_history(self, guild: disnake.Guild) -> None:
        self.backfill_running[guild.id] = True
        try:
            boundary = await asyncio.to_thread(self._ensure_boundary, guild.id)
            channels = await self._collect_scannable_channels(guild)
            total_new = 0
            for ch in channels:
                scanned = await self._backfill_single_channel(guild, ch, boundary)
                total_new += scanned
                if scanned > 0:
                    await asyncio.sleep(0.2)
            if total_new > 0:
                print(
                    f"[ActivityBackfill] Hoàn tất đồng bộ lịch sử cho {guild.name}: "
                    f"+{total_new:,} tin nhắn từ {len(channels)} kênh/thread."
                )
        except asyncio.CancelledError:
            return
        except Exception as exc:
            print(f"[ActivityBackfill] Lỗi tổng khi đồng bộ guild {guild.id}: {exc}")
        finally:
            self.backfill_running[guild.id] = False

    @commands.Cog.listener()
    async def on_ready(self):
        now = time.time()
        for guild in self.bot.guilds:
            await asyncio.to_thread(self._ensure_boundary, guild.id)
            # Seed active voice sessions for users already in public voice
            for vc in guild.voice_channels:
                if guild.afk_channel and vc.id == guild.afk_channel.id:
                    continue
                if not is_public_channel(vc):
                    continue
                for member in vc.members:
                    if not member.bot:
                        self.voice_sessions.setdefault((guild.id, member.id), now)

            # Automatically resume/complete historical backfill in background
            self._start_backfill_for_guild(guild)

    @commands.Cog.listener()
    async def on_message(self, message: disnake.Message):
        if message.author.bot or message.guild is None:
            return

        if is_excluded_channel(message.channel):
            return

        boundary = self.live_boundaries.get(message.guild.id)
        if boundary is None:
            boundary = await asyncio.to_thread(self._ensure_boundary, message.guild.id)
        if message.id <= boundary:
            return

        public_ch = is_public_channel(message.channel)
        channel_obj = message.channel.parent if isinstance(message.channel, disnake.Thread) else message.channel
        channel_id = channel_obj.id if channel_obj else None
        channel_name = getattr(channel_obj, "name", None) if public_ch else None

        await asyncio.to_thread(
            self.db.record_message,
            message.guild.id,
            message.author.id,
            channel_id=channel_id,
            channel_name=channel_name,
            is_public_channel=public_ch,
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
            return is_public_channel(channel)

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

        if action == "start":
            started = self._start_backfill_for_guild(inter.guild)
            if started:
                embed = success_embed(
                    "Đã khởi chạy đồng bộ lịch sử",
                    "Bot đang quét ngầm các kênh chưa hoàn tất để bổ sung số liệu tin nhắn từ lúc lập server tới hiện tại.",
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
        running = bool(self.backfill_running.get(inter.guild.id, False))
        status_text = (
            "Đang quét ngầm..."
            if running
            else ("Hoàn tất toàn bộ kênh đã quét" if summary["completed_all"] else "Chưa hoàn tất")
        )
        embed = make_embed(
            title="Trạng thái đồng bộ lịch sử tin nhắn",
            color=Theme.INFO,
            requester=inter.author,
        )
        embed.add_field(name="Trạng thái", value=status_text, inline=True)
        embed.add_field(
            name="Kênh / Thread đã hoàn tất",
            value=f"`{summary['completed_channels']} / {summary['tracked_channels']}`",
            inline=True,
        )
        embed.add_field(name="Tin nhắn lịch sử đã quét", value=f"**{summary['scanned_messages']:,}**", inline=True)
        embed.add_field(
            name="Mốc dữ liệu sớm nhất",
            value=summary["earliest_message_date"] or "Chưa có dữ liệu",
            inline=True,
        )
        await inter.response.send_message(embed=embed, ephemeral=True)

    @commands.slash_command(
        name="sync_history",
        description="Xem tiến độ hoặc kích hoạt đồng bộ lịch sử tin nhắn toàn server vào DB (Admin)",
    )
    @commands.has_permissions(administrator=True)
    async def sync_history(
        self,
        inter: disnake.ApplicationCommandInteraction,
        action: str = commands.Param(
            default="status",
            choices=["status", "start"],
            description="status: xem tiến độ | start: chạy tiếp đồng bộ cho kênh mới",
        ),
    ):
        await self._run_sync_history(inter, action)

    @commands.slash_command(
        name="backfill",
        description="Alias của /sync_history — Đồng bộ lịch sử tin nhắn toàn server (Admin)",
    )
    @commands.has_permissions(administrator=True)
    async def backfill(
        self,
        inter: disnake.ApplicationCommandInteraction,
        action: str = commands.Param(
            default="status",
            choices=["status", "start"],
            description="status: xem tiến độ | start: chạy tiếp đồng bộ cho kênh mới",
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
