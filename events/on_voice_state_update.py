import asyncio
import os

import disnake
from disnake.ext import commands, tasks


class VoiceBotOut(commands.Cog):
    """Tự động rời kênh voice khi bot chỉ còn một mình (không còn thành viên nào ngoài bot)."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._pending_checks: dict[int, asyncio.Task] = {}
        self.voice_empty_watchdog.start()

    def cog_unload(self):
        self.voice_empty_watchdog.cancel()
        for task in self._pending_checks.values():
            if not task.done():
                task.cancel()
        self._pending_checks.clear()

    def _get_bot_voice_channel(
        self, guild: disnake.Guild
    ) -> disnake.VoiceChannel | disnake.StageChannel | None:
        vc = guild.voice_client
        if vc is not None and vc.channel is not None:
            resolved = guild.get_channel(vc.channel.id)
            if isinstance(resolved, (disnake.VoiceChannel, disnake.StageChannel)):
                return resolved
            if isinstance(vc.channel, (disnake.VoiceChannel, disnake.StageChannel)):
                return vc.channel

        me = guild.me
        if me is not None and me.voice is not None and me.voice.channel is not None:
            resolved = guild.get_channel(me.voice.channel.id)
            if isinstance(resolved, (disnake.VoiceChannel, disnake.StageChannel)):
                return resolved
            return me.voice.channel
        return None

    def _has_human_members(
        self, channel: disnake.VoiceChannel | disnake.StageChannel
    ) -> bool:
        return any(not m.bot for m in channel.members)

    def _drain_tts_queue(self, guild_id: int) -> None:
        tts_cog = self.bot.get_cog("TTSs")
        queues = getattr(tts_cog, "queues", None)
        if not isinstance(queues, dict):
            return
        queue = queues.get(guild_id)
        if queue is None:
            return
        while not queue.empty():
            try:
                _, leftover_path = queue.get_nowait()
                queue.task_done()
                if leftover_path and os.path.exists(leftover_path):
                    os.remove(leftover_path)
            except Exception:
                break

    async def _force_leave(self, guild: disnake.Guild) -> None:
        # Clear any queued TTS items for this guild so the TTS worker does not immediately reconnect.
        self._drain_tts_queue(guild.id)

        vc = guild.voice_client
        if vc is not None:
            if isinstance(vc, disnake.VoiceClient):
                try:
                    if vc.is_playing() or vc.is_paused():
                        vc.stop()
                except Exception:
                    pass
            try:
                await vc.disconnect(force=True)
            except Exception as exc:
                print(
                    f"[VoiceBotOut] Lỗi disconnect voice client tại guild {guild.id}: {exc}"
                )

        # Fallback: if gateway voice state still shows bot in a channel (e.g. after reconnect/DAVE desync).
        if guild.me and guild.me.voice and guild.me.voice.channel is not None:
            try:
                await guild.change_voice_state(channel=None)
            except Exception as exc:
                print(
                    f"[VoiceBotOut] Lỗi change_voice_state(None) tại guild {guild.id}: {exc}"
                )

    async def _check_and_leave(
        self, guild: disnake.Guild, *, delay: float = 0.0
    ) -> None:
        try:
            if delay > 0:
                await asyncio.sleep(delay)

            channel = self._get_bot_voice_channel(guild)
            if channel is None:
                return

            if self._has_human_members(channel):
                return

            await self._force_leave(guild)
        except asyncio.CancelledError:
            return
        finally:
            if self._pending_checks.get(guild.id) is asyncio.current_task():
                self._pending_checks.pop(guild.id, None)

    def _schedule_check(self, guild: disnake.Guild, *, delay: float = 2.0) -> None:
        existing = self._pending_checks.pop(guild.id, None)
        if existing is not None and not existing.done():
            existing.cancel()
        self._pending_checks[guild.id] = asyncio.create_task(
            self._check_and_leave(guild, delay=delay)
        )

    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: disnake.Member,
        before: disnake.VoiceState,
        after: disnake.VoiceState,
    ):
        if before.channel == after.channel:
            return

        guild = member.guild
        if guild is None:
            return

        bot_channel = self._get_bot_voice_channel(guild)
        if bot_channel is None:
            return

        # Case 1: Bot itself was moved or joined a channel that has no human members.
        if self.bot.user and member.id == self.bot.user.id:
            if after.channel is not None and not self._has_human_members(after.channel):
                self._schedule_check(guild, delay=10.0)
            return

        # Case 2: Another member left or moved out of the bot's current voice channel.
        if before.channel is not None and before.channel.id == bot_channel.id:
            resolved = guild.get_channel(bot_channel.id)
            fresh_channel = (
                resolved
                if isinstance(resolved, (disnake.VoiceChannel, disnake.StageChannel))
                else before.channel
            )
            if not self._has_human_members(fresh_channel):
                self._schedule_check(guild, delay=2.0)

    @tasks.loop(seconds=30)
    async def voice_empty_watchdog(self):
        """Safety net: periodically verify the bot isn't stuck alone in any voice channel."""
        for guild in list(self.bot.guilds):
            channel = self._get_bot_voice_channel(guild)
            if (
                channel is not None
                and not self._has_human_members(channel)
                and guild.id not in self._pending_checks
            ):
                await self._force_leave(guild)

    @voice_empty_watchdog.before_loop
    async def before_watchdog(self):
        await self.bot.wait_until_ready()


def setup(bot: commands.Bot):
    bot.add_cog(VoiceBotOut(bot))
