from datetime import datetime, timezone

import disnake
from disnake.ext import commands

import config
from utils.ui import Theme, make_embed, truncate


class ServerInfo(commands.Cog):
    """Get information about the server"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def _run_serverinfo(self, inter: disnake.ApplicationCommandInteraction):
        guild = inter.guild
        if not guild:
            return

        humans = [m for m in guild.members if not m.bot]
        bots = [m for m in guild.members if m.bot]

        online = sum(1 for m in humans if m.status == disnake.Status.online)
        idle = sum(1 for m in humans if m.status == disnake.Status.idle)
        dnd = sum(1 for m in humans if m.status == disnake.Status.dnd)
        offline = sum(1 for m in humans if m.status == disnake.Status.offline)

        created_ts = int(guild.created_at.timestamp())
        age_days = max(0, (datetime.now(timezone.utc) - guild.created_at).days)
        owner_text = guild.owner.mention if guild.owner else "Không xác định"

        staff_roles = [r for r in reversed(guild.roles) if not r.is_default() and not r.managed][:2]

        embed = make_embed(
            title=f"Thông tin Server — {guild.name}",
            description=guild.description or f"ID Server: `{guild.id}`",
            color=Theme.PRIMARY,
            thumbnail=guild.icon.url if guild.icon else None,
            image=guild.banner.url if guild.banner else None,
            requester=inter.author,
        )

        embed.add_field(name="Chủ sở hữu", value=owner_text, inline=True)
        embed.add_field(
            name="Thành lập",
            value=f"<t:{created_ts}:D>\n({age_days:,} ngày tuổi)",
            inline=True,
        )
        embed.add_field(
            name="Server Boost",
            value=f"Cấp **{guild.premium_tier}** ({guild.premium_subscription_count} boosts)",
            inline=True,
        )

        embed.add_field(
            name=f"Thành viên ({guild.member_count})",
            value=(
                f"Người: **{len(humans)}** • Bot: **{len(bots)}**\n"
                f"Online: `{online}` • Idle: `{idle}` • DND: `{dnd}` • Offline: `{offline}`"
            ),
            inline=False,
        )

        embed.add_field(
            name="Kênh",
            value=(
                f"Text: **{len(guild.text_channels)}**\n"
                f"Voice: **{len(guild.voice_channels)}**\n"
                f"Danh mục: **{len(guild.categories)}**"
            ),
            inline=True,
        )
        embed.add_field(
            name="Tài nguyên",
            value=(
                f"Roles: **{len(guild.roles) - 1}**\n"
                f"Emojis: **{len(guild.emojis)}**\n"
                f"Stickers: **{len(guild.stickers)}**"
            ),
            inline=True,
        )

        if staff_roles:
            staff_lines = []
            for role in staff_roles:
                members_str = ", ".join(m.display_name for m in role.members[:8]) or "Chưa có"
                if len(role.members) > 8:
                    members_str += f" (+{len(role.members) - 8})"
                staff_lines.append(f"**{role.name}:** {members_str}")
            embed.add_field(name="Ban quản trị", value=truncate("\n".join(staff_lines), 1024), inline=False)

        if bots:
            bots_preview = truncate(", ".join(b.mention for b in bots), 500)
            embed.add_field(name=f"Danh sách Bot ({len(bots)})", value=bots_preview, inline=False)

        view = None
        dashboard_url = getattr(config, "DASHBOARD_PUBLIC_URL", "")
        if getattr(config, "DASHBOARD_ENABLED", False) and dashboard_url:
            view = disnake.ui.View()
            view.add_item(
                disnake.ui.Button(
                    label="Xem Server Dashboard",
                    style=disnake.ButtonStyle.link,
                    url=dashboard_url,
                )
            )

        if view:
            await inter.response.send_message(embed=embed, view=view)
        else:
            await inter.response.send_message(embed=embed)

    @commands.slash_command(name="serverinfo", description="Xem thông tin chi tiết của server")
    async def serverinfo(self, inter: disnake.ApplicationCommandInteraction):
        await self._run_serverinfo(inter)

    @commands.slash_command(name="si", description="Alias của /serverinfo — Xem thông tin server")
    async def si(self, inter: disnake.ApplicationCommandInteraction):
        await self._run_serverinfo(inter)

    @commands.slash_command(name="sinfo", description="Alias của /serverinfo — Xem thông tin server")
    async def sinfo(self, inter: disnake.ApplicationCommandInteraction):
        await self._run_serverinfo(inter)


def setup(bot: commands.Bot):
    bot.add_cog(ServerInfo(bot))
