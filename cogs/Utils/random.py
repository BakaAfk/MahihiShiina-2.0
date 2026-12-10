import random

import disnake
from disnake.ext import commands

from utils.ui import Theme, make_embed, send_error, warning_embed


class RerollView(disnake.ui.View):
    def __init__(self, author: disnake.abc.User, max_value: int, count: int = 1):
        super().__init__(timeout=90.0)
        self.author = author
        self.max_value = max_value
        self.count = count

    def build_embed(self, rolled: int) -> disnake.Embed:
        return make_embed(
            title="Random Roll",
            description=f"# **{rolled:,}**\nPhạm vi: `0` — `{self.max_value:,}`",
            color=Theme.GAME,
            requester=self.author,
            footer=f"Lượt roll #{self.count} • Yêu cầu bởi {self.author.display_name}",
            footer_icon=self.author.display_avatar.url,
        )

    @disnake.ui.button(label="Roll lại", style=disnake.ButtonStyle.primary)
    async def reroll(self, button: disnake.ui.Button, interaction: disnake.MessageInteraction):
        if interaction.author.id != self.author.id:
            await interaction.response.send_message(
                embed=warning_embed("Không phải lượt của bạn", "Hãy dùng `/random` để roll riêng.", use_now=False),
                ephemeral=True,
            )
            return
        self.count += 1
        rolled = random.randint(0, self.max_value)
        await interaction.response.edit_message(embed=self.build_embed(rolled), view=self)


class RandomNumber(commands.Cog):
    """Random number command"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def _run_random(self, inter: disnake.ApplicationCommandInteraction, value: int):
        if value < 0:
            await send_error(inter, "Giá trị `value` phải lớn hơn hoặc bằng `0`.")
            return

        rolled = random.randint(0, value)
        view = RerollView(inter.author, value)
        await inter.response.send_message(embed=view.build_embed(rolled), view=view)

    @commands.slash_command(name="random", description="Random số từ 0 đến value")
    async def random(
        self,
        inter: disnake.ApplicationCommandInteraction,
        value: int = commands.Param(default=100, description="Giá trị tối đa (>= 0)", ge=0),
    ):
        await self._run_random(inter, value)

    @commands.slash_command(name="roll", description="Alias của /random — Random số từ 0 đến value")
    async def roll(
        self,
        inter: disnake.ApplicationCommandInteraction,
        value: int = commands.Param(default=100, description="Giá trị tối đa (>= 0)", ge=0),
    ):
        await self._run_random(inter, value)


def setup(bot: commands.Bot):
    bot.add_cog(RandomNumber(bot))
