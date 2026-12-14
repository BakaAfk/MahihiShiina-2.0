import disnake
from disnake.ext import commands

import config
from utils.audit_logger import emit_log
from utils.ui import send_error, success_embed


class Clear(commands.Cog):
    """Clear messages command"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def _run_clear(
        self,
        inter: disnake.ApplicationCommandInteraction,
        amount: int,
        member: disnake.Member | None,
    ):
        await inter.response.defer(ephemeral=True)

        def _check(message):
            if member:
                if message.author != member:
                    return False
                _check.count += 1
                return _check.count <= amount
            return True

        _check.count = 0

        if member:
            deleted_messages = await inter.channel.purge(limit=1000, check=_check)
        else:
            deleted_messages = await inter.channel.purge(limit=amount)

        summary = success_embed(
            "Đã dọn dẹp tin nhắn",
            f"Đã xóa thành công **{len(deleted_messages)}** tin nhắn trong {inter.channel.mention}.",
            requester=inter.author,
        )
        if member:
            summary.add_field(name="Bộ lọc thành viên", value=member.mention, inline=True)
        summary.add_field(name="Số lượng yêu cầu", value=f"`{amount}`", inline=True)

        try:
            await inter.edit_original_message(embed=summary)
        except disnake.NotFound:
            await inter.followup.send(embed=summary, ephemeral=True)

        self.bot.dispatch("clear_messages", inter, deleted_messages)

        if inter.guild is not None and not config.is_log_exempt_channel(inter.channel.id):
            await emit_log(
                self.bot,
                guild_id=inter.guild.id,
                category="moderation",
                action="clear_messages",
                level="warn",
                actor=inter.author,
                target=member,
                channel=inter.channel,
                title="Dọn dẹp tin nhắn (/clear)",
                summary=f"{inter.author.display_name} đã xóa {len(deleted_messages)} tin nhắn tại #{getattr(inter.channel, 'name', inter.channel.id)}.",
                details={"deleted_count": len(deleted_messages), "requested": amount},
                respect_ignore_user=False,
            )

    @commands.slash_command(name="clear", description="Xóa nhanh tin nhắn trong kênh hiện tại")
    @commands.has_permissions(manage_messages=True)
    async def clear(
        self,
        inter: disnake.ApplicationCommandInteraction,
        amount: int = commands.Param(ge=1, le=1000, description="Số lượng tin nhắn muốn xóa"),
        member: disnake.Member = commands.Param(default=None, description="Chỉ xóa tin nhắn của thành viên này (tùy chọn)"),
    ):
        await self._run_clear(inter, amount, member)

    @commands.slash_command(name="purge", description="Alias của /clear — Xóa nhanh tin nhắn trong kênh hiện tại")
    @commands.has_permissions(manage_messages=True)
    async def purge(
        self,
        inter: disnake.ApplicationCommandInteraction,
        amount: int = commands.Param(ge=1, le=1000, description="Số lượng tin nhắn muốn xóa"),
        member: disnake.Member = commands.Param(default=None, description="Chỉ xóa tin nhắn của thành viên này (tùy chọn)"),
    ):
        await self._run_clear(inter, amount, member)

    @clear.error
    @purge.error
    async def clear_error(self, inter: disnake.ApplicationCommandInteraction, error):
        if isinstance(error, commands.MissingPermissions):
            await send_error(inter, "Bạn cần quyền `Manage Messages` để sử dụng lệnh này.", title="Thiếu quyền hạn")
        else:
            await send_error(inter, f"Không thể xóa tin nhắn: `{error}`")


def setup(bot: commands.Bot):
    bot.add_cog(Clear(bot))
