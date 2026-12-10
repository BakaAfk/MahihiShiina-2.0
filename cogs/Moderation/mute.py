import asyncio
import json
import time
from pathlib import Path

import disnake
from disnake.ext import commands, tasks

import config


class MuteCommands(commands.Cog):
    """Mute related commands"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.mutes_file = Path(__file__).resolve().parent / "mutes.json"
        self.active_mutes: dict[str, dict[str, float]] = self._load_mutes()
        self.check_expired_mutes.start()

    def cog_unload(self):
        self.check_expired_mutes.cancel()

    def _load_mutes(self) -> dict[str, dict[str, float]]:
        if not self.mutes_file.exists():
            return {}
        try:
            with self.mutes_file.open("r", encoding="utf-8") as file:
                data = json.load(file)
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def _save_mutes(self) -> None:
        try:
            with self.mutes_file.open("w", encoding="utf-8") as file:
                json.dump(self.active_mutes, file, indent=4)
        except OSError as exc:
            print(f"[Mute] Không thể lưu mutes.json: {exc}")

    def _record_mute(self, guild_id: int, user_id: int, unmute_at: float) -> None:
        guild_key = str(guild_id)
        if guild_key not in self.active_mutes or not isinstance(self.active_mutes[guild_key], dict):
            self.active_mutes[guild_key] = {}
        self.active_mutes[guild_key][str(user_id)] = unmute_at
        self._save_mutes()

    def _remove_mute_record(self, guild_id: int, user_id: int) -> None:
        guild_key = str(guild_id)
        user_key = str(user_id)
        guild_mutes = self.active_mutes.get(guild_key)
        if isinstance(guild_mutes, dict) and user_key in guild_mutes:
            del guild_mutes[user_key]
            if not guild_mutes:
                del self.active_mutes[guild_key]
            self._save_mutes()

    async def _send_error(self, inter: disnake.ApplicationCommandInteraction, message: str) -> None:
        if inter.response.is_done():
            await inter.followup.send(message, ephemeral=True)
        else:
            await inter.response.send_message(message, ephemeral=True)

    async def _auto_unmute(self, guild: disnake.Guild, user_id: int) -> None:
        muted_role = guild.get_role(config.MUTED_ROLE_ID)
        member = guild.get_member(user_id)
        if muted_role and member and muted_role in member.roles:
            try:
                await member.remove_roles(muted_role, reason="Hết thời gian cấm chat")
            except (disnake.Forbidden, disnake.HTTPException) as exc:
                print(f"[Mute] Không thể gỡ role mute cho {user_id}: {exc}")
                return

            embed = disnake.Embed(
                title="Unmute Member",
                description=f"{member.mention} đã được un-mute",
                color=0x00FF00,
            )
            embed.add_field(name="Moderator", value=self.bot.user.mention if self.bot.user else "Bot")
            embed.add_field(name="Reason", value="Hết thời gian cấm chat")
            embed.set_author(name=str(member), icon_url=member.display_avatar.url)
            log_channel = guild.get_channel(config.LOG_CHANNEL_ID)
            if log_channel:
                try:
                    await log_channel.send(embed=embed)
                except (disnake.Forbidden, disnake.HTTPException):
                    pass

    @tasks.loop(seconds=15)
    async def check_expired_mutes(self):
        now = time.time()
        expired: list[tuple[int, int]] = []
        for guild_key, users in list(self.active_mutes.items()):
            if not isinstance(users, dict):
                continue
            for user_key, unmute_at in list(users.items()):
                if isinstance(unmute_at, (int, float)) and now >= unmute_at:
                    expired.append((int(guild_key), int(user_key)))

        for guild_id, user_id in expired:
            self._remove_mute_record(guild_id, user_id)
            guild = self.bot.get_guild(guild_id)
            if guild:
                await self._auto_unmute(guild, user_id)

    @check_expired_mutes.before_loop
    async def before_check_expired_mutes(self):
        await self.bot.wait_until_ready()

    @commands.slash_command(description="Cấm chat")
    @commands.has_permissions(mute_members=True)
    async def mute(
        self,
        inter: disnake.ApplicationCommandInteraction,
        user: disnake.Member,
        duration: int = commands.Param(name="time", description="Thời gian mute (giây)", ge=1),
        reason: str = commands.Param(description="Lý do cấm chat"),
    ):
        muted_role = inter.guild.get_role(config.MUTED_ROLE_ID)
        if not muted_role:
            await inter.response.send_message("Chưa cấu hình role mute.", ephemeral=True)
            return

        await user.add_roles(muted_role, reason=reason)
        unmute_at = time.time() + duration
        self._record_mute(inter.guild.id, user.id, unmute_at)

        await inter.response.send_message(f"Đã cấm chat {user.mention} trong {duration} giây.")

        embed = disnake.Embed(title="Mute Member", description=f"{user.mention} đã bị cấm chat", color=0xFF0000)
        embed.add_field(name="Moderator", value=inter.author.mention)
        embed.add_field(name="Duration", value=f"{duration} giây (hết hạn <t:{int(unmute_at)}:R>)")
        embed.add_field(name="Reason", value=reason)
        embed.set_author(name=str(user), icon_url=user.display_avatar.url)
        log_channel = inter.guild.get_channel(config.LOG_CHANNEL_ID)
        if log_channel:
            await log_channel.send(embed=embed)
        if inter.channel and inter.channel.id != config.LOG_CHANNEL_ID:
            await inter.channel.send(embed=embed)

        # Short mutes also schedule an exact asyncio wakeup in addition to the persistent loop.
        if duration <= 300:
            async def _unmute_soon():
                await asyncio.sleep(duration)
                guild_mutes = self.active_mutes.get(str(inter.guild.id), {})
                if str(user.id) in guild_mutes and guild_mutes[str(user.id)] <= time.time() + 1:
                    self._remove_mute_record(inter.guild.id, user.id)
                    await self._auto_unmute(inter.guild, user.id)

            asyncio.create_task(_unmute_soon())

    @mute.error
    async def mute_error(self, inter: disnake.ApplicationCommandInteraction, error):
        if isinstance(error, commands.MissingPermissions):
            await self._send_error(inter, "Bạn không đủ quyền hạn để sử dụng lệnh này")
        else:
            await self._send_error(inter, f"Đã có lỗi xảy ra: {error}")

    @commands.slash_command(description="Thả chat all")
    @commands.has_permissions(mute_members=True)
    async def unmute(self, inter: disnake.ApplicationCommandInteraction, user: disnake.Member):
        muted_role = inter.guild.get_role(config.MUTED_ROLE_ID)
        if not muted_role:
            await inter.response.send_message("Chưa cấu hình role mute.", ephemeral=True)
            return

        await user.remove_roles(muted_role, reason=f"Unmuted by {inter.author}")
        self._remove_mute_record(inter.guild.id, user.id)

        await inter.response.send_message(f"Đã thả rọ mõm {user.mention}")

        embed = disnake.Embed(title="Unmute Member", description=f"{user.mention} đã được thả rọ mõm", color=0x00FF00)
        embed.add_field(name="Moderator", value=inter.author.mention)
        embed.set_author(name=str(user), icon_url=user.display_avatar.url)
        log_channel = inter.guild.get_channel(config.LOG_CHANNEL_ID)
        if log_channel:
            await log_channel.send(embed=embed)
        if inter.channel and inter.channel.id != config.LOG_CHANNEL_ID:
            await inter.channel.send(embed=embed)

    @unmute.error
    async def unmute_error(self, inter: disnake.ApplicationCommandInteraction, error):
        if isinstance(error, commands.MissingPermissions):
            await self._send_error(inter, "Bạn không đủ quyền hạn để sử dụng lệnh này")
        else:
            await self._send_error(inter, f"Đã có lỗi xảy ra: {error}")


def setup(bot: commands.Bot):
    bot.add_cog(MuteCommands(bot))