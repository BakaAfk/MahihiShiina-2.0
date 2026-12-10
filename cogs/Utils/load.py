import time

import disnake
from disnake.ext import commands
import psutil

from utils.ui import Theme, format_duration, make_embed, progress_bar


class Stat(commands.Cog):
    """Statistics command to check server load"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def _run_load(self, inter: disnake.ApplicationCommandInteraction):
        cpu = psutil.cpu_percent(interval=None)
        mem = psutil.virtual_memory()
        ram_used = mem.used / 1048576
        ram_total = mem.total / 1048576

        start_time = getattr(self.bot, "start_time", None)
        uptime_text = format_duration(time.time() - start_time) if start_time else "Không rõ"
        ws_ms = round(self.bot.latency * 1000)

        peak = max(cpu, mem.percent)
        if peak < 65:
            color = Theme.SUCCESS
        elif peak < 85:
            color = Theme.WARNING
        else:
            color = Theme.ERROR

        bot_avatar = self.bot.user.display_avatar.url if self.bot.user else None
        embed = make_embed(
            title="Trạng thái hệ thống",
            color=color,
            thumbnail=bot_avatar,
            requester=inter.author,
        )
        embed.add_field(
            name="CPU",
            value=f"`{progress_bar(cpu)}` **{cpu:.1f}%**",
            inline=False,
        )
        embed.add_field(
            name="RAM",
            value=f"`{progress_bar(mem.percent)}` **{mem.percent:.1f}%** (`{ram_used:.0f} / {ram_total:.0f} MB`)",
            inline=False,
        )
        embed.add_field(name="Uptime", value=uptime_text, inline=True)
        embed.add_field(name="Latency", value=f"`{ws_ms} ms`", inline=True)
        embed.add_field(
            name="Modules",
            value=f"`{len(self.bot.cogs)}` cogs • `{len(self.bot.slash_commands)}` lệnh",
            inline=True,
        )
        await inter.response.send_message(embed=embed)

    @commands.slash_command(name="load", description="Kiểm tra hiệu năng và trạng thái của bot")
    async def load(self, inter: disnake.ApplicationCommandInteraction):
        await self._run_load(inter)

    @commands.slash_command(name="status", description="Alias của /load — Kiểm tra hiệu năng hệ thống")
    async def status(self, inter: disnake.ApplicationCommandInteraction):
        await self._run_load(inter)


def setup(bot: commands.Bot):
    bot.add_cog(Stat(bot))
