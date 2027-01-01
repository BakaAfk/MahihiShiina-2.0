import asyncio
import time
from pathlib import Path

import disnake
from disnake.ext import commands, tasks

import config
from utils.audit_logger import emit_log
from utils.data_files import load_json_file, save_json_file
from utils.ui import (
    Theme,
    format_duration,
    is_same_log_channel,
    make_embed,
    send_error,
    truncate,
)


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
        return load_json_file(self.mutes_file, {})

    def _save_mutes(self) -> None:
        try:
            save_json_file(self.mutes_file, self.active_mutes)
        except OSError as exc:
            print(f"[Mute] Không thể lưu mutes.json: {exc}")

    def _record_mute(self, guild_id: int, user_id: int, unmute_at: float) -> None:
        guild_key = str(guild_id)
        if guild_key not in self.active_mutes or not isinstance(
            self.active_mutes[guild_key], dict
        ):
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

    async def _auto_unmute(self, guild: disnake.Guild, user_id: int) -> None:
        muted_role = guild.get_role(config.MUTED_ROLE_ID)
        member = guild.get_member(user_id)
        if muted_role and member and muted_role in member.roles:
            try:
                await member.remove_roles(muted_role, reason="Hết thời gian cấm chat")
            except (disnake.Forbidden, disnake.HTTPException) as exc:
                print(f"[Mute] Không thể gỡ role mute cho {user_id}: {exc}")
                return

            embed = make_embed(
                title="Tự động gỡ Mute",
                description=f"{member.mention} đã hết thời gian cấm chat.",
                color=Theme.SUCCESS,
                author=member,
                thumbnail=member.display_avatar.url,
            )
            embed.add_field(
                name="Thực hiện bởi",
                value=self.bot.user.mention if self.bot.user else "Bot",
                inline=True,
            )
            embed.add_field(name="Lý do", value="Hết thời gian cấm chat", inline=True)
            await emit_log(
                self.bot,
                guild_id=guild.id,
                category="moderation",
                action="auto_unmute",
                level="info",
                source="system",
                target=member,
                title="Tự động gỡ Mute",
                summary=f"{member.display_name} đã hết thời gian cấm chat.",
                discord_embed=embed,
                respect_ignore_user=False,
            )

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

    @commands.slash_command(description="Cấm chat tạm thời một thành viên")
    @commands.has_permissions(mute_members=True)
    async def mute(
        self,
        inter: disnake.ApplicationCommandInteraction,
        user: disnake.Member = commands.Param(description="Thành viên cần cấm chat"),
        duration: int = commands.Param(
            name="time", description="Thời gian mute (giây)", ge=1
        ),
        reason: str = commands.Param(description="Lý do cấm chat"),
    ):
        guild = inter.guild
        if guild is None:
            await send_error(inter, "Lệnh chỉ hoạt động trong server.")
            return

        muted_role = guild.get_role(config.MUTED_ROLE_ID)
        if not muted_role:
            await send_error(
                inter,
                "Chưa cấu hình role mute. Dùng `/config role muted_role` để thiết lập.",
                title="Thiếu cấu hình",
            )
            return

        await user.add_roles(muted_role, reason=reason)
        unmute_at = time.time() + duration
        self._record_mute(guild.id, user.id, unmute_at)

        embed = make_embed(
            title="Đã Cấm Chat Thành Viên",
            description=f"{user.mention} đã bị áp dụng chế độ cấm chat.",
            color=Theme.MODERATION,
            author=user,
            thumbnail=user.display_avatar.url,
            requester=inter.author,
        )
        embed.add_field(name="Moderator", value=inter.author.mention, inline=True)
        embed.add_field(
            name="Thời lượng",
            value=f"**{format_duration(duration)}**\nHết hạn: <t:{int(unmute_at)}:R>",
            inline=True,
        )
        embed.add_field(name="Lý do", value=truncate(reason, 1000), inline=False)

        await inter.response.send_message(embed=embed)

        same_ch = is_same_log_channel(inter, config.LOG_CHANNEL_ID)
        await emit_log(
            self.bot,
            guild_id=guild.id,
            category="moderation",
            action="mute",
            level="warn",
            actor=inter.author,
            target=user,
            channel=inter.channel,
            title="Cấm chat (Mute)",
            summary=f"{inter.author.display_name} đã mute {user.display_name} ({format_duration(duration)}). Lý do: {reason}",
            details={"duration_sec": duration, "reason": reason},
            send_to_discord=not same_ch,
            discord_embed=embed,
            respect_ignore_user=False,
        )

        if duration <= 300:

            async def _unmute_soon():
                await asyncio.sleep(duration)
                guild_mutes = self.active_mutes.get(str(guild.id), {})
                if (
                    str(user.id) in guild_mutes
                    and guild_mutes[str(user.id)] <= time.time() + 1
                ):
                    self._remove_mute_record(guild.id, user.id)
                    await self._auto_unmute(guild, user.id)

            asyncio.create_task(_unmute_soon())

    @mute.error
    async def mute_error(self, inter: disnake.ApplicationCommandInteraction, error):
        if isinstance(error, commands.MissingPermissions):
            await send_error(
                inter,
                "Bạn cần quyền `Mute Members` để sử dụng lệnh này.",
                title="Thiếu quyền hạn",
            )
        else:
            await send_error(inter, f"Không thể cấm chat thành viên: `{error}`")

    @commands.slash_command(description="Gỡ cấm chat cho thành viên")
    @commands.has_permissions(mute_members=True)
    async def unmute(
        self,
        inter: disnake.ApplicationCommandInteraction,
        user: disnake.Member = commands.Param(description="Thành viên cần gỡ cấm chat"),
    ):
        guild = inter.guild
        if guild is None:
            await send_error(inter, "Lệnh chỉ hoạt động trong server.")
            return

        muted_role = guild.get_role(config.MUTED_ROLE_ID)
        if not muted_role:
            await send_error(inter, "Chưa cấu hình role mute.", title="Thiếu cấu hình")
            return

        await user.remove_roles(muted_role, reason=f"Unmuted by {inter.author}")
        self._remove_mute_record(guild.id, user.id)

        embed = make_embed(
            title="Đã Gỡ Cấm Chat",
            description=f"{user.mention} đã được phép trò chuyện trở lại.",
            color=Theme.SUCCESS,
            author=user,
            thumbnail=user.display_avatar.url,
            requester=inter.author,
        )
        embed.add_field(name="Moderator", value=inter.author.mention, inline=True)

        await inter.response.send_message(embed=embed)

        same_ch = is_same_log_channel(inter, config.LOG_CHANNEL_ID)
        await emit_log(
            self.bot,
            guild_id=guild.id,
            category="moderation",
            action="unmute",
            level="info",
            actor=inter.author,
            target=user,
            channel=inter.channel,
            title="Gỡ cấm chat (Unmute)",
            summary=f"{inter.author.display_name} đã gỡ mute cho {user.display_name}.",
            send_to_discord=not same_ch,
            discord_embed=embed,
            respect_ignore_user=False,
        )

    @unmute.error
    async def unmute_error(self, inter: disnake.ApplicationCommandInteraction, error):
        if isinstance(error, commands.MissingPermissions):
            await send_error(
                inter,
                "Bạn cần quyền `Mute Members` để sử dụng lệnh này.",
                title="Thiếu quyền hạn",
            )
        else:
            await send_error(inter, f"Không thể gỡ cấm chat: `{error}`")


def setup(bot: commands.Bot):
    bot.add_cog(MuteCommands(bot))
