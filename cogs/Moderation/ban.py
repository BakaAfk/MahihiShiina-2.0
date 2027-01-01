import disnake
from disnake.ext import commands

import config
from utils.audit_logger import emit_log
from utils.ui import (
    EmbedPaginatorView,
    Theme,
    chunk_items,
    info_embed,
    is_same_log_channel,
    make_embed,
    send_error,
    truncate,
    try_send_dm_embed,
)


class BanCommands(commands.Cog):
    """Ban related commands"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.slash_command(description="Cấm (ban) thành viên khỏi server")
    @commands.has_permissions(ban_members=True)
    async def ban(
        self,
        inter: disnake.ApplicationCommandInteraction,
        user: disnake.User = commands.Param(description="Người dùng cần ban"),
        *,
        reason: str = commands.Param(description="Lý do ban"),
    ):
        guild = inter.guild
        if guild is None:
            await send_error(inter, "Lệnh chỉ hoạt động trong server.")
            return

        dm_embed = make_embed(
            title=f"Bạn đã bị ban khỏi {guild.name}",
            description=f"**Lý do:** {reason}",
            color=Theme.MODERATION,
            thumbnail=guild.icon.url if guild.icon else None,
        )
        dm_sent = await try_send_dm_embed(user, dm_embed)

        await guild.ban(user, reason=reason)

        embed = make_embed(
            title="Đã Ban Thành Viên",
            description=f"{user.mention} (`{user.id}`) đã bị cấm khỏi server.",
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
            action="ban",
            level="warn",
            actor=inter.author,
            target=user,
            channel=inter.channel,
            title="Ban thành viên",
            summary=f"{inter.author.display_name} đã ban {user} ({user.id}). Lý do: {reason}",
            details={"reason": reason, "dm_sent": dm_sent},
            send_to_discord=not same_ch,
            discord_embed=embed,
            respect_ignore_user=False,
        )

    @ban.error
    async def ban_error(self, inter: disnake.ApplicationCommandInteraction, error):
        if isinstance(error, commands.MissingPermissions):
            await send_error(
                inter,
                "Bạn cần quyền `Ban Members` để sử dụng lệnh này.",
                title="Thiếu quyền hạn",
            )
        else:
            await send_error(inter, f"Không thể ban thành viên: `{error}`")

    @commands.slash_command(description="Gỡ cấm (unban) cho người dùng")
    @commands.has_permissions(ban_members=True)
    async def unban(
        self,
        inter: disnake.ApplicationCommandInteraction,
        user: disnake.User = commands.Param(description="Người dùng cần gỡ ban"),
    ):
        guild = inter.guild
        if guild is None:
            await send_error(inter, "Lệnh chỉ hoạt động trong server.")
            return

        await guild.unban(user)

        embed = make_embed(
            title="Đã Gỡ Ban Thành Viên",
            description=f"{user.mention} (`{user.id}`) đã được ân xá và có thể tham gia lại server.",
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
            action="unban",
            level="info",
            actor=inter.author,
            target=user,
            channel=inter.channel,
            title="Unban thành viên",
            summary=f"{inter.author.display_name} đã gỡ ban cho {user} ({user.id}).",
            send_to_discord=not same_ch,
            discord_embed=embed,
            respect_ignore_user=False,
        )

    @unban.error
    async def unban_error(self, inter: disnake.ApplicationCommandInteraction, error):
        if isinstance(error, commands.MissingPermissions):
            await send_error(
                inter,
                "Bạn cần quyền `Ban Members` để sử dụng lệnh này.",
                title="Thiếu quyền hạn",
            )
        else:
            await send_error(inter, f"Không thể gỡ ban: `{error}`")

    async def _run_banlist(self, inter: disnake.ApplicationCommandInteraction):
        guild = inter.guild
        if guild is None:
            await send_error(inter, "Lệnh chỉ hoạt động trong server.")
            return

        await inter.response.defer()
        bans = await guild.bans().flatten()

        if not bans:
            await inter.edit_original_message(
                embed=info_embed(
                    "Danh sách Ban trống",
                    "Hiện không có thành viên nào bị ban trong server này.",
                )
            )
            return

        pages = chunk_items(bans, 10)
        embeds: list[disnake.Embed] = []
        total = len(bans)

        for page_idx, entries in enumerate(pages, start=1):
            lines: list[str] = []
            start_num = (page_idx - 1) * 10 + 1
            for offset, ban_entry in enumerate(entries):
                user = ban_entry.user
                reason = truncate(ban_entry.reason or "Không có lý do", 120)
                lines.append(
                    f"**{start_num + offset}.** **{user}** (`{user.id}`)\n> Lý do: {reason}"
                )

            embed = make_embed(
                title=f"Danh sách Ban ({total} thành viên)",
                description="\n".join(lines),
                color=Theme.MODERATION,
                requester=inter.author,
                footer=f"Trang {page_idx}/{len(pages)} • Tổng {total} người bị ban",
                footer_icon=inter.author.display_avatar.url,
            )
            embeds.append(embed)

        if len(embeds) == 1:
            await inter.edit_original_message(embed=embeds[0])
        else:
            view = EmbedPaginatorView(embeds, author_id=inter.author.id)
            await inter.edit_original_message(embed=embeds[0], view=view)

    @commands.slash_command(
        name="banlist", description="Xem danh sách thành viên đang bị ban"
    )
    async def banlist(self, inter: disnake.ApplicationCommandInteraction):
        await self._run_banlist(inter)


def setup(bot: commands.Bot):
    bot.add_cog(BanCommands(bot))
