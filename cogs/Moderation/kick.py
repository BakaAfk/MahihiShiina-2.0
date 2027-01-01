import disnake
from disnake.ext import commands

import config
from utils.audit_logger import emit_log
from utils.ui import (
    Theme,
    is_same_log_channel,
    make_embed,
    send_error,
    truncate,
    try_send_dm_embed,
)


class KickCommands(commands.Cog):
    """Kick command"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.slash_command(description="Đuổi (kick) thành viên khỏi server")
    @commands.has_permissions(kick_members=True)
    async def kick(
        self,
        inter: disnake.ApplicationCommandInteraction,
        user: disnake.Member = commands.Param(description="Thành viên cần kick"),
        *,
        reason: str = commands.Param(description="Lý do kick"),
    ):
        guild = inter.guild
        if guild is None:
            await send_error(inter, "Lệnh chỉ hoạt động trong server.")
            return

        dm_embed = make_embed(
            title=f"Bạn đã bị kick khỏi {guild.name}",
            description=f"**Lý do:** {reason}",
            color=Theme.WARNING,
            thumbnail=guild.icon.url if guild.icon else None,
        )
        dm_sent = await try_send_dm_embed(user, dm_embed)

        await guild.kick(user, reason=reason)

        embed = make_embed(
            title="Đã Kick Thành Viên",
            description=f"{user.mention} (`{user.id}`) đã bị đuổi khỏi server.",
            color=Theme.MODERATION,
            author=user,
            thumbnail=user.display_avatar.url,
            requester=inter.author,
        )
        embed.add_field(name="Moderator", value=inter.author.mention, inline=True)
        embed.add_field(
            name="Thông báo DM",
            value="Đã gửi" if dm_sent else "Không gửi được",
            inline=True,
        )
        embed.add_field(name="Lý do", value=truncate(reason, 1000), inline=False)

        await inter.response.send_message(embed=embed)

        same_ch = is_same_log_channel(inter, config.LOG_CHANNEL_ID)
        await emit_log(
            self.bot,
            guild_id=guild.id,
            category="moderation",
            action="kick",
            level="warn",
            actor=inter.author,
            target=user,
            channel=inter.channel,
            title="Kick thành viên",
            summary=f"{inter.author.display_name} đã kick {user} ({user.id}). Lý do: {reason}",
            details={"reason": reason, "dm_sent": dm_sent},
            send_to_discord=not same_ch,
            discord_embed=embed,
            respect_ignore_user=False,
        )

    @kick.error
    async def kick_error(self, inter: disnake.ApplicationCommandInteraction, error):
        if isinstance(error, commands.MissingPermissions):
            await send_error(
                inter,
                "Bạn cần quyền `Kick Members` để sử dụng lệnh này.",
                title="Thiếu quyền hạn",
            )
        else:
            await send_error(inter, f"Không thể kick thành viên: `{error}`")


def setup(bot: commands.Bot):
    bot.add_cog(KickCommands(bot))
