"""Slash command to view a quick snapshot and open the live public Server Dashboard."""

from __future__ import annotations

import asyncio

import disnake
from disnake.ext import commands

import config
from utils.activity_db import get_activity_db
from utils.ui import Theme, format_voice_minutes, make_embed, warning_embed


class DashboardCommand(commands.Cog):
    """Quick link & snapshot for the public server dashboard"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def _run_dashboard(self, inter: disnake.ApplicationCommandInteraction):
        if not getattr(config, "DASHBOARD_ENABLED", True):
            await inter.response.send_message(
                embed=warning_embed("Dashboard đang tắt", "Web dashboard hiện chưa được bật trong cấu hình."),
                ephemeral=True,
            )
            return

        guild = inter.guild
        db = get_activity_db()
        totals = await asyncio.to_thread(db.get_guild_totals, guild.id) if guild else {}

        humans = [m for m in guild.members if not m.bot] if guild else []
        online = sum(1 for m in humans if m.status != disnake.Status.offline)
        in_voice = sum(1 for m in humans if m.voice and m.voice.channel)

        url = getattr(config, "DASHBOARD_PUBLIC_URL", f"http://78.154.103.37:{config.DASHBOARD_PORT}")

        embed = make_embed(
            title=f"{guild.name if guild else 'Server'} — Public Dashboard",
            description=(
                "Theo dõi hoạt động công khai của server theo thời gian thực: "
                "số ngày vào server, bảng xếp hạng tin nhắn lịch sử, thời gian voice, biểu đồ hoạt động và Karuta records.\n"
                "*Chỉ hiển thị thống kê công khai — không lưu hay hiển thị nội dung tin nhắn.*"
            ),
            color=Theme.PRIMARY,
            thumbnail=guild.icon.url if guild and guild.icon else None,
            requester=inter.author,
        )
        embed.add_field(name="Thành viên Online", value=f"**{online}** / {len(humans)}", inline=True)
        embed.add_field(name="Tổng tin nhắn", value=f"**{totals.get('total_messages', 0):,}**", inline=True)
        embed.add_field(
            name="Hôm nay",
            value=f"**{totals.get('messages_today', 0):,}** tin • **{totals.get('active_today', 0)}** người",
            inline=True,
        )
        embed.add_field(name="Đang trong Voice", value=f"**{in_voice}** người", inline=True)
        embed.add_field(
            name="Tổng giờ Voice",
            value=f"**{format_voice_minutes(totals.get('total_voice_seconds', 0))}**",
            inline=True,
        )
        embed.add_field(name="Địa chỉ Web", value=f"`{url}`", inline=True)

        base_url = url.rstrip("/")
        view = disnake.ui.View()
        view.add_item(
            disnake.ui.Button(
                label="Mở Server Dashboard",
                style=disnake.ButtonStyle.link,
                url=base_url,
            )
        )
        view.add_item(
            disnake.ui.Button(
                label="maimai B50 Hub",
                style=disnake.ButtonStyle.link,
                url=f"{base_url}/maimai",
            )
        )
        view.add_item(
            disnake.ui.Button(
                label="Admin Panel",
                style=disnake.ButtonStyle.link,
                url=f"{base_url}/admin",
            )
        )
        await inter.response.send_message(embed=embed, view=view)

    @commands.slash_command(name="dashboard", description="Mở bảng thống kê công khai của server trên web")
    async def dashboard(self, inter: disnake.ApplicationCommandInteraction):
        await self._run_dashboard(inter)

    @commands.slash_command(name="dash", description="Alias của /dashboard — Mở bảng thống kê server")
    async def dash(self, inter: disnake.ApplicationCommandInteraction):
        await self._run_dashboard(inter)

    @commands.slash_command(name="stats", description="Alias của /dashboard — Xem nhanh thống kê server")
    async def stats(self, inter: disnake.ApplicationCommandInteraction):
        await self._run_dashboard(inter)


def setup(bot: commands.Bot):
    bot.add_cog(DashboardCommand(bot))
