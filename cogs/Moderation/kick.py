import disnake
from disnake.ext import commands

import config
from utils.audit_logger import emit_log
from utils.ui import Theme, make_embed, send_error, truncate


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
        dm_sent = True
        try:
            dm_embed = make_embed(
                title=f"Bạn đã bị kick khỏi {inter.guild.name}",
                description=f"**Lý do:** {reason}",
                color=Theme.WARNING,
                thumbnail=inter.guild.icon.url if inter.guild.icon else None,
            )
            await user.send(embed=dm_embed)
        except (disnake.Forbidden, disnake.HTTPException):
            dm_sent = False

        await inter.guild.kick(user, reason=reason)

        embed = make_embed(
            title="Đã Kick Thành Viên",
            description=f"{user.mention} (`{user.id}`) đã bị đuổi khỏi server.",
            color=Theme.MODERATION,
            author=user,
            thumbnail=user.display_avatar.url,
            requester=inter.author,
        )
        embed.add_field(name="Moderator", value=inter.author.mention, inline=True)
        embed.add_field(name="Thông báo DM", value="Đã gửi" if dm_sent else "Không gửi được", inline=True)
        embed.add_field(name="Lý do", value=truncate(reason, 1000), inline=False)

        await inter.response.send_message(embed=embed)

        same_ch = bool(inter.channel and config.LOG_CHANNEL_ID == inter.channel.id)
        await emit_log(
            self.bot,
            guild_id=inter.guild.id,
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
            await send_error(inter, "Bạn cần quyền `Kick Members` để sử dụng lệnh này.", title="Thiếu quyền hạn")
        else:
            await send_error(inter, f"Không thể kick thành viên: `{error}`")


def setup(bot: commands.Bot):
    bot.add_cog(KickCommands(bot))
