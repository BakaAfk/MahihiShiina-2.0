import time

import disnake
from disnake.ext import commands

from utils.ui import Theme, make_embed


class PingCommand(commands.Cog):
    """Check the bot's latency"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def _run_ping(self, inter: disnake.ApplicationCommandInteraction):
        ws_ms = round(self.bot.latency * 1000)

        if ws_ms < 100:
            color, quality = Theme.SUCCESS, "Rất mượt"
        elif ws_ms < 220:
            color, quality = Theme.WARNING, "Ổn định"
        else:
            color, quality = Theme.ERROR, "Độ trễ cao"

        started = time.perf_counter()
        embed = make_embed(
            title="Pong!",
            description="Đang đo độ trễ phản hồi API...",
            color=color,
            requester=inter.author,
        )
        embed.add_field(name="WebSocket", value=f"`{ws_ms} ms`", inline=True)
        embed.add_field(name="Trạng thái", value=quality, inline=True)
        await inter.response.send_message(embed=embed)

        api_ms = round((time.perf_counter() - started) * 1000)
        embed.description = None
        embed.add_field(name="API Round-trip", value=f"`{api_ms} ms`", inline=True)
        await inter.edit_original_message(embed=embed)

    @commands.slash_command(name="ping", description="Check độ trễ của bot")
    async def ping(self, inter: disnake.ApplicationCommandInteraction):
        await self._run_ping(inter)

    @commands.slash_command(name="latency", description="Alias của /ping — Check độ trễ của bot")
    async def latency(self, inter: disnake.ApplicationCommandInteraction):
        await self._run_ping(inter)


def setup(bot: commands.Bot):
    bot.add_cog(PingCommand(bot))
