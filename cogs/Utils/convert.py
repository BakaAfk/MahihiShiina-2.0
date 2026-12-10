import disnake
from disnake.ext import commands

from utils.ui import Theme, make_embed, send_error, truncate


class ConvertHex(commands.Cog):
    """Convert hex to text command"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def _run_hex(self, inter: disnake.ApplicationCommandInteraction, hex_string: str):
        try:
            raw = bytes.fromhex(hex_string.strip())
            text = raw.decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            await send_error(inter, "Chuỗi Hex không hợp lệ hoặc không thể giải mã UTF-8.", title="Hex không hợp lệ")
            return

        safe_text = truncate(text.replace("```", "'''"), 1800)
        embed = make_embed(
            title="Giải mã Hex sang Text",
            description=f"```\n{safe_text}\n```",
            color=Theme.INFO,
            requester=inter.author,
        )
        embed.add_field(name="Kích thước", value=f"`{len(raw)} bytes`", inline=True)
        embed.add_field(name="Độ dài chuỗi", value=f"`{len(text)} ký tự`", inline=True)
        await inter.response.send_message(embed=embed)

    @commands.slash_command(name="hex2text", description="Chuyển đổi chuỗi Hex sang văn bản")
    async def hex2text(
        self,
        inter: disnake.ApplicationCommandInteraction,
        hex_string: str = commands.Param(description="Chuỗi hex cần giải mã"),
    ):
        await self._run_hex(inter, hex_string)

    @commands.slash_command(name="hex", description="Alias của /hex2text — Chuyển đổi chuỗi Hex sang văn bản")
    async def hex_alias(
        self,
        inter: disnake.ApplicationCommandInteraction,
        hex_string: str = commands.Param(description="Chuỗi hex cần giải mã"),
    ):
        await self._run_hex(inter, hex_string)


def setup(bot: commands.Bot):
    bot.add_cog(ConvertHex(bot))
