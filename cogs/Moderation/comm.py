import disnake
from disnake.ext import commands

from utils.audit_logger import emit_log
from utils.ui import send_error, success_embed, truncate


class Communication(commands.Cog):
    """Send direct messages to users through the bot"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def _run_comm(
        self,
        inter: disnake.ApplicationCommandInteraction,
        user: disnake.User,
        message: str,
        attachment: disnake.Attachment | None,
    ):
        await inter.response.defer(ephemeral=True)
        await user.send(message)
        if attachment:
            await user.send(file=await attachment.to_file())

        embed = success_embed(
            "Đã gửi tin nhắn DM",
            f"Tin nhắn đã được chuyển tới {user.mention}.",
            thumbnail=user.display_avatar.url,
            requester=inter.author,
        )
        embed.add_field(name="Nội dung", value=truncate(message, 900), inline=False)
        if attachment:
            embed.add_field(name="Tệp đính kèm", value=f"[{attachment.filename}]({attachment.url})", inline=False)

        await inter.edit_original_message(embed=embed)
        if inter.guild is not None:
            await emit_log(
                self.bot,
                guild_id=inter.guild.id,
                category="moderation",
                action="comm_dm",
                level="info",
                actor=inter.author,
                target=user,
                title="Gửi DM qua Bot (/comm)",
                summary=f"{inter.author.display_name} gửi DM tới {user} ({user.id}).",
                details={"has_attachment": bool(attachment), "length": len(message)},
                send_to_discord=False,
                respect_ignore_user=False,
            )

    @commands.slash_command(name="comm", description="Gửi tin nhắn riêng (DM) tới người dùng qua bot")
    @commands.has_permissions(administrator=True)
    async def comm(
        self,
        inter: disnake.ApplicationCommandInteraction,
        user: disnake.User = commands.Param(description="Người nhận DM"),
        *,
        message: str = commands.Param(description="Nội dung tin nhắn"),
        attachment: disnake.Attachment = commands.Param(default=None, description="Tệp đính kèm (tùy chọn)"),
    ):
        await self._run_comm(inter, user, message, attachment)

    @commands.slash_command(name="dm", description="Alias của /comm — Gửi tin nhắn riêng (DM) tới người dùng")
    @commands.has_permissions(administrator=True)
    async def dm(
        self,
        inter: disnake.ApplicationCommandInteraction,
        user: disnake.User = commands.Param(description="Người nhận DM"),
        *,
        message: str = commands.Param(description="Nội dung tin nhắn"),
        attachment: disnake.Attachment = commands.Param(default=None, description="Tệp đính kèm (tùy chọn)"),
    ):
        await self._run_comm(inter, user, message, attachment)

    @comm.error
    @dm.error
    async def comm_error(self, inter: disnake.ApplicationCommandInteraction, error):
        if isinstance(error, commands.MissingPermissions):
            await send_error(inter, "Bạn cần quyền `Administrator` để sử dụng lệnh này.", title="Thiếu quyền hạn")
        else:
            await send_error(inter, f"Không thể gửi DM: `{error}`")


def setup(bot: commands.Bot):
    bot.add_cog(Communication(bot))
