import disnake
from disnake.ext import commands

from utils.ui import send_error, success_embed


class SetNickname(commands.Cog):
    """Set nickname for a user"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def _run_setnick(
        self,
        inter: disnake.ApplicationCommandInteraction,
        nickname: str,
        user: disnake.Member | None,
    ):
        target = user or inter.author
        old_nick = target.display_name
        await target.edit(nick=nickname)

        embed = success_embed(
            "Đã cập nhật Nickname",
            f"Đã đổi tên hiển thị của {target.mention}.",
            thumbnail=target.display_avatar.url,
            requester=inter.author,
        )
        embed.add_field(name="Trước đó", value=f"`{old_nick}`", inline=True)
        embed.add_field(name="Hiện tại", value=f"`{nickname}`", inline=True)
        await inter.response.send_message(embed=embed)

    @commands.slash_command(name="setnick", description="Đổi nickname cho thành viên")
    @commands.has_permissions(manage_nicknames=True)
    async def setnick(
        self,
        inter: disnake.ApplicationCommandInteraction,
        nickname: str = commands.Param(description="Nickname mới (tối đa 32 ký tự)", max_length=32),
        user: disnake.Member = commands.Param(default=None, description="Thành viên cần đổi nickname"),
    ):
        await self._run_setnick(inter, nickname, user)

    @commands.slash_command(name="nick", description="Alias của /setnick — Đổi nickname cho thành viên")
    @commands.has_permissions(manage_nicknames=True)
    async def nick(
        self,
        inter: disnake.ApplicationCommandInteraction,
        nickname: str = commands.Param(description="Nickname mới (tối đa 32 ký tự)", max_length=32),
        user: disnake.Member = commands.Param(default=None, description="Thành viên cần đổi nickname"),
    ):
        await self._run_setnick(inter, nickname, user)

    @setnick.error
    @nick.error
    async def setnick_error(self, inter: disnake.ApplicationCommandInteraction, error):
        if isinstance(error, commands.MissingPermissions):
            await send_error(inter, "Bạn cần quyền `Manage Nicknames` để sử dụng lệnh này.", title="Thiếu quyền hạn")
        else:
            await send_error(inter, f"Không thể đổi nickname: `{error}`")


def setup(bot: commands.Bot):
    bot.add_cog(SetNickname(bot))
