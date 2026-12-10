"""Background listener + resumable historical backfill across ALL server channels.

Tracks aggregate metrics across every readable channel (public & private, text channels,
voice text chats, stage text chats, forum threads, public & private archived threads):
- Ignores bots and DMs.
- Never stores message content (only numeric counts, dates, hours, and voice durations).
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import time
from typing import Any

import disnake
from disnake.ext import commands, tasks

from utils.activity_db import VN_TZ, get_activity_db
from utils.ui import Theme, info_embed, make_embed, send_error, success_embed


class ActivityTracker(commands.Cog):
    """Tracks live activity and backfills full historical message stats across all channels."""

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

        # 1) All Text Channels (both public & private) + active & archived (public & private) threads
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

        last_id = int(state["last_message_id"])
        cutoff_id = int(state["cutoff_message_id"]) or boundary_snowflake

        parent_obj = channel.parent if isinstance(channel, disnake.Thread) else channel
        record_channel_id = parent_obj.id if parent_obj else channel.id
        record_channel_name = getattr(parent_obj, "name", None) or channel.name

        member_counts: dict[str, dict[str, Any]] = {}
        daily_counts: dict[tuple[str, str], int] = {}
        hourly_counts: dict[int, int] = {}
        channel_msg_delta = 0
        batch_scanned = 0
        total_scanned_channel = 0
        newest_id = last_id

        after_obj = disnake.Object(id=last_id) if last_id > 0 else None
        before_obj = disnake.Object(id=cutoff_id + 1)

        async def _flush(mark_completed: bool = False):
            nonlocal member_counts, daily_counts, hourly_counts, channel_msg_delta, batch_scanned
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
                channel_msg_delta=channel_msg_delta,
                last_message_id=newest_id,
                scanned_delta=batch_scanned,
                completed=mark_completed,
            )
            member_counts = {}
            daily_counts = {}
            hourly_counts = {}
            channel_msg_delta = 0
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
                    channel_msg_delta += 1

                if batch_scanned >= 500:
                    await _flush(mark_completed=False)
                    await asyncio.sleep(0.25)

            await _flush(mark_completed=True)
        except (disnake.Forbidden, disnake.NotFound):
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
                    f"[ActivityBackfill] Hoàn tất đồng bộ lịch sử toàn bộ kênh cho {guild.name}: "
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
            # Seed active voice sessions across ALL voice/stage channels (except AFK channel)
            afk_id = guild.afk_channel.id if guild.afk_channel else None
            for vc in list(guild.voice_channels) + list(getattr(guild, "stage_channels", [])):
                if afk_id and vc.id == afk_id:
                    continue
                for member in vc.members:
                    if not member.bot:
                        self.voice_sessions.setdefault((guild.id, member.id), now)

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

        await asyncio.to_thread(
            self.db.record_message,
            message.guild.id,
            message.author.id,
            channel_id=channel_id,
            channel_name=channel_name,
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

        if action == "rescan":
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
                    "Bot đang đồng bộ lại số liệu tin nhắn từ đầu trên toàn bộ kênh (cả public và private) và giữ nguyên thời gian Voice.",
                    requester=inter.author,
                ),
                ephemeral=True,
            )
            return

        if action == "start":
            started = self._start_backfill_for_guild(inter.guild)
            if started:
                embed = success_embed(
                    "Đã khởi chạy đồng bộ lịch sử",
                    "Bot đang quét ngầm toàn bộ các kênh/thread chưa hoàn tất (cả public và private) từ lúc lập server tới hiện tại.",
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
        description="Xem tiến độ hoặc đồng bộ lịch sử tin nhắn toàn bộ kênh vào DB (Admin)",
    )
    @commands.has_permissions(administrator=True)
    async def sync_history(
        self,
        inter: disnake.ApplicationCommandInteraction,
        action: str = commands.Param(
            default="status",
            choices=["status", "start", "rescan"],
            description="status: xem tiến độ | start: quét kênh mới | rescan: quét lại sạch từ đầu",
        ),
    ):
        await self._run_sync_history(inter, action)

    @commands.slash_command(
        name="backfill",
        description="Alias của /sync_history — Đồng bộ lịch sử tin nhắn toàn bộ kênh (Admin)",
    )
    @commands.has_permissions(administrator=True)
    async def backfill(
        self,
        inter: disnake.ApplicationCommandInteraction,
        action: str = commands.Param(
            default="status",
            choices=["status", "start", "rescan"],
            description="status: xem tiến độ | start: quét kênh mới | rescan: quét lại sạch từ đầu",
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
